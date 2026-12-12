from copy import deepcopy
from datetime import timedelta
from importlib import import_module
from types import SimpleNamespace

import pytest
from django.apps import apps
from django.conf import settings
from django.contrib.auth.models import AnonymousUser
from django.core.cache import cache
from django.db import connection
from django.template.loader import render_to_string
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import override
from django_scopes import scopes_disabled

from eventyay.base.models import Submission, SubmissionStates, SubmissionType, TalkSlot
from eventyay.base.models.cfp import default_fields
from eventyay.cfp.flow import (
    FIELD_DEFAULTS,
    FIELD_STEP_MAP,
    CfPFlow,
    ProfileStep,
    get_field_default,
    get_flow_field_entry,
    get_flow_field_texts,
)
from eventyay.common.session_video import (
    ensure_session_video_question,
    session_videos_enabled,
    set_submission_video_urls,
)
from eventyay.orga.forms.cfp import CfPBuiltinFieldSettingsForm, CfPSettingsForm
from eventyay.submission.forms.submission import InfoForm


@pytest.fixture(autouse=True)
def _disable_scopes():
    with scopes_disabled():
        yield


def test_field_step_map_and_defaults_coverage():
    """Verify all 23 built-in fields are mapped and have defaults."""
    assert len(FIELD_STEP_MAP) == 23
    fields_without_help_text = {
        'title',
        'submission_type',
        'track',
        'content_locale',
        'slides',
        'do_not_record',
        'fullname',
        'avatar',
        'availabilities',
        'social_links',
    }
    for field_key, step in FIELD_STEP_MAP.items():
        assert step in ('info', 'profile')
        assert field_key in FIELD_DEFAULTS
        assert 'label' in FIELD_DEFAULTS[field_key]
        assert 'help_text' in FIELD_DEFAULTS[field_key]

        label = get_field_default(field_key, 'label', 'en')
        help_text = get_field_default(field_key, 'help_text', 'en')
        assert isinstance(label, str) and len(label) > 0
        assert isinstance(help_text, str)
        if field_key in fields_without_help_text:
            assert help_text == ''
        else:
            assert len(help_text) > 0


def test_builtin_field_settings_form_initial_defaults(event):
    """Verify form initializes with default strings when no custom flow is configured."""
    event.locale_array = 'en,de'
    event.save()
    event.__dict__.pop('locales', None)
    form = CfPBuiltinFieldSettingsForm(event=event, field_key='organization')
    assert 'label' in form.fields
    assert 'help_text' in form.fields
    assert 'enable_gravatar' not in form.fields

    default_en_label = get_field_default('organization', 'label', 'en')
    default_en_help = get_field_default('organization', 'help_text', 'en')
    assert form.initial['label'].data['en'] == default_en_label
    assert form.initial['help_text'].data['en'] == default_en_help


def test_builtin_field_settings_form_avatar_has_no_gravatar_option(event):
    """Verify the speaker photo settings no longer offer a Gravatar option."""
    form = CfPBuiltinFieldSettingsForm(event=event, field_key='avatar')
    assert 'enable_gravatar' not in form.fields

    post_data = {
        'label_0': 'Speaker Photo',
        'help_text_0': 'Please upload your photo.',
    }
    bound_form = CfPBuiltinFieldSettingsForm(event=event, field_key='avatar', data=post_data)
    assert bound_form.is_valid(), bound_form.errors
    bound_form.save()

    event.cfp.refresh_from_db()
    assert 'cfp_enable_gravatar' not in event.cfp.settings


def test_builtin_field_settings_form_save_and_editor_sync(event):
    """Verify changes saved in settings form persist to flow config and sync with Editor."""
    event.locale_array = 'en,de'
    event.save()
    event.__dict__.pop('locales', None)
    lang_codes = [l[0] for l in settings.LANGUAGES]
    en_idx = lang_codes.index('en')
    de_idx = lang_codes.index('de')
    post_data = {
        f'label_{en_idx}': 'Organization / Company',
        f'label_{de_idx}': 'Organisation / Unternehmen',
        f'help_text_{en_idx}': 'Which company do you represent?',
        f'help_text_{de_idx}': 'Welches Unternehmen vertreten Sie?',
    }
    form = CfPBuiltinFieldSettingsForm(event=event, field_key='organization', data=post_data)
    assert form.is_valid(), form.errors
    form.save()

    flow_config = event.cfp.settings.get('flow')
    assert flow_config is not None
    steps = flow_config.get('steps', {})
    profile_fields = steps.get('profile', {}).get('fields', [])
    org_field = next((f for f in profile_fields if f.get('key') == 'organization'), None)
    assert org_field is not None
    assert org_field['label']['en'] == 'Organization / Company'
    assert org_field['label']['de'] == 'Organisation / Unternehmen'
    assert org_field['help_text']['en'] == 'Which company do you represent?'
    assert org_field['help_text']['de'] == 'Welches Unternehmen vertreten Sie?'

    # Verify synchronization with Editor config
    flow = CfPFlow(event)
    editor_steps = flow.get_editor_config()
    editor_profile_step = next(s for s in editor_steps if s['identifier'] == 'profile')
    editor_org = next((f for f in editor_profile_step['fields'] if f.get('key') == 'organization'), None)
    assert editor_org is not None
    assert editor_org['label'].data['en'] == 'Organization / Company'
    assert editor_org['help_text'].data['en'] == 'Which company do you represent?'


