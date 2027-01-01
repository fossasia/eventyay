import gc
import time
import uuid
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlparse

import pytest
from bs4 import BeautifulSoup
from celery.exceptions import TimeoutError as CeleryTimeoutError
from django import forms
from django.conf import settings
from django.contrib.auth import login, logout
from django.contrib.auth.models import AnonymousUser
from django.contrib.messages.storage.fallback import FallbackStorage
from django.contrib.sessions.backends.cache import SessionStore
from django.core.cache import cache, caches
from django.core.cache.backends.locmem import LocMemCache
from django.core.exceptions import PermissionDenied
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, RequestFactory
from django.urls import reverse
from django.utils.timezone import now
from django_scopes import scope
from rest_framework import status
from rest_framework.test import APIClient

from eventyay.api.views.exporters import EventExportersViewSet
from eventyay.base.models import CachedFile, Order, OrderPosition, Product, Quota
from eventyay.base.services.cart import add_products_to_cart
from eventyay.base.services.export import export
from eventyay.base.services.orders import perform_order
from eventyay.base.models.admin_mail import AdminEmailQueue, AdminRecipientGroup
from eventyay.base.models.auth import StaffSession
from eventyay.base.services.orders import cancel_order
from eventyay.base.services.waitinglist import assign_automatically
from eventyay.base.views.tasks import AsyncAction, AsyncFormView, AsyncMixin
from eventyay.helpers.security import (
    CHECKOUT_TASK_OWNER_ROTATION_GRACE,
    CHECKOUT_TASK_OWNER_SESSION_KEY,
    checkout_task_owner,
)
from eventyay.control.forms import CachedFileInput
from eventyay.plugins.sendmail.models import ComposingFor, EmailQueue


@pytest.fixture(autouse=True)
def isolated_storage(settings, tmp_path):
    settings.CACHES = {
        **settings.CACHES,
        'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache', 'LOCATION': 'async-task-security'},
    }
    settings.MEDIA_ROOT = str(tmp_path)
    settings.SITE_URL = 'https://testserver'
    settings.SITE_NETLOC = 'testserver'
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def task_result(settings, mocker):
    settings.HAS_CELERY = True
    result = MagicMock(id=str(uuid.uuid4()), info=3, state='PENDING')
    result.ready.return_value = False
    result.successful.return_value = True

    def apply_async(*args, **kwargs):
        if kwargs.get('task_id'):
            result.id = kwargs['task_id']
        return result

    mocker.patch.object(assign_automatically, 'apply_async', side_effect=apply_async)
    mocker.patch('eventyay.base.views.tasks.AsyncResult', return_value=result)
    return result


class SampleAsyncFormView(AsyncFormView):
    form_class = forms.Form
    success_url = '/done/'


def make_request(request, session):
    request.session = session
    request.user = AnonymousUser()
    request._messages = FallbackStorage(request)
    return request


def make_action(request):
    action = AsyncAction()
    action.task = assign_automatically
    action.request = request
    action.success_url = '/done/'
    return action


def start_task(session):
    make_action(make_request(RequestFactory().post('/task/?ajax=1'), session)).do()


def poll_task(session, task_id):
    request = make_request(RequestFactory().get('/task/', {'async_id': task_id, 'ajax': 1}), session)
    return make_action(request).get_result(request)


def event_url(name, event):
    return reverse(name, kwargs={'event': event.slug, 'organizer': event.organizer.slug})


def login_client(user, staff=False):
    client = Client()
    client.force_login(user)
    if staff:
        StaffSession.objects.create(user=user, session_key=client.session.session_key)
    return client


def test_async_task_poll_rejects_unbound_and_malformed_ids():
    rf = RequestFactory()
    mixin = AsyncMixin()
    session = SessionStore()
    session.create()
    for q in ('12345678-1234-1234-1234-1234567890ab', 'bad!!id'):
        req = rf.get(f'/task/?async_id={q}')
        req.session = session
        mixin.request = req
        with pytest.raises(PermissionDenied):
            mixin.get_result(req)


@pytest.mark.django_db
def test_started_task_can_only_be_polled_by_its_session(organizer_client, user, event, task_result):
    url = event_url('control:event.orders.waitinglist.auto', event)

    started = organizer_client.post(f'{url}?ajax=1').json()
    assert started['async_id'] == task_result.id
    assert started['ready'] is False

    task_result.ready.return_value = True
    assert login_client(user).get(started['check_url']).status_code == 403

    polled = organizer_client.get(started['check_url'])
    assert polled.status_code == 200
    assert polled.json()['success'] is True


