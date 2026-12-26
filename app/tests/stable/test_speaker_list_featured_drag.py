from datetime import timedelta
from urllib.parse import parse_qs, urlparse

import pytest
from bs4 import BeautifulSoup
from django.test import Client
from django.urls import reverse
from django.utils import timezone
from django_scopes import scope

from eventyay.agenda.views.utils import get_public_featured_speaker_profiles, speaker_profile_display_order
from eventyay.base.models import Room, SpeakerProfile, Submission, SubmissionStates, SubmissionType, TalkSlot, User
from eventyay.base.models.speaker_voucher import SpeakerVoucherSettings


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


EXPECTED_ORDER_TOOLTIP = (
    'Speakers can be arranged in a custom order to determine their display order in the '
    'Featured Speakers section. This custom order is displayed by default. To reorder only '
    'featured speakers, use the Featured filter above.'
)


@pytest.mark.django_db
def test_speaker_list_clear_sorting_button_visibility_and_preserves_filters(orga_client, event):
    with scope(event=event):
        _speaker(event, 'ada@example.org', 'Ada', featured=True, position=2)
        _speaker(event, 'bea@example.org', 'Bea', featured=False, position=0)
        _speaker(event, 'cy@example.org', 'Cy', featured=True, position=1)

    for manual_params in ({}, {'sort': 'position'}):
        default_res = orga_client.get(event.orga_urls.speakers, manual_params)
        assert default_res.status_code == 200
        doc = BeautifulSoup(default_res.content, 'html.parser')
        assert doc.select_one('.speaker-clear-sort-btn') is None
        assert f'dragsort-url="{event.orga_urls.speakers}"' in default_res.content.decode()

    for sort_key in ('speaker_name', '-is_featured', '-position'):
        sorted_res = orga_client.get(
            event.orga_urls.speakers,
            {'sort': sort_key, 'readiness': 'featured', 'q': 'example.org', 'page': '1'},
        )
        assert sorted_res.status_code == 200
        doc = BeautifulSoup(sorted_res.content, 'html.parser')
        clear_link = doc.select_one('[data-ajax-results-region] a.speaker-clear-sort-btn')
        assert clear_link is not None
        assert clear_link.find_parent('table') is None
        assert clear_link.has_attr('data-ajax-sort-link')
        assert 'Clear sorting' in clear_link.get_text(' ', strip=True)
        assert 'sort-link' not in clear_link.get('class', [])
        query = parse_qs(urlparse(clear_link['href']).query)
        assert 'sort' not in query
        assert 'page' not in query
        assert query.get('readiness') == ['featured']
        assert query.get('q') == ['example.org']
        assert 'dragsort-url' not in sorted_res.content.decode()

        reset_res = orga_client.get(f'{event.orga_urls.speakers}{clear_link["href"]}')
        assert reset_res.status_code == 200
        assert _list_names(reset_res) == ['Cy', 'Ada']
        assert f'dragsort-url="{event.orga_urls.speakers}?readiness=featured"' in reset_res.content.decode()
        assert reset_res.content.decode().count(ACTIVE_HANDLE) == 2

    sort_only_res = orga_client.get(event.orga_urls.speakers, {'sort': 'speaker_name'})
    assert sort_only_res.status_code == 200
    clear_link = BeautifulSoup(sort_only_res.content, 'html.parser').select_one('a.speaker-clear-sort-btn')
    assert clear_link is not None
    assert clear_link['href'].startswith('?')
    assert 'sort' not in parse_qs(urlparse(clear_link['href']).query)


@pytest.mark.django_db
def test_speaker_list_order_info_tooltip_accessible(orga_client, event):
    with scope(event=event):
        _speaker(event, 'ada@example.org', 'Ada', featured=True, position=0)

    response = orga_client.get(event.orga_urls.speakers)
    assert response.status_code == 200
    doc = BeautifulSoup(response.content, 'html.parser')
    button = doc.select_one('thead button.speaker-order-info-btn[type="button"]')
    assert button is not None
    tooltip_id = button.get('aria-describedby')
    assert tooltip_id == 'speaker-order-tooltip'
    assert button.get('aria-expanded') == 'false'
    tooltip = doc.select_one(f'#{tooltip_id}[role="tooltip"]')
    assert tooltip is not None
    assert ' '.join(tooltip.get_text().split()) == EXPECTED_ORDER_TOOLTIP
    assert 'speaker_list_sort.js' in response.content.decode()


