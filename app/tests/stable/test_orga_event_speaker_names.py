import pytest
from django import forms
from django.test import RequestFactory
from django_scopes import scope

from eventyay.base.models import User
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


@pytest.mark.django_db
def test_session_search_finds_the_event_speaker_name(event, submission, user):
    with scope(event=event):
        _name_for_event(user, event, 'Ana at A')
        submission.speakers.add(user)
        form = SubmissionFilterForm(event=event, data={'q': 'Ana at A'})
        assert form.is_valid()
        assert submission in form.filter_queryset(event.submissions.all())
