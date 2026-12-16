import pytest
from bs4 import BeautifulSoup
from django.conf import settings
from django.urls import reverse
from django_scopes import scopes_disabled

from eventyay.base.models import TalkQuestion, TalkQuestionTarget, TalkQuestionVariant
from eventyay.cfp.flow import FIELD_STEP_MAP, get_field_default, get_overview_field_texts


@pytest.fixture(autouse=True)
def disable_scopes():
    with scopes_disabled():
        yield


def settings_url(event, field):
    return reverse(
        'orga:cfp.field.settings',
        kwargs={'organizer': event.organizer.slug, 'event': event.slug, 'field': field},
    )


def overview(client, event):
    url = reverse('orga:cfp.questions.view', kwargs={'organizer': event.organizer.slug, 'event': event.slug})
    response = client.get(url)
    assert response.status_code == 200
    return BeautifulSoup(response.content, 'html.parser')


def heading_cell(content, row_id):
    cell = content.select_one(f'tr[dragsort-id="{row_id}"] > th')
    assert cell, f'Row {row_id} not found'
    return cell


def bold_text(cell):
    heading = cell.select_one('.font-weight-bold')
    assert heading
    return next(heading.stripped_strings)


def help_text(cell):
    hint = cell.select_one('.cfp-field-help-text')
    return hint.decode_contents().strip() if hint else None


def test_overview_shows_custom_label_in_bold_and_help_text_below(organizer_client, event):
    response = organizer_client.post(
        settings_url(event, 'title'),
        {'label_0': 'What is the title', 'help_text_0': 'Share a relevant title'},
    )
    assert response.status_code == 302

    cell = heading_cell(overview(organizer_client, event), 'title')
    assert bold_text(cell) == 'What is the title'
    assert help_text(cell) == 'Share a relevant title'
    # The original system field name is no longer shown as heading.
    assert 'Title' not in cell.stripped_strings


def test_overview_shows_default_label_and_help_text_without_customization(organizer_client, event):
    content = overview(organizer_client, event)

    cell = heading_cell(content, 'job_title')
    assert bold_text(cell) == get_field_default('job_title', 'label', 'en')
    assert help_text(cell) == get_field_default('job_title', 'help_text', 'en')


@pytest.mark.parametrize('field_key', ['title', 'track', 'fullname', 'social_links'])
def test_overview_has_no_secondary_text_for_fields_without_help_text(organizer_client, event, field_key):
    cell = heading_cell(overview(organizer_client, event), field_key)
    assert bold_text(cell) == get_field_default(field_key, 'label', 'en')
    assert help_text(cell) is None


def test_overview_hides_help_text_that_was_explicitly_cleared(organizer_client, event):
    response = organizer_client.post(
        settings_url(event, 'organization'),
        {'label_0': 'Company', 'help_text_0': ''},
    )
    assert response.status_code == 302

    cell = heading_cell(overview(organizer_client, event), 'organization')
    assert bold_text(cell) == 'Company'
    assert help_text(cell) is None


def test_overview_reflects_reset_to_default(organizer_client, event):
    url = settings_url(event, 'biography')
    organizer_client.post(url, {'label_0': 'About you', 'help_text_0': 'Tell us about yourself'})
    cell = heading_cell(overview(organizer_client, event), 'biography')
    assert bold_text(cell) == 'About you'
    assert help_text(cell) == 'Tell us about yourself'

    organizer_client.post(url, {'action': 'reset'})
    cell = heading_cell(overview(organizer_client, event), 'biography')
    assert bold_text(cell) == get_field_default('biography', 'label', 'en')
    assert 'Tell us about yourself' not in cell.get_text()
    assert help_text(cell) == get_field_default('biography', 'help_text', 'en')


def test_overview_reflects_changes_made_in_the_editor(organizer_client, event):
    event.cfp_flow.save_config(
        [
            {
                'identifier': 'info',
                'fields': [
                    {'key': 'abstract', 'label': {'en': 'Short summary'}, 'help_text': {'en': 'Two sentences max'}},
                ],
            },
            {
                'identifier': 'profile',
                'fields': [
                    {'key': 'avatar', 'label': {'en': 'Your picture'}, 'help_text': {'en': 'A square photo'}},
                ],
            },
        ]
    )
    event.__dict__.pop('cfp_flow', None)

    content = overview(organizer_client, event)
    cell = heading_cell(content, 'abstract')
    assert bold_text(cell) == 'Short summary'
    assert help_text(cell) == 'Two sentences max'
    cell = heading_cell(content, 'avatar')
    assert bold_text(cell) == 'Your picture'
    assert help_text(cell) == 'A square photo'


