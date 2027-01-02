"""
Regression tests for the OAuth / device-API / voucher security fixes in PR #8257.

These live under ``app/tests/stable/`` so they are collected by the CI test
run (see ``[tool.pytest.ini_options]`` in ``app/pyproject.toml`` and the path
instructions referenced by the automated reviews).

NOTE: this module is self-contained (it defines its own fixtures) because the
``organizer``/``event``/``subevent`` fixtures in ``app/tests/tickets/api/
conftest.py`` are directory-scoped and are not shared with ``app/tests/stable``.
"""

import base64
import json
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import quote

import pytest
from django.core.exceptions import ValidationError
from django.test import RequestFactory
from django.utils.crypto import get_random_string
from django.utils.timezone import now
from django_scopes import scope, scopes_disabled
from rest_framework.test import APIClient

from eventyay.api.documentation import postprocess_schema
from eventyay.api.models import OAuthAccessToken, OAuthApplication, OAuthGrant, OAuthRefreshToken
from eventyay.api.serializers.organizer import DeviceSerializer
from eventyay.base.models import Device, Event, Organizer, Team, User
from eventyay.base.models.vouchers import Voucher
from eventyay.control.views.users import UserAnonymizeView, UserEditView

REDIRECT_URI = 'https://pretalx.com'


@pytest.fixture
def client():
    return APIClient()


@pytest.fixture
def organizer():
    return Organizer.objects.create(name='Dummy', slug='dummy')


@pytest.fixture
def admin_team(organizer):
    return Team.objects.create(
        organizer=organizer,
        can_change_teams=True,
        name='Admin team',
        all_events=True,
        can_create_events=True,
    )


@pytest.fixture
def admin_user(admin_team):
    u = User.objects.create_user('dummy@dummy.dummy', 'dummy')
    admin_team.members.add(u)
    return u


@pytest.fixture
def application():
    secret = get_random_string(32)
    app = OAuthApplication.objects.create(
        name='pretalx',
        redirect_uris=REDIRECT_URI,
        client_type='confidential',
        client_secret=secret,
        authorization_grant_type='authorization-code',
    )
    return app, secret


def _basic_auth(client_id, secret):
    return 'Basic ' + base64.b64encode(('%s:%s' % (client_id, secret)).encode()).decode()


def _authorize_and_get_code(client, application, organizer, scope='read write'):
    """Run the consent flow and return the authorization code (a Grant row)."""
    app, secret = application
    client.login(email='dummy@dummy.dummy', password='dummy')
    resp = client.get(
        '/api/v1/oauth/authorize?client_id=%s&redirect_uri=%s&response_type=code' % (app.client_id, quote(REDIRECT_URI))
    )
    assert resp.status_code == 200
    resp = client.post(
        '/api/v1/oauth/authorize',
        data={
            'organizers': str(organizer.pk),
            'redirect_uri': REDIRECT_URI,
            'scope': scope,
            'client_id': app.client_id,
            'response_type': 'code',
            'allow': 'Authorize',
        },
    )
    assert resp.status_code == 302
    assert resp['Location'].startswith('https://pretalx.com?code=')
    code = resp['Location'].split('=')[1]
    client.logout()
    return code


def _exchange_code(client, application, code):
    app, secret = application
    return client.post(
        '/api/v1/oauth/token',
        data={
            'code': code,
            'redirect_uri': REDIRECT_URI,
            'grant_type': 'authorization_code',
        },
        HTTP_AUTHORIZATION=_basic_auth(app.client_id, secret),
    )
# ---------------------------------------------------------------------------
# 1. Inactive users cannot exchange an authorization code for a token.
# ---------------------------------------------------------------------------
@pytest.mark.django_db
def test_inactive_user_cannot_exchange_authorization_code(client, admin_user, organizer, application):
    code = _authorize_and_get_code(client, application, organizer)
    admin_user.is_active = False
    admin_user.save()

    resp = _exchange_code(client, application, code)

    assert resp.status_code == 400
    assert 'access_token' not in json.loads(resp.content.decode())


# ---------------------------------------------------------------------------
# 2. Inactive users cannot refresh an OAuth token.
# ---------------------------------------------------------------------------
@pytest.mark.django_db
def test_inactive_user_cannot_refresh_token(client, admin_user, organizer, application):
    code = _authorize_and_get_code(client, application, organizer)
    resp = _exchange_code(client, application, code)
    assert resp.status_code == 200
    refresh_token = json.loads(resp.content.decode())['refresh_token']

    admin_user.is_active = False
    admin_user.save()

    app, secret = application
    resp = client.post(
        '/api/v1/oauth/token',
        data={
            'refresh_token': refresh_token,
            'grant_type': 'refresh_token',
        },
        HTTP_AUTHORIZATION=_basic_auth(app.client_id, secret),
    )

    assert resp.status_code == 400
    assert 'access_token' not in json.loads(resp.content.decode())


