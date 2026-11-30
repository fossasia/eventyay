"""Talk-style organizer fixtures for Speakers list / voucher tests under tests/stable.

Overrides the parent tests/stable/conftest.py ``event`` fixture so CfP/submission
helpers work without pulling in talk's session-wide collectstatic hook.
"""

import datetime as dt

import pytest
from django.utils.timezone import now
from django_scopes import scope, scopes_disabled

from eventyay.base.models import (
    Event,
    SpeakerProfile,
    Submission,
    SubmissionType,
    Team,
    User,
)
from eventyay.base.models import Organizer as Organiser
from eventyay.base.models.settings import GlobalSettings


@pytest.fixture
def instance_identifier():
    return GlobalSettings().get_instance_identifier()


@pytest.fixture
def organiser(instance_identifier):
    with scopes_disabled():
        o = Organiser.objects.create(name='Super Organiser', slug='superorganiser')
        Team.objects.create(
            name='Organisers',
            organizer=o,
            can_create_events=True,
            can_change_teams=True,
            can_change_organizer_settings=True,
            can_change_event_settings=True,
            can_change_submissions=True,
        )
        Team.objects.create(
            name='Organisers and reviewers',
            organizer=o,
            can_create_events=True,
            can_change_teams=True,
            can_change_organizer_settings=True,
            can_change_event_settings=True,
            can_change_submissions=True,
            is_reviewer=True,
        )
        Team.objects.create(name='Reviewers', organizer=o, is_reviewer=True)
    return o


@pytest.fixture
def event(organiser):
    today = now()
    with scopes_disabled():
        event = Event.objects.create(
            name='Fancy testevent',
            is_public=True,
            slug='test',
            email='orga@orga.org',
            date_from=today,
            date_to=today + dt.timedelta(days=3),
            organizer=organiser,
        )
        event.feature_flags['export_html_on_release'] = False
        event.save()
        for team in organiser.teams.all():
            team.limit_events.add(event)
        event.cfp.fields['biography']['visibility'] = 'optional'
        event.cfp.save(update_fields=['fields'])
    return event


@pytest.fixture
def orga_user(event):
    with scopes_disabled():
        user = User.objects.create_user(
            password='orgapassw0rd',
            email='orgauser@orga.org',
            fullname='Orga User',
        )
        team = event.organiser.teams.filter(
            can_change_organizer_settings=True, is_reviewer=False
        ).first()
        team.members.add(user)
        team.save()
    return user


@pytest.fixture
def orga_client(orga_user, client):
    client.force_login(orga_user)
    return client


@pytest.fixture
def review_user(organiser, event):
    with scopes_disabled():
        user = User.objects.create_user(
            password='reviewpassw0rd',
            email='reviewuser@orga.org',
            fullname='Review User',
        )
        if not event.organiser:
            event.organiser = organiser
            event.save()
        team, _ = event.organiser.teams.get_or_create(
            can_change_organizer_settings=False, is_reviewer=True
        )
        team.members.add(user)
        team.save()
    return user


@pytest.fixture
def review_client(review_user, client):
    client.force_login(review_user)
    return client


@pytest.fixture
def submission_type(event):
    with scope(event=event):
        return SubmissionType.objects.create(
            name='Workshop', event=event, default_duration=60
        )


@pytest.fixture
def speaker(event):
    with scopes_disabled():
        user = User.objects.create_user(
            password='speakerpwd1!', fullname='Jane Speaker', email='jane@speaker.org'
        )
    with scope(event=event):
        SpeakerProfile.objects.create(
            user=user, event=event, biography='Best speaker in the world.'
        )
    return user


@pytest.fixture
def other_speaker(event):
    with scopes_disabled():
        user = User.objects.create_user(
            email='speaker2@example.com', password='speakerpwd1!', fullname='Krümelmonster'
        )
    with scope(event=event):
        SpeakerProfile.objects.create(user=user, event=event, biography='COOKIIIIES!!')
    return user


@pytest.fixture
def submission_data(event, submission_type):
    return {
        'title': 'Lametta im Wandel der Zeiten',
        'submission_type': submission_type,
        'description': 'Früher war es nämlich mehr. Und wir mussten es bügeln.',
        'abstract': 'Ich habe Quellen!',
        'notes': 'Und mein Enkel braucht auch noch ein Geschenk.',
        'internal_notes': 'Ich habe gestern mit dem Redner telefoniert. -- slubby',
        'content_locale': 'en',
        'event': event,
    }


@pytest.fixture
def submission(submission_data, speaker, event):
    with scope(event=event):
        sub = Submission.objects.create(**submission_data)
        sub.save()
        sub.speakers.add(speaker)
        return sub


@pytest.fixture
def other_submission(event, other_speaker):
    with scope(event=event):
        sub = Submission.objects.create(
            title='Albrecht Dürer. Sein Leben, seine Zeit',
            event=event,
            submission_type=event.cfp.default_type,
            description='1 guter Talk',
            abstract='Verstehste?',
            notes='I like cookies A LOT',
            content_locale='en',
        )
        sub.save()
        sub.speakers.add(other_speaker)
        return sub


@pytest.fixture
def confirmed_submission(submission_data, speaker, event):
    with scope(event=event):
        sub = Submission.objects.create(**submission_data)
        sub.save()
        sub.speakers.add(speaker)
        sub.accept()
        sub.confirm()
        return sub
