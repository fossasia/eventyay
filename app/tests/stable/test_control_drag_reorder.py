import json
from decimal import Decimal
from unittest import mock

import pytest
from bs4 import BeautifulSoup
from django.urls import reverse
from django_scopes import scope

from eventyay.base.cache import NamespacedCache
from eventyay.base.models import Product, ProductCategory, Quota, Team, User
from eventyay.presale.views.event import get_grouped_products, product_group_by_category


@pytest.fixture(autouse=True)
def site_url(settings):
    # The control middleware redirects requests for any other host.
    settings.SITE_URL = 'https://testserver'


def _url(event, name):
    return reverse(name, kwargs={'organizer': event.organizer.slug, 'event': event.slug})


def _post_order(client, event, name, ids):
    return client.post(_url(event, name), json.dumps({'ids': [str(pk) for pk in ids]}), content_type='application/json')


@pytest.fixture
def shop(event):
    """Two categories, each with three products, all on sale."""
    with scope(organizer=event.organizer, event=event):
        drinks = ProductCategory.objects.create(event=event, name='Drinks', position=1)
        tickets = ProductCategory.objects.create(event=event, name='Tickets', position=0)
        products = {}
        for category, names in ((tickets, ('Day', 'Week', 'VIP')), (drinks, ('Tea', 'Coffee', 'Juice'))):
            for position, name in enumerate(names):
                products[name] = Product.objects.create(
                    event=event, name=name, category=category, position=position, default_price=Decimal('10.00')
                )
        quota = Quota.objects.create(event=event, name='All', size=None)
        quota.products.add(*products.values())
    return {'tickets': tickets, 'drinks': drinks, **products}


def _names_by_category(event):
    with scope(organizer=event.organizer, event=event):
        products = Product.objects.filter(event=event).order_by('category__position', 'category_id', 'position')
        grouped = {}
        for product in products:
            category = str(product.category.name) if product.category else ''
            grouped.setdefault(category, []).append(str(product.name))
        return grouped


def _public_shop(event):
    """Category and product names in the order the public ticket shop shows them."""
    with scope(organizer=event.organizer, event=event):
        products, _ = get_grouped_products(event)
        return [
            (str(category.name), [str(product.name) for product in category_products])
            for category, category_products in product_group_by_category(products)
        ]


def _rows(response, list_index=None):
    lists = BeautifulSoup(response.content, 'html.parser').select('tbody[data-dnd-url]')
    chosen = lists if list_index is None else [lists[list_index]]
    return [row for body in chosen for row in body.select(':scope > tr[data-dnd-id]')]


@pytest.mark.django_db
def test_products_page_shows_left_drag_handles_without_arrow_buttons(organizer_client, event, shop):
    response = organizer_client.get(_url(event, 'control:event.products'))
    body = response.content.decode()

    assert response.status_code == 200
    assert 'fa-arrow-up' not in body
    assert 'fa-arrow-down' not in body
    # One list per category, so products can only be dragged within their category.
    lists = BeautifulSoup(response.content, 'html.parser').select('tbody[data-dnd-url]')
    assert len(lists) == 2
    assert {body['data-dnd-url'] for body in lists} == {_url(event, 'control:event.products.reorder')}
    rows = _rows(response)
    assert [row['data-dnd-id'] for row in rows] == [
        str(shop[name].pk) for name in ('Day', 'Week', 'VIP', 'Tea', 'Coffee', 'Juice')
    ]
    for row in rows:
        first_cell = row.find('td')
        assert 'dragsort-handle-column' in first_cell['class']
        handle = first_cell.select_one('button.dragsort-handle')
        assert handle['aria-label'].startswith('Move ')


@pytest.mark.django_db
def test_categories_page_shows_left_drag_handles_without_arrow_buttons(organizer_client, event, shop):
    response = organizer_client.get(_url(event, 'control:event.products.categories'))
    body = response.content.decode()

    assert response.status_code == 200
    assert 'fa-arrow-up' not in body
    assert 'fa-arrow-down' not in body
    rows = _rows(response)
    assert [row['data-dnd-id'] for row in rows] == [str(shop['tickets'].pk), str(shop['drinks'].pk)]
    assert rows[0].find('td').select_one('button.dragsort-handle')['aria-label'] == 'Move Tickets'


