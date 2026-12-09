from datetime import timedelta
from decimal import Decimal

import pytest
from django.template.loader import get_template
from django.test import RequestFactory, override_settings
from django.urls import reverse
from django.utils.timezone import now
from django_scopes import scope

from eventyay.base.models import Order, OrderPosition, Product, Question


@pytest.fixture
def order_with_addon(event):
    with scope(organizer=event.organizer, event=event):
        ticket = Product.objects.create(event=event, name='Conference Ticket', default_price=Decimal('23.00'))
        workshop = Product.objects.create(event=event, name='Workshop Add-On', default_price=Decimal('5.00'))
        question = Question.objects.create(event=event, question='Dietary needs', type=Question.TYPE_STRING)
        question.products.add(ticket, workshop)
        order = Order.objects.create(
            code='NAME1',
            event=event,
            email='buyer@example.com',
            status=Order.STATUS_PAID,
            datetime=now(),
            expires=now() + timedelta(days=10),
            total=Decimal('28.00'),
        )
        position = OrderPosition.objects.create(order=order, product=ticket, price=Decimal('23.00'))
        OrderPosition.objects.create(order=order, product=workshop, price=Decimal('5.00'), addon_to=position)
    return order


@override_settings(SITE_URL='https://testserver')
@pytest.mark.django_db
def test_control_order_info_page_shows_product_and_addon_names(
    organizer_client, event, order_with_addon, allow_all_entitlements
):
    url = reverse(
        'control:event.order.info',
        kwargs={'organizer': event.organizer.slug, 'event': event.slug, 'code': order_with_addon.code},
    )

    response = organizer_client.get(url)

    assert response.status_code == 200
    content = response.content.decode()
    assert 'Conference Ticket' in content
    assert '+ Workshop Add-On' in content


@pytest.mark.django_db
def test_venueless_order_info_shows_product_name(event, order_with_addon):
    with scope(organizer=event.organizer, event=event):
        position = order_with_addon.positions.get(addon_to__isnull=True)
        request = RequestFactory().get('/')
        request.event = event
        html = get_template('pretix_venueless/order_info.html').render(
            {'order': order_with_addon, 'event': event, 'positions': [position]},
            request=request,
        )

    assert 'Conference Ticket' in html
