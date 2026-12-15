from datetime import timedelta

import pytest
from bs4 import BeautifulSoup
from django.test import Client
from django.utils import timezone
from django_scopes import scope

from eventyay.agenda.views.utils import speaker_profile_display_order
from eventyay.base.models import SpeakerProfile, Submission, SubmissionStates, SubmissionType, User


@pytest.fixture
def orga_client(client: Client, user: User, team) -> Client:
    team.can_change_submissions = True
    team.is_reviewer = False
    team.save()
    client.force_login(user)
    return client


def _speaker(event, email: str, fullname: str, *, featured: bool, position: int | None = None) -> SpeakerProfile:
    user = User.objects.create_user(email=email, password='x', fullname=fullname)
    return SpeakerProfile.objects.create(
        event=event,
        user=user,
        is_featured=featured,
        position=position,
    )


def _public_names(event) -> list[str]:
    profiles = SpeakerProfile.objects.filter(event=event).order_by('-is_featured', *speaker_profile_display_order())
    return [profile.user.fullname for profile in profiles]


def _list_names(response) -> list[str]:
    return [profile.user.fullname for profile in response.context['speakers']]


@pytest.mark.django_db
def test_featured_filter_shows_only_featured_speakers_with_drag(orga_client, event):
    with scope(event=event):
        _speaker(event, 'ada@example.org', 'Ada', featured=True, position=2)
        _speaker(event, 'bea@example.org', 'Bea', featured=False, position=0)
        _speaker(event, 'cy@example.org', 'Cy', featured=True, position=1)

    response = orga_client.get(event.orga_urls.speakers, {'readiness': 'featured'})
    body = response.content.decode()
    assert response.status_code == 200
    assert _list_names(response) == ['Cy', 'Ada']
    assert 'name="readiness"' in body
    assert 'Featured' in body
    assert 'name="featured"' not in body
    assert f'dragsort-url="{event.orga_urls.speakers}?readiness=featured"' in body
    assert body.count('Move item') == 2

    sorted_featured = orga_client.get(
        event.orga_urls.speakers,
        {'readiness': 'featured', 'sort': 'speaker_name'},
    )
    sorted_body = sorted_featured.content.decode()
    assert _list_names(sorted_featured) == ['Ada', 'Cy']
    assert 'dragsort-url' not in sorted_body
    assert 'dragsort-button' not in sorted_body


@pytest.mark.django_db
def test_featured_column_sort_hides_drag_controls(orga_client, event):
    with scope(event=event):
        _speaker(event, 'ada@example.org', 'Ada', featured=True, position=1)
        _speaker(event, 'bea@example.org', 'Bea', featured=False, position=0)

    response = orga_client.get(event.orga_urls.speakers, {'sort': '-is_featured'})
    body = response.content.decode()
    assert response.status_code == 200
    assert _list_names(response) == ['Ada', 'Bea']
    assert 'dragsort-url' not in body
    assert 'dragsort-button' not in body

    default = orga_client.get(event.orga_urls.speakers)
    assert f'dragsort-url="{event.orga_urls.speakers}"' in default.content.decode()


@pytest.mark.django_db
def test_featured_filter_drag_reorders_only_featured_speakers(orga_client, event):
    with scope(event=event):
        ada = _speaker(event, 'ada@example.org', 'Ada', featured=True, position=2)
        bea = _speaker(event, 'bea@example.org', 'Bea', featured=False, position=0)
        cy = _speaker(event, 'cy@example.org', 'Cy', featured=True, position=1)
        assert _public_names(event) == ['Cy', 'Ada', 'Bea']

    saved = orga_client.post(
        f'{event.orga_urls.speakers}?readiness=featured',
        {'order': f'{ada.pk},{cy.pk}'},
    )
    assert saved.status_code == 204

    with scope(event=event):
        ada.refresh_from_db()
        bea.refresh_from_db()
        cy.refresh_from_db()
        assert (ada.position, cy.position, bea.position) == (1, 2, 0)
        assert bea.is_featured is False
        assert _public_names(event) == ['Ada', 'Cy', 'Bea']


@pytest.mark.django_db
def test_featured_filter_drag_saves_order_when_positions_are_missing(orga_client, event):
    with scope(event=event):
        ada = _speaker(event, 'ada@example.org', 'Ada', featured=True)
        bea = _speaker(event, 'bea@example.org', 'Bea', featured=False, position=0)
        cy = _speaker(event, 'cy@example.org', 'Cy', featured=True)
        assert ada.position is None
        assert cy.position is None
        assert _public_names(event) == ['Ada', 'Cy', 'Bea']

    saved = orga_client.post(
        f'{event.orga_urls.speakers}?readiness=featured',
        {'order': f'{cy.pk},{ada.pk}'},
    )
    assert saved.status_code == 204

    with scope(event=event):
        ada.refresh_from_db()
        bea.refresh_from_db()
        cy.refresh_from_db()
        assert cy.position is not None
        assert ada.position is not None
        assert cy.position < ada.position
        assert bea.position == 0
        assert bea.is_featured is False
        assert _public_names(event) == ['Cy', 'Ada', 'Bea']