# ---------------------------------------------------------------------------
# 3. Inactive users cannot use previously issued credentials on protected APIs.
# ---------------------------------------------------------------------------
@pytest.mark.django_db
def test_inactive_user_cannot_use_existing_access_token(client, admin_user, organizer, application):
    code = _authorize_and_get_code(client, application, organizer)
    resp = _exchange_code(client, application, code)
    assert resp.status_code == 200
    access_token = json.loads(resp.content.decode())['access_token']

    # A previously valid token still works for an active user...
    resp = client.get('/api/v1/organizers/', HTTP_AUTHORIZATION='Bearer %s' % access_token)
    assert resp.status_code == 200

    # ...but is rejected once the account is deactivated.
    admin_user.is_active = False
    admin_user.save()
    resp = client.get('/api/v1/organizers/', HTTP_AUTHORIZATION='Bearer %s' % access_token)
    assert resp.status_code == 401


# ---------------------------------------------------------------------------
# 4./5./6. Deactivation & anonymisation revoke the user's OAuth credentials.
# ---------------------------------------------------------------------------
def _make_credentials(user, application):
    app, _secret = application
    access = OAuthAccessToken.objects.create(
        user=user,
        application=app,
        token='access-%s' % get_random_string(16),
        expires=now() + timedelta(hours=24),
        scope='read write',
    )
    refresh = OAuthRefreshToken.objects.create(
        user=user,
        application=app,
        token='refresh-%s' % get_random_string(16),
        access_token=access,
        revoked=None,
    )
    grant = OAuthGrant.objects.create(
        user=user,
        application=app,
        code='grant-%s' % get_random_string(16),
        expires=now() + timedelta(seconds=60),
        redirect_uri=REDIRECT_URI,
        scope='read write',
    )
    return access, refresh, grant


def _submit_user_edit(user, changed_data, cleaned_data):
    def save():
        for field in changed_data:
            setattr(user, field, cleaned_data[field])
        user.save(update_fields=changed_data)
        return user

    request = RequestFactory().post('/')
    request.user = user
    view = UserEditView()
    view.request = request
    view.object = user
    view.kwargs = {'id': user.pk}
    form = SimpleNamespace(changed_data=changed_data, cleaned_data=cleaned_data, save=save)
    with patch('eventyay.control.views.users.messages.success'):
        return view.form_valid(form)


@pytest.mark.django_db
def test_user_edit_deactivation_revokes_oauth_credentials(admin_user, application):
    access, refresh, grant = _make_credentials(admin_user, application)
    response = _submit_user_edit(
        admin_user,
        ['is_active'],
        {'is_active': False},
    )

    assert response.status_code == 302
    admin_user.refresh_from_db()
    assert not admin_user.is_active
    access.refresh_from_db()
    assert access.expires < now()
    refresh.refresh_from_db()
    assert refresh.revoked is not None
    assert not OAuthGrant.objects.filter(pk=grant.pk).exists()


@pytest.mark.django_db
def test_user_edit_deactivation_clears_rotation_link_and_preserves_revoked_at(admin_user, application):
    app, _secret = application
    access, refresh, grant = _make_credentials(admin_user, application)
    access.source_refresh_token = refresh
    access.save(update_fields=['source_refresh_token'])
    original_revoked_at = now() - timedelta(days=2)
    already_revoked = OAuthRefreshToken.objects.create(
        user=admin_user,
        application=app,
        token='refresh-old-%s' % get_random_string(16),
        revoked=original_revoked_at,
    )

    response = _submit_user_edit(
        admin_user,
        ['is_active'],
        {'is_active': False},
    )

    assert response.status_code == 302
    access.refresh_from_db()
    assert access.expires < now()
    assert access.source_refresh_token_id is None
    refresh.refresh_from_db()
    assert refresh.revoked is not None
    already_revoked.refresh_from_db()
    assert already_revoked.revoked == original_revoked_at
    assert not OAuthGrant.objects.filter(pk=grant.pk).exists()


@pytest.mark.django_db
def test_user_edit_2fa_audit_is_logged_without_deactivation(admin_user):
    _submit_user_edit(
        admin_user,
        ['require_2fa'],
        {'is_active': True, 'require_2fa': True},
    )

    admin_user.refresh_from_db()
    assert admin_user.is_active
    assert admin_user.require_2fa
    assert admin_user.all_logentries.filter(action_type='eventyay.user.settings.2fa.enabled').exists()


@pytest.mark.django_db
def test_anonymisation_revokes_oauth_credentials(admin_user, application):
    access, refresh, grant = _make_credentials(admin_user, application)
    request = RequestFactory().post('/')
    request.user = admin_user
    view = UserAnonymizeView()
    view.request = request
    view.kwargs = {'id': admin_user.pk}
    with patch('eventyay.control.views.users.messages.success'):
        response = view.post(request, id=admin_user.pk)

    assert response.status_code == 302
    admin_user.refresh_from_db()
    assert not admin_user.is_active
    assert admin_user.email == f'{admin_user.pk}@disabled.eventyay.com'
    assert not admin_user.notifications_send
    access.refresh_from_db()
    assert access.expires < now()
    refresh.refresh_from_db()
    assert refresh.revoked is not None
    assert not OAuthGrant.objects.filter(pk=grant.pk).exists()
