import json
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from urllib.parse import parse_qs, urlsplit

import jwt
import pytest
import responses
from allauth.account.models import EmailAddress
from allauth.core.context import request_context
from allauth.socialaccount.models import SocialAccount, SocialApp, SocialLogin
from bs4 import BeautifulSoup
from django.apps import apps
from django.core.exceptions import ValidationError
from django.db import connections
from django.test import Client
from django.urls import reverse
from django.utils.timezone import now
from django_scopes import scopes_disabled
from redis import Redis

from eventyay.base.models import User
from eventyay.base.models import cache as model_cache
from eventyay.base.settings import GlobalSettingsObject, GlobalSettingsObject_SettingsStore
from eventyay.plugins.socialauth.views import SocialLoginView


ISSUER = 'https://id.example/realm'
OIDC = 'openid_connect'
TOKEN = 'https://id.example/token'
USERINFO = 'https://id.example/userinfo'
SIGNUP_STATE = 'socialaccount_sociallogin'
transactional = pytest.mark.django_db(transaction=True, available_apps=[app.name for app in apps.get_app_configs()])


@pytest.fixture(autouse=True)
def test_settings(settings, monkeypatch):
    settings.COMPRESS_ENABLED = False
    settings.COMPRESS_PRECOMPILERS = []
    settings.EVENTYAY_REGISTRATION = True
    monkeypatch.setattr(model_cache, 'sredis', lambda key: Redis.from_url(settings.REDIS_URL))
    with scopes_disabled():
        yield


def configuration():
    settings = GlobalSettingsObject().settings
    settings.flush()
    return settings.get('login_providers', as_type=dict)


def save(rf, **fields):
    SocialLoginView().save_login_providers(rf.post('/', fields))


def credentials(issuer=ISSUER, client_id='client', secret='secret', **fields):
    return {
        'save_credentials': 'credentials',
        'openid_connect_issuer': issuer,
        'openid_connect_client_id': client_id,
        'openid_connect_secret': secret,
        **fields,
    }


def configure(rf, issuer=ISSUER, client_id='client', secret='secret'):
    save(rf, **credentials(issuer, client_id, secret))
    save(rf, openid_connect_login='enabled')
    return SocialApp.objects.get(provider=OIDC)


def verified_user(email='user@example.org'):
    user = User.objects.create_user(email, 'password')
    EmailAddress.objects.create(user=user, email=user.email, primary=True, verified=True)
    return user


def admin_login(client):
    admin = User.objects.create_user('admin@example.org', 'password', is_staff=True)
    client.force_login(admin)
    session = client.session
    session['eventyay_auth_login_time'] = time.time()
    session.save()
    admin.staffsession_set.create(date_start=now(), session_key=session.session_key)


def discovery(issuer_url, **overrides):
    return responses.get(
        issuer_url.removesuffix('/') + '/.well-known/openid-configuration',
        json={
            'issuer': issuer_url,
            'authorization_endpoint': 'https://id.example/authorize',
            'token_endpoint': TOKEN,
            'userinfo_endpoint': USERINFO,
            'jwks_uri': 'https://id.example/jwks',
            **overrides,
        },
    )


def start(browser, app):
    url = reverse('openid_connect_login', args=[app.provider_id])
    response = browser.get(url)
    state = parse_qs(urlsplit(response.url).query)['state'][0]
    return reverse('openid_connect_callback', args=[app.provider_id]), {'state': state, 'code': 'code'}


@pytest.mark.django_db
@responses.activate
def test_admin_setup_label_and_existing_account_linking(client, rf):
    admin_login(client)
    url = reverse('plugins:socialauth:admin.global.social.auth.settings')
    assert 'openid_connect_issuer' in client.get(url).text
    client.post(url, {'openid_connect_login': 'enabled'})
    assert not SocialApp.objects.filter(provider=OIDC).exists()
    client.post(url, credentials(openid_connect_display_name='Company login'))
    assert not SocialApp.objects.filter(provider=OIDC).exists()
    client.post(url, {'openid_connect_login': 'enabled'})
    app = SocialApp.objects.get(provider=OIDC)
    assert app.name == 'Company login'
    assert 'disabled' in client.get(url).text

    # Direct posts cannot bypass the disabled-only rule or replace the live credential pair.
    client.post(url, credentials('https://other.example', 'other', 'other'))
    client.post(url, credentials('https://other.example', openid_connect_login='disabled'))
    app.refresh_from_db()
    assert (app.settings['server_url'], app.client_id, app.secret) == (ISSUER, 'client', 'secret')
    client.post(url, {'save_credentials': 'credentials', 'openid_connect_secret': 'rotated'})
    client.post(url, {'save_credentials': 'credentials', 'openid_connect_display_name': 'Staff login'})
    app.refresh_from_db()
    assert (app.settings['server_url'], app.client_id, app.secret, app.name) == (
        ISSUER,
        'client',
        'rotated',
        'Staff login',
    )

    user = verified_user()
    discovery(ISSUER)
    token = responses.post(TOKEN, json={'access_token': 'token'})
    responses.get(
        USERINFO,
        json={
            'sub': 'subject',
            'email': user.email,
            'email_verified': True,
            'preferred_username': 'oidc-user',
        },
    )
    browser = Client()
    assert 'Login with Staff login' in browser.get(reverse('auth.login')).text
    callback, params = start(browser, app)
    browser.get(callback, params)
    assert parse_qs(token.calls[0].request.body)['client_secret'] == ['rotated']
    assert int(browser.session['_auth_user_id']) == user.pk
    link = SocialAccount.objects.get(provider=app.provider_id, user=user)
    assert link.uid == 'subject'
    detail = client.get(reverse('eventyay_admin:admin.users.edit', kwargs={'id': user.pk}))
    entry = next(item for item in detail.context['connected_accounts'] if item['uid'] == 'subject')
    assert (entry['provider_label'], entry['email'], entry['username']) == ('Staff login', user.email, 'oidc-user')


