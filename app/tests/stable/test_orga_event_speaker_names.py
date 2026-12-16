import pytest
from bs4 import BeautifulSoup
from django import forms
from django.test import Client, RequestFactory
from django.utils import timezone
from django_scopes import scope

from eventyay.base.models import QueuedMail, Review, SpeakerProfile, Submission, SubmissionStates, User
from eventyay.orga.speaker_names import (
    event_speaker_sort_key,
    label_users_by_event_name,
    speaker_name_for_request,
)
from eventyay.submission.forms import SubmissionFilterForm
from eventyay.talk_rules.submission import get_reviewable_submissions


def _request(event):
    request = RequestFactory().get('/')
    request.event = event
    return request


def _name_for_event(user, event, display_name):
    user.fullname = 'Ana Account'
    user.save(update_fields=['fullname'])
    profile, _created = user.profiles.get_or_create(event=event)
    profile.display_name = display_name
    profile.save(update_fields=['display_name'])
    return profile


@pytest.mark.django_db
def test_organiser_pages_use_the_event_speaker_name(event, user):
    with scope(event=event):
        _name_for_event(user, event, 'Ana at A')
        assert speaker_name_for_request(_request(event), user) == 'Ana at A'


@pytest.mark.django_db
def test_organiser_pages_without_an_event_name_use_the_account_name(event, user):
    with scope(event=event):
        user.fullname = 'Ana Account'
        user.save(update_fields=['fullname'])
        assert speaker_name_for_request(_request(event), user) == 'Ana Account'


@pytest.mark.django_db
def test_choice_labels_use_the_event_speaker_name(event, user):
    with scope(event=event):
        _name_for_event(user, event, 'Ana at A')
        field = forms.ModelChoiceField(queryset=User.objects.filter(pk=user.pk))
        label_users_by_event_name(field, event)
        assert field.label_from_instance(user) == 'Ana at A'


@pytest.mark.django_db
def test_speaker_sort_uses_the_event_speaker_name(event, user):
    with scope(event=event):
        _name_for_event(user, event, 'Ana at A')
        ordered = User.objects.filter(pk=user.pk).annotate(event_speaker_sort=event_speaker_sort_key(event))
        assert ordered.get().event_speaker_sort == 'ana at a'


def _submission(event, user):
    submission = Submission.objects.create(
        title='A talk',
        event=event,
        submission_type=event.cfp.default_type,
        abstract='Abstract',
        content_locale='en',
    )
    submission.speakers.add(user)
    return submission


@pytest.mark.django_db
def test_session_search_finds_the_event_speaker_name(event, user):
    with scope(event=event):
        _name_for_event(user, event, 'Ana at A')
        submission = _submission(event, user)
        form = SubmissionFilterForm(event=event, data={'q': 'Ana at A'})
        assert form.is_valid()
        assert submission in form.filter_queryset(event.submissions.all())


@pytest.mark.django_db
def test_session_search_ignores_an_older_event_speaker_name(event, user):
    with scope(event=event):
        user.fullname = 'Ana Account'
        user.save(update_fields=['fullname'])
        submission = _submission(event, user)
        SpeakerProfile.objects.create(event=event, user=user, display_name='Old Stage Name')
        SpeakerProfile.objects.create(event=event, user=user, display_name='Ana at A')
        hidden = SubmissionFilterForm(event=event, data={'q': 'Old Stage Name'})
        visible = SubmissionFilterForm(event=event, data={'q': 'Ana at A'})
        assert hidden.is_valid() and visible.is_valid()
        sessions = event.submissions.all()
        assert submission not in hidden.filter_queryset(sessions)
        assert submission in visible.filter_queryset(sessions)


def _user(email, fullname):
    return User.objects.create_user(email=email, password='testpass123', fullname=fullname, locale='en')


@pytest.mark.django_db
def test_event_name_search_returns_a_two_speaker_session_once(event, user):
    with scope(event=event):
        _name_for_event(user, event, 'Ana at A')
        other = _user('bea@example.com', 'Bea Account')
        profile, _created = other.profiles.get_or_create(event=event)
        profile.display_name = 'Bea at A'
        profile.save(update_fields=['display_name'])
        submission = _submission(event, user)
        submission.speakers.add(other)
        form = SubmissionFilterForm(event=event, data={'q': 'Ana at A'})
        assert form.is_valid()
        found = list(form.filter_queryset(event.submissions.all()))
        assert [row.pk for row in found] == [submission.pk]