@pytest.mark.django_db
def test_dragging_a_product_moves_it_directly_and_persists(organizer_client, event, shop):
    response = _post_order(
        organizer_client, event, 'control:event.products.reorder', [shop['VIP'].pk, shop['Day'].pk, shop['Week'].pk]
    )

    assert response.status_code == 200
    assert response.json() == {'ok': True}
    assert _names_by_category(event) == {'Tickets': ['VIP', 'Day', 'Week'], 'Drinks': ['Tea', 'Coffee', 'Juice']}
    reloaded = organizer_client.get(_url(event, 'control:event.products'))
    assert [row['data-dnd-id'] for row in _rows(reloaded, 0)] == [str(shop[name].pk) for name in ('VIP', 'Day', 'Week')]


@pytest.mark.django_db
def test_page_wide_product_order_keeps_every_product_in_its_category(organizer_client, event, shop):
    # The page sends all lists together; each category is reordered on its own.
    order = [shop[name].pk for name in ('Week', 'Day', 'VIP', 'Juice', 'Tea', 'Coffee')]
    assert _post_order(organizer_client, event, 'control:event.products.reorder', order).status_code == 200

    assert _names_by_category(event) == {'Tickets': ['Week', 'Day', 'VIP'], 'Drinks': ['Juice', 'Tea', 'Coffee']}
    with scope(organizer=event.organizer, event=event):
        assert {product.category_id for product in shop['tickets'].products.all()} == {shop['tickets'].pk}
        assert shop['drinks'].products.count() == 3


@pytest.mark.django_db
def test_reordering_part_of_a_category_keeps_the_other_products_in_place(organizer_client, event, shop):
    # Only Day and VIP were on the page (for example, because of pagination).
    response = _post_order(organizer_client, event, 'control:event.products.reorder', [shop['VIP'].pk, shop['Day'].pk])

    assert response.status_code == 200
    assert _names_by_category(event) == {'Tickets': ['VIP', 'Week', 'Day'], 'Drinks': ['Tea', 'Coffee', 'Juice']}


@pytest.mark.django_db
def test_existing_order_with_tied_positions_is_kept_when_dragging(organizer_client, event, shop):
    with scope(organizer=event.organizer, event=event):
        Product.objects.filter(pk__in=[shop['Tea'].pk, shop['Coffee'].pk, shop['Juice'].pk]).update(position=0)
    before = _public_shop(event)[1][1]
    assert sorted(before) == ['Coffee', 'Juice', 'Tea']

    # Moving the first drink to the end keeps the others as the shop showed them.
    pks = {str(shop[name].name): shop[name].pk for name in ('Tea', 'Coffee', 'Juice')}
    new_order = [*before[1:], before[0]]
    assert (
        _post_order(
            organizer_client, event, 'control:event.products.reorder', [pks[name] for name in new_order]
        ).status_code
        == 200
    )

    assert _public_shop(event)[1][1] == new_order
    with scope(organizer=event.organizer, event=event):
        positions = sorted(Product.objects.filter(category=shop['drinks']).values_list('position', flat=True))
    assert positions == [0, 1, 2]


@pytest.mark.django_db
def test_dragging_a_category_reorders_it_and_updates_the_public_shop(organizer_client, event, shop):
    assert [name for name, _ in _public_shop(event)] == ['Tickets', 'Drinks']

    response = _post_order(
        organizer_client, event, 'control:event.products.categories.reorder', [shop['drinks'].pk, shop['tickets'].pk]
    )

    assert response.status_code == 200
    assert _public_shop(event) == [('Drinks', ['Tea', 'Coffee', 'Juice']), ('Tickets', ['Day', 'Week', 'VIP'])]
    reloaded = organizer_client.get(_url(event, 'control:event.products.categories'))
    assert [row['data-dnd-id'] for row in _rows(reloaded)] == [str(shop['drinks'].pk), str(shop['tickets'].pk)]


@pytest.mark.django_db
def test_product_order_is_reflected_in_the_public_shop(organizer_client, event, shop):
    _post_order(organizer_client, event, 'control:event.products.reorder', [shop['Juice'].pk, shop['Tea'].pk])

    assert _public_shop(event) == [('Tickets', ['Day', 'Week', 'VIP']), ('Drinks', ['Juice', 'Coffee', 'Tea'])]


@pytest.mark.django_db
@pytest.mark.parametrize(
    ('name', 'ids'),
    [
        ('control:event.products.reorder', lambda shop: [shop['VIP'].pk, shop['Day'].pk]),
        ('control:event.products.categories.reorder', lambda shop: [shop['drinks'].pk, shop['tickets'].pk]),
    ],
)
def test_reordering_clears_the_cached_public_shop(organizer_client, event, shop, name, ids):
    with mock.patch.object(NamespacedCache, 'clear') as clear:
        assert _post_order(organizer_client, event, name, ids(shop)).status_code == 200
    clear.assert_called()