def test_builtin_field_settings_view_get_and_post(organizer_client, event):
    """Verify CfPBuiltinFieldSettings view handles GET, POST save, and 404 for unknown fields."""
    url = reverse(
        'orga:cfp.field.settings',
        kwargs={'organizer': event.organizer.slug, 'event': event.slug, 'field': 'abstract'},
    )
    response = organizer_client.get(url)
    assert response.status_code == 200
    assert 'Field settings:' in response.content.decode()

    # Unknown field raises 404
    bad_url = reverse(
        'orga:cfp.field.settings',
        kwargs={'organizer': event.organizer.slug, 'event': event.slug, 'field': 'nonexistent_field'},
    )
    bad_response = organizer_client.get(bad_url)
    assert bad_response.status_code == 404

    # POST save
    post_data = {
        'label_0': 'Custom Abstract Title',
        'help_text_0': 'Give a short summary of your talk.',
    }
    post_response = organizer_client.post(url, post_data)
    assert post_response.status_code == 302
    assert post_response.url == url

    # Check updated form initial
    get_response = organizer_client.get(url)
    assert get_response.status_code == 200
    assert 'Custom Abstract Title' in get_response.content.decode()


def test_builtin_field_settings_reset_to_default(organizer_client, event):
    """Verify Reset to default removes custom labels and help text so all locales fall back to dynamic translations."""
    event.locale_array = 'en,de'
    event.save()
    event.__dict__.pop('locales', None)
    url = reverse(
        'orga:cfp.field.settings',
        kwargs={'organizer': event.organizer.slug, 'event': event.slug, 'field': 'title'},
    )

    # First, save customized values in both en and de
    lang_codes = [l[0] for l in settings.LANGUAGES]
    en_idx = lang_codes.index('en')
    de_idx = lang_codes.index('de')
    post_data = {
        f'label_{en_idx}': 'Custom Title EN',
        f'label_{de_idx}': 'Custom Title DE',
        f'help_text_{en_idx}': 'Custom Help EN',
        f'help_text_{de_idx}': 'Custom Help DE',
    }
    save_response = organizer_client.post(url, post_data)
    assert save_response.status_code == 302

    # Now post reset
    reset_response = organizer_client.post(url, {'action': 'reset'})
    assert reset_response.status_code == 302

    # Verify custom keys are popped so all locales cleanly fall back to defaults
    event.cfp.refresh_from_db()
    flow_config = event.cfp.settings.get('flow', {})
    fields = flow_config.get('steps', {}).get('info', {}).get('fields', [])
    title_field = next((f for f in fields if f.get('key') == 'title'), None)
    assert title_field is not None
    assert 'label' not in title_field
    assert 'help_text' not in title_field



def test_forms_overview_renders_settings_links_and_custom_labels(organizer_client, event):
    """Verify Forms overview page renders settings buttons and custom field label under field name."""
    # Customize a field first
    url = reverse(
        'orga:cfp.field.settings',
        kwargs={'organizer': event.organizer.slug, 'event': event.slug, 'field': 'notes'},
    )
    post_response = organizer_client.post(url, {
        'label_0': 'Private Notes for Committee',
        'help_text_0': 'Only organizers will see these notes.',
    })
    assert post_response.status_code == 302

    overview_url = reverse(
        'orga:cfp.questions.view',
        kwargs={'organizer': event.organizer.slug, 'event': event.slug},
    )
    response = organizer_client.get(overview_url)
    assert response.status_code == 200
    content = response.content.decode()

    # Verify settings link for notes is rendered
    assert url in content
    # Verify standard field name and custom label below it are displayed
    assert 'Notes' in content
    assert 'Private Notes for Committee' in content
    # Verify the old floating photo-settings popover is not in the overview page
    assert 'profile-picture-settings-popover' not in content

    # Verify custom help text is rendered on the settings page
    settings_response = organizer_client.get(url)
    assert settings_response.status_code == 200
    assert 'Only organizers will see these notes.' in settings_response.content.decode()



def test_speaker_photo_source_and_license_public_visibility(event):
    event.cfp.fields['avatar_source']['public'] = False
    event.cfp.fields['avatar_license']['public'] = False
    event.cfp.save(update_fields=['fields'])
    init_form = CfPSettingsForm(read_only=False, locales=event.locales, obj=event, prefix='settings')

    assert init_form.fields['cfp_public_avatar_source'].initial is False
    assert init_form.fields['cfp_public_avatar_license'].initial is False

    post_data = {}
    for name, field in init_form.fields.items():
        if name == 'content_locales':
            post_data[f'settings-{name}'] = event.locales
        elif name in {'cfp_public_avatar_source', 'cfp_public_avatar_license'}:
            continue
        elif hasattr(field, 'choices'):
            valid_choices = [c[0] for c in field.choices if c[0]]
            fallback_val = valid_choices[0] if valid_choices else ''
            post_data[f'settings-{name}'] = field.initial if field.initial in valid_choices else fallback_val
        elif field.initial is not None:
            post_data[f'settings-{name}'] = field.initial

    post_data['settings-cfp_public_avatar_source'] = 'on'
    bound_form = CfPSettingsForm(
        read_only=False,
        locales=event.locales,
        obj=event,
        data=post_data,
        prefix='settings',
    )
    assert bound_form.is_valid(), bound_form.errors
    bound_form.save()

    event.cfp.refresh_from_db()
    assert event.cfp.is_field_public('avatar_source') is True
    assert event.cfp.is_field_public('avatar_license') is False


def test_avatar_attribution_public_migration_backfill(event):
    migration = import_module('eventyay.base.migrations.0110_default_avatar_attribution_public')
    fields = deepcopy(event.cfp.fields)
    fields['avatar_source']['public'] = False
    fields['avatar_license']['public'] = False
    fields['custom_field'] = {'public': False, 'marker': 'preserve'}
    event.cfp.fields = fields
    event.cfp.save(update_fields=['fields'])

    schema_editor = SimpleNamespace(connection=connection)
    migration.make_avatar_attribution_public(apps, schema_editor)

    event.cfp.refresh_from_db()
    assert event.cfp.fields['avatar_source']['public'] is True
    assert event.cfp.fields['avatar_license']['public'] is True
    assert event.cfp.fields['custom_field'] == {'public': False, 'marker': 'preserve'}
    updated_fields = deepcopy(event.cfp.fields)

    migration.make_avatar_attribution_public(apps, schema_editor)

    event.cfp.refresh_from_db()
    assert event.cfp.fields == updated_fields