@pytest.mark.django_db
def test_review_count_is_not_multiplied_by_speaker_joins(event, user):
    with scope(event=event):
        left = _user('left@example.com', 'Left Speaker')
        right = _user('right@example.com', 'Right Speaker')
        one = Submission.objects.create(
            title='One review',
            event=event,
            submission_type=event.cfp.default_type,
            state=SubmissionStates.SUBMITTED,
        )
        one.speakers.add(left, right)
        two = Submission.objects.create(
            title='Two reviews',
            event=event,
            submission_type=event.cfp.default_type,
            state=SubmissionStates.SUBMITTED,
        )
        two.speakers.add(left)
        Review.objects.create(submission=one, user=user, text='Good')
        Review.objects.create(submission=two, user=user, text='Good')
        Review.objects.create(submission=two, user=left, text='Also good')
        joined = event.submissions.filter(speakers__isnull=False)
        ordered = list(get_reviewable_submissions(event, user, queryset=joined))
        counts = {}
        order = []
        for row in ordered:
            counts[row.pk] = row.review_count
            if row.pk not in order:
                order.append(row.pk)
        assert counts[one.pk] == 1
        assert counts[two.pk] == 2
        assert order.index(one.pk) < order.index(two.pk)


@pytest.fixture
def orga_client(client: Client, user: User, team) -> Client:
    team.can_change_submissions = True
    team.is_reviewer = False
    team.save()
    client.force_login(user)
    return client


@pytest.mark.django_db
def test_password_reset_confirmation_uses_the_event_speaker_name(orga_client, event):
    with scope(event=event):
        speaker = _user('ana@example.com', 'Ana Account')
        profile = _name_for_event(speaker, event, 'Ana at A')
        url = profile.orga_urls.password_reset
    response = orga_client.get(url)
    assert response.status_code == 200
    doc = BeautifulSoup(response.content, 'html.parser')
    labels = [el.get_text(strip=True) for el in doc.select('p > strong')]
    assert 'Ana at A (ana@example.com)' in labels
    assert 'Ana Account' not in response.content.decode()


@pytest.mark.django_db
def test_password_reset_confirmation_falls_back_to_the_account_name(orga_client, event):
    with scope(event=event):
        speaker = _user('bea@example.com', 'Bea Account')
        profile, _created = speaker.profiles.get_or_create(event=event)
        profile.display_name = ''
        profile.save(update_fields=['display_name'])
        url = profile.orga_urls.password_reset
    response = orga_client.get(url)
    assert response.status_code == 200
    doc = BeautifulSoup(response.content, 'html.parser')
    labels = [el.get_text(strip=True) for el in doc.select('p > strong')]
    assert 'Bea Account (bea@example.com)' in labels


@pytest.mark.django_db
def test_multiple_profiles_and_renaming_refresh_across_orga_screens(orga_client, event, team):
    team.is_reviewer = True
    team.save(update_fields=['is_reviewer'])
    with scope(event=event):
        speaker = _user('ana@example.com', 'Ana Account')
        _submission(event, speaker)
        SpeakerProfile.objects.create(event=event, user=speaker, display_name='First Stage Name')
        latest = SpeakerProfile.objects.create(event=event, user=speaker, display_name='Second Stage Name')
        outbox_mail = QueuedMail.objects.create(event=event, subject='Outbox subject', text='Body')
        outbox_mail.to_users.add(speaker)
        sent_mail = QueuedMail.objects.create(event=event, subject='Sent subject', text='Body', sent=timezone.now())
        sent_mail.to_users.add(speaker)
        urls = (
            event.orga_urls.submissions,
            event.orga_urls.reviews,
            f'{event.orga_urls.reviews}bulk/',
            event.orga_urls.outbox,
            event.orga_urls.sent_mails,
            outbox_mail.urls.base,
            sent_mail.urls.base,
            event.orga_urls.compose_mails_sessions,
        )

    for url in urls:
        response = orga_client.get(url)
        assert response.status_code == 200
        body = response.content.decode()
        assert 'Second Stage Name' in body
        assert 'First Stage Name' not in body
        assert 'Ana Account' not in body

    with scope(event=event):
        latest.display_name = 'Renamed Stage Name'
        latest.save(update_fields=['display_name'])

    for url in urls:
        response = orga_client.get(url)
        assert response.status_code == 200
        body = response.content.decode()
        assert 'Renamed Stage Name' in body
        assert 'Second Stage Name' not in body
