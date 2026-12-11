from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from channels.layers import get_channel_layer
from channels.testing import WebsocketCommunicator
from django.contrib.auth.models import AnonymousUser
from django.core import signing
from django.db import connection
from django.template.loader import render_to_string
from django.test import RequestFactory
from django.urls import reverse
from django.utils.timezone import now, override
from django_scopes import scope

from eventyay.base.models import Announcement, Event, Order, OrderPosition, Product, User
from eventyay.base.services.event_announcements import (
    SUBSCRIPTION_SALT,
    claim_notification,
    enabled,
    group,
    has_ticket,
    transition,
    visible,
)
from eventyay.eventyay_common.forms.announcements import AnnouncementForm
from eventyay.features.live import announcement_consumer


def test_legacy_setting_and_explicit_override(event):
    assert not enabled(event)
    event.config = {'live_features': {'announcements': True}}
    assert enabled(event)
    event.settings.set('announcements_enabled', False)
    assert not enabled(event)


def test_only_first_activation_offers_delivery(event):
    event.settings.set('announcements_enabled', True)
    item = event.announcements.create(text='Venue change')
    with patch('eventyay.base.services.event_announcements.publish') as publish:
        transition(event, item.pk, Announcement.States.ACTIVE)
        transition(event, item.pk, Announcement.States.ACTIVE)
        publish.assert_called_once_with(event.pk, str(item.pk))
        assert [row['id'] for row in visible(event)] == [str(item.pk)]
        transition(event, item.pk, Announcement.States.ARCHIVED)
        publish.assert_called_with(event.pk, None)
    assert visible(event) == []


def test_expired_activation_cannot_offer_delivery(event):
    event.settings.set('announcements_enabled', True)
    item = event.announcements.create(text='Old announcement', show_until=now() - timedelta(minutes=1))
    with patch('eventyay.base.services.event_announcements.publish') as publish:
        transition(event, item.pk, Announcement.States.ACTIVE)
        publish.assert_called_once_with(event.pk, None)
    assert visible(event) == []


@pytest.mark.parametrize('status,testmode,canceled,admission,eligible', [
    (Order.STATUS_PAID, False, False, True, True),
    (Order.STATUS_PENDING, False, False, True, False),
    (Order.STATUS_EXPIRED, False, False, True, False),
    (Order.STATUS_CANCELED, False, False, True, False),
    (Order.STATUS_PAID, True, False, True, False),
    (Order.STATUS_PAID, False, True, True, False),
    (Order.STATUS_PAID, False, False, False, False),
])
def test_ticket_eligibility(event, user, status, testmode, canceled, admission, eligible):
    assert not has_ticket(event, AnonymousUser())
    assert not has_ticket(event, user)
    with scope(event=event, organizer=event.organizer):
        product = Product.objects.create(event=event, name='Registration', default_price=0, admission=admission)
        order = Order.objects.create(
            event=event, status=status, testmode=testmode, email=user.email, total=0, locale='en',
        )
        ticket = OrderPosition.objects.create(order=order, product=product, price=0, canceled=canceled)
        assert has_ticket(event, user) is eligible
        ticket.attendee_email = 'other@example.org'
        ticket.save(update_fields=['attendee_email'])
        assert not has_ticket(event, user)
        ticket.attendee_email = user.email.upper()
        ticket.save(update_fields=['attendee_email'])
        assert has_ticket(event, user) is eligible


def test_manage_requires_permission_and_enabled_event(client, event, user, team, settings):
    settings.SITE_URL = 'https://testserver'
    settings.SITE_NETLOC = 'testserver'
    url = reverse('eventyay_common:event.announcements', kwargs={
        'organizer': event.organizer.slug, 'event': event.slug,
    })
    team.can_change_event_settings = False
    team.save(update_fields=['can_change_event_settings'])
    client.force_login(user)
    event.settings.set('announcements_enabled', True)
    assert client.get(url).status_code == 403
    team.can_change_event_settings = True
    team.save(update_fields=['can_change_event_settings'])
    assert client.get(url).status_code == 200
    response = client.post(url, {'text': 'Draft from Home', 'action': 'save'})
    assert response.status_code == 302
    assert event.announcements.get().state == Announcement.States.DRAFT
    other_event = Event.objects.create(
        organizer=event.organizer, name='Another event', slug='other-event',
        date_from=event.date_from, date_to=event.date_to, live=True,
    )
    other = other_event.announcements.create(text='Belongs to another event')
    detail = reverse('eventyay_common:event.announcement', kwargs={
        'organizer': event.organizer.slug, 'event': event.slug, 'pk': other.pk,
    })
    assert client.post(detail, {'action': 'active'}).status_code == 404
    other.refresh_from_db()
    assert other.state == Announcement.States.DRAFT
    event.settings.set('announcements_enabled', False)
    assert client.get(url).status_code == 403


