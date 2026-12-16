"""The speaker profile opens as a read-only overview; editing has its own page."""

import re
from datetime import timedelta

import pytest
from django.contrib.auth import get_user_model
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from django_scopes import scope
from i18nfield.strings import LazyI18nString

from eventyay.base.models import (
    Answer,
    AnswerOption,
    SpeakerSocialLink,
    TalkQuestion,
    TalkQuestionTarget,
    TalkQuestionVariant,
)


@pytest.fixture
def overview_url(event):
    return reverse('cfp:event.user.view', kwargs={'organizer': event.organizer.slug, 'event': event.slug})


@pytest.fixture
def edit_url(event):
    return reverse('cfp:event.user.profile.edit', kwargs={'organizer': event.organizer.slug, 'event': event.slug})


@pytest.fixture
def profile(event, user):
    with scope(event=event):
        profile = user.event_profile(event)
        profile.display_name = 'Ada Speaker'
        profile.biography = 'Writes compilers for fun.'
        profile.job_title = 'Principal Engineer'
        profile.organization = 'Analytical Engines Ltd'
        profile.save()
    return profile


@pytest.fixture
def speaker_client(client, user):
    client.force_login(user)
    return client


def make_speaker_question(event, text, **kwargs):
    with scope(event=event):
        return TalkQuestion.objects.create(
            event=event,
            question=text,
            variant=kwargs.pop('variant', TalkQuestionVariant.STRING),
            target=TalkQuestionTarget.SPEAKER,
            **kwargs,
        )


def entry_html(content, field_name):
    """The overview markup of one field, up to the next field."""
    match = re.search(
        rf'data-field="{re.escape(field_name)}"(.*?)(?=data-field="|speaker-profile-edit)',
        content,
        re.DOTALL,
    )
    assert match, f'{field_name} is not listed in the overview'
    return match.group(1)


def visibility(content, field_name):
    return re.search(r'data-visibility="(\w+)"', entry_html(content, field_name)).group(1)


def profile_post_data(**overrides):
    data = {
        'form': 'profile',
        'fullname': 'Ada Speaker',
        'biography': 'Writes compilers for fun.',
        'job_title': 'Principal Engineer',
        'organization': 'Analytical Engines Ltd',
    }
    data.update(overrides)
    return data


@pytest.mark.django_db
def test_profile_opens_as_read_only_overview(speaker_client, profile, overview_url, edit_url):
    response = speaker_client.get(overview_url)

    assert response.status_code == 200
    assert 'cfp/event/user_profile.html' in [template.name for template in response.templates]
    content = response.content.decode()
    assert re.search(r'<title>\s*Your Speaker Profile - ', content)
    assert '<h2>Your Speaker Profile</h2>' in content
    assert 'Your Profile' not in content
    assert 'speaker-profile-form' not in content
    assert 'name="biography"' not in content
    assert 'type="submit"' not in content.split('speaker-profile-overview', 1)[1].split('speaker-profile-edit', 1)[0]
    assert f'href="{edit_url}"' in content
    assert 'Edit speaker profile' in content


@pytest.mark.django_db
def test_overview_lists_profile_information_and_custom_fields(
    speaker_client, event, user, profile, overview_url
):
    with scope(event=event):
        event.cfp.fields['social_links'] = {'visibility': 'optional', 'public': True}
        event.cfp.save()
        SpeakerSocialLink.objects.create(profile=profile, network='github', url='https://github.com/ada')
        public_question = make_speaker_question(event, 'Favourite language', is_public=True)
        private_question = make_speaker_question(event, 'Dietary needs', is_public=False)
        Answer.objects.create(question=public_question, person=user, answer='Python')
        Answer.objects.create(question=private_question, person=user, answer='Vegetarian, no nuts')

    content = speaker_client.get(overview_url).content.decode()

    assert 'Ada Speaker' in entry_html(content, 'fullname')
    assert 'Writes compilers for fun.' in entry_html(content, 'biography')
    assert 'Principal Engineer' in entry_html(content, 'job_title')
    assert 'Analytical Engines Ltd' in entry_html(content, 'organization')
    assert 'https://github.com/ada' in entry_html(content, 'social_links')
    assert 'Favourite language' in entry_html(content, f'question_{public_question.pk}')
    assert 'Python' in entry_html(content, f'question_{public_question.pk}')
    assert 'Dietary needs' in entry_html(content, f'question_{private_question.pk}')
    assert 'Vegetarian, no nuts' in entry_html(content, f'question_{private_question.pk}')