def test_overview_shows_customized_content_locale_label_and_help_text(organizer_client, event):
    event.cfp.settings['cfp_ask_content_locale'] = 'optional'
    event.cfp.save(update_fields=['settings'])
    organizer_client.post(
        settings_url(event, 'content_locale'),
        {'label_0': 'Presentation language', 'help_text_0': 'Pick the language you will speak'},
    )

    content = overview(organizer_client, event)
    cell = heading_cell(content, 'content_locale')
    assert bold_text(cell) == 'Presentation language'
    assert 'Content Locale' not in cell.get_text()
    assert help_text(cell) == 'Pick the language you will speak'


def test_overview_help_text_renders_markdown_and_strips_unsafe_html(organizer_client, event):
    organizer_client.post(
        settings_url(event, 'notes'),
        {'label_0': 'Notes', 'help_text_0': 'Only **organisers** see this <img src=x onerror=alert(1)>'},
    )

    rendered_help = help_text(heading_cell(overview(organizer_client, event), 'notes'))
    assert '<strong>organisers</strong>' in rendered_help
    assert 'onerror' not in rendered_help


@pytest.mark.parametrize(
    'target',
    [TalkQuestionTarget.SUBMISSION, TalkQuestionTarget.SPEAKER, TalkQuestionTarget.REVIEWER],
)
def test_overview_shows_custom_field_help_text(organizer_client, event, target):
    with_help = TalkQuestion.objects.create(
        event=event,
        target=target,
        variant=TalkQuestionVariant.STRING,
        question='Favourite colour',
        help_text='Pick *one* colour',
    )
    without_help = TalkQuestion.objects.create(
        event=event,
        target=target,
        variant=TalkQuestionVariant.STRING,
        question='Favourite food',
    )

    content = overview(organizer_client, event)
    cell = heading_cell(content, with_help.pk)
    assert bold_text(cell) == 'Favourite colour'
    assert help_text(cell) == 'Pick <em>one</em> colour'
    cell = heading_cell(content, without_help.pk)
    assert bold_text(cell) == 'Favourite food'
    assert help_text(cell) is None


def test_builtin_field_texts_use_current_language(event):
    event.locale_array = 'en,de'
    event.save()
    event.__dict__.pop('locales', None)
    event.cfp_flow.save_config(
        [
            {
                'identifier': 'info',
                'fields': [
                    {
                        'key': 'title',
                        'label': {'en': 'Talk title', 'de': 'Vortragstitel'},
                        'help_text': {'en': 'Keep it short', 'de': 'Kurz halten'},
                    },
                ],
            },
        ]
    )
    event.__dict__.pop('cfp_flow', None)

    labels, help_texts = get_overview_field_texts(event, 'de')
    assert labels['title'] == 'Vortragstitel'
    assert help_texts['title'] == 'Kurz halten'
    # Defaults of other fields are translated into the current language as well.
    assert labels['track'] == get_field_default('track', 'label', 'de')

    labels, help_texts = get_overview_field_texts(event, 'en')
    assert labels['title'] == 'Talk title'
    assert help_texts['title'] == 'Keep it short'


def test_builtin_field_texts_fall_back_to_other_language(event):
    event.cfp_flow.save_config(
        [
            {
                'identifier': 'info',
                'fields': [{'key': 'title', 'label': {'en': 'Talk title'}, 'help_text': {'en': 'Hint'}}],
            }
        ]
    )
    event.__dict__.pop('cfp_flow', None)

    fallback_locale = next(code for code, __ in settings.LANGUAGES if code != 'en')
    labels, help_texts = get_overview_field_texts(event, fallback_locale)
    assert labels['title'] == 'Talk title'
    assert help_texts['title'] == 'Hint'


def test_builtin_field_texts_cover_all_fields(event):
    labels, help_texts = get_overview_field_texts(event, 'en')
    assert set(labels) == set(FIELD_STEP_MAP)
    assert set(help_texts) == set(FIELD_STEP_MAP)
    assert all(labels.values())


