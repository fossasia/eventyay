"""A core organizer keeps full access when they also belong to a narrower team."""

import pytest
from django.test import RequestFactory
from django_scopes import scope

from eventyay.base.models import ReviewPhase, Team, Track, User
from eventyay.base.services.organizer_creation import create_core_team
from eventyay.orga.views.review import ReviewSubmission
from eventyay.talk_rules.orga import enforces_hide_speaker_emails, enforces_hide_speaker_names
from eventyay.talk_rules.tracks import get_allowed_tracks


@pytest.fixture
def owner(db):
    return User.objects.create_user('owner@example.com', 'ownerpass123', fullname='Owner')


@pytest.fixture
def core_team(organizer, owner):
    return create_core_team(organizer, owner)


@pytest.fixture
def restricted_team(organizer, event):
    with scope(event=event):
        track = Track.objects.create(event=event, name='Main', color='#336699')
    team = Team.objects.create(
        organizer=organizer,
        name='Program committee',
        all_events=True,
        is_reviewer=True,
        force_hide_speaker_names=True,
        force_hide_speaker_emails=True,
    )
    team.limit_tracks.add(track)
    return team


@pytest.mark.django_db
def test_core_member_keeps_grants_and_speaker_visibility(owner, event, core_team, restricted_team):
    owner.teams.add(restricted_team)

    permissions = owner.get_event_permission_set(event.organizer, event)
    assert 'can_change_teams' in permissions
    assert 'can_change_event_settings' in permissions
    assert 'can_view_orders' in permissions
    assert 'can_change_submissions' in owner.get_permissions_for_event(event)

    assert enforces_hide_speaker_names(owner, event) is False
    assert enforces_hide_speaker_emails(owner, event) is False
    assert owner.has_perm('base.orga_list_speakerprofile', event)
    with scope(event=event):
        assert get_allowed_tracks(event, owner) is None


@pytest.mark.django_db
def test_restricted_team_alone_still_hides_speakers(event, restricted_team):
    reviewer = User.objects.create_user('reviewer@example.com', 'reviewerpass123', fullname='Reviewer')
    restricted_team.members.add(reviewer)

    assert enforces_hide_speaker_names(reviewer, event) is True
    assert enforces_hide_speaker_emails(reviewer, event) is True
    assert not reviewer.has_perm('base.orga_list_speakerprofile', event)
    assert 'can_change_event_settings' not in reviewer.get_event_permission_set(event.organizer, event)


@pytest.mark.django_db
def test_unrelated_team_does_not_restore_hidden_speakers(organizer, event, restricted_team):
    reviewer = User.objects.create_user('boxoffice@example.com', 'boxofficepass123', fullname='Box office')
    restricted_team.members.add(reviewer)
    orders_team = Team.objects.create(
        organizer=organizer,
        name='Box office',
        all_events=True,
        can_view_orders=True,
    )
    orders_team.members.add(reviewer)

    assert enforces_hide_speaker_names(reviewer, event) is True
    assert enforces_hide_speaker_emails(reviewer, event) is True
    assert not reviewer.has_perm('base.orga_list_speakerprofile', event)


@pytest.mark.django_db
def test_split_hide_flags_still_hide_emails(organizer, event):
    reviewer = User.objects.create_user('split@example.com', 'splitpass123', fullname='Split')
    names_team = Team.objects.create(
        organizer=organizer,
        name='Hide names',
        all_events=True,
        is_reviewer=True,
        force_hide_speaker_names=True,
    )
    emails_team = Team.objects.create(
        organizer=organizer,
        name='Hide emails',
        all_events=True,
        is_reviewer=True,
        force_hide_speaker_emails=True,
    )
    names_team.members.add(reviewer)
    emails_team.members.add(reviewer)

    assert enforces_hide_speaker_names(reviewer, event) is False
    assert enforces_hide_speaker_emails(reviewer, event) is True
    assert not reviewer.has_perm('base.orga_view_speaker_emails', event)


@pytest.mark.django_db
def test_event_limited_team_still_hides_speakers(organizer, event):
    reviewer = User.objects.create_user('limited@example.com', 'limitedpass123', fullname='Limited')
    team = Team.objects.create(
        organizer=organizer,
        name='One event',
        all_events=False,
        is_reviewer=True,
        force_hide_speaker_names=True,
        force_hide_speaker_emails=True,
    )
    team.limit_events.add(event)
    team.members.add(reviewer)

    assert enforces_hide_speaker_names(reviewer, event) is True
    assert enforces_hide_speaker_emails(reviewer, event) is True


@pytest.mark.django_db
def test_anonymisation_editor_stays_available_for_core_organizer(owner, event, core_team, restricted_team):
    """Editor tab is event-wide; speaker visibility for review content stays viewer-specific."""
    owner.teams.add(restricted_team)
    request = RequestFactory().get('/')
    request.user = owner
    request.event = event
    view = ReviewSubmission()
    view.request = request

    assert enforces_hide_speaker_names(owner, event) is False
    assert owner.has_perm('base.orga_list_speakerprofile', event)

    with scope(event=event):
        # Keep the editor so organizers can redact content for restricted reviewers.
        assert view.has_anonymised_review is True


@pytest.mark.django_db
def test_anonymisation_editor_from_review_phase(owner, event, core_team):
    request = RequestFactory().get('/')
    request.user = owner
    request.event = event
    view = ReviewSubmission()
    view.request = request

    with scope(event=event):
        assert view.has_anonymised_review is False
        ReviewPhase.objects.create(
            event=event,
            name='Blind review',
            is_active=False,
            can_see_speaker_names=False,
        )
        del view.has_anonymised_review
        assert view.has_anonymised_review is True