@pytest.mark.asyncio
async def test_feed_only_offers_live_activations_to_connected_tabs(settings, monkeypatch):
    settings.CHANNEL_LAYERS = {'default': {'BACKEND': 'channels.layers.InMemoryChannelLayer'}}
    event_id = '1'
    item_id = 'f2123c44-f899-44ea-8e02-2087cff462ea'
    item = {'id': item_id, 'text': 'Venue change'}
    snapshot = AsyncMock(return_value=[])
    claim = AsyncMock(side_effect=[True, False])
    monkeypatch.setattr('channels.consumer.aclose_old_connections', AsyncMock())
    monkeypatch.setattr('channels.generic.websocket.aclose_old_connections', AsyncMock())
    monkeypatch.setattr(announcement_consumer, 'snapshot', snapshot)
    monkeypatch.setattr(announcement_consumer, 'claim', claim)
    consumer = announcement_consumer.EventAnnouncementConsumer.as_asgi()

    async def application(scope, receive, send):
        scope['user'] = SimpleNamespace(pk=10)
        scope['session'] = SimpleNamespace(session_key=None)
        await consumer(scope, receive, send)

    def make_tab():
        return WebsocketCommunicator(
            application, '/ws/announcements/',
            headers=[(b'host', b'event.example'), (b'origin', b'https://event.example')],
        )

    token = signing.dumps([event_id, 'event.example', None], salt=SUBSCRIPTION_SALT)
    claim_message = {'type': 'claim', 'event': event_id, 'id': item_id}
    first, second = make_tab(), make_tab()
    try:
        for tab in (first, second):
            assert (await tab.connect())[0]
            await tab.send_json_to({'type': 'subscribe', 'token': token})
            assert await tab.receive_json_from() == {'type': 'snapshot', 'event': event_id, 'items': []}
            await tab.send_json_to(claim_message)
            assert await tab.receive_nothing()
        claim.assert_not_awaited()
        snapshot.return_value = [item]
        await get_channel_layer().group_send(group(event_id), {
            'type': 'announcements.changed', 'event_id': event_id, 'activation': item_id,
            'deadline': (now() + timedelta(seconds=30)).timestamp(),
        })
        for tab in (first, second):
            assert (await tab.receive_json_from())['activation'] == item_id
        await first.send_json_to(claim_message)
        assert (await first.receive_json_from())['type'] == 'notify'
        await second.send_json_to(claim_message)
        assert await second.receive_nothing()
        assert claim.await_count == 2
        late = make_tab()
        try:
            assert (await late.connect())[0]
            await late.send_json_to({'type': 'subscribe', 'token': token})
            assert (await late.receive_json_from())['items'] == [item]
            await get_channel_layer().group_send(group(event_id), {
                'type': 'announcements.changed', 'event_id': event_id, 'activation': item_id,
                'deadline': (now() + timedelta(seconds=30)).timestamp(),
            })
            assert (await late.receive_json_from())['activation'] is None
            await late.send_json_to(claim_message)
            assert await late.receive_nothing()
            assert claim.await_count == 2
        finally:
            await late.disconnect()
    finally:
        await first.disconnect()
        await second.disconnect()


