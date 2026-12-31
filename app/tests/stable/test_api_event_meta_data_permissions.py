import pytest
from django_scopes import scope
from rest_framework.test import APIClient

from eventyay.base.models import Event, SubEvent


def make_api_client(auth_mode: str, user, team) -> APIClient:
    client = APIClient()
    if auth_mode == 'user':
        client.force_login(user)
    else:
        token = team.tokens.create(name='Event metadata permission tests')
        client.credentials(HTTP_AUTHORIZATION=f'Token {token.token}')
    return client


@pytest.mark.django_db
@pytest.mark.parametrize('auth_mode', ['user', 'team_token'])
@pytest.mark.parametrize('can_change_organizer_settings', [True, False])
def test_event_api_meta_data_respects_organizer_settings_permission(
    organizer,
    user,
    team,
    allow_all_entitlements,
    auth_mode: str,
    can_change_organizer_settings: bool,
) -> None:
    with scope(organizer=organizer):
        team.can_change_organizer_settings = can_change_organizer_settings
        team.save(update_fields=['can_change_organizer_settings'])
        organizer.meta_properties.create(name='track_type', protected=False)
        protected_prop = organizer.meta_properties.create(name='billing_tier', protected=True)

    client = make_api_client(auth_mode, user, team)
    list_url = f'/api/v1/organizers/{organizer.slug}/events/'
    slug = f'meta-{auth_mode.replace("_", "-")}-{int(can_change_organizer_settings)}'

    create_resp = client.post(
        list_url,
        {
            'name': {'en': 'Meta Test Event'},
            'live': False,
            'currency': 'EUR',
            'date_from': '2030-06-01T10:00:00Z',
            'date_to': '2030-06-02T10:00:00Z',
            'slug': slug,
            'meta_data': {'track_type': 'Conference', 'billing_tier': 'Gold'},
        },
        format='json',
    )
    assert create_resp.status_code == 201

    with scope(organizer=organizer):
        created_event = Event.objects.get(organizer=organizer, slug=slug)
        meta_values = dict(created_event.meta_values.select_related('property').values_list('property__name', 'value'))
        expected = (
            {'track_type': 'Conference', 'billing_tier': 'Gold'}
            if can_change_organizer_settings
            else {'track_type': 'Conference'}
        )
        assert meta_values == expected
        if not can_change_organizer_settings:
            created_event.meta_values.create(property=protected_prop, value='Initial')

    detail_url = f'{list_url}{slug}/'
    update_resp = client.patch(
        detail_url,
        {'meta_data': {'track_type': 'Workshop', 'billing_tier': 'Platinum'}},
        format='json',
    )
    assert update_resp.status_code == 200

    with scope(organizer=organizer):
        meta_values = dict(created_event.meta_values.select_related('property').values_list('property__name', 'value'))
        expected = (
            {'track_type': 'Workshop', 'billing_tier': 'Platinum'}
            if can_change_organizer_settings
            else {'track_type': 'Workshop', 'billing_tier': 'Initial'}
        )
        assert meta_values == expected

    clear_resp = client.patch(detail_url, {'meta_data': {}}, format='json')
    assert clear_resp.status_code == 200

    with scope(organizer=organizer):
        meta_values = dict(created_event.meta_values.select_related('property').values_list('property__name', 'value'))
        assert meta_values == ({} if can_change_organizer_settings else {'billing_tier': 'Initial'})


@pytest.mark.django_db
@pytest.mark.parametrize('auth_mode', ['user', 'team_token'])
@pytest.mark.parametrize('can_change_organizer_settings', [True, False])
def test_subevent_api_meta_data_respects_organizer_settings_permission(
    organizer,
    event,
    user,
    team,
    allow_all_entitlements,
    auth_mode: str,
    can_change_organizer_settings: bool,
) -> None:
    with scope(organizer=organizer, event=event):
        event.has_subevents = True
        event.save(update_fields=['has_subevents'])
        team.can_change_organizer_settings = can_change_organizer_settings
        team.save(update_fields=['can_change_organizer_settings'])
        organizer.meta_properties.create(name='track_type', protected=False)
        protected_prop = organizer.meta_properties.create(name='billing_tier', protected=True)

    client = make_api_client(auth_mode, user, team)
    list_url = f'/api/v1/organizers/{organizer.slug}/events/{event.slug}/subevents/'

    create_resp = client.post(
        list_url,
        {
            'name': {'en': 'Day 1'},
            'date_from': '2030-06-01T10:00:00Z',
            'date_to': '2030-06-01T18:00:00Z',
            'active': True,
            'meta_data': {'track_type': 'Conference', 'billing_tier': 'Gold'},
        },
        format='json',
    )
    assert create_resp.status_code == 201
    subevent_id = create_resp.json()['id']

    with scope(organizer=organizer, event=event):
        created_subevent = SubEvent.objects.get(event=event, pk=subevent_id)
        meta_values = dict(
            created_subevent.meta_values.select_related('property').values_list('property__name', 'value')
        )
        expected = (
            {'track_type': 'Conference', 'billing_tier': 'Gold'}
            if can_change_organizer_settings
            else {'track_type': 'Conference'}
        )
        assert meta_values == expected
        if not can_change_organizer_settings:
            created_subevent.meta_values.create(property=protected_prop, value='Initial')

    detail_url = f'{list_url}{subevent_id}/'
    update_resp = client.patch(
        detail_url,
        {'meta_data': {'track_type': 'Workshop', 'billing_tier': 'Platinum'}},
        format='json',
    )
    assert update_resp.status_code == 200

    with scope(organizer=organizer, event=event):
        meta_values = dict(
            created_subevent.meta_values.select_related('property').values_list('property__name', 'value')
        )
        expected = (
            {'track_type': 'Workshop', 'billing_tier': 'Platinum'}
            if can_change_organizer_settings
            else {'track_type': 'Workshop', 'billing_tier': 'Initial'}
        )
        assert meta_values == expected

    clear_resp = client.patch(detail_url, {'meta_data': {}}, format='json')
    assert clear_resp.status_code == 200

    with scope(organizer=organizer, event=event):
        meta_values = dict(
            created_subevent.meta_values.select_related('property').values_list('property__name', 'value')
        )
        assert meta_values == ({} if can_change_organizer_settings else {'billing_tier': 'Initial'})