def honor_task_id(result):
    def apply_async(*args, **kwargs):
        if kwargs.get('task_id'):
            result.id = kwargs['task_id']
        return result

    return apply_async


def test_task_started_by_async_form_view_is_bound_to_session(task_result, mocker):
    mocker.patch.object(SampleAsyncFormView.async_execute, 'apply_async', side_effect=honor_task_id(task_result))
    view = SampleAsyncFormView()
    view.request = make_request(RequestFactory().post('/task/?ajax=1'), SessionStore())
    view.kwargs = {}
    view.form_valid(view.get_form())

    assert poll_task(SessionStore(view.request.session.session_key), task_result.id).status_code == 200
    other = SessionStore()
    other.create()
    with pytest.raises(PermissionDenied):
        poll_task(other, task_result.id)


def test_task_ownership_survives_overlapping_session_writes(task_result):
    session = SessionStore()
    session['started'] = True
    session.save()
    overlapping = SessionStore(session.session_key)
    overlapping['last_seen'] = 1

    start_task(SessionStore(session.session_key))
    overlapping.save()

    assert poll_task(SessionStore(session.session_key), task_result.id).status_code == 200


def test_task_ownership_survives_session_key_rotation(task_result):
    session = SessionStore()
    session.create()
    req = make_request(RequestFactory().post('/task/?ajax=1'), session)
    owner = checkout_task_owner(req)
    start_task(session)

    session.cycle_key()
    assert session[CHECKOUT_TASK_OWNER_SESSION_KEY] == owner
    assert poll_task(session, task_result.id).status_code == 200


@pytest.mark.django_db
def test_two_unknown_session_cookies_get_distinct_task_owners(task_result, settings):
    settings.SESSION_ENGINE = 'django.contrib.sessions.backends.cache'
    sessions = []
    owners = []
    for key in ('dead-cookie-1', 'dead-cookie-2'):
        session = SessionStore(key)
        req = RequestFactory().get('/')
        req.session = session
        req.COOKIES = {settings.SESSION_COOKIE_NAME: key}
        owners.append(checkout_task_owner(req))
        sessions.append(session)
    assert owners[0] and owners[1] and owners[0] != owners[1]

    start_task(sessions[0])
    with pytest.raises(PermissionDenied):
        poll_task(sessions[1], task_result.id)


def test_owner_recovered_from_cookie_after_session_rotation(task_result):
    session = SessionStore()
    session.create()
    old_key = session.session_key
    owner = checkout_task_owner(make_request(RequestFactory().get('/'), session))
    start_task(session)

    session.cycle_key()
    fresh = SessionStore(session_key=session.session_key)
    req = RequestFactory().get('/')
    req.session = fresh
    req.COOKIES = {settings.SESSION_COOKIE_NAME: old_key}
    assert checkout_task_owner(req) == owner
    assert poll_task(fresh, task_result.id).status_code == 200


@pytest.mark.django_db
def test_logout_revokes_cookie_owner_recovery(user, task_result):
    session = SessionStore()
    session.create()
    old_key = session.session_key
    request = make_request(RequestFactory().get('/'), session)
    request.user = user
    request.COOKIES = {settings.SESSION_COOKIE_NAME: old_key}
    owner = checkout_task_owner(request)
    start_task(session)

    logout(request)
    gc.collect()

    recovered = SessionStore()
    recovered.create()
    recovered_req = RequestFactory().get('/')
    recovered_req.session = recovered
    recovered_req.COOKIES = {settings.SESSION_COOKIE_NAME: old_key}
    assert checkout_task_owner(recovered_req) != owner
    with pytest.raises(PermissionDenied):
        poll_task(recovered, task_result.id)


