import pytest
from django import forms
from django.test import RequestFactory
from django_scopes import scope

from eventyay.base.models import Review, SpeakerProfile, Submission, SubmissionStates, User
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
