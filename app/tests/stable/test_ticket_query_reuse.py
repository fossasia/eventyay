from datetime import timedelta
from decimal import Decimal

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils.timezone import now
from django_scopes import scope

from eventyay.base.email import get_available_placeholders, get_email_context
from eventyay.base.models import Event, EventMetaProperty, EventMetaValue, Order, Organizer, Product, ProductVariation
from eventyay.base.services.orders import send_download_reminders
from eventyay.base.services.quotas import QuotaAvailability
from eventyay.multidomain.urlreverse import eventreverse
from eventyay.presale.forms.order import OrderPositionChangeForm


pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def site(settings):
    settings.SITE_URL = 'https://testserver'
    settings.SITE_NETLOC = 'testserver'


@pytest.fixture
def shop(event):
    event.tickets_published = True
    event.sales_channels = ['web']
    event.save(update_fields=['tickets_published', 'sales_channels'])
    with scope(event=event, organizer=event.organizer):
        yield event


def count_queries(queries, *models) -> int:
    tables = [f'FROM "{model._meta.db_table}"' for model in models]
    return sum(any(table in query['sql'] for table in tables) for query in queries)


def create_event(organizer, slug='other'):
    return Event.objects.create(
        organizer=organizer, name=slug.title(), slug=slug, date_from=now() + timedelta(days=30), live=True
    )


def create_order(event, **kwargs):
    kwargs.setdefault('status', Order.STATUS_PAID)
    kwargs.setdefault('datetime', now())
    kwargs.setdefault('email', 'buyer@example.com')
    return Order.objects.create(event=event, expires=now() + timedelta(days=7), total=10, locale='en', **kwargs)


def create_shirt(event, sizes=(10, 10, 10)):
    product = event.products.create(name='Shirt', default_price=Decimal('10'), allow_user_variation_change=True)
    variations = []
    for name, size in zip(('Small', 'Medium', 'Large'), sizes):
        variation = product.variations.create(value=name)
        quota = event.quotas.create(name=name, size=size)
        quota.products.add(product)
        quota.variations.add(variation)
        variations.append(variation)
    return product, variations


def test_metadata_placeholders_share_one_lookup(shop):
    def metadata_queries():
        with CaptureQueriesContext(connection) as queries:
            context = get_email_context(event=shop)
        return context, count_queries(queries, EventMetaProperty, EventMetaValue)

    region = EventMetaProperty.objects.create(organizer=shop.organizer, name='region', default='north')
    EventMetaValue.objects.create(event=shop, property=region, value='south')
    context, single = metadata_queries()
    assert context['meta_region'] == 'south'

    for name in ('city', 'venue'):
        EventMetaProperty.objects.create(organizer=shop.organizer, name=name, default=f'{name}-default')
    context, several = metadata_queries()

    assert context['meta_city'] == 'city-default'
    assert context['meta_venue'] == 'venue-default'
    assert single > 0
    assert several == single


def test_metadata_placeholders_are_isolated_across_events_and_renders(shop):
    region = EventMetaProperty.objects.create(organizer=shop.organizer, name='region', default='north')
    value = EventMetaValue.objects.create(event=shop, property=region, value='south')
    other = create_event(shop.organizer)
    unrelated = create_event(Organizer.objects.create(name='Unrelated', slug='unrelated'), slug='unrelated')

    placeholder = get_available_placeholders(shop, ['event'])['meta_region']
    assert placeholder.render({'event': shop}) == 'south'
    assert placeholder.render({'event': other}) == 'north'
    assert placeholder.render({'event': unrelated}) == ''

    assert get_email_context(event=shop)['meta_region'] == 'south'
    value.value = 'west'
    value.save()
    assert get_email_context(event=shop)['meta_region'] == 'west'
    assert get_email_context(event=other)['meta_region'] == 'north'


def create_reminder_orders(event, channels):
    event.settings.ticket_download = True
    event.settings.mail_days_download_reminder = 40
    event.settings.mail_sales_channel_download_reminder = channels
    product = event.products.create(name='Ticket', default_price=10, admission=True)
    orders = {}
    for channel in ('web', 'web', 'bar', 'bar'):
        order = create_order(event, datetime=now() - timedelta(days=20), sales_channel=channel)
        order.positions.create(product=product, price=10)
        orders.setdefault(channel, []).append(order.pk)
    return orders