@pytest.mark.django_db
def test_login_keeps_rotated_session_and_limits_old_cookie_recovery(user, task_result):
    session = SessionStore()
    session.create()
    old_key = session.session_key
    request = make_request(RequestFactory().get('/'), session)
    request.COOKIES = {settings.SESSION_COOKIE_NAME: old_key}
    owner = checkout_task_owner(request)
    start_task(session)

    login(request, user, backend='django.contrib.auth.backends.ModelBackend')
    gc.collect()
    request.COOKIES = {settings.SESSION_COOKIE_NAME: old_key}
    assert checkout_task_owner(request) == owner
    assert poll_task(request.session, task_result.id).status_code == 200

    cache_key = caches['default'].make_key(f'checkout_task_owner:{old_key}')
    expires_at = caches['default']._expire_info[cache_key]
    assert expires_at - time.time() <= CHECKOUT_TASK_OWNER_ROTATION_GRACE

    inflight = SessionStore()
    inflight_req = RequestFactory().get('/')
    inflight_req.session = inflight
    inflight_req.COOKIES = {settings.SESSION_COOKIE_NAME: old_key}
    assert checkout_task_owner(inflight_req) == owner
    assert CHECKOUT_TASK_OWNER_SESSION_KEY not in inflight

    cache.delete(f'checkout_task_owner:{old_key}')
    assert checkout_task_owner(inflight_req) != owner
    with pytest.raises(PermissionDenied):
        poll_task(inflight, task_result.id)
    assert poll_task(request.session, task_result.id).status_code == 200

    post_login_file = make_cached_file(owner)
    assert post_login_file.is_allowed_for_session(checkout_task_owner(request))
    assert not post_login_file.is_allowed_for_session(checkout_task_owner(inflight_req))


@pytest.mark.django_db
def test_guest_without_session_can_poll_own_task(client, settings, event, paid_order, task_result, mocker):
    event.tickets_published = True
    event.save(update_fields=['tickets_published'])
    event.settings.set('require_registered_account_for_tickets', False)
    event.settings.set('cancel_allow_user', True)
    with scope(event=event, organizer=event.organizer):
        Order.objects.filter(pk=paid_order.pk).update(status=Order.STATUS_PENDING)
    mocker.patch.object(cancel_order, 'apply_async', side_effect=honor_task_id(task_result))
    url = f'/{event.organizer.slug}/{event.slug}/order/{paid_order.code}/{paid_order.secret}/cancel/do'

    started = client.post(url, secure=True)
    assert started.status_code == 302
    assert f'async_id={task_result.id}' in started.url
    assert settings.SESSION_COOKIE_NAME in started.cookies

    task_result.ready.return_value = True
    assert Client().get(started.url, secure=True).status_code == 403
    assert client.get(started.url, secure=True).status_code == 302


@pytest.mark.django_db
def test_widget_cart_async_poll_uses_real_cart_binding(event, allow_all_entitlements, mocker, settings):
    settings.HAS_CELERY = True
    with scope(event=event, organizer=event.organizer):
        event.tickets_published = True
        event.save(update_fields=['tickets_published'])
        event.settings.set('require_registered_account_for_tickets', False)
        product = Product.objects.create(event=event, name='Widget ticket', default_price=Decimal('10.00'))
        Quota.objects.create(event=event, name='Main', size=50).products.add(product)

    task_result = MagicMock(id=str(uuid.uuid4()))
    task_result.ready.return_value = True
    task_result.successful.return_value = True
    mocker.patch.object(add_products_to_cart, 'apply_async', side_effect=honor_task_id(task_result))
    mocker.patch('eventyay.base.views.tasks.AsyncResult', return_value=task_result)
    widget_cache = LocMemCache(f'widget-cart-async-{uuid.uuid4()}', {})
    mocker.patch('eventyay.presale.views.cart.widget_data_cache', widget_cache)

    cart_add = f'/{event.organizer.slug}/{event.slug}/widget/abcdefghij123456/cart/add?ajax=1'
    owner_client = Client()
    started = owner_client.post(cart_add, {f'item_{product.pk}': '1'}, secure=True)
    assert started.status_code == 200
    check_url = started.json()['check_url']
    parsed = urlparse(check_url)
    query = parse_qs(parsed.query)
    async_id = query['async_id'][0]
    cart_id = query['take_cart_id'][0]
    assert widget_cache.get(f'cart_async_task_{async_id}') == cart_id
    assert owner_client.get(check_url, secure=True).json()['success'] is True

    bare_poll = f'{parsed.path}?async_id={async_id}&ajax=1'
    assert Client().get(bare_poll, secure=True).status_code == 403
    assert Client().get(f'{bare_poll}&take_cart_id=wrong-cart-id', secure=True).status_code == 403
    widget_poll = Client().get(check_url, secure=True)
    assert widget_poll.status_code == 200
    assert widget_poll.json()['success'] is True


