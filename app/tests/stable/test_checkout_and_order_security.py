import gc
import time
import uuid
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest
from celery.exceptions import TimeoutError as CeleryTimeoutError
from django.conf import settings as django_settings
from django.contrib.auth import login, logout
from django.core.cache import cache, caches
from django.core.cache.backends.locmem import LocMemCache
from django.db import connection, transaction
from django.contrib.sessions.backends.cache import SessionStore
from django.test import Client, RequestFactory
from django.test.utils import CaptureQueriesContext
from django.utils.timezone import now
from django_scopes import scope
from rest_framework.exceptions import ValidationError

from eventyay.api.serializers.order import OrderCreateSerializer
from eventyay.base.models import CartPosition, Event, Invoice, Order, Organizer, Product, ProductAddOn, Quota, Voucher
from eventyay.base.payment import GiftCardPayment
from eventyay.base.services.cart import set_cart_addons
from eventyay.base.services.invoices import generate_invoice
from eventyay.base.services.orders import perform_order
from eventyay.helpers.security import (
    CHECKOUT_TASK_OWNER_ROTATION_GRACE,
    CHECKOUT_TASK_OWNER_SESSION_KEY,
    checkout_task_owner,
)
from eventyay.presale.views import checkout
from eventyay.presale.views.cart import generate_cart_id


pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def site(settings, allow_all_entitlements):
    settings.SITE_URL = 'https://testserver'
    settings.SITE_NETLOC = 'testserver'
    settings.CACHES = {
        **settings.CACHES,
        'default': {
            'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
            'LOCATION': 'checkout-order-security',
        },
    }
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def event_scope(event):
    with scope(event=event, organizer=event.organizer):
        yield


@pytest.fixture
def ticket(event, event_scope):
    event.tickets_published = True
    event.save(update_fields=['tickets_published'])
    event.settings.set('require_registered_account_for_tickets', False)
    event.settings.set('order_email_asked', True)
    event.settings.set('order_email_required', True)
    event.settings.set('order_email_asked_twice', False)
    product = Product.objects.create(event=event, name='Pass', default_price=Decimal('0.00'), admission=True)
    Quota.objects.create(event=event, name='Passes', size=10).products.add(product)
    return product


@pytest.fixture
def shop(event):
    return f'/{event.organizer.slug}/{event.slug}/'


class PendingTask:
    state = 'PENDING'
    info = None

    def __init__(self, task, args, kwargs):
        self.id = str(uuid.uuid4())
        self.task = task
        self.args = args
        self.kwargs = kwargs
        self.done = False

    def finish(self):
        self.info = self.task.apply(args=self.args, kwargs=self.kwargs).get()
        self.done = True

    def ready(self):
        return self.done

    def successful(self):
        return self.done

    def get(self, timeout=None, propagate=True):
        if not self.done:
            raise CeleryTimeoutError()
        return self.info


@pytest.fixture
def tasks(settings, mocker):
    settings.HAS_CELERY = True
    task_cache = LocMemCache('checkout-security', {})
    task_cache.clear()
    mocker.patch('eventyay.presale.views.checkout.cache', task_cache)
    started = {}

    def enqueue(task):
        def apply_async(args=(), kwargs=None, **options):
            pending = PendingTask(task, args, kwargs or {})
            if options.get('task_id'):
                pending.id = options['task_id']
            started[pending.id] = pending
            return pending

        return apply_async

    for task in (perform_order, set_cart_addons):
        mocker.patch.object(task, 'apply_async', side_effect=enqueue(task))
    mocker.patch('eventyay.base.views.tasks.AsyncResult', side_effect=started.__getitem__)
    return started


def add_to_cart(client, shop, ticket):
    assert client.post(f'{shop}cart/add', {f'item_{ticket.pk}': '1'}, secure=True).status_code == 302


def fill_checkout(client, shop, ticket):
    add_to_cart(client, shop, ticket)
    response = client.post(f'{shop}checkout/questions/', {'email': 'buyer@example.com'}, secure=True)
    assert response.status_code == 302
    assert urlsplit(response.url).path == f'{shop}checkout/confirm/'


