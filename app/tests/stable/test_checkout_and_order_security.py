from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.test import RequestFactory, override_settings
from django.views.generic import View

from eventyay.base.payment import GiftCardPayment
from eventyay.presale.views.cart import generate_cart_id
from eventyay.presale.views.checkout import CheckoutView


class _Step(View):
    identifier = 'questions'
    requires_valid_cart = False
    is_applicable = lambda self, r: True
    is_completed = lambda self, r, warn=False: False
    get_step_url = lambda self, r: f'/checkout/{self.identifier}/'


@override_settings(HAS_CELERY=True)
@patch('eventyay.presale.views.checkout.validate_cart')
@patch('eventyay.presale.views.checkout.cart_exists', return_value=True)
@patch('eventyay.presale.views.checkout.get_checkout_flow')
def test_checkout_async_id_cannot_bypass_non_async_step(mock_flow, mock_cart, mock_val):
    s1, s2 = _Step(), _Step()
    s2.identifier = 'confirm'
    mock_flow.return_value = [s1, s2]
    req = RequestFactory().get('/checkout/confirm/?async_id=fake')
    req.session = {}
    req.event = MagicMock(pk=1, presale_is_running=True)
    req.event.settings.require_registered_account_for_tickets = False
    req.user = MagicMock(is_authenticated=False)
    resp = CheckoutView().dispatch(req, step='confirm')
    assert resp.status_code == 302 and resp.url == '/checkout/questions/'


@patch('eventyay.base.payment.GiftCard.objects.get')
def test_giftcard_api_details_hides_unaccepted_card(mock_get):
    org = SimpleNamespace(pk=1, slug='org-a')
    gc = MagicMock(pk=42, secret='SECRET', issuer=SimpleNamespace(slug='org-b'))
    gc.accepted_by.return_value = False
    mock_get.return_value = gc
    assert GiftCardPayment(MagicMock(organizer=org)).api_payment_details(SimpleNamespace(info_data={'gift_card': 42})) == {}


@patch('eventyay.presale.views.cart.CartPosition.objects.filter')
def test_generate_cart_id_omits_raw_session_key(mock_filter):
    mock_filter.return_value.exists.return_value = False
    req = SimpleNamespace(session=SimpleNamespace(session_key='RAW_SECRET_SESSION', create=lambda: None))
    cid = generate_cart_id(request=req)
    assert 'RAW_SECRET_SESSION' not in cid and '@' not in cid and len(cid) == 48


@override_settings(HAS_CELERY=True)
@patch('eventyay.presale.views.checkout.validate_cart')
@patch('eventyay.presale.views.checkout.cart_exists', return_value=True)
@patch('eventyay.presale.views.checkout.get_checkout_flow')
def test_checkout_async_id_allows_async_selected_step_after_incomplete_prior_step(mock_flow, mock_cart, mock_val):
    from django.http import HttpResponse
    from eventyay.base.views.tasks import AsyncAction

    class _AsyncConfirm(AsyncAction, _Step):
        def get(self, request, *args, **kwargs):
            return HttpResponse('polled')

    s1 = _Step()
    s2 = _AsyncConfirm()
    s2.identifier = 'confirm'
    mock_flow.return_value = [s1, s2]
    req = RequestFactory().get('/checkout/confirm/?async_id=valid')
    req.session = {}
    req.event = MagicMock(pk=1, presale_is_running=True)
    req.event.settings.require_registered_account_for_tickets = False
    req.user = MagicMock(is_authenticated=False)
    resp = CheckoutView().dispatch(req, step='confirm')
    assert resp.status_code == 200 and resp.content == b'polled'


@override_settings(HAS_CELERY=True)
@patch('eventyay.presale.views.checkout.validate_cart')
@patch('eventyay.presale.views.checkout.cart_exists', return_value=True)
@patch('eventyay.presale.views.checkout.get_checkout_flow')
def test_checkout_blank_async_id_redirects_to_incomplete_step(mock_flow, mock_cart, mock_val):
    from django.http import HttpResponse
    from eventyay.base.views.tasks import AsyncAction

    class _AsyncConfirm(AsyncAction, _Step):
        def get(self, request, *args, **kwargs):
            return HttpResponse('polled')

    s1 = _Step()
    s2 = _AsyncConfirm()
    s2.identifier = 'confirm'
    mock_flow.return_value = [s1, s2]
    req = RequestFactory().get('/checkout/confirm/?async_id=')
    req.session = {}
    req.event = MagicMock(pk=1, presale_is_running=True)
    req.event.settings.require_registered_account_for_tickets = False
    req.user = MagicMock(is_authenticated=False)
    resp = CheckoutView().dispatch(req, step='confirm')
    assert resp.status_code == 302 and resp.url == '/checkout/questions/'