@patch('eventyay.api.views.exporters.get_object_or_404')
def test_api_export_download_enforces_principal_event_and_asyncid_scope(mock_get):
    def make_view(uid, eid):
        v = EventExportersViewSet()
        v.request = SimpleNamespace(
            user=SimpleNamespace(is_authenticated=True, pk=uid),
            auth=None,
            event=SimpleNamespace(pk=eid),
            organizer=SimpleNamespace(pk=1),
        )
        return v

    owner = make_view(1, 10)
    mock_get.return_value = MagicMock(session_key=f'{owner._get_export_session_key()}:task-a', file=MagicMock())
    assert (
        make_view(2, 10).download(cfid='00000000-0000-0000-0000-000000000001', asyncid='task-a').status_code
        == status.HTTP_410_GONE
    )
    assert (
        make_view(1, 20).download(cfid='00000000-0000-0000-0000-000000000001', asyncid='task-a').status_code
        == status.HTTP_410_GONE
    )
    assert (
        make_view(1, 10).download(cfid='00000000-0000-0000-0000-000000000001', asyncid='task-other').status_code
        == status.HTTP_410_GONE
    )
    assert (
        make_view(1, 10).download(cfid='00000000-0000-0000-0000-000000000001', asyncid='é').status_code
        == status.HTTP_410_GONE
    )


def make_cached_file(session_key):
    cf = CachedFile.objects.create(
        date=now(),
        expires=now() + timedelta(days=1),
        filename='agenda.txt',
        type='text/plain',
        web_download=True,
        session_key=session_key,
    )
    cf.file.save('agenda.txt', ContentFile(b'agenda'))
    return cf


def download_url(cf):
    return reverse('cachedfile.download', kwargs={'id': cf.pk})


def rendered_attachment(response):
    assert response.status_code == 200
    soup = BeautifulSoup(response.content, 'html.parser')
    hidden = soup.select_one('input[name="attachment-cachedfile"]')
    assert hidden is not None
    return hidden['value'], soup.select_one('a.thumbnailed-file-link')['href']


def upload():
    return SimpleUploadedFile('agenda.txt', b'agenda', content_type='text/plain')


def assert_downloadable(client, url):
    response = client.get(url)
    assert response.status_code == 200
    assert b''.join(response.streaming_content) == b'agenda'


@pytest.fixture
def paid_order(event, allow_all_entitlements):
    with scope(event=event, organizer=event.organizer):
        product = Product.objects.create(name='Ticket', event=event, default_price=13)
        order = Order.objects.create(
            event=event,
            status=Order.STATUS_PAID,
            expires=now() + timedelta(hours=1),
            total=13,
            code='ABCDE',
            email='buyer@example.org',
            datetime=now(),
            locale='en',
        )
        OrderPosition.objects.create(order=order, product=product, price=13)
    return order


COMPOSE_VIEWS = {
    'attendees': (
        'control:event.mail.send',
        {'recipients': 'orders', 'order_status': ['p'], 'subject_0': 'Hello', 'text_0': '<p>Welcome</p>'},
    ),
    'teams': ('control:event.mail.compose_teams', {'subject_0': 'Hello', 'message_0': '<p>Welcome</p>'}),
}


def queued_attachments(event):
    with scope(event=event):
        return [str(pk) for pk in EmailQueue.objects.filter(event=event).latest('created_at').attachments]


@pytest.mark.django_db
@pytest.mark.parametrize('session_key', [None, '', 'another-session'])
def test_cachedfile_download_requires_matching_principal(organizer_client, session_key):
    assert organizer_client.get(download_url(make_cached_file(session_key))).status_code == 404
    assert Client().get(download_url(make_cached_file(session_key))).status_code == 404
    req = RequestFactory().get('/')
    req.session = organizer_client.session
    owner = checkout_task_owner(req)
    assert_downloadable(organizer_client, download_url(make_cached_file(owner)))


@pytest.mark.django_db
def test_cachedfile_input_ignores_unbound_files():
    cf = make_cached_file(None)
    widget = CachedFileInput()
    assert widget.value_from_datadict({'f-cachedfile': str(cf.pk)}, {}, 'f') is None
    widget.session_key = 'sess-1'
    assert widget.value_from_datadict({'f-cachedfile': str(cf.pk)}, {}, 'f') is None