@pytest.mark.django_db
@pytest.mark.parametrize(
    'issuer',
    [
        'http://id.example',
        'https://a:b@id.example',
        'https://id.example:99999',
        'https://id.example/?query',
        'https://id.example/#fragment',
        'https://[broken',
    ],
)
def test_invalid_issuer_never_saves(rf, issuer):
    with pytest.raises(ValidationError, match='HTTPS issuer'):
        save(rf, **credentials(issuer))
    assert not SocialApp.objects.filter(provider=OIDC).exists()


@pytest.mark.django_db
@pytest.mark.parametrize('pair', [('https://other.example', 'client'), (ISSUER, 'other')])
@responses.activate
def test_switch_and_revert_restores_old_subject_links(client, rf, pair):
    original = configure(rf)
    user = verified_user()
    link = SocialAccount.objects.create(user=user, provider=original.provider_id, uid='subject')
    save(rf, openid_connect_login='disabled')
    replacement = configure(rf, *pair)
    assert replacement.provider_id != original.provider_id
    assert SocialAccount.objects.get(pk=link.pk).provider == original.provider_id
    discovery(pair[0])
    responses.post(TOKEN, json={'access_token': 'token'})
    info = responses.get(USERINFO, json={'sub': 'subject'})
    callback, params = start(client, replacement)
    assert client.get(callback, params).url == reverse('socialaccount_signup')
    assert '_auth_user_id' not in client.session

    save(rf, openid_connect_login='disabled')
    restored = configure(rf)
    assert restored.provider_id == original.provider_id
    assert restored.pk != original.pk
    if pair[0] != ISSUER:
        discovery(ISSUER)
    assert info.call_count == 1
    callback, params = start(client, restored)
    client.get(callback, params)
    assert int(client.session['_auth_user_id']) == user.pk
    assert list(SocialAccount.objects.filter(uid='subject')) == [link]


@pytest.mark.django_db
@pytest.mark.parametrize('change', ['different_issuer', 'revert', 'reenable', 'secret'])
@responses.activate
def test_pending_and_callback_from_previous_enable_period_expire(client, rf, change):
    app = configure(rf)
    discovery(ISSUER)
    responses.post(TOKEN, json={'access_token': 'token'})
    responses.get(USERINFO, json={'sub': 'subject'})
    callback, params = start(client, app)
    signup = reverse('socialaccount_signup')
    assert client.get(callback, params).url == signup
    old_callback = start(client, app)

    # Reproduce the ambiguity in stock Allauth's serialized OIDC provider.
    previous = client.session[SIGNUP_STATE]
    assert previous['provider'] == {'id': app.provider_id, 'app.client_id': 'client'}
    if change == 'different_issuer':
        session = client.session
        previous['provider']['id'] = OIDC
        session[SIGNUP_STATE] = previous
        session.save()

    save(rf, openid_connect_login='disabled')
    if change in ('different_issuer', 'revert'):
        replacement = configure(rf, 'https://other.example')
        if change == 'different_issuer':
            with request_context(rf.get('/')):
                restored = SocialLogin.deserialize(previous)
            assert restored.provider.app.pk == replacement.pk
            assert restored.account.provider == app.provider_id
    if change != 'different_issuer':
        save(rf, openid_connect_login='disabled')
        configure(rf, secret='rotated' if change == 'secret' else 'secret')

    assert client.get(*old_callback).url == reverse('auth.login')
    assert client.post(signup, {'email': 'signup@example.org'}).url == reverse('auth.login')
    assert SIGNUP_STATE not in client.session
    assert not SocialAccount.objects.exists()


