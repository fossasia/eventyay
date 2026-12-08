import re
from datetime import timedelta
from pathlib import Path

import pytest
from bs4 import BeautifulSoup
from django.contrib.staticfiles import finders
from django.core.cache.backends.dummy import DummyCache
from django.utils import timezone
from django_scopes import scope

from eventyay.base.models import CartPosition, Product
from eventyay.presale import style
from tests.testutils.sessions import get_cart_session_key


@pytest.mark.django_db
def test_checkout_invoice_street_can_only_resize_vertically(client, event, settings, monkeypatch):
    event.tickets_published = True
    event.save(update_fields=['tickets_published'])
    event.settings.require_registered_account_for_tickets = False
    event.settings.invoice_address_asked = True
    event.settings.invoice_address_required = True
    cart_id = get_cart_session_key(client, event)
    with scope(event=event, organizer=event.organizer):
        product = Product.objects.create(event=event, name='Ticket', default_price=10, admission=True)
        CartPosition.objects.create(
            event=event,
            cart_id=cart_id,
            product=product,
            price=10,
            expires=timezone.now() + timedelta(minutes=10),
        )

    response = client.get(f'/{event.organizer.slug}/{event.slug}/checkout/questions/')
    assert response.status_code == 200
    selector = '#questions_group #invoice textarea.form-control'
    page = BeautifulSoup(response.content, 'html.parser')
    assert page.select_one(f'{selector}[name="street"]') is not None

    main_scss = finders.find('pretixpresale/scss/main.scss')
    assert main_scss is not None
    settings.STATIC_ROOT = Path(main_scss).parents[2]
    monkeypatch.setattr(style, 'cache', DummyCache('checkout-invoice-regression', {}))
    with scope(event=event, organizer=event.organizer):
        css, _ = style.compile_scss(event, fonts=False)
    assert re.search(rf'{re.escape(selector)}\s*\{{\s*resize:\s*vertical\s*;?\s*\}}', css)
