import time
from datetime import timedelta
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest
from django.conf import settings
from django.contrib.auth import SESSION_KEY
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.urls import reverse
from django.utils.timezone import now
from django_scopes import scope
from rest_framework.test import APIClient

from eventyay.api.models import OAuthAccessToken, OAuthApplication, OAuthGrant
from eventyay.base.models import CachedFile, Device, Organizer, Team
from eventyay.base.models.auth import StaffSession
from eventyay.common.consts import KEY_LAST_FORCE_LOGIN, KEY_LAST_LOGIN_CHECK


pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures('allow_all_entitlements')]

REDIRECT_URI = 'https://example.org/callback'
GIFT_CARD_EXPORTERS = ('giftcardlist', 'giftcardredemptionlist')


def token_client(team):
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION='Token ' + team.tokens.create(name='Test').token)
    return client


def organizer_api_url(organizer, path):
    return f'/api/v1/organizers/{organizer.slug}/{path}'


# Team API tokens


@pytest.fixture
def limited_team(organizer, event):
    team = Team.objects.create(
        organizer=organizer, name='Limited', can_change_teams=True, can_view_orders=True, can_manage_gift_cards=True
    )
    team.limit_events.add(event)
    return team


def test_event_limited_token_has_no_organizer_permissions(organizer, event, limited_team):
    token = limited_team.tokens.create(name='Test')

    assert token.get_organizer_permission_set(organizer) == set()
    assert token.has_organizer_permission(organizer, 'can_change_teams') is False
    assert token.has_organizer_permission(organizer, ('can_change_teams',)) is False
    assert token.has_organizer_permission(organizer, ('can_change_teams', 'can_view_orders')) is False
    assert token.has_organizer_permission(organizer, 'can_view_orders') is False
    assert token.has_organizer_permission(organizer) is False
    assert 'can_view_orders' in token.get_event_permission_set(organizer, event)

    other = Organizer.objects.create(name='Other', slug='other')
    assert token.get_organizer_permission_set(other) == set()
    assert token.has_organizer_permission(other) is False


def test_all_events_token_keeps_can_change_teams(organizer, team):
    token = team.tokens.create(name='Test')

    assert 'can_change_teams' in token.get_organizer_permission_set(organizer)
    assert token.has_organizer_permission(organizer, 'can_change_teams') is True
    assert token.has_organizer_permission(organizer, ('can_change_teams',)) is True


@pytest.mark.parametrize('path', ['teams/', 'teams/{pk}/', 'teams/{pk}/members/', 'teams/{pk}/tokens/'])
def test_team_endpoints_require_all_events_token(organizer, team, limited_team, path):
    url = organizer_api_url(organizer, path.format(pk=limited_team.pk))

    assert token_client(limited_team).get(url).status_code == 403
    assert token_client(team).get(url).status_code == 200


def test_event_limited_token_cannot_widen_its_own_scope(organizer, limited_team):
    url = organizer_api_url(organizer, f'teams/{limited_team.pk}/')

    response = token_client(limited_team).patch(url, {'all_events': True, 'limit_events': []}, format='json')

    assert response.status_code == 403
    limited_team.refresh_from_db()
    assert limited_team.all_events is False


@pytest.mark.parametrize('path', ['events/'])
def test_event_limited_token_keeps_event_listing_endpoint(organizer, limited_team, path):
    assert token_client(limited_team).get(organizer_api_url(organizer, path)).status_code == 200


@pytest.mark.parametrize('path', ['giftcards/', 'exporters/'])
def test_event_limited_token_blocks_organizer_level_endpoints(organizer, limited_team, path):
    assert token_client(limited_team).get(organizer_api_url(organizer, path)).status_code == 403


# OAuth


@pytest.fixture
def application(user):
    return OAuthApplication.objects.create(
        name='Badge Printer',
        client_type='confidential',
        authorization_grant_type='authorization-code',
        redirect_uris=REDIRECT_URI,
        user=user,
    )