def test_profile_step_social_links_context(event, rf):
    """Verify ProfileStep passes configured social_links label and help text to context."""
    event.cfp.settings['flow'] = {
        'steps': {
            'profile': {
                'fields': [
                    {
                        'key': 'social_links',
                        'label': {'en': 'Custom Social Media Heading'},
                        'help_text': {'en': 'Add your LinkedIn or Twitter profile.'},
                    }
                ]
            }
        }
    }
    event.cfp.settings['cfp_request_social_links'] = True
    event.cfp.save(update_fields=['settings'])

    request = rf.get('/cfp/')
    request.user = AnonymousUser()
    request.event = event
    request.LANGUAGE_CODE = 'en'
    step = ProfileStep(event)
    step.request = request
    step.cfp_session = {'data': {}, 'files': {}}

    context = step.get_context_data()
    assert context['social_links_label'] == 'Custom Social Media Heading'
    assert context['social_links_help_text'] == 'Add your LinkedIn or Twitter profile.'


def test_builtin_field_settings_explicitly_empty_help_text_and_disabled_locales(event):
    """Verify empty help text is preserved (not replaced with default) and disabled locales are retained on save."""
    event.locale_array = 'en'
    event.save()
    event.__dict__.pop('locales', None)
    event.cfp.settings['flow'] = {
        'steps': {
            'profile': {
                'fields': [
                    {
                        'key': 'job_title',
                        'label': {'en': 'Job Title EN', 'de': 'Berufsbezeichnung DE'},
                        'help_text': {'en': ''},
                    }
                ]
            }
        }
    }
    event.cfp.save(update_fields=['settings'])

    form = CfPBuiltinFieldSettingsForm(event=event, field_key='job_title')
    assert form.initial['help_text'].data['en'] == ''

    post_data = {
        'label_0': 'Updated Job Title EN',
        'help_text_0': '',
    }
    bound_form = CfPBuiltinFieldSettingsForm(event=event, field_key='job_title', data=post_data)
    assert bound_form.is_valid(), bound_form.errors
    bound_form.save()

    event.cfp.refresh_from_db()
    flow_config = event.cfp.settings.get('flow', {})
    fields = flow_config.get('steps', {}).get('profile', {}).get('fields', [])
    job_field = next((f for f in fields if f.get('key') == 'job_title'), None)
    assert job_field is not None
    assert job_field['label']['en'] == 'Updated Job Title EN'
    assert job_field['label']['de'] == 'Berufsbezeichnung DE'
    assert job_field['help_text']['en'] == ''


def test_builtin_field_settings_form_valid_redirect(organizer_client, event):
    """Verify form_valid redirects back to the field settings page."""
    url = reverse(
        'orga:cfp.field.settings',
        kwargs={'organizer': event.organizer.slug, 'event': event.slug, 'field': 'title'},
    )
    post_data = {
        'label_0': 'My Proposal Title',
        'help_text_0': 'My Help Text',
    }
    response = organizer_client.post(url, post_data)
    assert response.status_code == 302
    assert response.url == url


def test_builtin_field_settings_help_text_sanitized(event):
    """Verify malicious script/handlers in custom help text are sanitized on form save."""
    post_data = {
        'label_0': 'Session Abstract',
        'help_text_0': '<script>alert("xss")</script><p>Safe explanation</p><img src=x onerror=alert(1)>',
    }
    form = CfPBuiltinFieldSettingsForm(event=event, field_key='abstract', data=post_data)
    assert form.is_valid(), form.errors
    form.save()

    event.cfp.refresh_from_db()
    flow_config = event.cfp.settings.get('flow', {})
    fields = flow_config.get('steps', {}).get('info', {}).get('fields', [])
    abstract_field = next((f for f in fields if f.get('key') == 'abstract'), None)
    assert abstract_field is not None
    saved_help = abstract_field['help_text']['en']
    assert '<script>' not in saved_help
    assert 'onerror' not in saved_help
    assert 'Safe explanation' in saved_help


def test_profile_step_social_links_help_text_sanitized(event, rf):
    """Verify ProfileStep sanitizes malicious script in social links help text."""
    event.__dict__.pop('cfp_flow', None)
    event.cfp.settings['flow'] = {
        'steps': {
            'profile': {
                'fields': [
                    {
                        'key': 'social_links',
                        'label': {'en': 'Socials'},
                        'help_text': {'en': '<script>alert("pwned")</script>Connect with us'},
                    }
                ]
            }
        }
    }
    event.cfp.settings['cfp_request_social_links'] = True
    event.cfp.save(update_fields=['settings'])

    request = rf.get('/cfp/')
    request.user = AnonymousUser()
    request.event = event
    request.LANGUAGE_CODE = 'en'
    step = ProfileStep(event)
    step.request = request
    step.cfp_session = {'data': {}, 'files': {}}
    context = step.get_context_data()
    assert '<script>' not in context['social_links_help_text']
    assert 'Connect with us' in context['social_links_help_text']


