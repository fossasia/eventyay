import datetime
from decimal import Decimal

import pytest
from django.contrib.staticfiles import finders
from django.utils.timezone import now
from django_scopes import scope

from eventyay.base.models import (
    Event,
    Organizer,
    Product,
    ProductCategory,
    ProductMetaProperty,
    ProductMetaValue,
    ProductVariation,
    Quota,
)


@pytest.fixture
def widget_event(db, settings):
    settings.SITE_URL = 'https://testserver'
    settings.SITE_NETLOC = 'testserver'
    organizer = Organizer.objects.create(name='Widget Org', slug='widget-org')
    event = Event.objects.create(
        organizer=organizer,
        name='Widget Conf',
        slug='widget-conf',
        date_from=now() + datetime.timedelta(days=30),
        live=True,
        is_public=True,
        tickets_published=True,
        sales_channels=['web'],
    )
    event.settings.timezone = 'UTC'
    return event


@pytest.mark.django_db
def test_widget_product_list_includes_variation_metadata(client, widget_event):
    with scope(organizer=widget_event.organizer, event=widget_event):
        category = ProductCategory.objects.create(event=widget_event, name='Tickets', position=0)
        product = Product.objects.create(
            event=widget_event,
            category=category,
            name='Pass',
            default_price=Decimal('50.00'),
            max_per_order=2,
            active=True,
        )
        early = ProductVariation.objects.create(
            product=product,
            value='Early Bird',
            default_price=Decimal('40.00'),
            available_until=now() + datetime.timedelta(days=5),
            active=True,
            position=0,
        )
        upcoming = ProductVariation.objects.create(
            product=product,
            value='Late Bird',
            default_price=Decimal('60.00'),
            available_from=now() + datetime.timedelta(days=10),
            active=True,
            position=1,
        )
        sold_out = ProductVariation.objects.create(
            product=product,
            value='VIP',
            default_price=Decimal('100.00'),
            active=True,
            position=2,
        )
        q_open = Quota.objects.create(event=widget_event, name='Open', size=10)
        q_open.products.add(product)
        q_open.variations.add(early, upcoming)
        q_empty = Quota.objects.create(event=widget_event, name='Sold out', size=0)
        q_empty.products.add(product)
        q_empty.variations.add(sold_out)

    response = client.get(f'/{widget_event.organizer.slug}/{widget_event.slug}/widget/product_list')
    assert response.status_code == 200
    item = response.json()['items_by_category'][0]['items'][0]

    assert item['effective_max_per_order'] == 2
    assert item['single_variation_selection'] is False
    assert item['limit_one_per_user'] is False

    by_id = {v['id']: v for v in item['variations']}
    assert by_id[early.pk]['sales_state'] == 'active'
    assert by_id[early.pk]['sales_date_display']
    assert by_id[early.pk]['order_max'] == 2

    assert by_id[upcoming.pk]['sales_state'] == 'upcoming'
    assert by_id[upcoming.pk]['sales_date_display']
    assert by_id[upcoming.pk]['order_max'] == 0

    assert by_id[sold_out.pk]['sales_state'] == 'sold_out'
    assert by_id[sold_out.pk]['sales_date_display'] is None
    assert by_id[sold_out.pk]['order_max'] == 0


@pytest.mark.django_db
@pytest.mark.parametrize('use_limit_one_meta', [False, True])
def test_widget_product_list_single_variation_selection(client, widget_event, use_limit_one_meta):
    with scope(organizer=widget_event.organizer, event=widget_event):
        product = Product.objects.create(
            event=widget_event,
            name='Conference Pass',
            default_price=Decimal('25.00'),
            max_per_order=None if use_limit_one_meta else 1,
            active=True,
        )
        if use_limit_one_meta:
            prop = ProductMetaProperty.objects.create(event=widget_event, name='limit_one_per_user')
            ProductMetaValue.objects.create(product=product, property=prop, value='true')
        v1 = ProductVariation.objects.create(product=product, value='Standard', active=True)
        v2 = ProductVariation.objects.create(product=product, value='Student', active=True)
        quota = Quota.objects.create(event=widget_event, name='All', size=20)
        quota.products.add(product)
        quota.variations.add(v1, v2)

    response = client.get(f'/{widget_event.organizer.slug}/{widget_event.slug}/widget/product_list')
    assert response.status_code == 200
    item = response.json()['items_by_category'][0]['items'][0]

    assert item['single_variation_selection'] is True
    assert item['limit_one_per_user'] is use_limit_one_meta
    assert [v['order_max'] for v in item['variations']] == [1, 1]


def test_widget_js_and_scss_variation_alignment():
    js_path = finders.find('pretixpresale/js/widget/widget.js')
    scss_path = finders.find('pretixpresale/scss/widget.scss')
    assert js_path
    assert scss_path

    with open(js_path, encoding='utf-8') as fp:
        js = fp.read()
    with open(scss_path, encoding='utf-8') as fp:
        scss = fp.read()

    assert 'pretix-widget-variation-toggle' in js
    assert 'pretix-widget-variation-toggle-caret' in js
    assert "django.pgettext('widget', 'Show variants')" in js
    assert "django.pgettext('widget', 'Hide variants')" in js
    assert 'avail[0] === 100 && order_max > 0' in js
    assert 'is_exclusive_disabled' in js
    assert 'effective_max_per_order' in js
    assert 'sales_date_display' in js
    assert 'limit_one_per_user' in js

    for selector in (
        '.pretix-widget-variation-toggle',
        '.pretix-widget-variation-toggle-caret',
        '.pretix-widget-variation',
        '.pretix-widget-variation-active',
        '.pretix-widget-variation-upcoming',
        '.pretix-widget-variation-sold-out',
        '.pretix-widget-variation-sales-date--active',
        '.pretix-widget-limit-one-per-user',
        '.pretix-widget-variation-limit-error',
    ):
        assert selector in scss