@pytest.mark.django_db
def test_overview_shows_private_information_to_its_owner_and_marks_it(
    speaker_client, event, user, profile, overview_url
):
    with scope(event=event):
        event.cfp.fields['social_links'] = {'visibility': 'optional', 'public': True}
        event.cfp.save()
        public_question = make_speaker_question(event, 'Favourite language', is_public=True)
        private_question = make_speaker_question(event, 'Emergency contact', is_public=False)
        Answer.objects.create(question=public_question, person=user, answer='Python')
        Answer.objects.create(question=private_question, person=user, answer='+49 30 1234567')

    content = speaker_client.get(overview_url).content.decode()

    # Defaults: name, biography and photo are public, job title and organization are not.
    assert visibility(content, 'fullname') == 'public'
    assert visibility(content, 'biography') == 'public'
    assert visibility(content, 'job_title') == 'private'
    assert visibility(content, 'organization') == 'private'
    assert visibility(content, 'social_links') == 'public'
    assert visibility(content, f'question_{public_question.pk}') == 'public'
    assert visibility(content, f'question_{private_question.pk}') == 'private'
    assert '+49 30 1234567' in entry_html(content, f'question_{private_question.pk}')
    assert 'Not public' in entry_html(content, 'job_title')


@pytest.mark.django_db
def test_overview_follows_organiser_field_configuration(speaker_client, event, profile, overview_url):
    with scope(event=event):
        event.cfp.fields['organization'] = {'visibility': 'do_not_ask', 'public': False}
        event.cfp.fields['job_title'] = {'visibility': 'optional', 'public': True}
        event.cfp.save()

    content = speaker_client.get(overview_url).content.decode()

    assert 'data-field="organization"' not in content
    assert 'Analytical Engines Ltd' not in content
    assert visibility(content, 'job_title') == 'public'


@pytest.mark.django_db
def test_overview_shows_only_own_profile(client, event, profile, overview_url):
    other =get_user_model().objects.create_user(email='other@example.com', password='x', fullname='Other')
    client.force_login(other)

    content = client.get(overview_url).content.decode()

    # Each speaker only ever sees their own profile on this page.
    assert 'Principal Engineer' not in content
    assert 'Analytical Engines Ltd' not in content


@pytest.mark.django_db
def test_edit_button_opens_existing_form(speaker_client, profile, overview_url, edit_url):
    response = speaker_client.get(edit_url)

    assert response.status_code == 200
    assert 'cfp/event/user_profile_edit.html' in [template.name for template in response.templates]
    content = response.content.decode()
    assert '<h2>Edit your speaker profile</h2>' in content
    assert 'class="speaker-profile-form"' in content
    assert 'name="biography"' in content
    assert 'name="fullname"' in content
    assert 'Writes compilers for fun.' in content
    assert re.search(r'<button type="submit"[^>]*>\s*Save\s*</button>', content)
    assert re.search(rf'<a href="{re.escape(overview_url)}"[^>]*>\s*Cancel\s*</a>', content)


@pytest.mark.django_db
def test_save_redirects_to_overview(speaker_client, event, user, profile, overview_url, edit_url):
    response = speaker_client.post(edit_url, profile_post_data(biography='Now writes interpreters.'))

    assert response.status_code == 302
    assert response.url == overview_url
    with scope(event=event):
        profile.refresh_from_db()
        assert profile.biography == 'Now writes interpreters.'
    content = speaker_client.get(response.url).content.decode()
    assert 'Now writes interpreters.' in entry_html(content, 'biography')


