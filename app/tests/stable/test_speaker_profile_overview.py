"""Read-only speaker profile overview and its separate edit page (#8401)."""

from datetime import UTC, datetime, timedelta

import pytest
from bs4 import BeautifulSoup
from django.core.files.base import ContentFile
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from django_scopes import scope

from eventyay.base.models import (
    Answer,
    AnswerOption,
    Availability,
    SpeakerProfile,
    TalkQuestion,
    TalkQuestionTarget,
    TalkQuestionVariant,
)
from eventyay.base.models.profile import SpeakerSocialLink
from eventyay.cfp.views.user import get_profile_overview_fields
from eventyay.person.forms import SpeakerProfileForm


@pytest.fixture(autouse=True)
def client_settings(settings, tmp_path):
    settings.COMPRESS_ENABLED = False
    settings.COMPRESS_OFFLINE = False
    settings.SITE_NETLOC = 'testserver'
    settings.SITE_URL = 'http://testserver'
    settings.MEDIA_ROOT = str(tmp_path)


@pytest.fixture
def profile(user, event):
    with scope(event=event):
        profile = SpeakerProfile.objects.create(
            user=user,
            event=event,
            display_name='Ana Speaker',
            biography='<p>Builds <strong>open</strong> tools</p>',
            job_title='Staff Engineer',
        )
        SpeakerSocialLink.objects.create(profile=profile, network='github', url='https://github.com/ana')
    return profile


def configure_fields(event, **fields):
    with scope(event=event):
        for name, config in fields.items():
            event.cfp.fields[name] = {**event.cfp.fields.get(name, {}), **config}
        event.cfp.save()


def create_question(event, text, variant=TalkQuestionVariant.STRING, **kwargs):
    with scope(event=event):
        return TalkQuestion.all_objects.create(
            event=event, question=text, variant=variant, target=TalkQuestionTarget.SPEAKER, **kwargs
        )


def answer_question(question, person, answer):
    with scope(event=question.event):
        return Answer.objects.create(question=question, person=person, answer=answer)


def get_page(client, url):
    response = client.get(url)
    assert response.status_code == 200
    return BeautifulSoup(response.content, 'lxml')


def get_fields(page):
    """Map each shown field to its value element and its visibility badge text."""
    return {
        item['data-profile-field']: (
            item.select_one('.submission-detail-value'),
            item.select_one('.submission-detail-label .badge').get_text(strip=True),
        )
        for item in page.select('[data-profile-field]')
    }


@pytest.mark.django_db
def test_overview_is_read_only_and_links_to_the_edit_page(authenticated_client, event, profile):
    page = get_page(authenticated_client, event.urls.user)

    assert 'Your Speaker Profile' in [heading.get_text(strip=True) for heading in page.select('h2')]
    assert not page.select('form.speaker-profile-form, [name="fullname"], [name="biography"]')
    edit_link = page.find('a', href=str(event.urls.user_edit))
    assert edit_link.get_text(strip=True) == 'Edit speaker profile'
    assert page.select('[data-profile-field]')[-1] in edit_link.find_all_previous()
    assert authenticated_client.post(event.urls.user, {'form': 'profile'}).status_code == 405


@pytest.mark.django_db
def test_overview_shows_all_configured_information(authenticated_client, user, event, profile):
    configure_fields(event, social_links={'visibility': 'optional'}, availabilities={'visibility': 'optional'})
    diet = create_question(event, 'Dietary needs')
    consent = create_question(event, 'Photo consent', TalkQuestionVariant.BOOLEAN)
    empty = create_question(event, 'Shirt size', default_answer='XL')
    answer_question(diet, user, 'Vegan')
    answer_question(consent, user, 'False')
    with scope(event=event):
        profile.photo.save('ana.png', ContentFile(b'photo'), save=True)
        Availability.objects.create(
            event=event, person=profile, start=event.date_from, end=event.date_from + timedelta(hours=2)
        )

    fields = get_fields(get_page(authenticated_client, event.urls.user))

    assert fields['fullname'][0].get_text(strip=True) == 'Ana Speaker'
    assert fields['biography'][0].select_one('strong').get_text() == 'open'
    assert fields['job_title'][0].get_text(strip=True) == 'Staff Engineer'
    assert fields['avatar'][0].select_one('img')['src'] == profile.get_photo_url()
    assert fields['social_links'][0].select_one('a')['href'] == 'https://github.com/ana'
    assert len(fields['availabilities'][0].select('li')) == 1
    assert fields[f'question_{diet.pk}'][0].get_text(strip=True) == 'Vegan'
    assert fields[f'question_{consent.pk}'][0].get_text(strip=True).lower() == 'no'
    # A configured default is not something the speaker submitted.
    for name in ('organization', f'question_{empty.pk}'):
        assert fields[name][0].get_text(strip=True) == 'Not provided'