def test_builtin_field_settings_dict_fields_mapping_keys_preserved(event):
    """Verify steps using dict mapping for fields retain existing field settings on save and reset."""
    event.cfp.settings['flow'] = {
        'steps': {
            'info': {
                'fields': {
                    'title': {'label': {'en': 'Existing Title'}, 'request': 'required'},
                    'abstract': {'label': {'en': 'Existing Abstract'}, 'request': 'optional'},
                }
            }
        }
    }
    event.cfp.save(update_fields=['settings'])

    post_data = {
        'label_0': 'Brand New Title',
        'help_text_0': 'Title help',
    }
    form = CfPBuiltinFieldSettingsForm(event=event, field_key='title', data=post_data)
    assert form.is_valid(), form.errors
    form.save()

    event.cfp.refresh_from_db()
    flow_config = event.cfp.settings.get('flow', {})
    fields = flow_config.get('steps', {}).get('info', {}).get('fields', [])
    # Verify abstract field is NOT lost
    abstract_field = next((f for f in fields if f.get('key') == 'abstract'), None)
    assert abstract_field is not None
    assert abstract_field['label']['en'] == 'Existing Abstract'

    # Verify title was updated
    title_field = next((f for f in fields if f.get('key') == 'title'), None)
    assert title_field is not None
    assert title_field['label']['en'] == 'Brand New Title'


def test_builtin_field_settings_identical_translations_preserved(event):
    """Verify intentionally identical translations across locales are preserved and not overwritten with gettext."""
    event.locale_array = 'en,de'
    event.save()
    event.__dict__.pop('locales', None)

    lang_codes = [l[0] for l in settings.LANGUAGES]
    en_idx = lang_codes.index('en')
    de_idx = lang_codes.index('de')

    post_data = {
        f'label_{en_idx}': 'Topic area',
        f'label_{de_idx}': 'Topic area',
        f'help_text_{en_idx}': 'Choose your track',
        f'help_text_{de_idx}': 'Choose your track',
    }
    form = CfPBuiltinFieldSettingsForm(event=event, field_key='track', data=post_data)
    assert form.is_valid(), form.errors
    form.save()

    event.cfp.refresh_from_db()
    flow_config = event.cfp.settings.get('flow', {})
    fields = flow_config.get('steps', {}).get('info', {}).get('fields', [])
    track_field = next((f for f in fields if f.get('key') == 'track'), None)
    assert track_field is not None
    assert track_field['label']['en'] == 'Topic area'
    assert track_field['label']['de'] == 'Topic area'
    assert track_field['help_text']['en'] == 'Choose your track'
    assert track_field['help_text']['de'] == 'Choose your track'


def test_builtin_field_settings_avatar_atomic_save(event, monkeypatch):
    """Verify the avatar flow config is not half-saved when the write fails."""
    post_data = {
        'label_0': 'My Avatar',
        'help_text_0': 'Upload avatar',
    }
    form = CfPBuiltinFieldSettingsForm(event=event, field_key='avatar', data=post_data)
    assert form.is_valid()

    real_save = event.cfp.save

    def save_then_fail(*args, **kwargs):
        real_save(*args, **kwargs)
        raise RuntimeError('Simulated failure after the database write')

    monkeypatch.setattr(event.cfp, 'save', save_then_fail)
    with pytest.raises(RuntimeError):
        form.save()

    event.cfp.refresh_from_db()
    assert 'My Avatar' not in str(event.cfp.settings.get('flow', {}))


def test_builtin_field_settings_reset_to_default_without_active_lang(organizer_client, event):
    """Verify reset clears custom label and help_text from flow config and falls back to dynamic defaults."""
    event.locale_array = 'en,de'
    event.save()
    event.__dict__.pop('locales', None)
    url = reverse(
        'orga:cfp.field.settings',
        kwargs={'organizer': event.organizer.slug, 'event': event.slug, 'field': 'title'},
    )

    lang_codes = [l[0] for l in settings.LANGUAGES]
    en_idx = lang_codes.index('en')
    de_idx = lang_codes.index('de')
    post_data = {
        f'label_{en_idx}': 'Custom Title EN',
        f'label_{de_idx}': 'Custom Title DE',
        f'help_text_{en_idx}': 'Custom Help EN',
        f'help_text_{de_idx}': 'Custom Help DE',
    }
    organizer_client.post(url, post_data)

    reset_response = organizer_client.post(url, {'action': 'reset'})
    assert reset_response.status_code == 302

    event.cfp.refresh_from_db()
    flow_config = event.cfp.settings.get('flow', {})
    fields = flow_config.get('steps', {}).get('info', {}).get('fields', [])
    title_field = next((f for f in fields if f.get('key') == 'title'), None)
    assert title_field is not None
    assert 'label' not in title_field
    assert 'help_text' not in title_field

    # Verify form reopens with platform defaults for all locales
    get_response = organizer_client.get(url)
    assert get_response.status_code == 200
    form = get_response.context['form']
    assert form.initial['label'].data['en'] == get_field_default('title', 'label', 'en')
    assert form.initial['label'].data['de'] == get_field_default('title', 'label', 'de')


def test_builtin_field_settings_template_stacked_locales(organizer_client, event):
    """Verify multilingual event renders all language inputs stacked simultaneously."""
    event.locale_array = 'en,de'
    event.save()
    event.__dict__.pop('locales', None)
    url = reverse(
        'orga:cfp.field.settings',
        kwargs={'organizer': event.organizer.slug, 'event': event.slug, 'field': 'title'},
    )
    response = organizer_client.get(url)
    assert response.status_code == 200
    content = response.content.decode()

    # Form renders both locale inputs simultaneously
    assert 'lang="en"' in content
    assert 'lang="de"' in content


