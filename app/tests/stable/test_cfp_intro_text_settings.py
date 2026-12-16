import json
import re

import pytest
from bs4 import BeautifulSoup
from django.conf import settings
from django.contrib.sessions.backends.db import SessionStore
from django.urls import reverse
from django.utils.translation import override
from django_scopes import scopes_disabled

from eventyay.cfp.flow import CfPFlow, InfoStep, ProfileStep, get_flow_step_texts, get_step_default
from eventyay.common.utils.language import (
    get_event_enforce_ui_language_cookie_name,
    get_event_language_cookie_name,
)
from eventyay.orga.forms.cfp import CfPStepIntroSettingsForm


@pytest.fixture(autouse=True)
def _disable_scopes():
    with scopes_disabled():
        yield


def test_forms_overview_renders_intro_rows_first_and_distinguishable(organizer_client, event):
    """Verify both intro text rows appear first in their sections without field controls."""
    forms_url = reverse(
        'orga:cfp.questions.view',
        kwargs={'organizer': event.organizer.slug, 'event': event.slug},
    )
    info_settings_url = reverse(
        'orga:cfp.step.settings',
        kwargs={'organizer': event.organizer.slug, 'event': event.slug, 'step': 'info'},
    )
    profile_settings_url = reverse(
        'orga:cfp.step.settings',
        kwargs={'organizer': event.organizer.slug, 'event': event.slug, 'step': 'profile'},
    )

    content = organizer_client.get(forms_url).content.decode()
    assert info_settings_url in content
    assert profile_settings_url in content
    assert 'Hey, nice to meet you!' in content
    assert 'Tell us something about yourself!' in content
    assert 'We’re glad that you want to contribute to our event with your proposal.' in content
    assert 'This information will be publicly displayed next to your session' in content

    intro_rows = re.findall(r'<tr class="cfp-intro-text-row">.*?</tr>', content, flags=re.DOTALL)
    assert len(intro_rows) == 2
    for row in intro_rows:
        assert 'cfp-intro-heading' in row
        assert 'cfp-intro-text' in row
        assert 'toggle-switch' not in row
        assert 'required-status-dropdown' not in row
        assert 'dragsort-button' not in row
        assert 'fa-cog' in row

    page = BeautifulSoup(content, 'lxml')
    intro_trs = page.select('tr.cfp-intro-text-row')
    assert len(intro_trs) == 2
    for intro_tr in intro_trs:
        cells = intro_tr.find_all(['th', 'td'], recursive=False)
        assert len(cells) == 9
        assert cells[0].name == 'td'
        assert 'dragsort-handle-column' in cells[0].get('class', [])
        assert cells[1].name == 'th'
        assert all(cell.name == 'td' for cell in cells[2:])
        assert 'text-right' in cells[8].get('class', [])
        assert cells[8].select_one('.fa-cog') is not None

    # Placed at the beginning of Proposal information and Speaker information tbodies
    proposal_section = content[content.index('id="proposal-information"'):content.index('id="speaker-information"')]
    assert proposal_section.index('cfp-intro-text-row') < proposal_section.index('dragsort-id="title"')
    speaker_section = content[content.index('id="speaker-information"'):]
    assert speaker_section.index('cfp-intro-text-row') < speaker_section.index('dragsort-id="fullname"')