@pytest.mark.django_db
def test_unchanged_order_writes_nothing(organizer_client, event, shop):
    with mock.patch.object(Product.objects, 'bulk_update') as bulk_update:
        order = [shop['Day'].pk, shop['Week'].pk, shop['VIP'].pk]
        assert _post_order(organizer_client, event, 'control:event.products.reorder', order).status_code == 200
    bulk_update.assert_not_called()


@pytest.mark.django_db
@pytest.mark.parametrize(
    'body',
    ['not json', json.dumps({}), json.dumps({'ids': []}), json.dumps({'ids': ['x']}), json.dumps({'ids': ['1', '1']})],
)
@pytest.mark.parametrize('name', ['control:event.products.reorder', 'control:event.products.categories.reorder'])
def test_malformed_reorder_requests_are_rejected(organizer_client, event, shop, name, body):
    response = organizer_client.post(_url(event, name), body, content_type='application/json')

    assert response.status_code == 400
    assert _names_by_category(event) == {'Tickets': ['Day', 'Week', 'VIP'], 'Drinks': ['Tea', 'Coffee', 'Juice']}


@pytest.mark.django_db
def test_ids_from_another_event_are_rejected(organizer_client, event, shop, organizer):
    other = event.__class__.objects.create(
        organizer=organizer, name='Other', slug='other-event', date_from=event.date_from
    )
    with scope(organizer=other.organizer, event=other):
        foreign_product = Product.objects.create(event=other, name='Foreign', default_price=Decimal('1.00'))
        foreign_category = ProductCategory.objects.create(event=other, name='Foreign')

    products = _post_order(
        organizer_client, event, 'control:event.products.reorder', [foreign_product.pk, shop['Day'].pk]
    )
    categories = _post_order(
        organizer_client, event, 'control:event.products.categories.reorder', [foreign_category.pk, shop['tickets'].pk]
    )

    assert products.status_code == 400
    assert categories.status_code == 400
    assert _public_shop(event)[0] == ('Tickets', ['Day', 'Week', 'VIP'])


@pytest.mark.django_db
@pytest.mark.parametrize('name', ['control:event.products.reorder', 'control:event.products.categories.reorder'])
def test_reordering_needs_post(organizer_client, event, shop, name):
    assert organizer_client.get(_url(event, name)).status_code == 405


@pytest.mark.django_db
@pytest.mark.parametrize(
    ('name', 'ids'),
    [
        ('control:event.products.reorder', lambda shop: [shop['VIP'].pk, shop['Day'].pk]),
        ('control:event.products.categories.reorder', lambda shop: [shop['drinks'].pk, shop['tickets'].pk]),
    ],
)
def test_reordering_needs_permission_to_change_products(client, event, organizer, shop, name, ids):
    viewer = User.objects.create_user(email='viewer@example.org', password='x')
    team = Team.objects.create(organizer=organizer, name='Viewers', all_events=True, can_view_orders=True)
    team.members.add(viewer)
    client.force_login(viewer)

    response = _post_order(client, event, name, ids(shop))

    assert response.status_code == 403
    assert _public_shop(event) == [('Tickets', ['Day', 'Week', 'VIP']), ('Drinks', ['Tea', 'Coffee', 'Juice'])]


@pytest.mark.django_db
@pytest.mark.parametrize(
    'old_path',
    ['products/{product}/up', 'products/{product}/down', 'categories/{category}/up', 'categories/{category}/down'],
)
def test_old_arrow_urls_are_gone(organizer_client, event, shop, old_path):
    path = old_path.format(product=shop['Day'].pk, category=shop['tickets'].pk)
    response = organizer_client.get(f'/control/event/{event.organizer.slug}/{event.slug}/{path}')

    assert response.status_code == 404


@pytest.mark.django_db
def test_products_without_a_category_can_be_reordered(organizer_client, event, shop):
    with scope(organizer=event.organizer, event=event):
        loose = [
            Product.objects.create(event=event, name=name, position=position, default_price=Decimal('5.00'))
            for position, name in enumerate(('Sticker', 'Poster', 'Badge'))
        ]

    response = _post_order(
        organizer_client, event, 'control:event.products.reorder', [loose[2].pk, loose[0].pk, loose[1].pk]
    )

    assert response.status_code == 200
    with scope(organizer=event.organizer, event=event):
        names = [str(p.name) for p in Product.objects.filter(event=event, category__isnull=True).order_by('position')]
        assert names == ['Badge', 'Sticker', 'Poster']
        assert Product.objects.filter(pk__in=[p.pk for p in loose], category__isnull=False).count() == 0
    assert _names_by_category(event)['Tickets'] == ['Day', 'Week', 'VIP']
