import datetime
import shutil
import subprocess
from decimal import Decimal
from unittest.mock import PropertyMock, patch

import pytest
from django.contrib.staticfiles import finders
from django.utils.timezone import now
from django_scopes import scope

from eventyay.base.channels import get_all_sales_channels
from eventyay.base.models import (
    CartPosition,
    Event,
    Organizer,
    Product,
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


def _make_varied_product(event, name='Pass', max_per_order=2, size=10):
    product = Product.objects.create(
        event=event, name=name, default_price=Decimal('30.00'), max_per_order=max_per_order, active=True
    )
    v1 = ProductVariation.objects.create(product=product, value='A', active=True, position=0)
    v2 = ProductVariation.objects.create(product=product, value='B', active=True, position=1)
    quota = Quota.objects.create(event=event, name=f'{name} quota', size=size)
    quota.products.add(product)
    quota.variations.add(v1, v2)
    return product, v1, v2


@pytest.mark.django_db
def test_widget_variation_metadata_and_sales_states(client, widget_event):
    with scope(organizer=widget_event.organizer, event=widget_event):
        product, early, upcoming = _make_varied_product(widget_event, max_per_order=2)
        early.available_until = now() + datetime.timedelta(days=5)
        early.save(update_fields=['available_until'])
        upcoming.available_from = now() + datetime.timedelta(days=10)
        upcoming.save(update_fields=['available_from'])
        sold_out = ProductVariation.objects.create(product=product, value='VIP', active=True, position=2)
        q_empty = Quota.objects.create(event=widget_event, name='Empty', size=0)
        q_empty.products.add(product)
        q_empty.variations.add(sold_out)

    resp = client.get(f'/{widget_event.organizer.slug}/{widget_event.slug}/widget/product_list')
    item = resp.json()['items_by_category'][0]['items'][0]
    by_id = {v['id']: v for v in item['variations']}

    assert item['effective_max_per_order'] == 2
    assert by_id[early.pk]['sales_state'] == 'active' and by_id[early.pk]['sales_date_display']
    assert by_id[upcoming.pk]['sales_state'] == 'upcoming' and by_id[upcoming.pk]['order_max'] == 0
    assert by_id[sold_out.pk]['sales_state'] == 'sold_out' and by_id[sold_out.pk]['order_max'] == 0


@pytest.mark.django_db
@pytest.mark.parametrize('limit_one_meta', [False, True])
def test_widget_single_variation_selection(client, widget_event, limit_one_meta):
    with scope(organizer=widget_event.organizer, event=widget_event):
        product, _, _ = _make_varied_product(widget_event, max_per_order=None if limit_one_meta else 1)
        if limit_one_meta:
            prop = ProductMetaProperty.objects.create(event=widget_event, name='limit_one_per_user')
            ProductMetaValue.objects.create(product=product, property=prop, value='true')

    item = client.get(f'/{widget_event.organizer.slug}/{widget_event.slug}/widget/product_list').json()[
        'items_by_category'
    ][0]['items'][0]
    assert item['single_variation_selection'] is True
    assert item['limit_one_per_user'] is limit_one_meta
    assert [v['order_max'] for v in item['variations']] == [1, 1]


@pytest.mark.django_db
def test_widget_respects_cart_quantity_and_unlimited_channel_limit(client, widget_event):
    url = f'/{widget_event.organizer.slug}/{widget_event.slug}/widget/product_list'
    with scope(organizer=widget_event.organizer, event=widget_event):
        product, v1, _ = _make_varied_product(widget_event, max_per_order=2)
        CartPosition.objects.create(
            event=widget_event,
            cart_id='c1',
            product=product,
            variation=v1,
            price=Decimal('30.00'),
            expires=now() + datetime.timedelta(minutes=30),
        )

    channels = get_all_sales_channels()
    with patch.object(
        type(channels['web']), 'unlimited_products_per_order', new_callable=PropertyMock, return_value=True
    ):
        no_cart = client.get(url).json()['items_by_category'][0]['items'][0]
        with_cart = client.get(f'{url}?cart_id=c1').json()['items_by_category'][0]['items'][0]

    assert no_cart['effective_max_per_order'] == 2
    assert with_cart['effective_max_per_order'] == 1
    assert with_cart['single_variation_selection'] is True
    assert [v['order_max'] for v in with_cart['variations']] == [1, 1]


def test_widget_js_limit_enforcement():
    node = shutil.which('node')
    if not node:
        pytest.skip('node not available')
    js_path = finders.find('pretixpresale/js/widget/widget.js')
    script = f"""
const fs = require('fs'), assert = require('assert'), vm = require('vm');
const components = {{}};
const noop = () => {{}};
const elStub = () => ({{ setAttribute: noop, appendChild: noop, classList: {{ add: noop }} }});
const sb = {{
  console, location: {{ href: 'https://example.test/' }}, lang: 'en', siteglobals: {{}}, docReady: noop,
  module: {{ exports: {{ component: (n, o) => (components[n] = o) }} }}, exports: {{}},
  VueResize: {{ ResizeObserver: {{}} }},
  document: {{
    cookie: '', protocol: 'https:', createElement: elStub, body: {{ appendChild: noop }}, querySelectorAll: () => [],
  }},
  window: {{ EventyayWidget: {{ build_widgets: false, widget_data: {{}} }} }},
  django: {{
    pgettext: (_, s) => s, gettext: (s) => s,
    interpolate: (f, o, n) => n
      ? f.replace(/%\\((\\w+)\\)s/g, (_, k) => o[k])
      : f.replace(/%s/g, () => o.shift()),
  }},
}};
sb.window.document = sb.document;
vm.runInNewContext(fs.readFileSync({js_path!r}, 'utf8'), sb);
const run = (item, v, raw, max) => {{
  const errs = [], el = {{ type: 'number', value: String(raw) }};
  const ctx = Object.assign({{
    item, variation: v, order_max: max, corrected_value: null,
    $root: {{ $emit: noop }}, $emit: (_, m) => errs.push(m), $set: (o, k, x) => (o[k] = x),
  }}, components.availbox.methods);
  ctx.on_number_input({{ target: el }}); ctx.on_number_change({{ target: el }});
  return [v.amount_selected, errs];
}};
const a = {{ id: 1, amount_selected: 0 }}, b = {{ id: 2, amount_selected: 0 }};
const pItem = {{ id: 10, name: 'P', has_variations: true, effective_max_per_order: 2, variations: [a, b] }};
assert.deepStrictEqual(run(pItem, a, 3, 2), [2, ['You can only choose a maximum of 2 options for P.']]);
const c = {{ id: 3, amount_selected: 1 }}, d = {{ id: 4, amount_selected: 0 }};
const sItem = {{
  id: 11, name: 'S', has_variations: true, effective_max_per_order: null,
  single_variation_selection: true, variations: [c, d],
}};
assert.strictEqual(run(sItem, d, 1, 1)[0], 0);
const e = {{ id: 5, amount_selected: 0 }};
const zItem = {{ id: 12, name: 'Z', has_variations: true, effective_max_per_order: 0, variations: [e] }};
assert.strictEqual(run(zItem, e, 1, 2)[0], 0);
"""
    res = subprocess.run([node, '-e', script], capture_output=True, text=True, check=False)
    assert res.returncode == 0, res.stderr