def start_confirmation(client, shop, ticket):
    fill_checkout(client, shop, ticket)
    response = client.post(f'{shop}checkout/confirm/', secure=True)
    assert response.status_code == 302
    assert response.url.startswith(f'{shop}checkout/confirm/?async_id=')
    return response.url


def location(response):
    assert response.status_code == 302
    return urlsplit(response.url).path


def test_confirmation_poll_survives_session_key_rotation(client, event, shop, ticket, tasks, user):
    poll_url = start_confirmation(client, shop, ticket)
    (task,) = tasks.values()
    assert CHECKOUT_TASK_OWNER_SESSION_KEY in client.session
    client.force_login(user)

    task.finish()
    with scope(event=event, organizer=event.organizer):
        order = event.orders.get()
    order_path = f'{shop}order/{order.code}/{order.secret}/'
    assert location(client.get(poll_url, secure=True)) == order_path


def test_checkout_task_owner_survives_overlapping_session_writes():
    session = SessionStore()
    session['marker'] = 'kept'
    session.save()
    overlapping = SessionStore(session.session_key)
    overlapping['last_seen'] = 1

    req = RequestFactory().get('/')
    req.session = session
    owner = checkout_task_owner(req)
    overlapping.save()

    req2 = RequestFactory().get('/')
    req2.session = SessionStore(session.session_key)
    assert checkout_task_owner(req2) == owner


def test_two_unknown_session_cookies_get_distinct_task_owners(settings, event):
    settings.SESSION_ENGINE = 'django.contrib.sessions.backends.cache'
    settings.HAS_CELERY = True
    sessions = []
    owners = []
    for key in ('dead-cookie-1', 'dead-cookie-2'):
        session = SessionStore(key)
        req = RequestFactory().post('/checkout/confirm/?ajax=1')
        req.session = session
        req.COOKIES = {django_settings.SESSION_COOKIE_NAME: key}
        owners.append(checkout_task_owner(req))
        sessions.append(session)

    assert owners[0] and owners[1] and owners[0] != owners[1]

    task_id = str(uuid.uuid4())
    register_req = RequestFactory().post('/checkout/confirm/?ajax=1')
    register_req.session = sessions[0]
    register_req.event = event
    checkout.remember_checkout_task(register_req, '', 'confirm', task_id)
    poll_req = RequestFactory().get(f'/checkout/confirm/?async_id={task_id}&ajax=1')
    poll_req.session = sessions[1]
    poll_req.event = event
    poll_req.COOKIES = {django_settings.SESSION_COOKIE_NAME: 'dead-cookie-2'}
    assert not checkout.is_checkout_task(poll_req, '', 'confirm')


def test_logout_revokes_cookie_owner_recovery(user, event, settings):
    settings.HAS_CELERY = True
    session = SessionStore()
    session.create()
    old_key = session.session_key
    req = RequestFactory().get('/')
    req.session = session
    req.user = user
    req.COOKIES = {django_settings.SESSION_COOKIE_NAME: old_key}
    req.event = event
    owner = checkout_task_owner(req)
    task_id = str(uuid.uuid4())
    checkout.remember_checkout_task(req, '', 'confirm', task_id)

    logout(req)
    gc.collect()

    recovered = SessionStore()
    recovered.create()
    poll_req = RequestFactory().get(f'/checkout/confirm/?async_id={task_id}&ajax=1')
    poll_req.session = recovered
    poll_req.event = event
    poll_req.COOKIES = {django_settings.SESSION_COOKIE_NAME: old_key}
    assert checkout_task_owner(poll_req) != owner
    assert not checkout.is_checkout_task(poll_req, '', 'confirm')