@pytest.mark.django_db
def test_overview_follows_the_organiser_field_selection(authenticated_client, user, event, profile):
    configure_fields(event, job_title={'visibility': 'do_not_ask'}, avatar={'visibility': 'do_not_ask'})
    inactive = create_question(event, 'Retired question', active=False)
    answer_question(inactive, user, 'Old answer')

    fields = get_fields(get_page(authenticated_client, event.urls.user))

    assert 'fullname' in fields
    assert not {'job_title', 'avatar', 'social_links', 'email', f'question_{inactive.pk}'} & fields.keys()


@pytest.mark.django_db
def test_visibility_badges_follow_the_event_settings(authenticated_client, event, profile):
    configure_fields(event, social_links={'visibility': 'optional', 'public': False})
    public = create_question(event, 'Pronouns', is_public=True)
    private = create_question(event, 'Phone', is_public=False)

    badges = {name: badge for name, (_, badge) in get_fields(get_page(authenticated_client, event.urls.user)).items()}
    assert badges['fullname'] == badges['biography'] == badges['avatar_source'] == 'Public'
    assert badges[f'question_{public.pk}'] == 'Public'
    assert badges['job_title'] == badges['social_links'] == badges[f'question_{private.pk}'] == 'Not public'

    configure_fields(
        event, job_title={'public': True}, biography={'public': False}, avatar={'public': False}
    )
    badges = {name: badge for name, (_, badge) in get_fields(get_page(authenticated_client, event.urls.user)).items()}
    assert badges['job_title'] == 'Public'
    assert badges['biography'] == 'Not public'
    # Attribution is never published without the photo it belongs to.
    assert badges['avatar'] == badges['avatar_source'] == badges['avatar_license'] == 'Not public'


@pytest.mark.django_db
def test_public_fields_stay_marked_while_the_schedule_is_hidden(authenticated_client, event, profile):
    """Featured speakers are public without a schedule, so the badge must not hide that."""
    event.feature_flags['show_schedule'] = False
    event.save()

    assert get_fields(get_page(authenticated_client, event.urls.user))['biography'][1] == 'Public'


@pytest.mark.django_db
def test_unanswered_follow_up_questions_are_left_out(authenticated_client, user, event, profile):
    parent = create_question(event, 'Need a visa?', TalkQuestionVariant.BOOLEAN)
    follow_up = {'dependency_question': parent, 'dependency_values': ['True']}
    unanswered = create_question(event, 'Which visa?', **follow_up)
    answered = create_question(event, 'Nationality', **follow_up)
    answer_question(answered, user, 'Indian')

    fields = get_fields(get_page(authenticated_client, event.urls.user))

    assert f'question_{unanswered.pk}' not in fields
    assert fields[f'question_{answered.pk}'][0].get_text(strip=True) == 'Indian'


@pytest.mark.django_db
@pytest.mark.parametrize(('parent_answer', 'shown'), [('True', True), ('False', False)])
def test_empty_follow_up_is_shown_when_its_parent_answer_applies(
    authenticated_client, user, event, profile, parent_answer, shown
):
    parent = create_question(event, 'Need a visa?', TalkQuestionVariant.BOOLEAN)
    follow_up = create_question(event, 'Which visa?', dependency_question=parent, dependency_values=['True'])
    answer_question(parent, user, parent_answer)

    fields = get_fields(get_page(authenticated_client, event.urls.user))

    assert (f'question_{follow_up.pk}' in fields) is shown
    if shown:
        assert fields[f'question_{follow_up.pk}'][0].get_text(strip=True) == 'Not provided'