@pytest.mark.django_db
def test_cancel_returns_to_overview_without_saving(speaker_client, event, profile, overview_url, edit_url):
    content = speaker_client.get(edit_url).content.decode()
    cancel = re.search(r'<a href="([^"]+)"[^>]*>\s*Cancel\s*</a>', content)
    assert cancel.group(1) == overview_url

    response = speaker_client.get(cancel.group(1))

    assert response.status_code == 200
    assert '<h2>Your Speaker Profile</h2>' in response.content.decode()
    with scope(event=event):
        profile.refresh_from_db()
        assert profile.biography == 'Writes compilers for fun.'


@pytest.mark.django_db
@pytest.mark.parametrize('url_name', ['cfp:event.user.view', 'cfp:event.user.profile.edit'])
def test_profile_pages_require_login(client, event, url_name):
    url = reverse(url_name, kwargs={'organizer': event.organizer.slug, 'event': event.slug})

    response = client.get(url)

    assert response.status_code == 302
    assert 'login' in response.url

    response = client.post(url, profile_post_data())
    assert response.status_code == 302
    assert 'login' in response.url


@pytest.mark.django_db
def test_frozen_custom_field_cannot_be_changed(speaker_client, event, user, profile, edit_url):
    question = make_speaker_question(event, 'T-shirt size', freeze_after=timezone.now() - timedelta(days=1))
    with scope(event=event):
        Answer.objects.create(question=question, person=user, answer='M')

    content = speaker_client.get(edit_url).content.decode()
    field = re.search(rf'<input[^>]*name="question_{question.pk}"[^>]*>', content).group(0)
    assert 'disabled' in field

    response = speaker_client.post(edit_url, profile_post_data(**{f'question_{question.pk}': 'XXL'}))

    assert response.status_code == 302
    with scope(event=event):
        assert Answer.objects.get(question=question, person=user).answer == 'M'


@pytest.mark.django_db
def test_invalid_input_stays_on_edit_page_with_errors(speaker_client, event, profile, edit_url):
    question = make_speaker_question(event, 'Pronouns', question_required='required')

    response = speaker_client.post(edit_url, profile_post_data(biography=''))

    assert response.status_code == 200
    assert 'cfp/event/user_profile_edit.html' in [template.name for template in response.templates]
    errors = response.context['profile_form'].errors
    assert 'biography' in errors
    assert f'question_{question.pk}' in errors
    assert '<h2>Edit your speaker profile</h2>' in response.content.decode()
    with scope(event=event):
        profile.refresh_from_db()
        assert profile.biography == 'Writes compilers for fun.'


@pytest.mark.django_db
def test_custom_field_answer_is_saved_from_edit_page(speaker_client, event, user, profile, overview_url, edit_url):
    question = make_speaker_question(event, 'Pronouns', question_required='required')

    response = speaker_client.post(edit_url, profile_post_data(**{f'question_{question.pk}': 'she/her'}))

    assert response.status_code == 302
    assert response.url == overview_url
    with scope(event=event):
        assert Answer.objects.get(question=question, person=user).answer == 'she/her'


@pytest.mark.django_db
def test_posting_to_overview_url_still_saves(speaker_client, event, profile, overview_url):
    response = speaker_client.post(overview_url, profile_post_data(job_title='CTO'))

    assert response.status_code == 302
    assert response.url == overview_url
    with scope(event=event):
        profile.refresh_from_db()
        assert profile.job_title == 'CTO'

    response = speaker_client.post(overview_url, profile_post_data(biography=''))
    assert response.status_code == 200
    assert 'cfp/event/user_profile_edit.html' in [template.name for template in response.templates]