def test_login_keeps_rotated_session_and_limits_old_cookie_recovery(user, event, settings):
    settings.HAS_CELERY = True
    session = SessionStore()
    session.create()
    old_key = session.session_key
    req = RequestFactory().get('/')
    req.session = session
    req.COOKIES = {django_settings.SESSION_COOKIE_NAME: old_key}
    req.event = event
    owner = checkout_task_owner(req)
    task_id = str(uuid.uuid4())
    checkout.remember_checkout_task(req, '', 'confirm', task_id)

    login(req, user, backend='django.contrib.auth.backends.ModelBackend')
    gc.collect()
    poll_after_login = RequestFactory().get(f'/checkout/confirm/?async_id={task_id}&ajax=1')
    poll_after_login.session = req.session
    poll_after_login.event = event
    poll_after_login.COOKIES = {django_settings.SESSION_COOKIE_NAME: old_key}
    assert checkout_task_owner(poll_after_login) == owner
    assert checkout.is_checkout_task(poll_after_login, '', 'confirm')

    cache_key = caches['default'].make_key(f'checkout_task_owner:{old_key}')
    expires_at = caches['default']._expire_info[cache_key]
    assert expires_at - time.time() <= CHECKOUT_TASK_OWNER_ROTATION_GRACE

    inflight = SessionStore()
    inflight_req = RequestFactory().get(f'/checkout/confirm/?async_id={task_id}&ajax=1')
    inflight_req.session = inflight
    inflight_req.event = event
    inflight_req.COOKIES = {django_settings.SESSION_COOKIE_NAME: old_key}
    assert checkout_task_owner(inflight_req) == owner
    assert checkout.is_checkout_task(inflight_req, '', 'confirm')
    assert CHECKOUT_TASK_OWNER_SESSION_KEY not in inflight

    cache.delete(f'checkout_task_owner:{old_key}')
    assert checkout_task_owner(inflight_req) != owner
    assert not checkout.is_checkout_task(inflight_req, '', 'confirm')
    assert checkout.is_checkout_task(poll_after_login, '', 'confirm')


def test_genuine_confirmation_poll_reaches_order(client, event, shop, ticket, tasks):
    poll_url = start_confirmation(client, shop, ticket)
    (task,) = tasks.values()

    response = client.get(poll_url, secure=True)
    assert response.status_code == 200
    assert 'pretixpresale/waiting.html' in [t.name for t in response.templates]

    # Prior steps no longer look complete, as happens once the order consumes checkout data.
    session = client.session
    session['carts'][session[f'current_cart_event_{event.pk}']].pop('email')
    session.save()
    assert client.get(f'{poll_url}&ajax=1', secure=True).json()['ready'] is False

    task.finish()
    with scope(event=event, organizer=event.organizer):
        assert not CartPosition.objects.filter(event=event).exists()
        order = event.orders.get()
    order_path = f'{shop}order/{order.code}/{order.secret}/'
    assert urlsplit(client.get(f'{poll_url}&ajax=1', secure=True).json()['redirect']).path == order_path
    # The binding survives the cart reset that follows a successful order.
    assert location(client.get(poll_url, secure=True)) == order_path


def test_genuine_ajax_confirmation_poll(client, event, shop, ticket, tasks):
    fill_checkout(client, shop, ticket)
    data = client.post(f'{shop}checkout/confirm/', {'ajax': '1'}, secure=True).json()
    assert data['ready'] is False
    assert client.get(data['check_url'], secure=True).json()['ready'] is False

    tasks[data['async_id']].finish()
    result = client.get(data['check_url'], secure=True).json()
    assert result['success'] is True
    with scope(event=event, organizer=event.organizer):
        assert event.orders.get().secret in result['redirect']


def test_genuine_widget_confirmation_poll(client, event, shop, ticket, tasks):
    widget_shop = f'{shop}widget/abcdefghij123456/'
    poll_url = start_confirmation(client, widget_shop, ticket)
    assert client.get(poll_url, secure=True).status_code == 200

    # The same task ID is not accepted for another cart namespace in the same session.
    assert location(client.get(poll_url.replace(widget_shop, shop), secure=True)) == shop


@pytest.mark.parametrize('async_id', ['', ' ', 'fake', '0b6f3c1e-8a4d-4f7e-9c2b-5d1a7e3f9b60', 'x' * 65])
def test_unknown_async_id_does_not_skip_checks(client, shop, ticket, tasks, async_id):
    poll_url = f'{shop}checkout/confirm/?async_id={async_id}'
    assert location(client.get(poll_url, secure=True)) == shop

    add_to_cart(client, shop, ticket)
    assert location(client.get(poll_url, secure=True)) == f'{shop}checkout/questions/'