ACTIVE_HANDLE = "class='dragsort-button dragsort-handle'"
DISABLED_HANDLE = "class='dragsort-handle disabled'"


def _speaker_rows(response):
    return BeautifulSoup(response.content, 'html.parser').select('tr[dragsort-id]')


@pytest.mark.django_db
@pytest.mark.parametrize('params', [{}, {'readiness': 'featured'}])
def test_speaker_list_uses_vertical_drag_handle_on_the_left(orga_client, event, params):
    with scope(event=event):
        _speaker(event, 'ada@example.org', 'Ada', featured=True, position=0)
        _speaker(event, 'cy@example.org', 'Cy', featured=True, position=1)

    response = orga_client.get(event.orga_urls.speakers, params)
    body = response.content.decode()
    assert response.status_code == 200
    assert body.count(ACTIVE_HANDLE) == 2
    assert body.count("class='dragsort-handle-icon'") == 2
    assert DISABLED_HANDLE not in body
    assert 'fa-arrows' not in body
    assert 'btn-primary dragsort-button' not in body
    rows = _speaker_rows(response)
    assert len(rows) == 2
    for row in rows:
        handle_cell, name_cell = row.find_all('td', recursive=False)[:2]
        assert handle_cell.select_one('button.dragsort-handle[draggable="true"]')
        assert 'speaker-list-name-cell' in name_cell['class']


@pytest.mark.django_db
def test_speaker_list_drag_handle_label_uses_event_name(orga_client, event):
    with scope(event=event):
        profile = _speaker(event, 'ada@example.org', 'Account Ada', featured=False, position=0)
        profile.display_name = 'Event Ada'
        profile.save(update_fields=['display_name'])

    response = orga_client.get(event.orga_urls.speakers)
    body = response.content.decode()
    assert response.status_code == 200
    assert "aria-label='Move Event Ada'" in body
    assert 'Move Account Ada' not in body


@pytest.mark.django_db
def test_speaker_list_drag_handle_is_disabled_outside_position_order(orga_client, event):
    with scope(event=event):
        _speaker(event, 'ada@example.org', 'Ada', featured=False, position=1)
        _speaker(event, 'bea@example.org', 'Bea', featured=False, position=0)

    response = orga_client.get(event.orga_urls.speakers, {'sort': 'user__fullname'})
    body = response.content.decode()
    assert response.status_code == 200
    assert body.count(DISABLED_HANDLE) == 2
    assert ACTIVE_HANDLE not in body
    assert 'dragsort-url' not in body
    rows = _speaker_rows(response)
    assert len(rows) == 2
    for row in rows:
        handle = row.select_one('.dragsort-handle')
        assert handle.name == 'span'
        assert not handle.has_attr('tabindex')
        assert not handle.select('a, button, input, [tabindex]')
        assert not row.select('[draggable]')


@pytest.mark.django_db
def test_speaker_list_drag_order_survives_reload(orga_client, event):
    with scope(event=event):
        ada = _speaker(event, 'ada@example.org', 'Ada', featured=False, position=0)
        bea = _speaker(event, 'bea@example.org', 'Bea', featured=False, position=1)
        cy = _speaker(event, 'cy@example.org', 'Cy', featured=False, position=2)

    assert _list_names(orga_client.get(event.orga_urls.speakers)) == ['Ada', 'Bea', 'Cy']

    saved = orga_client.post(event.orga_urls.speakers, {'order': f'{cy.pk},{ada.pk},{bea.pk}'})
    assert saved.status_code == 204

    reloaded = orga_client.get(event.orga_urls.speakers)
    assert _list_names(reloaded) == ['Cy', 'Ada', 'Bea']
    assert reloaded.content.decode().count(ACTIVE_HANDLE) == 3


@pytest.mark.django_db
def test_featured_and_arrival_buttons_still_update(orga_client, event):
    now = timezone.now()
    event.date_from = now
    event.date_to = now + timedelta(days=1)
    event.save(update_fields=['date_from', 'date_to'])
    with scope(event=event):
        profile = _speaker(event, 'ada@example.org', 'Ada', featured=False, position=0)
        submission_type = SubmissionType.objects.create(event=event, name='Talk', default_duration=30)
        submission = Submission.objects.create(
            title='Opening',
            event=event,
            submission_type=submission_type,
            abstract='Abstract',
            content_locale='en',
            state=SubmissionStates.ACCEPTED,
        )
        submission.speakers.add(profile.user)

    featured = orga_client.post(profile.orga_urls.toggle_featured)
    assert featured.status_code == 200
    arrived = orga_client.post(f'{profile.orga_urls.toggle_arrived}?next={event.orga_urls.speakers}')
    assert arrived.status_code == 302

    with scope(event=event):
        profile.refresh_from_db()
        assert profile.is_featured is True
        assert profile.has_arrived is True