def make_choice_answer(event, user, variant, labels, chosen):
    """A speaker question with translated options, answered with ``chosen``.

    ``Answer.answer`` is set to stale text, as saved in another language earlier.
    """
    question = make_speaker_question(event, f'Pick ({variant})', variant=variant)
    with scope(event=event):
        options = {
            key: AnswerOption.objects.create(question=question, answer=LazyI18nString(label))
            for key, label in labels.items()
        }
        answer = Answer.objects.create(question=question, person=user, answer='STALE SAVED TEXT')
        answer.options.add(*(options[key] for key in chosen))
    return question


COLOURS = {
    'red': {'en': 'Red', 'de': 'Rot'},
    'blue': {'en': 'Blue', 'de': 'Blau'},
    'green': {'en': 'Green', 'de': 'Gruen'},
}


@pytest.mark.django_db
@pytest.mark.parametrize(
    ('variant', 'chosen', 'expected', 'unexpected'),
    [
        (TalkQuestionVariant.MULTIPLE, ['red', 'green'], ['Red', 'Green'], ['Blue']),
        (TalkQuestionVariant.CHOICES, ['blue'], ['Blue'], ['Red', 'Green']),
        (TalkQuestionVariant.SELECT, ['green'], ['Green'], ['Red', 'Blue']),
    ],
    ids=['checkbox', 'radio', 'select'],
)
def test_overview_shows_selected_options(
    speaker_client, event, user, profile, overview_url, variant, chosen, expected, unexpected
):
    question = make_choice_answer(event, user, variant, COLOURS, chosen)

    html = entry_html(speaker_client.get(overview_url).content.decode(), f'question_{question.pk}')

    assert 'Not provided' not in html
    assert 'STALE SAVED TEXT' not in html
    for label in expected:
        assert label in html
    for label in unexpected:
        assert label not in html


@pytest.mark.django_db
def test_selected_options_follow_event_language(speaker_client, event, user, profile, overview_url):
    question = make_choice_answer(event, user, TalkQuestionVariant.MULTIPLE, COLOURS, ['red', 'blue'])

    html = entry_html(speaker_client.get(overview_url).content.decode(), f'question_{question.pk}')
    assert 'Red' in html and 'Blue' in html

    event.settings.locales = ['de']
    event.settings.content_locales = ['de']
    html = entry_html(speaker_client.get(overview_url).content.decode(), f'question_{question.pk}')
    assert 'Rot' in html and 'Blau' in html
    assert 'Red' not in html and 'Blue' not in html


@pytest.mark.django_db
def test_non_choice_answers_render_as_before(speaker_client, event, user, profile, overview_url):
    boolean = make_speaker_question(event, 'Needs travel support', variant=TalkQuestionVariant.BOOLEAN)
    number = make_speaker_question(event, 'Years of experience', variant=TalkQuestionVariant.NUMBER)
    with scope(event=event):
        Answer.objects.create(question=boolean, person=user, answer='True')
        Answer.objects.create(question=number, person=user, answer='12')

    content = speaker_client.get(overview_url).content.decode()

    assert 'yes' in entry_html(content, f'question_{boolean.pk}')
    assert '12' in entry_html(content, f'question_{number.pk}')


@pytest.mark.django_db
def test_overview_does_not_query_each_answers_question(speaker_client, event, user, profile, overview_url):
    for index in range(5):
        make_choice_answer(event, user, TalkQuestionVariant.SELECT, COLOURS, ['blue'])
        with scope(event=event):
            Answer.objects.create(question=make_speaker_question(event, f'Text {index}'), person=user, answer='a')

    with CaptureQueriesContext(connection) as queries:
        content = speaker_client.get(overview_url).content.decode()

    assert content.count('Blue') >= 5
    single_question_lookups = [
        query['sql']
        for query in queries.captured_queries
        if 'FROM "base_talkquestion"' in query['sql'] and '"base_talkquestion"."id" = ' in query['sql']
    ]
    assert single_question_lookups == []