@pytest.fixture
def authorize_params(application):
    return {
        'client_id': application.client_id,
        'response_type': 'code',
        'redirect_uri': REDIRECT_URI,
        'scope': 'read',
        'approval_prompt': 'force',
        'state': 'xyz',
    }


@pytest.fixture
def authorize_url(authorize_params):
    return f'{reverse("api-v1:authorize")}?{urlencode(authorize_params)}'


@pytest.fixture
def consent(authorize_params, organizer):
    return {**authorize_params, 'organizers': [organizer.pk], 'allow': 'Authorize'}


def age_session(client, key, seconds):
    session = client.session
    session[key] = int(time.time()) - seconds - 60
    session['marker'] = 'kept'
    session.save()


def assert_redirects_with_next(response, view_name, next_url):
    assert response.status_code == 302
    location = urlsplit(response.url)
    assert location.path == reverse(view_name)
    assert parse_qs(location.query)['next'] == [next_url]


def upload(client):
    return client.post(reverse('api-v1:upload'), {'file': SimpleUploadedFile('a.pdf', b'%PDF', 'application/pdf')})


@pytest.mark.parametrize(('oauth_scope', 'status'), [('read', 403), ('profile', 403), ('read write', 201)])
def test_upload_requires_write_scope(user, application, oauth_scope, status):
    OAuthAccessToken.objects.create(
        user=user, application=application, token='access', expires=now() + timedelta(hours=1), scope=oauth_scope
    )
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION='Bearer access')

    assert upload(client).status_code == status
    assert CachedFile.objects.exists() is (status == 201)


def test_upload_still_accepts_team_tokens_and_sessions(user, team):
    session_client = APIClient()
    session_client.force_login(user)

    assert upload(token_client(team)).status_code == 201
    assert upload(session_client).status_code == 201


def test_authorize_redirects_anonymous_user_to_login(client, authorize_url):
    assert_redirects_with_next(client.get(authorize_url), 'auth.login', authorize_url)


def test_authorize_accepts_valid_session(organizer_client, authorize_url, consent):
    assert organizer_client.get(authorize_url).status_code == 200

    response = organizer_client.post(authorize_url, consent)

    assert response.url.startswith(REDIRECT_URI)
    assert OAuthGrant.objects.count() == 1


def test_authorize_logs_out_expired_session(organizer_client, user, authorize_url, consent):
    age_session(organizer_client, KEY_LAST_FORCE_LOGIN, settings.EVENTYAY_SESSION_TIMEOUT_ABSOLUTE)

    response = organizer_client.post(authorize_url, consent)

    assert_redirects_with_next(response, 'auth.login', authorize_url)
    assert SESSION_KEY not in organizer_client.session
    assert not OAuthGrant.objects.exists()

    response = organizer_client.post(response.url, {'email': user.email, 'password': 'testpass123'})
    assert response.url == authorize_url
    assert organizer_client.get(response.url).status_code == 200


def test_authorize_asks_idle_session_to_reauthenticate(organizer_client, authorize_url, consent):
    age_session(organizer_client, KEY_LAST_LOGIN_CHECK, settings.EVENTYAY_SESSION_TIMEOUT_RELATIVE)

    assert_redirects_with_next(organizer_client.get(authorize_url), 'control:user.reauth', authorize_url)
    response = organizer_client.post(authorize_url, consent)

    assert_redirects_with_next(response, 'control:user.reauth', authorize_url)
    assert organizer_client.session['marker'] == 'kept'
    assert not OAuthGrant.objects.exists()

    response = organizer_client.post(response.url, {'password': 'testpass123'})
    assert response.url == authorize_url
    assert organizer_client.get(response.url).status_code == 200
    assert organizer_client.post(authorize_url, consent).url.startswith(REDIRECT_URI)
    assert OAuthGrant.objects.count() == 1