@pytest.mark.django_db
def test_unchecked_boolean_is_saved_as_false_and_false_follow_up_stays_visible(
    authenticated_client, user, event, profile
):
    parent = create_question(event, 'Need a visa?', TalkQuestionVariant.BOOLEAN)
    false_follow_up = create_question(
        event, 'Why not?', dependency_question=parent, dependency_values=['False']
    )
    true_follow_up = create_question(
        event, 'Which visa?', dependency_question=parent, dependency_values=['True']
    )
    hidden_boolean = create_question(
        event,
        'Need an invitation letter?',
        TalkQuestionVariant.BOOLEAN,
        dependency_question=parent,
        dependency_values=['True'],
    )

    edit_page = get_page(authenticated_client, event.urls.user_edit)
    assert edit_page.select_one(f'[name="question_{false_follow_up.pk}"]')
    assert edit_page.select_one(f'[name="question_{parent.pk}"]').has_attr('checked') is False

    response = authenticated_client.post(
        event.urls.user_edit,
        {'form': 'profile', 'fullname': 'Ana Speaker', 'biography': '<p>Builds open tools</p>'},
    )
    assert response.status_code == 302
    assert response['Location'] == event.urls.user

    with scope(event=event):
        saved = {answer.question_id: answer.answer for answer in Answer.objects.filter(person=user)}
    assert saved[parent.pk] == 'False'
    assert hidden_boolean.pk not in saved

    fields = get_fields(get_page(authenticated_client, event.urls.user))
    assert fields[f'question_{parent.pk}'][0].get_text(strip=True).lower() == 'no'
    assert fields[f'question_{false_follow_up.pk}'][0].get_text(strip=True) == 'Not provided'
    assert f'question_{true_follow_up.pk}' not in fields
    assert f'question_{hidden_boolean.pk}' not in fields

    checked = authenticated_client.post(
        event.urls.user_edit,
        {
            'form': 'profile',
            'fullname': 'Ana Speaker',
            'biography': '<p>Builds open tools</p>',
            f'question_{parent.pk}': 'on',
        },
    )
    assert checked.status_code == 302
    with scope(event=event):
        assert Answer.objects.get(question=parent, person=user).answer == 'True'
    fields = get_fields(get_page(authenticated_client, event.urls.user))
    assert fields[f'question_{parent.pk}'][0].get_text(strip=True).lower() == 'yes'
    assert f'question_{false_follow_up.pk}' not in fields
    assert fields[f'question_{true_follow_up.pk}'][0].get_text(strip=True) == 'Not provided'
    assert fields[f'question_{hidden_boolean.pk}'][0].get_text(strip=True).lower() == 'no'


@pytest.mark.django_db
def test_follow_up_of_a_choice_question_applies_for_the_selected_option(authenticated_client, user, event, profile):
    parent = create_question(event, 'Travel', TalkQuestionVariant.CHOICES)
    with scope(event=event):
        plane = AnswerOption.objects.create(question=parent, answer='Plane')
        AnswerOption.objects.create(question=parent, answer='Train')
    follow_up = create_question(event, 'Airport', dependency_question=parent, dependency_values=[str(plane.pk)])
    answer = answer_question(parent, user, 'Plane')
    with scope(event=event):
        answer.options.add(plane)

    fields = get_fields(get_page(authenticated_client, event.urls.user))

    assert fields[f'question_{follow_up.pk}'][0].get_text(strip=True) == 'Not provided'


@pytest.mark.django_db
def test_edit_page_saves_and_cancels_back_to_the_overview(authenticated_client, event, profile):
    page = get_page(authenticated_client, event.urls.user_edit)
    assert 'Edit your speaker profile' in [heading.get_text(strip=True) for heading in page.select('h2')]
    form = page.select_one('form.speaker-profile-form')
    assert form.find('a', href=str(event.urls.user)).get_text(strip=True) == 'Cancel'
    assert form.select_one('button[type="submit"]').get_text(strip=True) == 'Save'

    data = {'form': 'profile', 'fullname': 'Ana Speaker', 'biography': '<p>New bio</p>', 'job_title': 'Architect'}
    response = authenticated_client.post(event.urls.user_edit, data)
    assert response.status_code == 302
    assert response['Location'] == event.urls.user

    fields = get_fields(get_page(authenticated_client, response['Location']))
    assert fields['job_title'][0].get_text(strip=True) == 'Architect'


@pytest.mark.django_db
def test_invalid_changes_stay_on_the_edit_page(authenticated_client, event, profile):
    response = authenticated_client.post(
        event.urls.user_edit, {'form': 'profile', 'fullname': 'Ana Speaker', 'biography': ''}
    )

    assert response.status_code == 200
    assert response.context['profile_form'].errors.keys() == {'biography'}
    profile.refresh_from_db()
    assert profile.biography == '<p>Builds <strong>open</strong> tools</p>'


@pytest.mark.django_db
def test_removed_profile_shows_a_notice_instead_of_details(authenticated_client, event, profile):
    profile.removed_at = timezone.now()
    profile.save()

    page = get_page(authenticated_client, event.urls.user)

    assert 'Your speaker profile was removed and can no longer be edited.' in page.get_text()
    assert not page.select('[data-profile-field]')
    assert page.find('a', href=str(event.urls.user_edit)) is None

    response = authenticated_client.get(event.urls.user_edit)
    assert response.status_code == 302
    assert response['Location'] == event.urls.user


@pytest.mark.django_db
def test_both_pages_require_login_and_work_before_talks_are_published(client, user, event, profile):
    event.talks_published = False
    event.save(update_fields=['talks_published'])

    for url in (event.urls.user, event.urls.user_edit):
        response = client.get(url)
        assert response.status_code == 302
        assert '/login' in response['Location']

    client.force_login(user)
    for url in (event.urls.user, event.urls.user_edit):
        assert client.get(url).status_code == 200