@pytest.mark.parametrize(
    ('target', 'step'),
    [(TalkQuestionTarget.SUBMISSION, 'info'), (TalkQuestionTarget.SPEAKER, 'profile')],
)
@pytest.mark.parametrize('editor_help', ['Choose **one**', ''])
def test_overview_uses_editor_texts_for_custom_questions(organizer_client, event, target, step, editor_help):
    question = TalkQuestion.objects.create(
        event=event,
        target=target,
        variant=TalkQuestionVariant.STRING,
        question='Original question',
        help_text='Original hint',
    )
    field = {'key': f'question_{question.pk}', 'label': {'en': 'Your choice'}, 'help_text': {'en': editor_help}}
    event.cfp_flow.save_config([{'identifier': step, 'fields': [field]}])

    cell = heading_cell(overview(organizer_client, event), question.pk)
    assert bold_text(cell) == 'Your choice'
    assert help_text(cell) == ('Choose <strong>one</strong>' if editor_help else None)
    assert 'Original hint' not in cell.get_text()


def test_overview_shows_session_video_label_and_help_text(organizer_client, event):
    response = organizer_client.post(
        settings_url(event, 'session_videos'),
        {'label_0': 'Recording links', 'help_text_0': 'Add a video URL'},
    )
    assert response.status_code == 302
    cell = heading_cell(overview(organizer_client, event), 'session_videos')
    assert bold_text(cell) == 'Recording links'
    assert help_text(cell) == 'Add a video URL'
    assert cell.select_one('[aria-describedby="session-videos-help"]')


def test_overview_ignores_malformed_steps(event):
    event.cfp.settings['flow'] = {'steps': ['invalid']}
    labels, help_texts = get_overview_field_texts(event, 'en')
    assert labels['title'] == get_field_default('title', 'label', 'en')
    assert help_texts['biography'] == get_field_default('biography', 'help_text', 'en')


def test_overview_ignores_non_string_localized_values(event):
    event.cfp_flow.save_config(
        [
            {
                'identifier': 'info',
                'fields': [
                    {'key': 'title', 'label': {'en': 42}, 'help_text': {'en': ['hint']}},
                    {'key': 'abstract', 'label': 123, 'help_text': ''},
                ],
            },
            {
                'identifier': 'profile',
                'fields': [
                    {'key': 'biography', 'label': {'en': 'About'}, 'help_text': {'en': ['invalid']}},
                ],
            },
        ]
    )
    event.__dict__.pop('cfp_flow', None)

    labels, help_texts = get_overview_field_texts(event, 'en')
    assert labels['title'] == get_field_default('title', 'label', 'en')
    assert help_texts['title'] == get_field_default('title', 'help_text', 'en')
    assert labels['abstract'] == get_field_default('abstract', 'label', 'en')
    assert help_texts['abstract'] == ''
    assert labels['biography'] == 'About'
    assert help_texts['biography'] == get_field_default('biography', 'help_text', 'en')


@pytest.mark.parametrize(
    ('target', 'step', 'label', 'hint', 'expected_label', 'expected_hint'),
    [
        (TalkQuestionTarget.SUBMISSION, 'info', 'New label', 'Original hint', 'New label', 'Editor hint'),
        (TalkQuestionTarget.SPEAKER, 'profile', 'Original label', 'New hint', 'Editor label', 'New hint'),
        (TalkQuestionTarget.SPEAKER, 'profile', 'New label', '', 'New label', None),
    ],
)
def test_question_settings_update_only_edited_overrides(
    organizer_client, event, target, step, label, hint, expected_label, expected_hint
):
    question = TalkQuestion.objects.create(
        event=event,
        target=target,
        variant=TalkQuestionVariant.STRING,
        question='Original label',
        help_text='Original hint',
    )
    field = {'key': f'question_{question.pk}', 'label': {'en': 'Editor label'}, 'help_text': {'en': 'Editor hint'}}
    event.cfp_flow.save_config([{'identifier': step, 'fields': [field]}])
    response = organizer_client.post(
        question.urls.edit,
        {
            'target': target,
            'variant': question.variant,
            'question_required': question.question_required,
            'question_0': label,
            'help_text_0': hint,
        },
    )
    assert response.status_code == 302
    cell = heading_cell(overview(organizer_client, event), question.pk)
    assert bold_text(cell) == expected_label
    assert help_text(cell) == expected_hint
    event.cfp.refresh_from_db()
    labels, hints = get_overview_field_texts(event, 'en')
    assert labels[field['key']] == expected_label
    assert hints[field['key']] == (expected_hint or '')