@pytest.mark.django_db
def test_filtered_non_featured_drag_preserves_excluded_speaker_order(orga_client, event):
    with scope(event=event):
        ada = _speaker(event, 'ada@example.org', 'Ada', featured=False, position=0)
        bea = _speaker(event, 'bea@example.org', 'Bea', featured=False, position=1)
        cy = _speaker(event, 'cy@example.org', 'Cy', featured=False, position=2)
        dan = _speaker(event, 'dan@example.org', 'Dan', featured=False, position=3)

    # Reorder only the subset (ada, cy) and verify bea and dan stay in relative order.
    saved = orga_client.post(event.orga_urls.speakers, {'order': f'{cy.pk},{ada.pk}'})
    assert saved.status_code == 204

    with scope(event=event):
        reloaded = orga_client.get(event.orga_urls.speakers)
        assert _list_names(reloaded) == ['Cy', 'Bea', 'Ada', 'Dan']
        positions = {
            p.user.fullname: p.position
            for p in SpeakerProfile.objects.filter(pk__in=[ada.pk, bea.pk, cy.pk, dan.pk])
        }
        assert positions == {'Cy': 0, 'Bea': 1, 'Ada': 2, 'Dan': 3}


@pytest.mark.django_db
def test_temporary_column_sort_does_not_overwrite_saved_order(orga_client, event):
    with scope(event=event):
        ada = _speaker(event, 'ada@example.org', 'Ada', featured=True, position=2)
        bea = _speaker(event, 'bea@example.org', 'Bea', featured=False, position=0)
        cy = _speaker(event, 'cy@example.org', 'Cy', featured=True, position=1)

    sorted_res = orga_client.get(event.orga_urls.speakers, {'sort': 'speaker_name'})
    assert sorted_res.status_code == 200
    assert _list_names(sorted_res) == ['Ada', 'Bea', 'Cy']

    blocked_post = orga_client.post(
        f'{event.orga_urls.speakers}?sort=speaker_name',
        {'order': f'{ada.pk},{bea.pk},{cy.pk}'},
    )
    assert blocked_post.status_code == 400

    with scope(event=event):
        ada.refresh_from_db()
        bea.refresh_from_db()
        cy.refresh_from_db()
        assert (bea.position, cy.position, ada.position) == (0, 1, 2)

    default_res = orga_client.get(event.orga_urls.speakers)
    assert _list_names(default_res) == ['Bea', 'Cy', 'Ada']


@pytest.mark.django_db
def test_public_featured_speakers_endpoint_reflects_custom_order(orga_client, client, event):
    now = timezone.now()
    with scope(event=event):
        event.date_from = now
        event.date_to = now + timedelta(days=1)
        event.is_public = True
        event.talks_published = True
        event.feature_flags['show_featured_speakers'] = 'always'
        event.save(update_fields=['date_from', 'date_to', 'is_public', 'talks_published', 'feature_flags'])

        ada = _speaker(event, 'ada@example.org', 'Ada', featured=True, position=0)
        bea = _speaker(event, 'bea@example.org', 'Bea', featured=False, position=1)
        cy = _speaker(event, 'cy@example.org', 'Cy', featured=True, position=2)

        room = Room.objects.create(event=event, name='Main Hall')
        sub_type = SubmissionType.objects.create(event=event, name='Talk', default_duration=30)
        sub = Submission.objects.create(
            event=event,
            title='Keynote',
            submission_type=sub_type,
            state=SubmissionStates.CONFIRMED,
        )
        sub.speakers.add(ada.user, cy.user)
        slot = TalkSlot.objects.create(
            schedule=event.wip_schedule,
            submission=sub,
            room=room,
            start=now,
            end=now + timedelta(minutes=30),
            is_visible=True,
        )
        assert slot.pk is not None
        event.release_schedule('1.0')

    saved = orga_client.post(
        f'{event.orga_urls.speakers}?readiness=featured',
        {'order': f'{cy.pk},{ada.pk}'},
    )
    assert saved.status_code == 204

    with scope(event=event):
        assert [p.user.fullname for p in get_public_featured_speaker_profiles(event)] == ['Cy', 'Ada']
        bea.refresh_from_db()
        assert bea.position == 1

    url = reverse('agenda:speakers', kwargs={'organizer': event.organizer.slug, 'event': event.slug})
    res = client.get(url, {'featured': '1', 'format': 'json'})
    assert res.status_code == 200
    assert [row['name'] for row in res.json()['results']] == ['Cy', 'Ada']


