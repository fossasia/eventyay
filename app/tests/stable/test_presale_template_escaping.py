from datetime import timedelta
from decimal import Decimal
from unittest.mock import MagicMock, patch

import pytest
from bs4 import BeautifulSoup
from django import forms
from django.utils.safestring import mark_safe
from django.utils.timezone import now
from django_scopes import scope

from eventyay.base.configurations.lazy_i18n_string_list_base import LazyI18nStringList
from eventyay.base.models import Order, OrderPosition, Product, Question, Quota
from eventyay.common.templatetags.html_signal import html_signal
from eventyay.multidomain.urlreverse import eventreverse
from eventyay.presale.checkoutflowstep import confirm_step
from eventyay.presale.forms.renderers import CheckoutFieldRenderer


PAYLOAD = '<script>alert(1)</script>'
ESCAPED_PAYLOAD = '&lt;script&gt;alert(1)&lt;/script&gt;'


@pytest.fixture
def shop(event, settings, allow_all_entitlements):
    settings.SITE_URL = 'https://testserver'
    settings.SITE_NETLOC = 'testserver'
    settings.COMPRESS_ENABLED = False
    settings.COMPRESS_OFFLINE = False
    settings.HAS_CELERY = False
    event.tickets_published = True
    event.save(update_fields=['tickets_published'])
    event.settings.require_registered_account_for_tickets = False
    with scope(organizer=event.organizer, event=event):
        product = Product.objects.create(event=event, name='Pass', default_price=Decimal('0.00'), admission=True)
        quota = Quota.objects.create(event=event, name='Passes', size=10)
        quota.products.add(product)
        yield product


def open_checkout(client, event, product):
    event_url = f'/{event.organizer.slug}/{event.slug}/'
    assert client.post(f'{event_url}cart/add', {f'item_{product.pk}': '1'}, secure=True).status_code == 302
    response = client.get(f'{event_url}checkout/questions/', secure=True)
    assert response.status_code == 200
    return event_url, response.content.decode()


@pytest.mark.django_db
def test_position_email_escaping(client, event, shop):
    order = Order.objects.create(
        event=event,
        email=f'{PAYLOAD}@example.com',
        status=Order.STATUS_PAID,
        datetime=now(),
        expires=now() + timedelta(days=7),
        total=Decimal('0.00'),
        locale='en',
    )
    position = OrderPosition.objects.create(order=order, product=shop, price=Decimal('0.00'))
    url = eventreverse(
        event,
        'presale:event.order.position',
        kwargs={'order': order.code, 'position': position.positionid, 'secret': position.web_secret},
    )
    response = client.get(url)
    assert response.status_code == 200
    body = response.content.decode()
    assert f'This order is managed for you by <strong>{ESCAPED_PAYLOAD}@example.com</strong>.' in body
    assert PAYLOAD not in body


@pytest.mark.django_db
def test_checkout_escapes_contact_help_text_and_keeps_question_formatting(client, event, shop):
    event.settings.checkout_email_helptext = f'Email {PAYLOAD}'
    event.settings.order_phone_asked = True
    event.settings.checkout_phone_helptext = f'Phone {PAYLOAD}'
    for question_type in (Question.TYPE_STRING, Question.TYPE_FILE):
        question = Question.objects.create(
            event=event, question=f'Question {question_type}', type=question_type, help_text='**Bold hint**'
        )
        question.products.add(shop)

    _event_url, body = open_checkout(client, event, shop)
    assert f'Email {ESCAPED_PAYLOAD}' in body
    assert f'Phone {ESCAPED_PAYLOAD}' in body
    assert PAYLOAD not in body
    assert body.count('<strong>Bold hint</strong>') == 2


@pytest.mark.django_db
def test_checkout_confirm_messages_keep_only_safe_html(client, event, shop):
    event.settings.attendee_names_asked = False
    event.settings.confirm_texts = LazyI18nStringList(['I accept the **terms**'])
    event_url, _body = open_checkout(client, event, shop)
    response = client.post(f'{event_url}checkout/questions/', {'email': 'guest@example.com'}, secure=True)
    assert response.status_code == 302

    send = confirm_step.checkout_confirm_messages.send
    with patch.object(
        confirm_step.checkout_confirm_messages,
        'send',
        side_effect=lambda sender: [*send(sender), (None, {'unsafe': PAYLOAD})],
    ):
        response = client.get(f'{event_url}checkout/confirm/', secure=True)
    assert response.status_code == 200
    body = response.content.decode()
    assert '<strong>terms</strong>' in body
    assert ESCAPED_PAYLOAD in body
    assert PAYLOAD not in body


def render_field(help_text, error=None, **kwargs):
    form = forms.Form(data={'name': 'value'})
    form.fields['name'] = forms.CharField(help_text=help_text)
    if error:
        form.add_error('name', error)
    return CheckoutFieldRenderer(form['name'], **kwargs).render()


def test_renderer_escapes_help_text_and_errors_once():
    html = render_field(PAYLOAD, error='Use A & B')
    assert ESCAPED_PAYLOAD in html
    assert 'Use A &amp; B' in html


def test_renderer_keeps_safe_help_text_and_respects_show_help():
    assert '<b>Hint</b>' in render_field(mark_safe('<b>Hint</b>'))
    soup = BeautifulSoup(render_field('Hint', show_help=False), 'html.parser')
    assert soup.select('.help-block') == []


@patch('eventyay.common.templatetags.html_signal.import_string')
def test_html_signal_escapes_unsafe_and_keeps_safe_html(mock_import):
    sig = MagicMock()
    sig.send.return_value = [(None, PAYLOAD), (None, mark_safe('<b>ok</b>'))]
    mock_import.return_value = sig
    assert html_signal('fake.signal') == f'{ESCAPED_PAYLOAD}<b>ok</b>'