def test_builtin_field_settings_non_english_fallback_locale(organizer_client, event):
    """Verify event configured only in German clears custom keys on reset and defaults cleanly."""
    event.locale_array = 'de'
    event.save()
    event.__dict__.pop('locales', None)
    url = reverse(
        'orga:cfp.field.settings',
        kwargs={'organizer': event.organizer.slug, 'event': event.slug, 'field': 'title'},
    )
    de_idx = [l[0] for l in settings.LANGUAGES].index('de')
    organizer_client.post(url, {f'label_{de_idx}': 'Eigener Titel DE', f'help_text_{de_idx}': ''})

    response = organizer_client.post(url, {'action': 'reset'})
    assert response.status_code == 302

    event.cfp.refresh_from_db()
    flow_config = event.cfp.settings.get('flow', {})
    fields = flow_config.get('steps', {}).get('info', {}).get('fields', [])
    title_field = next((f for f in fields if f.get('key') == 'title'), None)
    assert title_field is not None
    assert 'label' not in title_field
    assert 'help_text' not in title_field


def test_builtin_field_settings_audit_logging_on_save_and_reset(organizer_client, event):
    """Verify saving or resetting field settings logs eventyay.cfp.update action."""
    url = reverse(
        'orga:cfp.field.settings',
        kwargs={'organizer': event.organizer.slug, 'event': event.slug, 'field': 'notes'},
    )
    initial_log_count = event.cfp.logged_actions().filter(action_type='eventyay.cfp.update').count()

    # Save
    save_response = organizer_client.post(url, {'label_0': 'New Notes', 'help_text_0': 'New Notes Help'})
    assert save_response.status_code == 302
    assert event.cfp.logged_actions().filter(action_type='eventyay.cfp.update').count() == initial_log_count + 1
    last_log = event.cfp.logged_actions().filter(action_type='eventyay.cfp.update').order_by('-id').first()
    assert last_log.parsed_data.get('field') == 'notes'

    # Reset
    reset_response = organizer_client.post(url, {'action': 'reset'})
    assert reset_response.status_code == 302
    assert event.cfp.logged_actions().filter(action_type='eventyay.cfp.update').count() == initial_log_count + 2
    last_log = event.cfp.logged_actions().filter(action_type='eventyay.cfp.update').order_by('-id').first()
    assert last_log.parsed_data.get('field') == 'notes'
    assert last_log.parsed_data.get('action') == 'reset'


def test_speaker_social_links_template_renders_html_unescaped(rf, event):
    """Verify speaker_social_links_formset.html renders sanitized HTML in social_links_help_text unescaped."""
    from eventyay.person.forms import build_speaker_social_links_formset

    formset = build_speaker_social_links_formset()
    html = render_to_string(
        'common/speaker_social_links_formset.html',
        {
            'social_media_formset': formset,
            'social_links_label': 'Socials',
            'social_links_help_text': '<a href="https://example.com">Visit our site</a>',
            'request': rf.get('/'),
        },
    )
    assert '<a href="https://example.com">Visit our site</a>' in html
    assert '&lt;a href=' not in html


def test_builtin_field_settings_unchanged_defaults_not_stored(event):
    """Verify saving field settings with unchanged default label and help text does not store them in flow config."""
    event.locale_array = 'en'
    event.save()
    event.__dict__.pop('locales', None)

    default_label = get_field_default('title', 'label', 'en')
    default_help = get_field_default('title', 'help_text', 'en')

    form = CfPBuiltinFieldSettingsForm(
        event=event,
        field_key='title',
        data={'label_0': default_label, 'help_text_0': default_help},
    )
    assert form.is_valid(), form.errors
    form.save()

    event.cfp.refresh_from_db()
    flow_config = event.cfp.settings.get('flow', {})
    fields = flow_config.get('steps', {}).get('info', {}).get('fields', [])
    title_field = next((f for f in fields if f.get('key') == 'title'), None)
    if title_field:
        assert 'label' not in title_field
        assert 'help_text' not in title_field


def test_builtin_field_settings_catalog_string_identical_translations_preserved(event):
    """Verify a known catalog msgid (e.g. Notes) with identical en and de values is not overwritten with gettext."""
    event.locale_array = 'en,de'
    event.save()
    event.__dict__.pop('locales', None)

    lang_codes = [l[0] for l in settings.LANGUAGES]
    en_idx = lang_codes.index('en')
    de_idx = lang_codes.index('de')

    post_data = {
        f'label_{en_idx}': 'Notes',
        f'label_{de_idx}': 'Notes',
        f'help_text_{en_idx}': 'Private committee notes',
        f'help_text_{de_idx}': 'Private committee notes',
    }
    form = CfPBuiltinFieldSettingsForm(event=event, field_key='track', data=post_data)
    assert form.is_valid(), form.errors
    form.save()

    event.cfp.refresh_from_db()
    flow_config = event.cfp.settings.get('flow', {})
    fields = flow_config.get('steps', {}).get('info', {}).get('fields', [])
    track_field = next((f for f in fields if f.get('key') == 'track'), None)
    assert track_field is not None
    assert track_field['label']['en'] == 'Notes'
    assert track_field['label']['de'] == 'Notes'
    assert track_field['help_text']['en'] == 'Private committee notes'
    assert track_field['help_text']['de'] == 'Private committee notes'

    # Reopening form keeps both as submitted rather than replacing German with PO translation
    reopened_form = CfPBuiltinFieldSettingsForm(event=event, field_key='track')
    assert reopened_form.initial['label'].data['en'] == 'Notes'
    assert reopened_form.initial['label'].data['de'] == 'Notes'



def test_builtin_field_settings_unrelated_steps_not_rewritten(event):
    """Verify saving a field in info step does not rewrite or convert dict fields in profile step."""
    event.cfp.settings['flow'] = {
        'steps': {
            'info': {
                'fields': [{'key': 'title', 'label': {'en': 'Existing Title'}}]
            },
            'profile': {
                'fields': {
                    'biography': {'label': {'en': 'Notes', 'de': 'Notes'}},
                }
            }
        }
    }
    event.cfp.save(update_fields=['settings'])

    post_data = {
        'label_0': 'Brand New Title',
        'help_text_0': '',
    }
    form = CfPBuiltinFieldSettingsForm(event=event, field_key='title', data=post_data)
    assert form.is_valid(), form.errors
    form.save()

    event.cfp.refresh_from_db()
    flow_config = event.cfp.settings.get('flow', {})
    profile_fields = flow_config.get('steps', {}).get('profile', {}).get('fields')
    assert isinstance(profile_fields, dict)
    assert profile_fields['biography']['label']['en'] == 'Notes'
    assert profile_fields['biography']['label']['de'] == 'Notes'