@pytest.mark.django_db
@pytest.mark.parametrize('composer', COMPOSE_VIEWS)
def test_compose_keeps_attachment_after_validation_error(organizer_client, user, event, paid_order, composer):
    name, data = COMPOSE_VIEWS[composer]
    url = event_url(name, event)

    invalid = organizer_client.post(url, {**data, 'test_email': 'invalid', 'attachment': upload()})
    assert 'test_email' in invalid.context['form'].errors
    file_id, link = rendered_attachment(invalid)
    assert_downloadable(organizer_client, link)

    resubmitted = {**data, 'attachment-cachedfile': file_id}
    invalid_again = organizer_client.post(url, {**resubmitted, 'test_email': 'invalid'})
    assert rendered_attachment(invalid_again) == (file_id, link)

    other = login_client(user)
    assert other.get(link).status_code == 404
    assert other.post(url, resubmitted).status_code == 302
    assert queued_attachments(event) == []

    assert organizer_client.post(url, resubmitted).status_code == 302
    assert queued_attachments(event) == [file_id]


@pytest.mark.django_db
def test_admin_compose_keeps_attachment_after_validation_error(staff_user):
    url = reverse('eventyay_admin:admin.messages.compose')
    data = {
        'recipient_group': AdminRecipientGroup.ALL_USERS,
        'subject_0': 'Platform update',
        'message_0': '<p>Hello</p>',
        'delivery_mode': 'now',
    }
    owner = login_client(staff_user, staff=True)

    invalid = owner.post(url, {**data, 'test_email': 'invalid', 'attachment': upload()})
    assert 'test_email' in invalid.context['form'].errors
    file_id, link = rendered_attachment(invalid)
    assert_downloadable(owner, link)

    resubmitted = {**data, 'action': 'draft', 'attachment-cachedfile': file_id}
    other = login_client(staff_user, staff=True)
    assert other.get(link).status_code == 404
    assert other.post(url, resubmitted).status_code == 302
    assert AdminEmailQueue.objects.get().attachment is None

    assert owner.post(url, resubmitted).status_code == 302
    assert AdminEmailQueue.objects.filter(attachment=file_id).exists()


@pytest.mark.django_db
@pytest.mark.parametrize('original_session', [None, 'another-session'])
@pytest.mark.parametrize(
    ('composer', 'composing_for'), [('attendees', ComposingFor.ATTENDEES), ('teams', ComposingFor.TEAMS)]
)
def test_copy_to_draft_grants_access_to_original_attachment(
    organizer_client, user, event, paid_order, composer, composing_for, original_session
):
    name, data = COMPOSE_VIEWS[composer]
    url = event_url(name, event)
    original = make_cached_file(original_session)
    with scope(event=event):
        mail = EmailQueue.objects.create(
            event=event,
            composing_for=composing_for,
            subject='Hello',
            message='<p>Welcome</p>',
            attachments=[original.pk],
            sent_at=now(),
        )

    copy_url = f'{url}?copyToDraft={mail.pk}'
    file_id, link = rendered_attachment(organizer_client.get(copy_url))
    assert file_id == str(original.pk)
    assert_downloadable(organizer_client, link)
    assert login_client(user).get(link).status_code == 404

    original.refresh_from_db()
    assert original.session_key == original_session

    assert organizer_client.post(url, {**data, 'attachment-cachedfile': file_id}).status_code == 302
    assert queued_attachments(event) == [file_id]


@pytest.mark.django_db
def test_compose_attachment_survives_account_settings_save(organizer_client, user, event, paid_order):
    name, data = COMPOSE_VIEWS['attendees']
    url = event_url(name, event)
    invalid = organizer_client.post(url, {**data, 'test_email': 'invalid', 'attachment': upload()})
    file_id, link = rendered_attachment(invalid)

    account_url = reverse('eventyay_common:account.general')
    response = organizer_client.post(
        account_url,
        {
            'fullname': f'{user.fullname} Jr',
            'email': user.email,
            'locale': user.locale or 'en',
            'timezone': user.timezone or 'UTC',
        },
        secure=True,
    )
    assert response.status_code == 302
    assert_downloadable(organizer_client, link)

    resubmitted = {**data, 'attachment-cachedfile': file_id}
    assert organizer_client.post(url, resubmitted).status_code == 302
    assert queued_attachments(event) == [file_id]


@pytest.fixture
def token_client(team, allow_all_entitlements):
    team.can_view_orders = True
    team.all_events = True
    team.save()
    api_client = APIClient()
    token = team.tokens.create(name='Export API')
    api_client.credentials(HTTP_AUTHORIZATION='Token ' + token.token)
    return api_client