# ---------------------------------------------------------------------------
# 7./8. Device initialization tokens are not exposed to read-only OAuth clients.
# ---------------------------------------------------------------------------
@scopes_disabled()
def _make_device(organizer):
    return Device.objects.create(
        organizer=organizer,
        device_id=1,
        name='Scanner',
        hardware_brand='Zebra',
        unique_serial='UOS3GNZ27O39V3QS',
        initialization_token='frkso3m2w58zuw70',
        hardware_model='TC25',
        software_brand='pretixSCAN',
        software_version='1.5.1',
        initialized=now(),
        all_events=False,
    )


def _serialize_device(device, organizer, token):
    request = SimpleNamespace(auth=token)
    with scope(organizer=organizer):
        return DeviceSerializer(device, context={'request': request, 'organizer': organizer}).data


@pytest.mark.django_db
def test_read_only_oauth_token_hides_initialization_token(admin_user, organizer, application):
    app, _secret = application
    token = OAuthAccessToken.objects.create(
        user=admin_user,
        application=app,
        token='readonly-token',
        expires=now() + timedelta(hours=1),
        scope='read',
    )
    data = _serialize_device(_make_device(organizer), organizer, token)
    assert 'initialization_token' not in data


@pytest.mark.django_db
def test_write_oauth_token_keeps_initialization_token(admin_user, organizer, application):
    app, _secret = application
    token = OAuthAccessToken.objects.create(
        user=admin_user,
        application=app,
        token='readwrite-token',
        expires=now() + timedelta(hours=1),
        scope='read write',
    )
    data = _serialize_device(_make_device(organizer), organizer, token)
    assert data['initialization_token'] == 'frkso3m2w58zuw70'


def test_device_schema_marks_initialization_token_optional():
    schema = {
        'info': {},
        'components': {
            'schemas': {
                'Device': {
                    'type': 'object',
                    'properties': {
                        'device_id': {'type': 'integer'},
                        'initialization_token': {'type': 'string'},
                    },
                    'required': ['device_id', 'initialization_token'],
                }
            }
        },
        'paths': {},
    }
    postprocess_schema(schema, generator=None, request=None, public=True)
    assert schema['components']['schemas']['Device']['required'] == ['device_id']


# ---------------------------------------------------------------------------
# 9./10. Vouchers cannot reference a subevent belonging to another event.
# ---------------------------------------------------------------------------
@scopes_disabled()
def _make_event(organizer, slug):
    e = Event.objects.create(
        organizer=organizer,
        name=slug,
        slug=slug,
        date_from=now(),
        is_public=True,
    )
    e.has_subevents = True
    e.save()
    return e


@scopes_disabled()
def _make_subevent(event):
    return event.subevents.create(name='Foobar', date_from=now())


@pytest.mark.django_db
def test_clean_subevent_rejects_subevent_from_other_event(organizer):
    event_a = _make_event(organizer, 'a')
    event_b = _make_event(organizer, 'b')
    subevent_b = _make_subevent(event_b)

    with pytest.raises(ValidationError):
        Voucher.clean_subevent({'subevent': subevent_b}, event_a)


@pytest.mark.django_db
def test_clean_subevent_accepts_subevent_from_same_event(organizer):
    event_a = _make_event(organizer, 'a')
    subevent_a = _make_subevent(event_a)

    # A valid subevent of the same event must not raise.
    Voucher.clean_subevent({'subevent': subevent_a}, event_a)


@pytest.mark.django_db
def test_voucher_full_clean_rejects_subevent_from_other_event(organizer):
    event_a = _make_event(organizer, 'a')
    event_b = _make_event(organizer, 'b')
    subevent_b = _make_subevent(event_b)

    voucher = Voucher(event=event_a, code='CROSS-EVENT', subevent=subevent_b)
    with scope(organizer=organizer):
        with pytest.raises(ValidationError) as exc_info:
            voucher.full_clean()
    assert 'subevent' in exc_info.value.message_dict


@pytest.mark.django_db
def test_voucher_full_clean_accepts_subevent_from_same_event(organizer):
    event_a = _make_event(organizer, 'a')
    subevent_a = _make_subevent(event_a)

    voucher = Voucher(event=event_a, code='SAME-EVENT', subevent=subevent_a)
    with scope(organizer=organizer):
        voucher.full_clean()


@pytest.mark.django_db
def test_voucher_full_clean_accepts_voucher_without_subevent(organizer):
    with scopes_disabled():
        non_series = Event.objects.create(
            organizer=organizer,
            name='single',
            slug='single',
            date_from=now(),
            is_public=True,
        )
    series_event = _make_event(organizer, 'series')

    with scope(organizer=organizer):
        Voucher(event=non_series, code='NO-SUBEVENT-SINGLE').full_clean()
        Voucher(event=series_event, code='NO-SUBEVENT-SERIES', block_quota=False).full_clean()