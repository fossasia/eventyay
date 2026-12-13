from decimal import Decimal

import pytest
from django.contrib.messages import get_messages
from django.utils.timezone import now
from django_scopes import scope

from eventyay.base.models import (
    CartPosition,
    Order,
    OrderPosition,
    Product,
    ProductMetaProperty,
    ProductMetaValue,
    Quota,
)
from tests.testutils.sessions import add_cart_session


pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures('allow_all_entitlements')]


@pytest.fixture
def shop_event(event):
    """Configure the test event as a public ticket shop allowing guest cart additions."""
    with scope(organizer=event.organizer, event=event):
        event.tickets_published = True
        event.sales_channels = ['web']
        event.save()
        event.settings.set('require_registered_account_for_tickets', False)
        event.settings.set('redirect_to_checkout_directly', False)
        return event


@pytest.fixture
def ticket_products(shop_event):
    """Create an unrestricted product and a limit_one_per_user product with open quota."""
    with scope(organizer=shop_event.organizer, event=shop_event):
        standard = Product.objects.create(
            event=shop_event,
            name='Standard Ticket',
            default_price=Decimal('25.00'),
        )
        limited = Product.objects.create(
            event=shop_event,
            name='VIP Ticket',
            default_price=Decimal('50.00'),
        )
        quota = Quota.objects.create(event=shop_event, name='General Quota', size=50)
        quota.products.add(standard, limited)

        prop = ProductMetaProperty.objects.create(event=shop_event, name='limit_one_per_user', default='')
        ProductMetaValue.objects.create(product=limited, property=prop, value='1')
        return standard, limited


def create_order_for_product(event, product, email, status=Order.STATUS_PAID):
    """Create an order and position for the given event, product, and buyer email."""
    with scope(organizer=event.organizer, event=event):
        order = Order.objects.create(
            event=event,
            email=email,
            status=status,
            total=product.default_price,
            expires=now(),
        )
        OrderPosition.objects.create(
            order=order,
            product=product,
            price=product.default_price,
        )
        return order


def test_cart_add_allows_unrestricted_product_when_buyer_has_existing_order(client, shop_event, ticket_products):
    """Buyers with an existing order can still add another unrestricted ticket to their cart."""
    standard, _ = ticket_products
    create_order_for_product(shop_event, standard, 'buyer@example.com', status=Order.STATUS_PAID)
    cart_id = add_cart_session(client, shop_event, {'email': 'buyer@example.com'})

    response = client.post(
        f'/{shop_event.organizer.slug}/{shop_event.slug}/cart/add?ajax=1',
        {f'item_{standard.pk}': '1'},
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload['success'] is True
    with scope(organizer=shop_event.organizer, event=shop_event):
        assert CartPosition.objects.filter(cart_id=cart_id, event=shop_event, product=standard).count() == 1


@pytest.mark.parametrize('order_status', [Order.STATUS_PENDING, Order.STATUS_PAID])
def test_cart_add_blocks_limited_product_case_insensitively(client, shop_event, ticket_products, order_status):
    """Products with limit_one_per_user remain blocked on CartAdd using case-insensitive email matching."""
    _, limited = ticket_products
    create_order_for_product(shop_event, limited, 'Buyer@Example.COM', status=order_status)
    cart_id = add_cart_session(client, shop_event, {'email': 'buyer@example.com'})

    ajax_response = client.post(
        f'/{shop_event.organizer.slug}/{shop_event.slug}/cart/add?ajax=1',
        {f'item_{limited.pk}': '1'},
    )

    assert ajax_response.status_code == 200
    payload = ajax_response.json()
    assert payload['success'] is False
    assert payload['message'] == 'Only one ticket per user is allowed for this product. You already have a ticket.'

    html_response = client.post(
        f'/{shop_event.organizer.slug}/{shop_event.slug}/cart/add',
        {f'item_{limited.pk}': '1'},
    )

    assert html_response.status_code == 302
    msgs = [str(m) for m in get_messages(html_response.wsgi_request)]
    assert 'Only one ticket per user is allowed for this product. You already have a ticket.' in msgs

    with scope(organizer=shop_event.organizer, event=shop_event):
        assert not CartPosition.objects.filter(cart_id=cart_id, event=shop_event, product=limited).exists()