def test_step_intro_settings_edit_multilingual_sync_and_reset(organizer_client, client, event, user):
    """Verify editing, multilingual translations, Editor sync, public flow rendering, and reset."""
    event.talks_published = True
    event.locale_array = 'en,de'
    event.save()
    event.__dict__.pop('locales', None)

    # Pre-populate custom field config in info step to ensure reset preserves fields
    event.cfp.settings['flow'] = {
        'steps': {
            'info': {
                'fields': [{'key': 'title', 'label': {'en': 'Session Title'}}],
            }
        }
    }
    event.cfp.save(update_fields=['settings'])

    info_url = reverse(
        'orga:cfp.step.settings',
        kwargs={'organizer': event.organizer.slug, 'event': event.slug, 'step': 'info'},
    )
    bad_url = reverse(
        'orga:cfp.step.settings',
        kwargs={'organizer': event.organizer.slug, 'event': event.slug, 'step': 'nonexistent'},
    )
    assert organizer_client.get(bad_url).status_code == 404

    get_resp = organizer_client.get(info_url)
    assert get_resp.status_code == 200
    assert 'lang="en"' in get_resp.content.decode()
    assert 'lang="de"' in get_resp.content.decode()

    lang_codes = [lang[0] for lang in settings.LANGUAGES]
    en_idx = lang_codes.index('en')
    de_idx = lang_codes.index('de')
    post_resp = organizer_client.post(
        info_url,
        {
            f'title_{en_idx}': 'Welcome Speakers',
            f'title_{de_idx}': 'Willkommen Vortragende',
            f'text_{en_idx}': '<script>alert(1)</script>Submit your talk below.',
            f'text_{de_idx}': 'Reichen Sie Ihren Vortrag ein.',
        },
    )
    assert post_resp.status_code == 302
    assert post_resp.url == info_url

    event.cfp.refresh_from_db()
    event.__dict__.pop('cfp_flow', None)

    # Synchronized with Editor config
    editor_steps = CfPFlow(event).get_editor_config()
    info_editor = next(s for s in editor_steps if s['identifier'] == 'info')
    assert info_editor['title'].data['en'] == 'Welcome Speakers'
    assert info_editor['title'].data['de'] == 'Willkommen Vortragende'
    assert '<script>' not in info_editor['text'].data['en']
    assert 'Submit your talk below.' in info_editor['text'].data['en']
    assert info_editor['text'].data['de'] == 'Reichen Sie Ihren Vortrag ein.'

    # Reflected on Forms overview page
    forms_url = reverse(
        'orga:cfp.questions.view',
        kwargs={'organizer': event.organizer.slug, 'event': event.slug},
    )
    forms_html = organizer_client.get(forms_url).content.decode()
    assert 'Welcome Speakers' in forms_html
    assert 'Submit your talk below.' in forms_html

    # Reflected in public proposal submission flow
    client.force_login(user)
    start_url = reverse('cfp:event.submit', kwargs={'organizer': event.organizer.slug, 'event': event.slug, 'step': 'info', 'tmpid': 'abc123'})
    with override('en'):
        public_en = client.get(start_url).content.decode()
        assert 'Welcome Speakers' in public_en
        assert 'Submit your talk below.' in public_en

    with override('de'):
        step_de = InfoStep(event)
        assert str(step_de.title) == 'Willkommen Vortragende'
        assert str(step_de.text) == 'Reichen Sie Ihren Vortrag ein.'

    # Reset restores defaults and preserves step field customizations
    reset_resp = organizer_client.post(info_url, {'action': 'reset'})
    assert reset_resp.status_code == 302
    event.cfp.refresh_from_db()
    event.__dict__.pop('cfp_flow', None)
    info_cfg = event.cfp.settings['flow']['steps']['info']
    assert 'title' not in info_cfg
    assert 'text' not in info_cfg
    assert info_cfg['fields'][0]['label']['en'] == 'Session Title'
    assert str(InfoStep(event).title) == get_step_default('info', 'title', 'en')


