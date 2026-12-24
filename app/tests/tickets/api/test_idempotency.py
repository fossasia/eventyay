from datetime import timedelta

import pytest
from django.test import modify_settings
from django.utils.timezone import now
from django_scopes import scope

from eventyay.base.models import Order


@pytest.mark.django_db
@modify_settings(MIDDLEWARE={'append': 'eventyay.api.middleware.IdempotencyMiddleware'})
def test_event_creation_replays_only_with_the_same_key(token_client, organizer):
    path = f'/api/v1/organizers/{organizer.slug}/events/'
    payload = {
        'name': {'en': 'Demo Conference'},
        'currency': 'EUR',
        'date_from': '2030-12-27T10:00:00Z',
        'date_to': '2030-12-28T10:00:00Z',
        'slug': 'conference',
        'timezone': 'Europe/Amsterdam',
    }
    keyed = {'HTTP_X_IDEMPOTENCY_KEY': 'create'}
    created = token_client.post(path, payload, format='json', **keyed)
    assert created.status_code == 201
    replay = token_client.post(path, payload, format='json', **keyed)
    assert replay.status_code == 201
    assert replay.json() == created.json()
    assert token_client.post(path, payload, format='json').status_code == 400
    assert token_client.post(path, payload, format='json', HTTP_X_IDEMPOTENCY_KEY='other').status_code == 400


@pytest.mark.django_db
@modify_settings(MIDDLEWARE={'append': 'eventyay.api.middleware.IdempotencyMiddleware'})
def test_allow_retry_409(token_client, organizer, event):
    with scope(event=event):
        order = Order.objects.create(
            code='FOO',
            event=event,
            email='dummy@dummy.test',
            status=Order.STATUS_EXPIRED,
            datetime=now() - timedelta(days=2),
            expires=now() - timedelta(days=1),
            total=23,
            locale='en',
        )
        path = f'/api/v1/organizers/{organizer.slug}/events/{event.slug}/orders/{order.code}/mark_paid/'
        with event.lock():
            response = token_client.post(path, format='json', HTTP_X_IDEMPOTENCY_KEY='foo')
            assert response.status_code == 409
            order.refresh_from_db()
            assert order.status == Order.STATUS_EXPIRED
        response = token_client.post(path, format='json', HTTP_X_IDEMPOTENCY_KEY='foo')
        assert response.status_code == 200
        order.refresh_from_db()
        assert order.status == Order.STATUS_PAID