@pytest.mark.django_db
def test_api_export_download_bound_to_run_principal(token_client, team, organizer, event, mocker):
    def fake_apply_async(*args, task_id=None, **kwargs):
        return MagicMock(id=task_id or str(uuid.uuid4()))

    mocker.patch.object(export, 'apply_async', side_effect=fake_apply_async)

    run_url = f'/api/v1/organizers/{organizer.slug}/events/{event.slug}/exporters/orderlist/run/'
    run_response = token_client.post(run_url, data={'_format': 'xlsx'}, format='json')
    assert run_response.status_code == status.HTTP_202_ACCEPTED
    download_path = urlparse(run_response.data['download']).path
    async_id = download_path.rstrip('/').split('/')[-2]

    other = APIClient()
    other.credentials(HTTP_AUTHORIZATION='Token ' + team.tokens.create(name='Other').token)
    assert other.get(download_path).status_code == status.HTTP_410_GONE

    wrong_async = download_path.replace(async_id, str(uuid.uuid4()))
    assert token_client.get(wrong_async).status_code == status.HTTP_410_GONE

    cf = CachedFile.objects.get()
    cf.file.save('orders.xlsx', ContentFile(b'xlsx'))
    cf.filename = 'orders.xlsx'
    cf.type = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    cf.save()
    ok = token_client.get(download_path)
    assert ok.status_code == 200


@pytest.mark.django_db
def test_api_export_download_gone_without_celery(token_client, team, event, settings):
    settings.HAS_CELERY = False
    task_id = str(uuid.uuid4())
    token = team.tokens.get()
    cf = CachedFile.objects.create(
        web_download=False,
        session_key=f'exporters-api-TeamAPIToken-{token.pk}-event-{event.pk}:{task_id}',
    )
    resp = token_client.get(
        f'/api/v1/organizers/{event.organizer.slug}/events/{event.slug}/exporters/orderlist/download/{task_id}/{cf.id}/'
    )
    assert resp.status_code == status.HTTP_410_GONE


class _PendingCheckoutTask:
    state = 'PENDING'
    info = None

    def __init__(self, task, args, kwargs):
        self.id = str(uuid.uuid4())
        self.task = task
        self.args = args
        self.kwargs = kwargs or {}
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
def checkout_shop_ticket(event, allow_all_entitlements):
    with scope(event=event, organizer=event.organizer):
        event.tickets_published = True
        event.save(update_fields=['tickets_published'])
        event.settings.set('require_registered_account_for_tickets', False)
        event.settings.set('order_email_asked', True)
        event.settings.set('order_email_required', True)
        product = Product.objects.create(event=event, name='Pass', default_price=Decimal('0.00'))
        Quota.objects.create(event=event, name='Passes', size=10).products.add(product)
    shop = f'/{event.organizer.slug}/{event.slug}/'
    return shop, product


@pytest.fixture
def checkout_tasks(settings, mocker):
    settings.HAS_CELERY = True
    started = {}

    def apply_async(args=(), kwargs=None, **options):
        pending = _PendingCheckoutTask(perform_order, args, kwargs)
        if options.get('task_id'):
            pending.id = options['task_id']
        started[pending.id] = pending
        return pending

    mocker.patch.object(perform_order, 'apply_async', side_effect=apply_async)
    mocker.patch('eventyay.base.views.tasks.AsyncResult', side_effect=started.__getitem__)
    return started


@pytest.mark.django_db
def test_checkout_confirm_poll_after_login(client, event, user, checkout_shop_ticket, checkout_tasks):
    shop, ticket = checkout_shop_ticket
    assert client.post(f'{shop}cart/add', {f'item_{ticket.pk}': '1'}, secure=True).status_code == 302
    assert (
        client.post(f'{shop}checkout/questions/', {'email': 'buyer@example.com'}, secure=True).status_code == 302
    )
    confirm = client.post(f'{shop}checkout/confirm/', secure=True)
    assert confirm.status_code == 302
    poll_url = confirm.url
    assert 'async_id=' in poll_url
    (task,) = checkout_tasks.values()
    assert CHECKOUT_TASK_OWNER_SESSION_KEY in client.session

    client.force_login(user)
    task.finish()
    with scope(event=event, organizer=event.organizer):
        order = event.orders.get()
    order_path = f'{shop}order/{order.code}/{order.secret}/'
    follow = client.get(poll_url, secure=True)
    assert follow.status_code == 302
    assert urlparse(follow.url).path == order_path