@pytest.mark.django_db
@responses.activate
def test_fresh_signup_and_password_security(client, rf):
    app = configure(rf)
    discovery(ISSUER)
    responses.post(TOKEN, json={'access_token': 'token'})
    responses.get(USERINFO, json={'sub': 'new'})
    callback, params = start(client, app)
    assert client.get(callback, params).url == reverse('socialaccount_signup')
    save(rf, save_credentials='credentials', openid_connect_secret='rotated')
    client.post(reverse('socialaccount_signup'), {'email': 'new@example.org'})
    assert SocialAccount.objects.get(uid='new').user.email == 'new@example.org'

    user = User.objects.create_user('unverified@example.org', 'password')
    EmailAddress.objects.filter(user=user).delete()
    client.logout()
    client.post(reverse('auth.login'), {'email': user.email, 'password': 'password'})
    assert int(client.session['_auth_user_id']) == user.pk
    client.logout()
    responses.replace(responses.GET, USERINFO, json={'sub': 'other', 'email': user.email, 'email_verified': True})
    callback, params = start(client, app)
    client.get(callback, params)
    user.refresh_from_db()
    assert not user.has_usable_password()
    assert SocialAccount.objects.get(uid='other').user == user


@pytest.mark.django_db
@pytest.mark.parametrize(
    'metadata', [[], {'issuer': 'https://wrong.example'}, {'token_endpoint': 'http://id.example/token'}]
)
@responses.activate
def test_changed_discovery_is_rejected_at_callback(client, rf, metadata):
    app = configure(rf)
    registered = discovery(ISSUER)
    callback, params = start(client, app)
    responses.remove(registered)
    if isinstance(metadata, dict):
        discovery(ISSUER, **metadata)
    else:
        responses.get(ISSUER + '/.well-known/openid-configuration', json=metadata)
    assert client.get(callback, params).url == reverse('auth.login')
    assert not SocialAccount.objects.exists()
    assert all(call.request.method == 'GET' for call in responses.calls)


@pytest.mark.django_db
@pytest.mark.parametrize('destination', ['http://id.example/token', 'https://other.example/token'])
@responses.activate
def test_token_post_is_not_forwarded_to_unsafe_redirect(client, rf, destination):
    app = configure(rf)
    discovery(ISSUER)
    responses.post(TOKEN, status=307, headers={'Location': destination})
    callback, params = start(client, app)
    assert client.get(callback, params).url == reverse('auth.login')
    assert all(call.request.url != destination for call in responses.calls)


@pytest.mark.django_db
@pytest.mark.parametrize('sub', ['subject', 'different'])
@responses.activate
def test_exact_slash_issuer_and_id_token_subject(client, rf, sub):
    issuer = ISSUER + '/'
    app = configure(rf, issuer)
    user = verified_user()
    discovery(issuer)
    id_token = jwt.encode(
        {
            'iss': issuer,
            'aud': app.client_id,
            'sub': sub,
            'exp': int(time.time()) + 600,
        },
        'test-secret-long-enough-for-the-signature',
        algorithm='HS256',
    )
    responses.post(TOKEN, json={'access_token': 'token', 'id_token': id_token})
    responses.get(USERINFO, json={'sub': 'subject', 'email': user.email, 'email_verified': True})
    callback, params = start(client, app)
    client.get(callback, params)
    assert SocialAccount.objects.filter(user=user).exists() == (sub == 'subject')


@pytest.mark.django_db
def test_invalid_saved_settings_preserve_password_login_and_raw_data(client):
    admin_login(client)
    row, _created = GlobalSettingsObject_SettingsStore.objects.update_or_create(
        key='login_providers',
        defaults={'value': '{invalid'},
    )
    html = Client().get(reverse('auth.login')).text
    assert BeautifulSoup(html, 'html.parser').select_one('input[type=password]')
    url = reverse('plugins:socialauth:admin.global.social.auth.settings')
    assert 'saved social login settings are invalid' in client.get(url).text
    client.post(url, {'openid_connect_login': 'enabled'})
    row.refresh_from_db()
    assert row.value == '{invalid'
    assert not SocialApp.objects.filter(provider=OIDC).exists()


@pytest.mark.django_db
def test_unrelated_settings_and_conflicting_app_are_preserved(rf):
    unknown = {'client_id': 'legacy', 'secret': 'keep'}
    GlobalSettingsObject().settings.set('login_providers', {'unknown': unknown})
    app = configure(rf)
    save(rf, openid_connect_login='disabled')
    foreign = SocialApp.objects.create(provider=OIDC, provider_id=app.provider_id, client_id='foreign')
    with pytest.raises(ValidationError, match='already in use'):
        save(rf, openid_connect_login='enabled')
    assert configuration()['unknown'] == unknown
    assert SocialApp.objects.get(pk=foreign.pk).client_id == 'foreign'