def test_unknown_async_id_is_not_polled_after_completed_steps(client, shop, ticket, tasks):
    fill_checkout(client, shop, ticket)
    poll_url = f'{shop}checkout/confirm/?async_id={uuid.uuid4()}'
    response = client.get(poll_url, secure=True)
    assert location(response) == f'{shop}checkout/confirm/'
    assert 'async_id' not in response.url

    result = client.get(f'{poll_url}&ajax=1', secure=True).json()
    assert result['ready'] is True and result['success'] is False
    assert urlsplit(result['redirect']).path == f'{shop}checkout/confirm/'


def test_expired_async_id_does_not_skip_checks(client, shop, ticket, tasks):
    poll_url = start_confirmation(client, shop, ticket)
    (task,) = tasks.values()
    task.finish()
    checkout.cache.clear()
    assert location(client.get(poll_url, secure=True)) == shop


def test_foreign_async_id_is_rejected(client, shop, ticket, tasks):
    poll_url = start_confirmation(client, shop, ticket)
    (task,) = tasks.values()
    task.finish()

    other = Client()
    assert location(other.get(poll_url, secure=True)) == shop
    fill_checkout(other, shop, ticket)
    assert location(other.get(poll_url, secure=True)) == f'{shop}checkout/confirm/'


def test_async_id_is_bound_to_its_step(client, event, shop, ticket, tasks):
    category = event.categories.create(name='Extras', is_addon=True)
    ProductAddOn.objects.create(base_product=ticket, addon_category=category, min_count=0, max_count=1)
    add_to_cart(client, shop, ticket)
    response = client.post(f'{shop}checkout/addons/', secure=True)
    assert location(response) == f'{shop}checkout/addons/'
    (task,) = tasks.values()
    assert client.get(response.url, secure=True).status_code == 200

    for step in ('confirm', 'payment'):
        assert location(client.get(f'{shop}checkout/{step}/?async_id={task.id}', secure=True)) == (
            f'{shop}checkout/questions/'
        )


def test_async_id_on_non_async_step_with_empty_cart(client, shop, ticket, tasks):
    assert location(client.get(f'{shop}checkout/questions/?async_id=fake', secure=True)) == shop


def test_generate_cart_id_omits_raw_session_key(db):
    request = SimpleNamespace(session=SimpleNamespace(session_key='rawsecretsession', create=lambda: None))
    cart_id = generate_cart_id(request=request)
    assert 'rawsecretsession' not in cart_id and '@' not in cart_id and len(cart_id) == 48


@pytest.fixture
def own_card(organizer):
    return organizer.issued_gift_cards.create(secret='OWNCARD1', currency='USD')


@pytest.fixture
def foreign_card(db):
    other = Organizer.objects.create(name='Other Organizer', slug='otherorg')
    return other.issued_gift_cards.create(secret='FOREIGN1', currency='USD')


def make_order(event, status=Order.STATUS_PENDING, total=Decimal('10.00')):
    return Order.objects.create(
        event=event, status=status, total=total, datetime=now(), expires=now() + timedelta(days=10), locale='en'
    )


@pytest.fixture
def order(event, event_scope):
    return make_order(event)


@pytest.fixture
def api_orders(event):
    return f'/api/v1/organizers/{event.organizer.slug}/events/{event.slug}/orders/'


def post_json(client, url, data):
    return client.post(url, data, content_type='application/json')


def test_giftcard_details_only_expose_accepted_cards(event, order, own_card, foreign_card):
    provider = GiftCardPayment(event)
    payment = order.payments.create(provider='giftcard', amount=5)
    payment.info_data = {'gift_card': own_card.pk}
    assert provider.api_payment_details(payment)['gift_card']['secret'] == own_card.secret

    for card_id in (foreign_card.pk, 'not-a-number', 1.5, None):
        payment.info_data = {'gift_card': card_id}
        assert provider.api_payment_details(payment) == {}
        assert provider.payment_control_render(None, payment) == ''
        assert provider.refund_control_render(None, payment) == ''


def create_payment(client, api_orders, order, **data):
    return post_json(client, f'{api_orders}{order.pk}/payments/', {'state': 'pending', 'amount': '5.00', **data})