@pytest.mark.django_db
@pytest.mark.parametrize('sort_key', ['voucher_sort', '-voucher_sort'])
def test_voucher_sort_blocks_reorder_post(orga_client, event, sort_key):
    with scope(event=event):
        SpeakerVoucherSettings.objects.update_or_create(
            event=event,
            defaults={'enabled': True, 'voucher_tag': 'speaker-pass'},
        )
        ada = _speaker(event, 'ada@example.org', 'Ada', featured=True, position=0)
        bea = _speaker(event, 'bea@example.org', 'Bea', featured=False, position=1)

    res = orga_client.post(
        f'{event.orga_urls.speakers}?sort={sort_key}',
        {'order': f'{bea.pk},{ada.pk}'},
    )
    assert res.status_code == 400

    with scope(event=event):
        ada.refresh_from_db()
        bea.refresh_from_db()
        assert (ada.position, bea.position) == (0, 1)


@pytest.mark.django_db
def test_readonly_speaker_list_shows_order_info_tooltip(client, user, team, event):
    team.is_reviewer = True
    team.can_change_submissions = False
    team.can_change_event_settings = False
    team.save()
    client.force_login(user)

    with scope(event=event):
        ada = _speaker(event, 'ada@example.org', 'Ada', featured=True, position=0)
        sub_type = SubmissionType.objects.create(event=event, name='Talk', default_duration=30)
        sub = Submission.objects.create(
            event=event,
            title='Reviewable Talk',
            submission_type=sub_type,
            state=SubmissionStates.SUBMITTED,
        )
        sub.speakers.add(ada.user)

    response = client.get(event.orga_urls.speakers, {'sort': 'speaker_name'})
    assert response.status_code == 200
    assert response.context['table_column_count'] == 6
    doc = BeautifulSoup(response.content, 'html.parser')
    assert len(doc.select('thead button.speaker-order-info-btn')) == 1
    assert len(doc.select('#speaker-order-tooltip[role="tooltip"]')) == 1
    assert doc.select_one('a.speaker-clear-sort-btn') is not None
    name_header = doc.select_one('thead th.speaker-list-name-cell')
    assert 'Order' not in name_header.get_text(' ', strip=True)
    assert len(doc.select('thead th')) == 6


@pytest.mark.django_db
@pytest.mark.parametrize('params', [{}, {'sort': 'speaker_name'}])
def test_speaker_list_thead_matches_columns_for_mobile_labels(orga_client, event, params):
    with scope(event=event):
        _speaker(event, 'ada@example.org', 'Ada', featured=True, position=0)

    response = orga_client.get(event.orga_urls.speakers, params)
    assert response.status_code == 200
    doc = BeautifulSoup(response.content, 'html.parser')
    table = doc.select_one('table.speaker-list-table')
    headers = table.select('thead th')
    first_row_cells = table.select_one('tbody tr').find_all('td', recursive=False)
    assert len(headers) == response.context['table_column_count'] == len(first_row_cells)
    assert table.select_one('#speaker-order-tooltip') is None
    assert ' '.join(headers[0].get_text().split()) == 'Order'
    for header in headers:
        assert 'Featured Speakers section' not in header.get_text()