def test_editor_changes_reflect_on_forms_and_settings(organizer_client, event):
    """Verify changes saved via the CfP Editor appear on Forms and Step Intro Settings."""
    editor_url = reverse(
        'orga:cfp.flow',
        kwargs={'organizer': event.organizer.slug, 'event': event.slug},
    )
    editor_steps = CfPFlow(event).get_editor_config(json_compat=True)
    for step in editor_steps:
        if step['identifier'] == 'profile':
            step['title'] = {'en': 'Speaker Bio Heading'}
            step['text'] = {'en': 'Tell attendees about your background.'}

    save_resp = organizer_client.post(
        editor_url,
        data=json.dumps(editor_steps),
        content_type='application/json',
    )
    assert save_resp.status_code == 200

    forms_url = reverse(
        'orga:cfp.questions.view',
        kwargs={'organizer': event.organizer.slug, 'event': event.slug},
    )
    forms_html = organizer_client.get(forms_url).content.decode()
    assert 'Speaker Bio Heading' in forms_html

    profile_settings_url = reverse(
        'orga:cfp.step.settings',
        kwargs={'organizer': event.organizer.slug, 'event': event.slug, 'step': 'profile'},
    )
    settings_form = organizer_client.get(profile_settings_url).context['form']
    assert settings_form.initial['title'].data['en'] == 'Speaker Bio Heading'
    assert settings_form.initial['text'].data['en'] == 'Tell attendees about your background.'
    event.cfp.refresh_from_db()
    event.__dict__.pop('cfp_flow', None)
    assert str(ProfileStep(event).title) == 'Speaker Bio Heading'


def test_empty_intro_text_does_not_leak_gettext_header(organizer_client, event):
    """Verify clearing introductory text on a multilingual event leaves text empty without PO metadata."""
    event.locale_array = 'en,de'
    event.save()
    event.__dict__.pop('locales', None)

    lang_codes = [lang[0] for lang in settings.LANGUAGES]
    en_idx = lang_codes.index('en')
    de_idx = lang_codes.index('de')

    info_url = reverse(
        'orga:cfp.step.settings',
        kwargs={'organizer': event.organizer.slug, 'event': event.slug, 'step': 'info'},
    )
    organizer_client.post(
        info_url,
        {
            f'title_{en_idx}': 'Heading',
            f'title_{de_idx}': 'Überschrift',
            f'text_{en_idx}': '',
            f'text_{de_idx}': '',
        },
    )
    event.cfp.refresh_from_db()
    event.__dict__.pop('cfp_flow', None)
    step = InfoStep(event)
    assert step.text.data.get('en', '') == ''
    assert step.text.data.get('de', '') == ''
    assert 'Project-Id-Version' not in str(step.text)


def test_forms_preview_uses_event_locale_when_ui_locale_not_enabled(organizer_client, event):
    """Verify Forms intro preview falls back to event.locale when UI locale is not enabled for the event."""
    event.locale = 'de'
    event.locale_array = 'de'
    event.save()
    event.__dict__.pop('locales', None)

    lang_codes = [lang[0] for lang in settings.LANGUAGES]
    de_idx = lang_codes.index('de')
    info_url = reverse(
        'orga:cfp.step.settings',
        kwargs={'organizer': event.organizer.slug, 'event': event.slug, 'step': 'info'},
    )
    response = organizer_client.post(
        info_url,
        {
            f'title_{de_idx}': 'Deutscher Titel',
            f'text_{de_idx}': 'Deutsche Einleitung.',
        },
    )
    assert response.status_code == 302
    assert response.url == info_url

    forms_url = reverse(
        'orga:cfp.questions.view',
        kwargs={'organizer': event.organizer.slug, 'event': event.slug},
    )
    forms_html = organizer_client.get(forms_url).content.decode()
    assert 'Deutscher Titel' in forms_html