# Organizer gift card exports


def export_params(identifier):
    params = {'_format': 'default'}
    if identifier == 'giftcardlist':
        params['date'] = '2026-01-01 12:00:00'
    return params


def listed_exporters(client, organizer):
    response = client.get(reverse('eventyay_common:organizer.export', kwargs={'organizer': organizer.slug}))
    assert response.status_code == 200
    return {ex.identifier for ex in response.context['exporters']}


def run_export(client, event, identifier):
    data = {f'{identifier}-{key}': value for key, value in export_params(identifier).items()}
    data.update({'exporter': identifier, f'{identifier}-events': [event.pk]})
    return client.post(reverse('eventyay_common:organizer.export.do', kwargs={'organizer': event.organizer.slug}), data)


def set_gift_card_permission(team, allowed):
    Team.objects.filter(pk=team.pk).update(can_manage_gift_cards=allowed)


@override_settings(SITE_URL='https://testserver')
@pytest.mark.parametrize('allowed', [True, False])
@pytest.mark.parametrize('identifier', GIFT_CARD_EXPORTERS)
def test_gift_card_export_requires_permission(organizer_client, team, event, identifier, allowed):
    set_gift_card_permission(team, allowed)

    listed = listed_exporters(organizer_client, event.organizer)
    assert 'orderlist' in listed
    assert (identifier in listed) is allowed

    response = run_export(organizer_client, event, identifier)

    assert response.status_code == 302
    if allowed:
        exported = CachedFile.objects.get()
        assert response.url == reverse('cachedfile.download', kwargs={'id': str(exported.pk)})
        assert 'giftcard' in exported.filename
    else:
        assert response.url == reverse('eventyay_common:organizer.export', kwargs={'organizer': event.organizer.slug})
        assert not CachedFile.objects.exists()


@override_settings(SITE_URL='https://testserver')
def test_gift_card_export_is_available_in_staff_session(staff_client, staff_user, team, event):
    set_gift_card_permission(team, False)
    team.members.add(staff_user)
    assert 'giftcardlist' not in listed_exporters(staff_client, event.organizer)

    StaffSession.objects.create(user=staff_user, session_key=staff_client.session.session_key)

    assert set(GIFT_CARD_EXPORTERS) <= listed_exporters(staff_client, event.organizer)
    response = run_export(staff_client, event, 'giftcardlist')
    exported = CachedFile.objects.get()
    assert response.url == reverse('cachedfile.download', kwargs={'id': str(exported.pk)})


@pytest.mark.parametrize('allowed', [True, False])
@pytest.mark.parametrize('identifier', GIFT_CARD_EXPORTERS)
def test_gift_card_export_api_requires_permission(team, event, identifier, allowed):
    set_gift_card_permission(team, allowed)
    client = token_client(team)
    url = organizer_api_url(event.organizer, 'exporters/')

    listed = {ex['identifier'] for ex in client.get(url).json()['results']}
    assert 'orderlist' in listed
    assert (identifier in listed) is allowed
    assert client.get(f'{url}{identifier}/').status_code == (200 if allowed else 404)

    response = client.post(
        f'{url}{identifier}/run/', {'events': [event.slug], **export_params(identifier)}, format='json'
    )

    assert response.status_code == (202 if allowed else 404)
    if allowed:
        assert 'giftcard' in CachedFile.objects.get().filename
    else:
        assert not CachedFile.objects.exists()


def test_gift_card_export_api_remains_available_to_devices(organizer, event):
    with scope(organizer=organizer):
        device = Device.objects.create(
            organizer=organizer, name='Desk', all_events=True, initialized=now(), api_token='device-token'
        )
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION='Device ' + device.api_token)

    response = client.get(organizer_api_url(organizer, 'exporters/'))

    assert set(GIFT_CARD_EXPORTERS) <= {ex['identifier'] for ex in response.json()['results']}