def test_default_field_label_is_title_not_proposal_title():
    """Verify default field label for title is Title rather than Proposal title."""
    assert str(FIELD_DEFAULTS['title']['label']) == 'Title'
    assert get_field_default('title', 'label', 'en') == 'Title'


def test_public_cfp_form_localized_label_and_help_text_with_identical_translations(event):
    """Verify public CfP form displays localized strings and honors intentional same-as-English translations."""
    event.locale_array = 'en,de'
    event.save()
    event.__dict__.pop('locales', None)

    en_idx = [l[0] for l in settings.LANGUAGES].index('en')
    de_idx = [l[0] for l in settings.LANGUAGES].index('de')

    post_data = {
        f'label_{en_idx}': 'Notes',
        f'label_{de_idx}': 'Notes',
        f'help_text_{en_idx}': 'Organizer notes in English',
        f'help_text_{de_idx}': 'Organisator Notizen auf Deutsch',
    }
    form = CfPBuiltinFieldSettingsForm(event=event, field_key='notes', data=post_data)
    assert form.is_valid(), form.errors
    form.save()

    event.cfp.refresh_from_db()
    flow_fields = event.cfp.settings.get('flow', {}).get('steps', {}).get('info', {}).get('fields', [])

    with override('en'):
        public_form_en = InfoForm(event=event, field_configuration=flow_fields)
        en_label = str(public_form_en.fields['notes'].label)
        en_help = str(public_form_en.fields['notes'].help_text)
        assert en_label == 'Notes'
        assert "{'en':" not in en_label
        assert 'Organizer notes in English' in en_help
        assert "{'en':" not in en_help

    with override('de'):
        public_form_de = InfoForm(event=event, field_configuration=flow_fields)
        de_label = str(public_form_de.fields['notes'].label)
        de_help = str(public_form_de.fields['notes'].help_text)
        # Should preserve the intentional 'Notes' rather than reverting to gettext 'Notizen'
        assert de_label == 'Notes'
        assert "{'en':" not in de_label
        assert 'Organisator Notizen auf Deutsch' in de_help
        assert "{'en':" not in de_help


def test_public_cfp_form_explicitly_empty_help_text_clears_field_help(event):
    """Verify explicitly setting empty help text on a field clears the help text on the public form."""
    event.locale_array = 'en'
    event.save()
    event.__dict__.pop('locales', None)

    en_idx = [l[0] for l in settings.LANGUAGES].index('en')
    post_data = {
        f'label_{en_idx}': 'Custom Notes',
        f'help_text_{en_idx}': '',
    }
    form = CfPBuiltinFieldSettingsForm(event=event, field_key='notes', data=post_data)
    assert form.is_valid(), form.errors
    form.save()

    event.cfp.refresh_from_db()
    flow_fields = event.cfp.settings.get('flow', {}).get('steps', {}).get('info', {}).get('fields', [])

    public_form = InfoForm(event=event, field_configuration=flow_fields)
    assert public_form.fields['notes'].help_text == ''


def test_builtin_field_settings_reset_to_default_restores_all_configuration_keys(organizer_client, event):
    """Verify Reset to default restores label, help_text, required, and speaker photo configurations."""
    # Modify original field configuration in event.cfp.fields
    event.cfp.fields['title']['visibility'] = 'optional'
    event.cfp.fields['avatar']['visibility'] = 'required'
    # Set custom keys in flow
    event.cfp.settings['flow'] = {
        'steps': {
            'info': {
                'fields': [{'key': 'title', 'label': {'en': 'Custom Title'}, 'help_text': {'en': 'Custom Help'}, 'required': False}]
            },
            'profile': {
                'fields': [{'key': 'avatar', 'label': {'en': 'Custom Photo'}, 'help_text': {'en': 'Custom Photo Help'}, 'required': True}]
            }
        }
    }
    event.cfp.save(update_fields=['settings', 'fields'])

    # Reset title
    title_url = reverse(
        'orga:cfp.field.settings',
        kwargs={'organizer': event.organizer.slug, 'event': event.slug, 'field': 'title'},
    )
    res_title = organizer_client.post(title_url, {'action': 'reset'})
    assert res_title.status_code == 302

    event.cfp.refresh_from_db()
    flow_config = event.cfp.settings.get('flow', {})
    title_field = next((f for f in flow_config.get('steps', {}).get('info', {}).get('fields', []) if f.get('key') == 'title'), None)
    assert title_field is not None
    assert 'label' not in title_field
    assert 'help_text' not in title_field
    assert 'required' not in title_field
    assert 'request' not in title_field
    assert event.cfp.fields['title'] == default_fields()['title']
    assert event.cfp.fields['title']['visibility'] == 'required'

    # Reset avatar (speaker photo)
    avatar_url = reverse(
        'orga:cfp.field.settings',
        kwargs={'organizer': event.organizer.slug, 'event': event.slug, 'field': 'avatar'},
    )
    res_avatar = organizer_client.post(avatar_url, {'action': 'reset'})
    assert res_avatar.status_code == 302

    event.cfp.refresh_from_db()
    flow_config = event.cfp.settings.get('flow', {})
    avatar_field = next((f for f in flow_config.get('steps', {}).get('profile', {}).get('fields', []) if f.get('key') == 'avatar'), None)
    assert avatar_field is not None
    assert 'label' not in avatar_field
    assert 'help_text' not in avatar_field
    assert 'required' not in avatar_field
    assert 'request' not in avatar_field
    assert event.cfp.fields['avatar'] == default_fields()['avatar']
    assert event.cfp.fields['avatar']['visibility'] == 'optional'


