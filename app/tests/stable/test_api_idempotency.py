import json
from datetime import timedelta

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.http import JsonResponse
from django.utils.timezone import now
from django_scopes import scope

from eventyay.api.middleware import IdempotencyMiddleware
from eventyay.base.models import CachedFile, Device, Order


@pytest.mark.parametrize('status', [409, 429, 503])
def test_retryable_responses_do_not_poison_idempotency_key(db, rf, status):
    responses = iter([JsonResponse({}, status=status), JsonResponse({'id': 1}, status=201)])
    middleware = IdempotencyMiddleware(lambda request: next(responses))
    request = rf.post('/api/orders/', headers={'X-Idempotency-Key': 'retry'})
    assert middleware(request).status_code == status
    success = middleware(request)
    assert success.status_code == 201
    replay = middleware(request)
    assert replay.status_code == 201
    assert replay.content == success.content


@pytest.mark.parametrize('status', [500, 502, 504])
def test_other_server_errors_are_replayed_not_reexecuted(db, rf, status):
    attempts = {'count': 0}

    def handler(request):
        attempts['count'] += 1
        return JsonResponse({'detail': 'failure'}, status=status)

    middleware = IdempotencyMiddleware(handler)
    headers = {'X-Idempotency-Key': 'server-error', 'Authorization': 'Token test'}
    first = middleware(rf.post('/api/orders/', headers=headers))
    assert first.status_code == status
    assert attempts['count'] == 1
    second = middleware(rf.post('/api/orders/', headers=headers))
    assert second.status_code == status
    assert attempts['count'] == 1
    assert second.content == first.content


def test_in_flight_request_conflicts_then_replays_original_response(db, rf):
    headers = {'X-Idempotency-Key': 'booking', 'Authorization': 'Token first'}

    def create_order(request):
        concurrent = middleware(rf.post('/api/orders/', headers=headers))
        assert concurrent.status_code == 409
        assert concurrent['Retry-After'] == '5'
        return JsonResponse({'id': 1}, status=201, headers={'Location': '/api/orders/1/'})

    middleware = IdempotencyMiddleware(create_order)
    first = middleware(rf.post('/api/orders/', headers=headers))
    assert first.status_code == 201
    replay = middleware(rf.patch('/api/another/', data='changed', headers=headers))
    assert replay.status_code == 201
    assert replay.content == first.content
    assert dict(replay.headers) == dict(first.headers)


def test_replay_is_isolated_by_key_credentials_and_session(db, rf, settings):
    headers = {'X-Idempotency-Key': 'booking', 'Authorization': 'Token first'}
    create = IdempotencyMiddleware(lambda request: JsonResponse({'id': 1}, status=201))
    deny = IdempotencyMiddleware(lambda request: JsonResponse({}, status=403))
    path = '/api/orders/'
    assert create(rf.post(path, headers=headers)).status_code == 201
    assert deny(rf.post(path, headers=headers)).status_code == 201
    for credentials in [
        {**headers, 'X-Idempotency-Key': 'other'},
        {**headers, 'Authorization': 'Token second'},
    ]:
        assert deny(rf.post(path, headers=credentials)).status_code == 403
    unkeyed = rf.post(path, headers={'Authorization': 'Token first'})
    assert create(unkeyed).status_code == 201
    assert deny(unkeyed).status_code == 403
    rf.cookies[settings.SESSION_COOKIE_NAME] = 'another-session'
    assert deny(rf.post(path, headers=headers)).status_code == 403


def test_unauthenticated_replay_is_bound_to_request_body(db, rf):
    headers = {'X-Idempotency-Key': 'device-init'}
    first = IdempotencyMiddleware(lambda request: JsonResponse({'api_token': 'device-a'}, status=201))
    second = IdempotencyMiddleware(lambda request: JsonResponse({'api_token': 'device-b'}, status=201))
    first_response = first(rf.post('/api/v1/device/initialize', data={'token': 'token-a'}, headers=headers))
    assert json.loads(first_response.content) == {'api_token': 'device-a'}
    replay = second(rf.post('/api/v1/device/initialize', data={'token': 'token-a'}, headers=headers))
    assert json.loads(replay.content) == {'api_token': 'device-a'}
    other = second(rf.post('/api/v1/device/initialize', data={'token': 'token-b'}, headers=headers))
    assert other.status_code == 201
    assert json.loads(other.content) == {'api_token': 'device-b'}