@transactional
@pytest.mark.parametrize('flow', ['auto', 'pending', 'link', 'email'])
@responses.activate
def test_duplicate_requests_leave_consistent_accounts(rf, flow):
    app = configure(rf)
    user = verified_user() if flow == 'link' else None
    unrelated = SocialAccount.objects.create(user=user, provider='github', uid='unrelated') if user else None
    clients = [Client(), Client()]
    discovery(ISSUER)
    states = [start(browser, app) for browser in clients]
    if flow == 'email':
        for token in ('first', 'second'):
            responses.post(TOKEN, json={'access_token': token})
    else:
        responses.post(TOKEN, json={'access_token': 'token'})
    barrier = Barrier(2)
    email = user.email if user else 'new@example.org'

    def userinfo(request):
        if flow != 'pending':
            barrier.wait(timeout=10)
        subject = request.headers['Authorization'].removeprefix('Bearer ') if flow == 'email' else 'same-subject'
        claims = {'sub': subject}
        if flow != 'pending':
            claims.update(email=email, email_verified=True)
        return 200, {'Content-Type': 'application/json'}, json.dumps(claims)

    responses.add_callback(responses.GET, USERINFO, callback=userinfo)
    if flow == 'pending':
        for browser, state in zip(clients, states, strict=True):
            assert browser.get(*state).url == reverse('socialaccount_signup')

    def request(browser, state, address):
        try:
            if flow == 'pending':
                barrier.wait(timeout=10)
                response = browser.post(reverse('socialaccount_signup'), {'email': address})
            else:
                response = browser.get(*state)
            return response.status_code
        finally:
            connections.close_all()

    addresses = [email, 'duplicate@example.org'] if flow == 'pending' else [email, email]
    with ThreadPoolExecutor(max_workers=2) as pool:
        pending = [pool.submit(request, b, s, e) for b, s, e in zip(clients, states, addresses, strict=True)]
        assert [job.result(timeout=10) for job in pending] == [302, 302]
    account = User.objects.get(email__in=addresses)
    links = SocialAccount.objects.filter(provider=app.provider_id)
    assert set(links.values_list('user_id', flat=True)) == {account.pk}
    if flow != 'email':
        assert links.get().uid == 'same-subject'
    if unrelated:
        assert SocialAccount.objects.filter(pk=unrelated.pk, user=user, uid='unrelated').exists()


@transactional
@responses.activate
def test_disable_allows_already_validated_callback_to_finish(client, rf):
    app = configure(rf)
    user = verified_user()
    link = SocialAccount.objects.create(user=user, provider=app.provider_id, uid='subject')
    discovery(ISSUER)
    responses.post(TOKEN, json={'access_token': 'token'})
    callback, params = start(client, app)

    def disable():
        try:
            save(rf, openid_connect_login='disabled')
        finally:
            connections.close_all()

    def userinfo(_request):
        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(disable).result(timeout=10)
        return 200, {'Content-Type': 'application/json'}, '{"sub":"subject"}'

    responses.add_callback(responses.GET, USERINFO, callback=userinfo)
    client.get(callback, params)
    assert int(client.session['_auth_user_id']) == user.pk
    assert SocialAccount.objects.get(pk=link.pk).provider == app.provider_id
    assert client.get(reverse('openid_connect_login', args=[app.provider_id])).status_code == 404


@pytest.mark.django_db
@responses.activate
def test_github_callback_uses_existing_allauth_behaviour(client, rf):
    save(rf, save_credentials='credentials', github_client_id='github-client', github_secret='github-secret')
    save(rf, github_login='enabled')
    user = verified_user()
    responses.post('https://github.com/login/oauth/access_token', json={'access_token': 'token'})
    responses.get('https://api.github.com/user', json={'email': user.email, 'id': 123, 'login': 'github-user'})
    responses.get(
        'https://api.github.com/user/emails',
        json=[
            {'email': user.email, 'primary': True, 'verified': True},
        ],
    )
    state = parse_qs(urlsplit(client.get(reverse('github_login')).url).query)['state'][0]
    client.get(reverse('github_callback'), {'code': 'code', 'state': state})
    assert int(client.session['_auth_user_id']) == user.pk
    assert SocialAccount.objects.get(provider='github', uid='123').user == user

    client.logout()
    responses.replace(responses.GET, 'https://api.github.com/user', json={'id': 456})
    responses.replace(responses.GET, 'https://api.github.com/user/emails', json=[])
    state = parse_qs(urlsplit(client.get(reverse('github_login')).url).query)['state'][0]
    signup = reverse('socialaccount_signup')
    assert client.get(reverse('github_callback'), {'code': 'code', 'state': state}).url == signup
    save(rf, github_login='disabled')
    assert client.get(signup).url == reverse('auth.login')
    assert SIGNUP_STATE not in client.session