def test_mixed_empty_translation_preserves_blank_locale(organizer_client, client, event, user):
    """Verify explicitly blank non-English intro text is preserved instead of falling back to English."""
    event.talks_published = True
    event.locale_array = 'en,de'
    event.save()
    event.__dict__.pop('locales', None)

    lang_codes = [lang[0] for lang in settings.LANGUAGES]
    en_idx = lang_codes.index('en')
    de_idx = lang_codes.index('de')

    info_url = reverse(
        'orga:cfp.step.settings',
        kwargs={'organizer': event.organizer.slug, 'event': event.slug, 'step': 'info'},
    )
    organizer_client.post(
        info_url,
        {
            f'title_{en_idx}': 'Heading',
            f'title_{de_idx}': 'Überschrift',
            f'text_{en_idx}': 'Custom introduction',
            f'text_{de_idx}': '',
        },
    )
    event.cfp.refresh_from_db()
    event.__dict__.pop('cfp_flow', None)

    assert get_flow_step_texts(event, 'info', 'en') == ('Heading', 'Custom introduction')
    assert get_flow_step_texts(event, 'info', 'de') == ('Überschrift', '')

    step = InfoStep(event)
    assert step.text.data.get('en') == 'Custom introduction'
    assert step.text.data.get('de') == ''

    client.force_login(user)
    start_url = reverse(
        'cfp:event.submit',
        kwargs={'organizer': event.organizer.slug, 'event': event.slug, 'step': 'info', 'tmpid': 'abc123'},
    )
    de_html = client.get(f'{start_url}?lang=de').content.decode()
    assert 'Überschrift' in de_html
    assert 'Custom introduction' not in de_html

    en_html = client.get(f'{start_url}?lang=en').content.decode()
    assert 'Heading' in en_html
    assert 'Custom introduction' in en_html

    # Independent UI/event languages: UI=de with event=en keeps English intro text,
    # while UI=en with event=de preserves the explicitly blank German text.
    enforce_cookie = get_event_enforce_ui_language_cookie_name(event.slug, event.organizer.slug)
    event_lang_cookie = get_event_language_cookie_name(event.slug, event.organizer.slug)
    client.cookies[enforce_cookie] = '0'

    client.cookies[event_lang_cookie] = 'en'
    ui_de_event_en = client.get(f'{start_url}?lang=de').content.decode()
    assert 'Heading' in ui_de_event_en
    assert 'Custom introduction' in ui_de_event_en

    client.cookies[event_lang_cookie] = 'de'
    ui_en_event_de = client.get(f'{start_url}?lang=en').content.decode()
    assert 'Überschrift' in ui_en_event_de
    assert 'Custom introduction' not in ui_en_event_de


def test_forms_preview_uses_public_fallback_for_missing_locale(organizer_client, event):
    """Verify enabling a new locale after saving English intro uses public fallback in Forms preview."""
    event.locale = 'en'
    event.locale_array = 'en'
    event.save()
    event.__dict__.pop('locales', None)

    lang_codes = [lang[0] for lang in settings.LANGUAGES]
    en_idx = lang_codes.index('en')

    info_url = reverse(
        'orga:cfp.step.settings',
        kwargs={'organizer': event.organizer.slug, 'event': event.slug, 'step': 'info'},
    )
    organizer_client.post(
        info_url,
        {
            f'title_{en_idx}': 'Custom English heading',
            f'text_{en_idx}': 'Custom English intro',
        },
    )

    event.locale_array = 'en,de'
    event.save()
    event.__dict__.pop('locales', None)
    event.cfp.refresh_from_db()
    event.__dict__.pop('cfp_flow', None)

    assert get_flow_step_texts(event, 'info', 'de') == ('Custom English heading', 'Custom English intro')

    forms_url = reverse(
        'orga:cfp.questions.view',
        kwargs={'organizer': event.organizer.slug, 'event': event.slug},
    )
    with override('de'):
        forms_html = organizer_client.get(forms_url).content.decode()
    assert 'Custom English heading' in forms_html