def test_device_initialize_replay_is_bound_when_authorization_header_is_present(db, rf):
    headers = {'X-Idempotency-Key': 'device-init', 'Authorization': 'Basic ignored'}
    first = IdempotencyMiddleware(lambda request: JsonResponse({'api_token': 'device-a'}, status=201))
    second = IdempotencyMiddleware(lambda request: JsonResponse({'api_token': 'device-b'}, status=201))
    first_response = first(rf.post('/api/v1/device/initialize', data={'token': 'token-a'}, headers=headers))
    assert json.loads(first_response.content) == {'api_token': 'device-a'}
    other = second(rf.post('/api/v1/device/initialize', data={'token': 'token-b'}, headers=headers))
    assert other.status_code == 201
    assert json.loads(other.content) == {'api_token': 'device-b'}


def test_ticket_check_replay_is_bound_when_authorization_header_is_present(db, rf):
    headers = {'X-Idempotency-Key': 'ticket-check', 'Authorization': 'Token ignored'}
    first = IdempotencyMiddleware(lambda request: JsonResponse({'code': 'AAAAA'}, status=200))
    second = IdempotencyMiddleware(lambda request: JsonResponse({'code': 'BBBBB'}, status=200))
    path = '/api/v1/org/event/ticket-check'
    first_response = first(rf.post(path, data={'email': 'a@example.com', 'code': 'AAAAA'}, headers=headers))
    other = second(rf.post(path, data={'email': 'b@example.com', 'code': 'BBBBB'}, headers=headers))
    assert json.loads(first_response.content) == {'code': 'AAAAA'}
    assert other.status_code == 200
    assert json.loads(other.content) == {'code': 'BBBBB'}


@pytest.mark.django_db
@pytest.mark.usefixtures('allow_all_entitlements')
def test_keyed_device_initialize_replays_through_api(client, organizer):
    details = {
        'hardware_brand': 'Samsung',
        'hardware_model': 'Galaxy S',
        'software_brand': 'Check-in',
        'software_version': '4.0.0',
    }
    with scope(organizer=organizer):
        device_a = Device.objects.create(name='Desk A', organizer=organizer, all_events=True)
        device_b = Device.objects.create(name='Desk B', organizer=organizer, all_events=True)
        payload_a = {**details, 'token': device_a.initialization_token}
        payload_b = {**details, 'token': device_b.initialization_token}

    headers = {'X-Idempotency-Key': 'init-flow'}
    first = client.post('/api/v1/device/initialize', payload_a, headers=headers)
    replay = client.post('/api/v1/device/initialize', payload_a, headers=headers)
    other = client.post('/api/v1/device/initialize', payload_b, headers=headers)
    assert first.status_code == 200
    assert replay.status_code == 200
    assert replay.json()['api_token'] == first.json()['api_token']
    assert other.status_code == 200
    assert other.json()['api_token'] != first.json()['api_token']


@pytest.mark.django_db
def test_keyed_ticket_check_retry_is_bound_to_body(client, organizer, event):
    with scope(event=event):
        Order.objects.create(
            event=event,
            code='TCKAAA',
            email='buyer-a@example.com',
            status=Order.STATUS_PAID,
            secret='ticketchecksecreta',
            datetime=now(),
            expires=now() + timedelta(days=1),
            total=0,
            locale='en',
        )
        Order.objects.create(
            event=event,
            code='TCKBBB',
            email='buyer-b@example.com',
            status=Order.STATUS_PAID,
            secret='ticketchecksecretb',
            datetime=now(),
            expires=now() + timedelta(days=1),
            total=0,
            locale='en',
        )

    path = f'/api/v1/{organizer.slug}/{event.slug}/ticket-check'
    headers = {'X-Idempotency-Key': 'ticket-flow', 'Authorization': 'Token ignored'}
    first = client.post(
        path,
        data={'email': 'buyer-a@example.com', 'code': 'TCKAAA'},
        content_type='application/json',
        headers=headers,
    )
    other = client.post(
        path,
        data={'email': 'buyer-b@example.com', 'code': 'TCKBBB'},
        content_type='application/json',
        headers=headers,
    )
    assert first.status_code == 200
    assert first.json()['code'] == 'TCKAAA'
    assert other.status_code == 200
    assert other.json()['code'] == 'TCKBBB'