@pytest.mark.django_db
def test_overview_only_shows_the_speakers_own_answers(authenticated_client, staff_user, event, profile):
    question = create_question(event, 'Phone')
    answer_question(question, staff_user, 'other speaker secret')

    page = get_page(authenticated_client, event.urls.user)

    assert get_fields(page)[f'question_{question.pk}'][0].get_text(strip=True) == 'Not provided'
    assert 'other speaker secret' not in page.get_text()


@pytest.mark.django_db
@pytest.mark.parametrize(
    'variant', [TalkQuestionVariant.CHOICES, TalkQuestionVariant.MULTIPLE, TalkQuestionVariant.SELECT]
)
def test_choice_answers_show_the_current_option_label(authenticated_client, user, event, profile, variant):
    question = create_question(event, 'Diet', variant)
    answer = answer_question(question, user, 'Vegan')
    with scope(event=event):
        option = AnswerOption.objects.create(question=question, answer='Vegan')
        answer.options.add(option)
        option.answer = 'Vegetarian'
        option.save()

    fields = get_fields(get_page(authenticated_client, event.urls.user))

    assert fields[f'question_{question.pk}'][0].get_text(strip=True) == 'Vegetarian'


@pytest.mark.django_db
def test_availabilities_use_the_timezone_of_the_edit_calendar(authenticated_client, event, profile):
    configure_fields(event, availabilities={'visibility': 'optional'})
    event.timezone = 'UTC'
    event.save()
    event.settings.timezone = 'Asia/Kolkata'
    start = datetime(2030, 5, 1, 9, 0, tzinfo=UTC)
    with scope(event=event):
        Availability.objects.create(event=event, person=profile, start=start, end=start + timedelta(hours=2))

    shown = get_fields(get_page(authenticated_client, event.urls.user))['availabilities'][0].get_text()

    assert '9 a.m.' in shown or '09:00' in shown
    assert '2:30' not in shown and '14:30' not in shown


@pytest.mark.django_db
def test_availabilities_are_listed_in_chronological_order(user, event, profile):
    configure_fields(event, availabilities={'visibility': 'optional'})
    start = datetime(2030, 5, 1, 9, 0, tzinfo=UTC)
    with scope(event=event):
        for days in (2, 0, 1):
            day = start + timedelta(days=days)
            Availability.objects.create(event=event, person=profile, start=day, end=day + timedelta(hours=2))
        form = SpeakerProfileForm(user=user, event=event, read_only=True, with_email=False)
        (field,) = [f for f in get_profile_overview_fields(form, 'en') if f.name == 'availabilities']
        shown = [availability.start for availability in field.value]

    assert shown == [start, start + timedelta(days=1), start + timedelta(days=2)]


@pytest.mark.django_db
def test_choice_answers_load_their_options_in_one_query(user, event, profile):
    for number in range(3):
        question = create_question(event, f'Choice {number}', TalkQuestionVariant.CHOICES)
        answer = answer_question(question, user, 'Yes')
        with scope(event=event):
            answer.options.add(AnswerOption.objects.create(question=question, answer='Yes'))

    with scope(event=event):
        form = SpeakerProfileForm(user=user, event=event, read_only=True, with_email=False)
        with CaptureQueriesContext(connection) as queries:
            fields = get_profile_overview_fields(form, 'en')

    assert [field.value for field in fields if field.name.startswith('question_')] == ['Yes'] * 3
    assert len([query for query in queries if AnswerOption._meta.db_table in query['sql']]) == 1


@pytest.mark.django_db
def test_datetime_answers_reuse_the_loaded_event(user, event, profile):
    for number in range(3):
        question = create_question(event, f'Arrival {number}', TalkQuestionVariant.DATETIME)
        answer_question(question, user, '2026-05-01T10:00:00+00:00')

    with scope(event=event):
        form = SpeakerProfileForm(user=user, event=event, read_only=True, with_email=False)
        with CaptureQueriesContext(connection) as queries:
            fields = get_profile_overview_fields(form, 'en')

    assert len([field for field in fields if field.name.startswith('question_') and field.value]) == 3
    assert not [query for query in queries if f'FROM "{event._meta.db_table}"' in query['sql']]


@pytest.mark.django_db
def test_first_visit_without_a_profile_shows_the_account_name(authenticated_client, user, event):
    event.talks_published = True
    event.save(update_fields=['talks_published'])

    fields = get_fields(get_page(authenticated_client, event.urls.user))

    assert fields['fullname'][0].get_text(strip=True) == user.fullname
    assert fields['biography'][0].get_text(strip=True) == 'Not provided'