def test_api_payment_accepts_own_gift_card(organizer_client, api_orders, order, own_card):
    response = create_payment(organizer_client, api_orders, order, provider='giftcard', info={'gift_card': own_card.pk})
    assert response.status_code == 201
    assert response.json()['details']['gift_card']['secret'] == own_card.secret
    assert create_payment(organizer_client, api_orders, order, provider='giftcard').status_code == 201


def test_api_payment_rejects_invalid_gift_card_info(organizer_client, api_orders, order, foreign_card):
    for info in (
        {'gift_card': foreign_card.pk},
        {'gift_card': 'abc'},
        {'gift_card': [1]},
        {'gift_card': 1.5},
        {'gift_card': '²'},
        {'gift_card': 0},
        {'gift_card': 2**63},
        {'gift_card': '1' * 20},
        [],
        'text',
        7,
    ):
        response = create_payment(organizer_client, api_orders, order, provider='giftcard', info=info)
        assert response.status_code == 400, info
        assert 'info' in response.json()
    assert not order.payments.exists()


def test_api_payment_leaves_other_providers_alone(organizer_client, api_orders, order, foreign_card):
    info = {'gift_card': foreign_card.pk}
    assert create_payment(organizer_client, api_orders, order, provider='manual', info=info).status_code == 201
    assert order.payments.get().info_data == info


def test_api_order_validates_gift_card_payment_info(organizer_client, api_orders, ticket, own_card, foreign_card):
    def create(info):
        return post_json(
            organizer_client,
            api_orders,
            {
                'email': 'buyer@example.com',
                'payment_provider': 'giftcard',
                'payment_info': info,
                'positions': [{'product': ticket.pk, 'price': '10.00'}],
            },
        )

    for info in ({'gift_card': foreign_card.pk}, {'gift_card': 1.5}, {'gift_card': '1' * 20}, []):
        response = create(info)
        assert response.status_code == 400
        assert 'payment_info' in response.json()
    assert create({'gift_card': own_card.pk}).status_code == 201


@pytest.fixture
def voucher(event, ticket):
    return Voucher.objects.create(event=event, code='LIMITED', product=ticket, max_usages=2)


def validated_order(event, ticket, voucher, count=1, simulate=False):
    serializer = OrderCreateSerializer(
        data={
            'email': 'buyer@example.com',
            'simulate': simulate,
            'positions': [{'product': ticket.pk, 'voucher': voucher.code} for _ in range(count)],
        },
        context={'event': event},
    )
    assert serializer.is_valid(), serializer.errors
    return serializer


def save_order(serializer):
    with transaction.atomic():
        return serializer.save()


def test_api_order_counts_repeated_voucher_use(event, ticket, voucher):
    with pytest.raises(ValidationError):
        save_order(validated_order(event, ticket, voucher, count=3))
    save_order(validated_order(event, ticket, voucher, count=2))
    voucher.refresh_from_db()
    assert voucher.redeemed == 2


def test_api_order_rechecks_voucher_redeemed_after_validation(event, ticket, voucher):
    serializer = validated_order(event, ticket, voucher)
    Voucher.objects.filter(pk=voucher.pk).update(redeemed=2)
    with pytest.raises(ValidationError) as exc:
        save_order(serializer)
    assert 'voucher' in exc.value.detail['positions'][0]
    voucher.refresh_from_db()
    assert voucher.redeemed == 2


@pytest.mark.parametrize('simulate', [False, True])
def test_api_order_rejects_voucher_deleted_after_validation(event, ticket, voucher, simulate):
    serializer = validated_order(event, ticket, voucher, simulate=simulate)
    Voucher.objects.filter(pk=voucher.pk).delete()
    with pytest.raises(ValidationError) as exc:
        save_order(serializer)
    assert 'voucher' in exc.value.detail['positions'][0]


def test_api_order_simulate_refreshes_vouchers_without_row_lock(event, ticket, voucher):
    order = validated_order(event, ticket, voucher, simulate=True).save()
    assert order.code == 'PREVIEW'
    voucher.refresh_from_db()
    assert voucher.redeemed == 0


def control_order_url(order):
    return f'/control/event/{order.event.organizer.slug}/{order.event.slug}/orders/{order.code}/'


