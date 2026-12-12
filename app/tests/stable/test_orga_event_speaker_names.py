import pytest
from django import forms
from django.test import RequestFactory
from django_scopes import scope

from eventyay.base.models import SpeakerProfile, Submission, User
from eventyay.orga.speaker_names import (
    event_speaker_sort_key,
    label_users_by_event_name,
    speaker_name_for_request,
)
from eventyay.submission.forms import SubmissionFilterForm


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
