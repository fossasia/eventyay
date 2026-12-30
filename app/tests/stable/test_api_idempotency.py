import pytest
from django.http import JsonResponse

from eventyay.api.middleware import IdempotencyMiddleware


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


@pytest.mark.parametrize(('method', 'path'), [('get', '/api/orders/'), ('post', '/control/login')])
def test_read_and_non_api_requests_are_never_cached(rf, method, path):
    responses = iter([JsonResponse({'id': 1}), JsonResponse({'id': 2})])
    middleware = IdempotencyMiddleware(lambda request: next(responses))
    request = rf.generic(method.upper(), path, headers={'X-Idempotency-Key': 'booking'})
    assert middleware(request).content != middleware(request).content