def test_download_reminders_use_each_events_channels(shop, mocker):
    send_mail = mocker.patch.object(Order, 'send_mail')
    other = create_event(shop.organizer)
    first_orders = create_reminder_orders(shop, ['web'])
    second_orders = create_reminder_orders(other, ['bar'])

    send_download_reminders(sender=None)

    sent = set(Order.objects.filter(download_reminder_sent=True).values_list('pk', flat=True))
    assert sent == set(first_orders['web'] + second_orders['bar'])
    assert send_mail.call_count == 4


def test_download_reminders_load_each_event_once(shop):
    create_reminder_orders(shop, [])

    with CaptureQueriesContext(connection) as queries:
        send_download_reminders(sender=None)

    assert count_queries(queries, Order) == 1
    assert count_queries(queries, Event) == 1
    assert f'"{Event._meta.db_table}"."name"' not in queries[0]['sql']


def log_product_change(order, product, old, new):
    order.log_action(
        'eventyay.event.order.changed.product',
        data={
            'positionid': 1,
            'old_product': product.pk,
            'old_variation': old.pk if old else None,
            'new_product': product.pk,
            'new_variation': new.pk if new else None,
            'old_price': '10.00',
            'new_price': '10.00',
        },
    )


def test_order_history_reuses_product_lookups(shop):
    product, (small, medium, _) = create_shirt(shop)
    order = create_order(shop)

    def render_history():
        entries = list(order.top_logentries())
        with CaptureQueriesContext(connection) as queries:
            messages = [str(entry.display()) for entry in entries]
        return messages, count_queries(queries, Product, ProductVariation)

    log_product_change(order, product, small, medium)
    _, single = render_history()
    for _ in range(4):
        log_product_change(order, product, medium, small)
    messages, several = render_history()

    assert single == several == 3
    assert 'Shirt - Medium' in messages[0]
    assert messages[0].index('Shirt - Medium') < messages[0].index('Shirt - Small')
    assert messages[-1].index('Shirt - Small') < messages[-1].index('Shirt - Medium')


def test_order_history_shows_product_changes(shop, organizer_client):
    product, (small, medium, _) = create_shirt(shop)
    order = create_order(shop)
    log_product_change(order, product, small, medium)
    log_product_change(order, product, None, None)
    order.log_action(
        'eventyay.event.order.changed.add',
        data={'positionid': 2, 'product': product.pk, 'variation': medium.pk, 'addon_to': None, 'price': '10.00'},
    )
    order.log_action(
        'eventyay.event.order.changed.reinstate',
        data={'positionid': 3, 'product': product.pk + 1000, 'price': '10.00'},
    )

    response = organizer_client.get(f'/control/event/{shop.organizer.slug}/{shop.slug}/orders/{order.code}/')

    assert response.status_code == 200
    content = response.content.decode()
    assert 'Position #1: Shirt - Small' in content
    assert 'Position #1: Shirt (' in content
    assert 'Position #2 created: Shirt - Medium' in content
    assert 'Position #3 ((deleted product)' in content


def test_widget_lists_products_with_quotas_and_counts_variations(shop, client):
    product, _ = create_shirt(shop, sizes=(10, 10))
    ticket = shop.products.create(name='Ticket', default_price=10)
    shop.quotas.create(name='Tickets', size=10).products.add(ticket)
    shop.products.create(name='No quota', default_price=10)

    response = client.get(eventreverse(shop, 'presale:event.widget.productlist'))

    assert response.status_code == 200
    items = {item['id']: item for category in response.json()['items_by_category'] for item in category['items']}
    assert set(items) == {product.pk, ticket.pk}
    assert items[product.pk]['has_variations'] == 2
    assert items[ticket.pk]['has_variations'] == 0


def test_order_change_shares_quota_availability(shop, user, authenticated_client, mocker):
    product, (small, medium, _) = create_shirt(shop, sizes=(10, 10, 0))
    order = create_order(shop, email=user.email)
    for _ in range(3):
        position = order.positions.create(product=product, variation=small, price=10)
    compute = mocker.spy(QuotaAvailability, '_compute')

    url = eventreverse(shop, 'presale:event.order.change', kwargs={'order': order.code, 'secret': order.secret})
    response = authenticated_client.get(url)

    assert response.status_code == 200
    positions = response.context['positions']
    assert len(positions) == 3
    for changed in positions:
        assert [value for value, _ in changed.form.fields['productvar'].choices] == [
            f'{product.pk}-{small.pk}',
            f'{product.pk}-{medium.pk}',
        ]
    assert compute.call_count == 1

    standalone = OrderPositionChangeForm(instance=position, invoice_address=None, event=shop)
    assert standalone.fields['productvar'].choices == positions[0].form.fields['productvar'].choices