def test_blank_heading_translation_preserves_setting_and_uses_public_fallback(organizer_client, client, event, user):
    """Verify blank localized heading preserves blank setting on reopen and matches public fallback."""
    event.talks_published = True
    event.locale = 'en'
    event.locale_array = 'en,de'
    event.save()
    event.__dict__.pop('locales', None)

    lang_codes = [lang[0] for lang in settings.LANGUAGES]
    en_idx = lang_codes.index('en')
    de_idx = lang_codes.index('de')

    info_url = reverse(
        'orga:cfp.step.settings',
        kwargs={'organizer': event.organizer.slug, 'event': event.slug, 'step': 'info'},
    )
    organizer_client.post(
        info_url,
        {
            f'title_{en_idx}': 'Custom heading',
            f'title_{de_idx}': '',
            f'text_{en_idx}': 'Custom introduction',
            f'text_{de_idx}': '',
        },
    )
    event.cfp.refresh_from_db()
    event.__dict__.pop('cfp_flow', None)

    assert get_flow_step_texts(event, 'info', 'de') == ('Custom heading', '')

    client.force_login(user)
    start_url = reverse(
        'cfp:event.submit',
        kwargs={'organizer': event.organizer.slug, 'event': event.slug, 'step': 'info', 'tmpid': 'abc456'},
    )
    de_html = client.get(f'{start_url}?lang=de').content.decode()
    assert 'Custom heading' in de_html
    assert get_step_default('info', 'title', 'de') not in de_html

    # Reopening settings must keep the blank German heading so an unchanged save doesn't overwrite it
    settings_html = organizer_client.get(info_url).content.decode()
    assert f'name="title_{de_idx}"' in settings_html
    assert get_step_default('info', 'title', 'de') not in settings_html

    organizer_client.post(
        info_url,
        {
            f'title_{en_idx}': 'Custom heading',
            f'title_{de_idx}': '',
            f'text_{en_idx}': 'Updated introduction',
            f'text_{de_idx}': '',
        },
    )
    event.cfp.refresh_from_db()
    event.__dict__.pop('cfp_flow', None)
    assert event.cfp.settings['flow']['steps']['info']['title']['de'] == ''
    assert get_flow_step_texts(event, 'info', 'de') == ('Custom heading', '')


def test_missing_non_english_locale_without_english_source_uses_fallback(organizer_client, event):
    """Verify missing locale without English source uses stored locale fallback, not synthetic blank."""
    event.locale = 'de'
    event.locale_array = 'de'
    event.save()
    event.__dict__.pop('locales', None)

    lang_codes = [lang[0] for lang in settings.LANGUAGES]
    de_idx = lang_codes.index('de')
    fr_idx = lang_codes.index('fr')

    info_url = reverse(
        'orga:cfp.step.settings',
        kwargs={'organizer': event.organizer.slug, 'event': event.slug, 'step': 'info'},
    )
    organizer_client.post(
        info_url,
        {
            f'title_{de_idx}': 'Eigene Überschrift',
            f'text_{de_idx}': 'Eigene Einleitung',
        },
    )

    event.locale_array = 'de,fr'
    event.save()
    event.__dict__.pop('locales', None)
    event.cfp.refresh_from_db()
    event.__dict__.pop('cfp_flow', None)

    assert get_flow_step_texts(event, 'info', 'fr') == ('Eigene Überschrift', 'Eigene Einleitung')
    step = InfoStep(event)
    assert 'fr' not in step.text.data
    assert step.text.localize('fr') == 'Eigene Einleitung'

    form = CfPStepIntroSettingsForm(event=event, step_id='info')
    assert form.initial['title'].data['fr'] == 'Eigene Überschrift'
    assert form.initial['text'].data['fr'] == 'Eigene Einleitung'

    # Explicit blank fr: '' still stays blank
    organizer_client.post(
        info_url,
        {
            f'title_{de_idx}': 'Eigene Überschrift',
            f'title_{fr_idx}': '',
            f'text_{de_idx}': 'Eigene Einleitung',
            f'text_{fr_idx}': '',
        },
    )
    event.cfp.refresh_from_db()
    event.__dict__.pop('cfp_flow', None)
    assert get_flow_step_texts(event, 'info', 'fr') == ('Eigene Überschrift', '')


