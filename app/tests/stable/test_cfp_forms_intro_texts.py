import pytest
from django.conf import settings
from django.urls import reverse
from django_scopes import scopes_disabled

from eventyay.cfp.flow import INTRO_TEXT_DEFAULTS, CfPFlow, get_intro_text_default
from eventyay.orga.forms.cfp import CfPIntroTextSettingsForm


@pytest.fixture(autouse=True)
def _disable_scopes():
    with scopes_disabled():
        yield


def _set_locales(event, locales):
    event.locale_array = ','.join(locales)
    event.save()
    event.__dict__.pop('locales', None)


def _intro_url(event, step):
    return reverse(
        'orga:cfp.intro.settings',
        kwargs={'organizer': event.organizer.slug, 'event': event.slug, 'step': step},
    )


def _forms_url(event):
    return reverse(
        'orga:cfp.questions.view',
        kwargs={'organizer': event.organizer.slug, 'event': event.slug},
    )


def _field_idx(locale):
    return [code for code, __ in settings.LANGUAGES].index(locale)


def _stored_step(event, step_id):
    event.cfp.refresh_from_db()
    return (event.cfp.settings.get('flow') or {}).get('steps', {}).get(step_id, {})


def test_step_defaults_come_from_shared_intro_text_defaults(event):
    flow = CfPFlow(event)
    for step_id in ('info', 'profile'):
        step = flow.steps_dict[step_id]
        assert str(step._title) == get_intro_text_default(step_id, 'title', 'en')
        assert str(step._text) == get_intro_text_default(step_id, 'text', 'en')
    assert get_intro_text_default('info', 'title', 'en') == 'Hey, nice to meet you!'
    assert get_intro_text_default('profile', 'title', 'en') == 'Tell us something about yourself!'


def test_forms_overview_shows_intro_rows_first_with_settings_link(organizer_client, event):
    response = organizer_client.get(_forms_url(event))
    assert response.status_code == 200
    content = response.content.decode()

    for step_id in ('info', 'profile'):
        assert content.count(f'data-intro-step="{step_id}"') == 1
        assert _intro_url(event, step_id) in content
        assert str(INTRO_TEXT_DEFAULTS[step_id]['title']) in content

    # Each intro row sits in its own tbody before the sortable field rows of its section.
    proposal_section = content[content.index('id="proposal-information"') : content.index('id="speaker-information"')]
    assert proposal_section.index('data-intro-step="info"') < proposal_section.index('dragsort-url=')
    assert proposal_section.index('data-intro-step="info"') < proposal_section.index('dragsort-id="title"')
    speaker_section = content[content.index('id="speaker-information"') :]
    assert speaker_section.index('data-intro-step="profile"') < speaker_section.index('dragsort-url=')
    assert speaker_section.index('data-intro-step="profile"') < speaker_section.index('dragsort-id="fullname"')

    # The intro rows carry no field options such as required state or lengths.
    row_start = proposal_section.index('<tr class="cfp-intro-text-row"')
    row = proposal_section[row_start : proposal_section.index('</tr>', row_start)]
    assert 'dragsort-id' not in row
    assert 'required-status-dropdown' not in row
    assert 'toggle-switch' not in row
    assert '<input' not in row


def test_intro_settings_view_get_and_unknown_step(organizer_client, event):
    response = organizer_client.get(_intro_url(event, 'info'))
    assert response.status_code == 200
    content = response.content.decode()
    assert 'Hey, nice to meet you!' in content
    assert 'Reset to default' in content
    assert 'Required' not in content

    assert organizer_client.get(_intro_url(event, 'profile')).status_code == 200
    assert organizer_client.get(_intro_url(event, 'user')).status_code == 404
    assert organizer_client.get(_intro_url(event, 'nonexistent')).status_code == 404


def test_intro_settings_requires_permission(client, event):
    response = client.get(_intro_url(event, 'info'))
    assert response.status_code in (302, 403, 404)


def test_intro_settings_save_updates_editor_and_public_flow(organizer_client, event):
    url = _intro_url(event, 'profile')
    response = organizer_client.post(
        url,
        {
            f'title_{_field_idx("en")}': 'About you',
            f'text_{_field_idx("en")}': 'Tell us **who** you are.',
        },
    )
    assert response.status_code == 302
    assert response.url == url

    stored = _stored_step(event, 'profile')
    assert stored['title']['en'] == 'About you'
    assert stored['text']['en'] == 'Tell us **who** you are.'

    event.__dict__.pop('cfp_flow', None)
    flow = CfPFlow(event)
    editor_step = next(s for s in flow.get_editor_config() if s['identifier'] == 'profile')
    assert editor_step['title'].data['en'] == 'About you'
    assert editor_step['text'].data['en'] == 'Tell us **who** you are.'
    assert flow.steps_dict['profile'].title.data['en'] == 'About you'

    overview = organizer_client.get(_forms_url(event)).content.decode()
    assert 'About you' in overview
    assert '<strong>who</strong>' in overview


