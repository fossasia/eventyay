from datetime import timedelta

import pytest
from django.utils.timezone import now
from django_scopes import scope

from eventyay.base.models import Product, ProductVariation, Quota
from eventyay.base.models.event import SubEvent
from eventyay.eventyay_common.onboarding import _has_available_tickets


def create_ticket(event, *, subevent=None, **product_fields):
    with scope(event=event, organizer=event.organizer):
        product = Product.objects.create(
            event=event,
            name='Ticket',
            default_price=10,
            **product_fields,
        )
        quota = Quota.objects.create(event=event, subevent=subevent, name='Tickets', size=10)
        quota.products.add(product)
    return product, quota


@pytest.mark.django_db
def test_ticket_availability_uses_purchase_rules_without_an_outer_scope(event):
    create_ticket(event)

    assert _has_available_tickets(event)

    with scope(event=event, organizer=event.organizer):
        Product.objects.filter(event=event).update(active=False)
    assert not _has_available_tickets(event)


@pytest.mark.django_db
def test_ticket_availability_ignores_zero_capacity_quotas(event):
    _, quota = create_ticket(event)
    with scope(event=event, organizer=event.organizer):
        quota.size = 0
        quota.save(update_fields=['size'])

    assert not _has_available_tickets(event)


@pytest.mark.django_db
def test_ticket_availability_ignores_products_not_yet_on_sale(event):
    create_ticket(event, available_from=now() + timedelta(days=1))

    assert not _has_available_tickets(event)


@pytest.mark.django_db
def test_ticket_availability_ignores_variations_not_yet_on_sale(event):
    with scope(event=event, organizer=event.organizer):
        product = Product.objects.create(event=event, name='Ticket', default_price=10)
        variation = ProductVariation.objects.create(
            product=product,
            value='Early bird',
            available_from=now() + timedelta(days=1),
        )
        quota = Quota.objects.create(event=event, name='Tickets', size=10)
        quota.variations.add(variation)

    assert not _has_available_tickets(event)


@pytest.mark.django_db
def test_series_ticket_availability_checks_active_subevent_presales(event):
    current_time = now()
    with scope(event=event, organizer=event.organizer):
        closed_date = SubEvent.objects.create(
            event=event,
            name='Not on sale',
            date_from=current_time + timedelta(days=30),
            date_to=current_time + timedelta(days=31),
            presale_start=current_time + timedelta(days=1),
            active=True,
        )
        inactive_date = SubEvent.objects.create(
            event=event,
            name='Inactive',
            date_from=current_time + timedelta(days=32),
            date_to=current_time + timedelta(days=33),
            active=False,
        )
        create_ticket(event, subevent=closed_date)
        create_ticket(event, subevent=inactive_date)

    assert not _has_available_tickets(event)

    with scope(event=event, organizer=event.organizer):
        open_date = SubEvent.objects.create(
            event=event,
            name='On sale',
            date_from=current_time + timedelta(days=34),
            date_to=current_time + timedelta(days=35),
            active=True,
        )
        create_ticket(event, subevent=open_date)

    assert _has_available_tickets(event)