@pytest.mark.django_db(transaction=True, available_apps=["eventyay.base"])
def test_concurrent_activation_offers_once(event):
    item = event.announcements.create(text='Venue change')

    def activate():
        try:
            transition(event, item.pk, Announcement.States.ACTIVE)
        finally:
            connection.close()

    with patch('eventyay.base.services.event_announcements.publish') as publish:
        with ThreadPoolExecutor(max_workers=2) as pool:
            jobs = [pool.submit(activate) for _ in range(2)]
            for job in jobs:
                job.result(timeout=10)
        publish.assert_called_once_with(event.pk, str(item.pk))


def test_expiration_uses_local_timezone():
    with override('Europe/Berlin'):
        form = AnnouncementForm({'text': 'Late start', 'show_until': '2027-01-15T09:00'})
        assert form.is_valid(), form.errors
        assert form.cleaned_data['show_until'].utcoffset() == timedelta(hours=1)
        ambiguous = AnnouncementForm({'text': 'Late start', 'show_until': '2027-10-31T02:30'})
        assert not ambiguous.is_valid()
        assert 'show_until' in ambiguous.errors


def test_claim_checks_account_and_ticket_then_deduplicates(event, user, settings):
    settings.CACHES = {'default': {
        'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
        'LOCATION': 'announcement-claim-test',
    }}
    event.settings.set('announcements_enabled', True)
    item = event.announcements.create(text='Venue change', state=Announcement.States.ACTIVE)
    deadline = (now() + timedelta(seconds=30)).timestamp()
    args = (event.pk, str(item.pk), user.pk, deadline)
    assert not claim_notification(*args)
    with scope(event=event, organizer=event.organizer):
        product = Product.objects.create(event=event, name='Ticket', default_price=25, admission=True)
        order = Order.objects.create(
            event=event, status=Order.STATUS_PAID, email=user.email, total=25, locale='en',
        )
        ticket = OrderPosition.objects.create(order=order, product=product, price=25)
        user.notifications_send = False
        user.save(update_fields=['notifications_send'])
        assert not claim_notification(*args)
        user.notifications_send = True
        user.save(update_fields=['notifications_send'])
        assert not claim_notification(*args[:3], now().timestamp() - 1)
        assert claim_notification(*args)
        assert not claim_notification(*args)
        ticket.canceled = True
        ticket.save(update_fields=['canceled'])
        second = event.announcements.create(text='Another announcement', state=Announcement.States.ACTIVE)
        assert not claim_notification(event.pk, str(second.pk), user.pk, deadline)


def test_public_mount_uses_custom_origin_and_can_be_reused_by_plugins(event, settings):
    settings.ALLOWED_HOSTS = ['event.example']
    request = RequestFactory().get('/', HTTP_HOST='event.example', secure=True)
    context = {'event': event, 'request': request}
    assert 'data-event-announcements' not in render_to_string(
        'common/video_announcements.html', context,
    )

    event.settings.set('announcements_enabled', True)
    html = render_to_string('common/video_announcements.html', context)
    assert f'data-event-announcements="{event.pk}"' in html
    assert 'event-announcements.js' in html
    token = html.split('data-subscription="', 1)[1].split('"', 1)[0]
    assert signing.loads(token, salt=SUBSCRIPTION_SALT) == [str(event.pk), 'event.example', None]


@pytest.mark.django_db(transaction=True, available_apps=['eventyay.base'])
def test_concurrent_notification_claims_have_one_winner(event, settings):
    (user,) = User.objects.bulk_create([User(email='concurrent-claim@example.test')])
    settings.CACHES = {'default': {
        'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
        'LOCATION': 'announcement-concurrent-claim',
    }}
    event.settings.set('announcements_enabled', True)
    item = event.announcements.create(text='Venue change', state=Announcement.States.ACTIVE)
    deadline = (now() + timedelta(seconds=30)).timestamp()
    barrier = Barrier(2)

    def check_ticket(*args):
        barrier.wait(timeout=5)
        return True

    def claim():
        try:
            return claim_notification(event.pk, str(item.pk), user.pk, deadline)
        finally:
            connection.close()

    with patch('eventyay.base.services.event_announcements.has_ticket', side_effect=check_ticket):
        with ThreadPoolExecutor(max_workers=2) as pool:
            claims = [pool.submit(claim) for _ in range(2)]
            assert sorted(result.result(timeout=10) for result in claims) == [False, True]