def test_session_videos_field_settings_customize_sync_and_reset(
    organizer_client, event, team, room, django_capture_on_commit_callbacks
):
    """Verify Session videos has a settings link, syncs custom texts across orga/public views, stays organizer-only, and resets."""
    team.can_change_submissions = True
    team.save(update_fields=['can_change_submissions'])

    event.locale_array = 'en,de'
    event.save()
    event.__dict__.pop('locales', None)

    stype = SubmissionType.objects.create(event=event, name='Talk', default_duration=30)
    submission = Submission.objects.create(
        event=event,
        title='Video Demo Talk',
        submission_type=stype,
        state=SubmissionStates.CONFIRMED,
        content_locale='en',
    )
    question = ensure_session_video_question(event)
    set_submission_video_urls(submission, ['https://www.youtube.com/watch?v=dQw4w9WgXcQ'])

    settings_url = reverse(
        'orga:cfp.field.settings',
        kwargs={'organizer': event.organizer.slug, 'event': event.slug, 'field': 'session_videos'},
    )
    forms_url = reverse(
        'orga:cfp.questions.view',
        kwargs={'organizer': event.organizer.slug, 'event': event.slug},
    )

    forms_response = organizer_client.get(forms_url)
    assert forms_response.status_code == 200
    assert settings_url in forms_response.content.decode()

    lang_codes = [lang[0] for lang in settings.LANGUAGES]
    en_idx = lang_codes.index('en')
    de_idx = lang_codes.index('de')
    post_response = organizer_client.post(
        settings_url,
        {
            f'label_{en_idx}': 'Recording Links',
            f'label_{de_idx}': 'Aufzeichnungslinks',
            f'help_text_{en_idx}': 'Paste official recording URLs.',
            f'help_text_{de_idx}': 'Offizielle Aufzeichnungs-URLs einfügen.',
        },
    )
    assert post_response.status_code == 302
    assert post_response.url == settings_url

    # Customized label appears on Forms overview
    forms_html = organizer_client.get(forms_url).content.decode()
    assert 'Recording Links' in forms_html

    # Customized label & help text appear on organizer submission views
    content_html = organizer_client.get(submission.orga_urls.base).content.decode()
    assert 'Recording Links' in content_html

    edit_html = organizer_client.get(submission.orga_urls.edit).content.decode()
    assert 'Recording Links' in edit_html
    assert 'Paste official recording URLs.' in edit_html

    list_html = organizer_client.get(event.orga_urls.submissions).content.decode()
    assert 'Recording Links' in list_html

    # Synced to canonical TalkQuestion and public schedule data
    question.refresh_from_db()
    assert question.question.data['en'] == 'Recording Links'
    assert question.question.data['de'] == 'Aufzeichnungslinks'
    assert question.help_text.data['en'] == 'Paste official recording URLs.'
    assert question.help_text.data['de'] == 'Offizielle Aufzeichnungs-URLs einfügen.'
    now = timezone.now()
    TalkSlot.objects.update_or_create(
        submission=submission,
        schedule=event.wip_schedule,
        defaults={
            'room': room,
            'start': now,
            'end': now + timedelta(minutes=30),
            'is_visible': True,
        },
    )
    event.release_schedule('v1')
    public_data = event.current_schedule.build_data(enrich=True)
    talk_entry = next(t for t in public_data['talks'] if t['code'] == submission.code)
    assert any(a['question'] == 'Recording Links' for a in talk_entry['answers'])

    # Remains organizer-only (not exposed on public CfP InfoForm)
    event.cfp.refresh_from_db()
    flow_fields = event.cfp.settings.get('flow', {}).get('steps', {}).get('info', {}).get('fields', [])
    public_form = InfoForm(event=event, field_configuration=flow_fields)
    assert 'session_videos' not in public_form.fields
    assert f'question_{question.pk}' not in public_form.fields

    # Reset to default restores texts while keeping session videos active
    reset_response = organizer_client.post(settings_url, {'action': 'reset'})
    assert reset_response.status_code == 302
    question.refresh_from_db()
    default_label = str(FIELD_DEFAULTS['session_videos']['label'])
    default_help = str(FIELD_DEFAULTS['session_videos']['help_text'])
    assert question.question.data['en'] == default_label
    assert question.help_text.data['en'] == default_help
    assert session_videos_enabled(event) is True

    # Re-customize, save displayed defaults explicitly -> canonical TalkQuestion syncs to FIELD_DEFAULTS
    organizer_client.post(
        settings_url,
        {
            f'label_{en_idx}': 'Resources',
            f'label_{de_idx}': 'Resources',
            f'help_text_{en_idx}': '<p>Custom help with block tag.</p>',
        },
    )
    list_html = organizer_client.get(event.orga_urls.submissions).content.decode()
    assert '<div class="text-muted small mb-2"><p>Custom help with block tag.</p></div>' in list_html

    # Editor save omitting session_videos preserves raw stored config (including identical translations)
    event.refresh_from_db()
    event.__dict__.pop('cfp_flow', None)
    editor_payload = event.cfp_flow.get_editor_config(json_compat=True)
    event.cfp_flow.save_config(editor_payload)
    event.cfp.refresh_from_db()
    _, preserved_entry = get_flow_field_entry(event, 'session_videos', create=False)
    assert preserved_entry is not None
    assert preserved_entry['label']['en'] == 'Resources'
    assert preserved_entry['label']['de'] == 'Resources'
    assert preserved_entry['help_text']['en'] == '<p>Custom help with block tag.</p>'

    # German Forms overview and organizer submission views preserve explicit identical-to-English override
    de_forms_html = organizer_client.get(f'{forms_url}?lang=de').content.decode()
    assert 'Resources' in de_forms_html
    assert 'Ressourcen' not in de_forms_html

    de_list_html = organizer_client.get(f'{event.orga_urls.submissions}?lang=de').content.decode()
    assert 'lang="de"' in de_list_html
    assert 'Resources' in de_list_html
    assert 'Ressourcen' not in de_list_html
    organizer_client.get(f'{event.orga_urls.submissions}?lang=en')

    # Enriched agenda cache is cleared after commit on both save and reset
    enriched_cache_key = f'eagenda:enriched:{event.current_schedule.pk}:0'
    with override_settings(
        CACHES={'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache'}}
    ):
        organizer_client.force_login(team.members.first())
        cache.set(enriched_cache_key, '{"stale": true}')
        assert cache.get(enriched_cache_key) == '{"stale": true}'
        with django_capture_on_commit_callbacks(execute=True):
            save_resp = organizer_client.post(
                settings_url,
                {
                    f'label_{en_idx}': 'Resources Updated',
                    f'help_text_{en_idx}': '',
                },
            )
        assert save_resp.status_code == 302
        assert save_resp.url == settings_url
        assert cache.get(enriched_cache_key) is None

        cache.set(enriched_cache_key, '{"stale": true}')
        assert cache.get(enriched_cache_key) == '{"stale": true}'
        with django_capture_on_commit_callbacks(execute=True):
            reset_resp = organizer_client.post(settings_url, {'action': 'reset'})
        assert reset_resp.status_code == 302
        assert reset_resp.url == settings_url
        assert cache.get(enriched_cache_key) is None

    # Saving the displayed defaults in the form pops overrides and syncs canonical question to FIELD_DEFAULTS
    organizer_client.post(
        settings_url,
        {
            f'label_{en_idx}': default_label,
            f'label_{de_idx}': get_field_default('session_videos', 'label', 'de'),
            f'help_text_{en_idx}': default_help,
            f'help_text_{de_idx}': get_field_default('session_videos', 'help_text', 'de'),
        },
    )
    question.refresh_from_db()
    assert question.question.data['en'] == default_label
    assert question.help_text.data['en'] == default_help

    # Re-customize and trigger full CfP flow reset() -> canonical TalkQuestion resets to defaults
    organizer_client.post(
        settings_url,
        {
            f'label_{en_idx}': 'Temporary Label',
            f'help_text_{en_idx}': 'Temporary help',
        },
    )
    event.refresh_from_db()
    event.__dict__.pop('cfp_flow', None)
    event.cfp_flow.reset()
    question.refresh_from_db()
    assert question.question.data['en'] == default_label
    assert question.help_text.data['en'] == default_help
    assert session_videos_enabled(event) is True