def test_reopening_intro_settings_after_enabling_locale_uses_public_fallback(organizer_client, client, event, user):
    """Verify newly enabled locale in intro settings initializes with public fallback instead of built-in defaults."""
    event.talks_published = True
    event.locale = 'en'
    event.locale_array = 'en'
    event.save()
    event.__dict__.pop('locales', None)

    lang_codes = [lang[0] for lang in settings.LANGUAGES]
    en_idx = lang_codes.index('en')
    de_idx = lang_codes.index('de')

    info_url = reverse(
        'orga:cfp.step.settings',
        kwargs={'organizer': event.organizer.slug, 'event': event.slug, 'step': 'info'},
    )
    organizer_client.post(
        info_url,
        {
            f'title_{en_idx}': 'Custom English heading',
            f'text_{en_idx}': 'Custom English intro',
        },
    )

    event.locale_array = 'en,de'
    event.save()
    event.__dict__.pop('locales', None)
    event.cfp.refresh_from_db()
    event.__dict__.pop('cfp_flow', None)

    form = CfPStepIntroSettingsForm(event=event, step_id='info')
    assert form.initial['title'].data['de'] == 'Custom English heading'
    assert form.initial['text'].data['de'] == 'Custom English intro'

    # Saving unchanged form values must not overwrite the public German fallback with built-in defaults
    organizer_client.post(
        info_url,
        {
            f'title_{en_idx}': form.initial['title'].data['en'],
            f'title_{de_idx}': form.initial['title'].data['de'],
            f'text_{en_idx}': form.initial['text'].data['en'],
            f'text_{de_idx}': form.initial['text'].data['de'],
        },
    )
    client.force_login(user)
    start_url = reverse(
        'cfp:event.submit',
        kwargs={'organizer': event.organizer.slug, 'event': event.slug, 'step': 'info', 'tmpid': 'abc789'},
    )
    de_html = client.get(f'{start_url}?lang=de').content.decode()
    assert 'Custom English heading' in de_html
    assert 'Custom English intro' in de_html
    assert get_step_default('info', 'text', 'de') not in de_html


def test_step_intro_settings_rejects_event_access_session_without_update_perm(client, event, user):
    """Verify event-access preview session without base.update_event cannot edit step introductions."""
    client.force_login(user)
    parent_store = SessionStore()
    parent_store['event_access'] = True
    parent_store.create()

    session = client.session
    session[f'eventyay_event_access_{event.pk}'] = parent_store.session_key
    session.save()

    info_url = reverse(
        'orga:cfp.step.settings',
        kwargs={'organizer': event.organizer.slug, 'event': event.slug, 'step': 'info'},
    )
    assert client.get(info_url).status_code == 404
    assert client.post(info_url, {'action': 'reset'}).status_code == 404


def test_malformed_flow_steps_does_not_crash_forms_page(organizer_client, event):
    """Verify non-dict steps in stored flow config is normalized instead of raising AttributeError."""
    event.cfp.settings['flow'] = {'steps': ['invalid']}
    event.cfp.save(update_fields=['settings'])

    forms_url = reverse(
        'orga:cfp.questions.view',
        kwargs={'organizer': event.organizer.slug, 'event': event.slug},
    )
    resp = organizer_client.get(forms_url)
    assert resp.status_code == 200


def test_regional_locale_preserves_blank_base_locale_intro(organizer_client, event):
    """Verify regional locale (e.g. de-formal) stays blank when base locale (de) is explicitly blank."""
    event.locale = 'en'
    event.locale_array = 'en,de,de-formal'
    event.save()
    event.__dict__.pop('locales', None)

    event.cfp.settings['flow'] = {
        'steps': {
            'info': {
                'title': {'en': 'Custom heading', 'de': 'Überschrift'},
                'text': {'en': 'Custom English intro', 'de': ''},
            }
        }
    }
    event.cfp.save(update_fields=['settings'])
    event.__dict__.pop('cfp_flow', None)

    assert get_flow_step_texts(event, 'info', 'de-formal')[1] == ''
    step = InfoStep(event)
    assert 'de-formal' not in step.text.data