@pytest.mark.django_db
def test_keyed_large_session_upload_replays_through_api(client, user):
    client.force_login(user)
    payload = b'%PDF-1.4\n' + (b'x' * (3 * 1024 * 1024))
    headers = {'X-Idempotency-Key': 'large-upload-flow'}
    first = client.post(
        '/api/v1/upload',
        {'file': SimpleUploadedFile('large.pdf', payload, content_type='application/pdf')},
        headers=headers,
    )
    retry = client.post(
        '/api/v1/upload',
        {'file': SimpleUploadedFile('large.pdf', payload, content_type='application/pdf')},
        headers=headers,
    )
    assert first.status_code == 201
    assert retry.status_code == 201
    assert retry.json()['id'] == first.json()['id']
    assert CachedFile.objects.count() == 1


def test_large_keyed_upload_is_not_rejected_by_idempotency_body_digest(db, rf, settings):
    settings.DATA_UPLOAD_MAX_MEMORY_SIZE = 16
    called = {'count': 0}

    def handler(request):
        called['count'] += 1
        return JsonResponse({'ok': True, 'n': called['count']}, status=201)

    middleware = IdempotencyMiddleware(handler)
    rf.cookies[settings.SESSION_COOKIE_NAME] = 'session-upload'
    request = rf.post(
        '/api/upload/',
        data=b'x' * 64,
        content_type='application/octet-stream',
        headers={'X-Idempotency-Key': 'upload'},
    )
    first = middleware(request)
    retry = middleware(
        rf.post(
            '/api/upload/',
            data=b'y' * 64,
            content_type='application/octet-stream',
            headers={'X-Idempotency-Key': 'upload'},
        )
    )
    assert first.status_code == 201
    assert retry.status_code == 201
    assert retry.content == first.content
    assert called['count'] == 1


def test_whitespace_authorization_does_not_break_idempotency(db, rf):
    headers = {'X-Idempotency-Key': 'device-init', 'Authorization': '   '}
    first = IdempotencyMiddleware(lambda request: JsonResponse({'api_token': 'device-a'}, status=201))
    second = IdempotencyMiddleware(lambda request: JsonResponse({'api_token': 'device-b'}, status=201))
    first_response = first(rf.post('/api/v1/device/initialize', data={'token': 'token-a'}, headers=headers))
    assert json.loads(first_response.content) == {'api_token': 'device-a'}
    other = second(rf.post('/api/v1/device/initialize', data={'token': 'token-b'}, headers=headers))
    assert json.loads(other.content) == {'api_token': 'device-b'}


def test_session_retry_with_changed_body_replays_original_response(db, rf, settings):
    rf.cookies[settings.SESSION_COOKIE_NAME] = 'session-retry'
    headers = {'X-Idempotency-Key': 'session-booking'}
    first = IdempotencyMiddleware(lambda request: JsonResponse({'id': 1}, status=201))
    second = IdempotencyMiddleware(lambda request: JsonResponse({'id': 2}, status=201))
    created = first(rf.post('/api/orders/', data={'item': 'a'}, headers=headers))
    replay = second(rf.post('/api/orders/', data={'item': 'b'}, headers=headers))
    assert json.loads(created.content) == {'id': 1}
    assert json.loads(replay.content) == {'id': 1}


def test_oversized_idempotency_key_skips_cache_instead_of_failing(db, rf):
    calls = {'count': 0}

    def handler(request):
        calls['count'] += 1
        return JsonResponse({'n': calls['count']}, status=201)

    middleware = IdempotencyMiddleware(handler)
    headers = {'X-Idempotency-Key': 'k' * 191, 'Authorization': 'Token test'}
    first = middleware(rf.post('/api/orders/', headers=headers))
    second = middleware(rf.post('/api/orders/', headers=headers))
    assert first.status_code == 201
    assert second.status_code == 201
    assert calls['count'] == 2


@pytest.mark.parametrize(('method', 'path'), [('get', '/api/orders/'), ('post', '/control/login')])
def test_read_and_non_api_requests_are_never_cached(rf, method, path):
    responses = iter([JsonResponse({'id': 1}), JsonResponse({'id': 2})])
    middleware = IdempotencyMiddleware(lambda request: next(responses))
    request = rf.generic(method.upper(), path, headers={'X-Idempotency-Key': 'booking'})
    assert middleware(request).content != middleware(request).content