@pytest.mark.django_db
def test_builtin_field_settings_retains_custom_texts_when_adding_locale(organizer_client, event):
    """Customizing an English-only event and later adding German retains custom label and help text on German views."""
    event.locale_array = 'en'
    event.save()
    event.__dict__.pop('locales', None)

    lang_codes = [lang[0] for lang in settings.LANGUAGES]
    en_idx = lang_codes.index('en')

    social_settings_url = reverse(
        'orga:cfp.field.settings',
        kwargs={'organizer': event.organizer.slug, 'event': event.slug, 'field': 'social_links'},
    )
    res = organizer_client.post(
        social_settings_url,
        {
            f'label_{en_idx}': 'Community Profiles',
            f'help_text_{en_idx}': 'Share your community handles.',
        },
    )
    assert res.status_code == 302

    event.locale_array = 'en,de'
    event.save()
    event.__dict__.pop('locales', None)
    event.cfp.refresh_from_db()
    event.__dict__.pop('cfp_flow', None)

    de_texts = get_flow_field_texts(event, 'social_links', 'de')
    assert de_texts.label == 'Community Profiles'
    assert de_texts.help_text == 'Share your community handles.'
    assert de_texts.has_custom_label is True
    assert de_texts.has_custom_help_text is True


@pytest.mark.django_db
def test_builtin_field_settings_blank_translation_label_falls_back_to_custom_label(event):
    """A blank label translation in a multi-locale dict falls back to the non-empty custom locale."""
    event.locale_array = 'en,de'
    event.save()
    event.__dict__.pop('locales', None)

    event.cfp.settings['flow'] = {
        'steps': {
            'info': {
                'fields': [
                    {
                        'key': 'session_videos',
                        'label': {'en': 'Recording Links', 'de': ''},
                    }
                ]
            }
        }
    }
    event.cfp.save(update_fields=['settings'])

    de_texts = get_flow_field_texts(event, 'session_videos', 'de')
    assert de_texts.label == 'Recording Links'
    assert de_texts.has_custom_label is True


@pytest.mark.django_db
def test_cfp_flow_save_config_syncs_explicit_session_videos_entry(event):
    """Explicit session_videos changes saved via CfPFlow.save_config sync to the canonical TalkQuestion."""
    question = ensure_session_video_question(event)
    payload = event.cfp_flow.get_editor_config(json_compat=True)
    info_step = next(step for step in payload if step['identifier'] == 'info')
    info_step['fields'].append(
        {
            'key': 'session_videos',
            'label': {'en': 'Editor Video Label'},
            'help_text': {'en': 'Editor Video Help'},
        }
    )
    event.cfp_flow.save_config(payload)
    question.refresh_from_db()
    assert question.question.data['en'] == 'Editor Video Label'
    assert question.help_text.data['en'] == 'Editor Video Help'