def test_intro_settings_save_keeps_field_configuration(organizer_client, event):
    field_url = reverse(
        'orga:cfp.field.settings',
        kwargs={'organizer': event.organizer.slug, 'event': event.slug, 'field': 'abstract'},
    )
    organizer_client.post(field_url, {'label_0': 'Short summary', 'help_text_0': 'Keep it short.'})

    organizer_client.post(
        _intro_url(event, 'info'),
        {
            f'title_{_field_idx("en")}': 'Welcome!',
            f'text_{_field_idx("en")}': 'Glad you are here.',
        },
    )

    stored = _stored_step(event, 'info')
    assert stored['title']['en'] == 'Welcome!'
    abstract = next(f for f in stored['fields'] if f.get('key') == 'abstract')
    assert abstract['label']['en'] == 'Short summary'

    # Saving field settings afterwards keeps the intro text, too.
    organizer_client.post(field_url, {'label_0': 'Summary', 'help_text_0': ''})
    assert _stored_step(event, 'info')['title']['en'] == 'Welcome!'


def test_editor_changes_show_up_in_intro_settings(event):
    flow = CfPFlow(event)
    steps = flow.get_editor_config(json_compat=True)
    for step in steps:
        if step['identifier'] == 'info':
            step['title'] = {'en': 'Editor heading'}
            step['text'] = {'en': 'Editor text'}
    flow.save_config(steps)
    event.cfp.refresh_from_db()

    form = CfPIntroTextSettingsForm(event=event, step_id='info')
    assert form.initial['title'].data['en'] == 'Editor heading'
    assert form.initial['text'].data['en'] == 'Editor text'

    # The other step keeps its (default) texts and is not affected.
    profile_form = CfPIntroTextSettingsForm(event=event, step_id='profile')
    assert profile_form.initial['title'].data['en'] == 'Tell us something about yourself!'


def test_intro_settings_translations_for_all_event_locales(organizer_client, event):
    _set_locales(event, ['en', 'de'])

    form = CfPIntroTextSettingsForm(event=event, step_id='info')
    assert set(form.initial['title'].data) == {'en', 'de'}
    assert form.initial['title'].data['de'] == get_intro_text_default('info', 'title', 'de')

    organizer_client.post(
        _intro_url(event, 'info'),
        {
            f'title_{_field_idx("en")}': 'Hello',
            f'title_{_field_idx("de")}': 'Hallo',
            f'text_{_field_idx("en")}': 'English text',
            f'text_{_field_idx("de")}': 'Deutscher Text',
        },
    )
    stored = _stored_step(event, 'info')
    assert stored['title'] == {'en': 'Hello', 'de': 'Hallo'}
    assert stored['text'] == {'en': 'English text', 'de': 'Deutscher Text'}


def test_unchanged_defaults_are_not_stored(event):
    _set_locales(event, ['en', 'de'])
    form = CfPIntroTextSettingsForm(event=event, step_id='info')
    data = {}
    for attr in ('title', 'text'):
        for loc in ('en', 'de'):
            data[f'{attr}_{_field_idx(loc)}'] = get_intro_text_default('info', attr, loc)
    form = CfPIntroTextSettingsForm(data=data, event=event, step_id='info')
    assert form.is_valid(), form.errors
    form.save()

    stored = _stored_step(event, 'info')
    assert 'title' not in stored
    assert 'text' not in stored


def test_heading_is_required(event):
    form = CfPIntroTextSettingsForm(data={'text_0': 'Some text'}, event=event, step_id='info')
    assert not form.is_valid()
    assert 'title' in form.errors


def test_intro_settings_reset_to_default(organizer_client, event):
    url = _intro_url(event, 'info')
    field_url = reverse(
        'orga:cfp.field.settings',
        kwargs={'organizer': event.organizer.slug, 'event': event.slug, 'field': 'notes'},
    )
    organizer_client.post(field_url, {'label_0': 'Private notes', 'help_text_0': ''})
    organizer_client.post(
        url,
        {
            f'title_{_field_idx("en")}': 'Custom heading',
            f'text_{_field_idx("en")}': 'Custom text',
        },
    )
    assert _stored_step(event, 'info')['title']['en'] == 'Custom heading'

    response = organizer_client.post(url, {'action': 'reset'})
    assert response.status_code == 302

    stored = _stored_step(event, 'info')
    assert 'title' not in stored
    assert 'text' not in stored
    # Field configuration of the same step is kept.
    notes = next(f for f in stored['fields'] if f.get('key') == 'notes')
    assert notes['label']['en'] == 'Private notes'

    event.__dict__.pop('cfp_flow', None)
    assert CfPFlow(event).steps_dict['info'].title.data['en'] == 'Hey, nice to meet you!'
    assert 'Hey, nice to meet you!' in organizer_client.get(url).content.decode()


def test_public_submission_flow_shows_custom_intro_text(organizer_client, event):
    organizer_client.post(
        _intro_url(event, 'info'),
        {
            f'title_{_field_idx("en")}': 'Pitch us your idea',
            f'text_{_field_idx("en")}': 'We read every proposal.',
        },
    )

    event.is_public = True
    event.talks_published = True
    event.save()

    # Submitting needs a logged-in user; the organizer's session works for that.
    start = organizer_client.get(str(event.urls.submit), follow=True)
    assert start.status_code == 200
    content = start.content.decode()
    assert 'Pitch us your idea' in content
    assert 'We read every proposal.' in content