@pytest.mark.parametrize('allowed', [False, True])
def test_offsetting_refund_requires_permission_on_target_event(organizer_client, team, event, order, allowed):
    order.status = Order.STATUS_PAID
    order.save()
    order.payments.create(provider='manual', amount=10, state='confirmed')
    target_event = Event.objects.create(
        organizer=event.organizer, name='Target', slug='target', date_from=now(), currency='USD'
    )
    target = make_order(target_event, total=Decimal('5.00'))
    team.all_events = False
    team.save()
    team.limit_events.add(*([event, target_event] if allowed else [event]))

    url = f'{control_order_url(order)}refund'
    data = {'start-mode': 'partial', 'start-partial_amount': '5.00', 'start-action': 'do_nothing'}
    preview = organizer_client.post(url, data)
    organizer_client.post(
        url,
        {
            **data,
            'perform': 'on',
            'refund_revision': preview.context['refund_revision'],
            'refund-offsetting': '5.00',
            'order-offsetting': target.code,
        },
    )

    target.refresh_from_db()
    if allowed:
        assert order.refunds.get().provider == 'offsetting'
        assert target.payments.get().provider == 'offsetting'
        assert target.status == Order.STATUS_PAID
    else:
        assert not order.refunds.exists()
        assert not target.payments.exists()
        assert target.status == Order.STATUS_PENDING


def test_invoice_creation_locks_order_and_creates_one_invoice(organizer_client, event, order, mocker):
    event.settings.set('invoice_generate', 'admin')
    outer_depth = len(connection.atomic_blocks)
    depths = []

    def tracked_generate(locked_order):
        depths.append(len(connection.atomic_blocks))
        return generate_invoice(locked_order, trigger_pdf=False)

    mocker.patch('eventyay.control.views.orders.generate_invoice', side_effect=tracked_generate)
    url = f'{control_order_url(order)}invoice'

    with CaptureQueriesContext(connection) as queries:
        assert organizer_client.post(url).status_code == 302
    sql = [q['sql'] for q in queries.captured_queries]
    lock = next(i for i, q in enumerate(sql) if f'FROM "{Order._meta.db_table}"' in q and 'FOR UPDATE' in q)
    invoice_checks = [i for i, q in enumerate(sql) if f'FROM "{Invoice._meta.db_table}"' in q]
    assert invoice_checks and lock < invoice_checks[0]

    assert organizer_client.post(url).status_code == 302
    assert order.invoices.count() == 1
    assert len(depths) == 1 and depths[0] > outer_depth


def test_api_invoice_creation_locks_order(organizer_client, event, order, api_orders):
    event.settings.set('invoice_generate', 'admin')
    url = f'{api_orders}{order.code}/create_invoice/'
    with CaptureQueriesContext(connection) as queries:
        assert organizer_client.post(url).status_code == 201
    sql = [q['sql'] for q in queries.captured_queries]
    lock = next(i for i, q in enumerate(sql) if f'FROM "{Order._meta.db_table}"' in q and 'FOR UPDATE' in q)
    invoice_checks = [i for i, q in enumerate(sql) if f'FROM "{Invoice._meta.db_table}"' in q]
    assert invoice_checks and lock < invoice_checks[0]
    assert organizer_client.post(url).status_code == 400
    assert order.invoices.count() == 1


def test_invoice_reissue_locks_order(organizer_client, event, order):
    event.settings.set('invoice_generate', 'admin')
    with scope(event=event, organizer=event.organizer):
        invoice = generate_invoice(order, trigger_pdf=False)
    url = f'{control_order_url(order)}invoices/{invoice.pk}/reissue'
    with CaptureQueriesContext(connection) as queries:
        assert organizer_client.post(url).status_code == 302
    sql = [q['sql'] for q in queries.captured_queries]
    lock = next(i for i, q in enumerate(sql) if f'FROM "{Order._meta.db_table}"' in q and 'FOR UPDATE' in q)
    invoice_checks = [i for i, q in enumerate(sql) if f'FROM "{Invoice._meta.db_table}"' in q]
    assert invoice_checks and lock < invoice_checks[0]
    assert order.invoices.count() == 3
