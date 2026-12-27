import json
from decimal import Decimal

import pytest
from bs4 import BeautifulSoup
from django.test import Client
from django.urls import reverse
from django_scopes import scope

from eventyay.base.cache import ObjectRelatedCache
from eventyay.base.models import Event, ProductCategory, Question


pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def site(settings):
    settings.SITE_URL = 'https://testserver'
    settings.SITE_NETLOC = 'testserver'


@pytest.fixture
def catalog(event):
    event.tickets_published = True
    event.sales_channels = ['web']
    event.save(update_fields=['tickets_published', 'sales_channels'])
    with scope(event=event, organizer=event.organizer):
        quota = event.quotas.create(name='All', size=100)
        passes = event.categories.create(name='Passes', position=2)
        extras = event.categories.create(name='Extras', position=5)
        products = [
            event.products.create(name=name, position=i * 2, category=category, default_price=Decimal('10'))
            for i, (name, category) in enumerate(
                [
                    ('Student', passes),
                    ('Virtual', passes),
                    ('Supporter', passes),
                    ('Shirt', extras),
                ]
            )
        ]
        quota.products.add(*products)
    return products


def url(event, name, **kwargs):
    return reverse(f'control:event.{name}', kwargs={'organizer': event.organizer.slug, 'event': event.slug, **kwargs})


def lists(client, path):
    response = client.get(path, secure=True)
    assert response.status_code == 200
    return BeautifulSoup(response.content, 'lxml').select('[data-dnd-url]')


def row_ids(group):
    return [row['data-dnd-id'] for row in group.select('[data-dnd-id]')]


def move(client, path, previous, ids):
    return client.post(path, {'previous': previous, 'ids': ids}, content_type='application/json', secure=True)


def shop(event):
    response = Client().get(f'/{event.organizer.slug}/{event.slug}/', secure=True)
    assert response.status_code == 200
    return [h.get_text(strip=True) for h in BeautifulSoup(response.content, 'lxml').select('h3, h4')]


def widget(event):
    response = Client().get(f'/{event.organizer.slug}/{event.slug}/widget/product_list', secure=True)
    assert response.status_code == 200
    return [
        (category['name'], [item['name'] for item in category['items']])
        for category in response.json()['items_by_category']
    ]


def test_product_and_category_order_in_warm_shop(
    organizer_client, event, catalog, django_capture_on_commit_callbacks, settings
):
    # Enable caching in the legacy test settings, which use database sessions.
    if settings.CACHES['default']['BACKEND'] == 'django.core.cache.backends.dummy.DummyCache':
        settings.CACHES = {
            **settings.CACHES,
            'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache', 'LOCATION': 'ticket-order'},
        }
    path = url(event, 'products')
    passes, extras = lists(organizer_client, path)
    (categories,) = lists(organizer_client, url(event, 'products.categories'))
    for group in (passes, extras, categories):
        for row in group.select('tr'):
            assert row.find('td').select_one('button.dragsort-handle[aria-label] svg')
            assert not row.select('.fa-arrow-up, .fa-arrow-down')
            assert len(row.select('.list-actions a')) == 3

    assert shop(event)[:6] == ['Passes', 'Student', 'Virtual', 'Supporter', 'Extras', 'Shirt']
    assert widget(event) == [('Passes', ['Student', 'Virtual', 'Supporter']), ('Extras', ['Shirt'])]
    cache = ObjectRelatedCache(event)
    cache.set('shop-preview', 'old')
    assert cache.get('shop-preview') == 'old'
    ids = row_ids(passes)
    new = [ids[2], ids[0], ids[1]]
    with django_capture_on_commit_callbacks(execute=True):
        assert move(organizer_client, passes['data-dnd-url'], ids, new).status_code == 204
    assert ObjectRelatedCache(event).get('shop-preview') is None
    assert row_ids(lists(organizer_client, path)[0]) == new
    assert shop(event)[:6] == ['Passes', 'Supporter', 'Student', 'Virtual', 'Extras', 'Shirt']
    assert widget(event) == [('Passes', ['Supporter', 'Student', 'Virtual']), ('Extras', ['Shirt'])]
    ids = row_ids(categories)
    with django_capture_on_commit_callbacks(execute=True):
        assert move(organizer_client, categories['data-dnd-url'], ids, ids[::-1]).status_code == 204
    assert row_ids(lists(organizer_client, path)[1]) == new
    assert shop(event)[:6] == ['Extras', 'Shirt', 'Passes', 'Supporter', 'Student', 'Virtual']
    assert widget(event) == [('Extras', ['Shirt']), ('Passes', ['Supporter', 'Student', 'Virtual'])]
    with scope(event=event, organizer=event.organizer):
        assert list(event.products.order_by('pk').values_list('category_id', 'default_price')) == [
            (p.category_id, p.default_price) for p in catalog
        ]


def test_product_and_category_drag_labels_preserve_special_characters(organizer_client, event):
    name = """Artist's "VIP" pass & <guest>"""
    with scope(event=event, organizer=event.organizer):
        category = event.categories.create(name=name)
        event.products.create(name=name, category=category, default_price=10)
    for page in ('products', 'products.categories'):
        (group,) = lists(organizer_client, url(event, page))
        handle = group.select_one('button.dragsort-handle')
        assert handle['aria-label'] == handle['title'] == f'Move {name}'


def test_constraints_stale_order_and_permissions(organizer_client, user, event, catalog, team):
    group, other = lists(organizer_client, url(event, 'products'))
    path = group['data-dnd-url']
    ids = row_ids(group)
    assert organizer_client.get(path, secure=True).status_code == 405
    protected = Client(enforce_csrf_checks=True)
    protected.force_login(user)
    assert protected.post(path, secure=True, HTTP_REFERER='https://testserver/').status_code == 403
    for bad in (None, [], [1], ids[:-1], [ids[0]] * 3, [ids[0], ids[1], row_ids(other)[0]]):
        assert move(organizer_client, path, ids, bad).status_code == 400
    forged = ids + row_ids(other)
    assert move(organizer_client, path, forged, forged[::-1]).status_code == 409
    assert move(organizer_client, path, ids[::-1], ids).status_code == 409
    assert row_ids(lists(organizer_client, url(event, 'products'))[0]) == ids
    team.can_change_items = False
    team.save(update_fields=['can_change_items'])
    assert move(organizer_client, path, ids, ids[::-1]).status_code == 403
    with scope(event=event, organizer=event.organizer):
        assert list(event.products.order_by('pk').values_list('position', flat=True)) == [0, 2, 4, 6]


def test_foreign_event_categories_rejected(organizer_client, event, catalog):
    other = Event.objects.create(
        name='Elsewhere',
        slug='elsewhere',
        organizer=event.organizer,
        date_from=event.date_from,
        date_to=event.date_to,
        currency='USD',
    )
    with scope(event=other, organizer=other.organizer):
        foreign = [str(ProductCategory.objects.create(event=other, name=name).pk) for name in ('One', 'Two')]
    path = url(event, 'products.categories.reorder')
    assert move(organizer_client, path, foreign, foreign[::-1]).status_code == 400


def test_paginated_uncategorized_products_and_ties(organizer_client, event):
    event.tickets_published = True
    event.sales_channels = ['web']
    event.save(update_fields=['tickets_published', 'sales_channels'])
    with scope(event=event, organizer=event.organizer):
        # Equal positions should keep the shop's name order for products on other pages.
        products = {name: event.products.create(name=name, default_price=10) for name in ('B', 'A', 'D', 'C')}
        event.quotas.create(name='Public', size=100).products.add(*products.values())
    assert shop(event)[1:5] == ['A', 'B', 'C', 'D']
    path = url(event, 'products')
    (second,) = lists(organizer_client, path + '?page_size=2&page=2')
    ids = row_ids(second)
    assert ids == [str(products[name].pk) for name in ('C', 'D')]
    assert move(organizer_client, second['data-dnd-url'], ids, ids[::-1]).status_code == 204
    (all_rows,) = lists(organizer_client, path + '?reorder=all')
    assert row_ids(all_rows) == [str(products[name].pk) for name in ('A', 'B')] + ids[::-1]
    assert shop(event)[1:5] == ['A', 'B', 'D', 'C']

    full_order = row_ids(all_rows)
    new_order = [full_order[2], *full_order[:2], full_order[3]]
    assert move(organizer_client, all_rows['data-dnd-url'], full_order, new_order).status_code == 204
    (first,) = lists(organizer_client, path + '?page_size=2&page=1')
    assert row_ids(first) == new_order[:2]
    assert shop(event)[1:5] == ['D', 'A', 'B', 'C']


def test_saved_form_rows_keep_their_parent_and_order(organizer_client, event, catalog):
    ticket, _, _, shirt = catalog
    with scope(event=event, organizer=event.organizer):
        for i, name in enumerate(('Red', 'Green')):
            variant = shirt.variations.create(value=name, position=i)
            event.quotas.get().variations.add(variant)
            category = event.categories.create(name=name, position=i + 10)
            ticket.addons.create(addon_category=category, position=i)
        question = event.questions.create(question='Color', type=Question.TYPE_CHOICE)
        for i, name in enumerate(('Blue', 'Black')):
            question.options.create(answer=name, position=i)
    for path in [
        url(event, 'product', product=shirt.pk),
        url(event, 'product', product=ticket.pk),
        url(event, 'products.questions.edit', question=question.pk),
    ]:
        group = lists(organizer_client, path)[0]
        ids = row_ids(group)
        assert len(ids) == 2
        assert len(group.select('button.dragsort-handle')) == 2
        assert move(organizer_client, group['data-dnd-url'], ids, ids[::-1]).status_code == 204
        assert row_ids(lists(organizer_client, path)[0]) == ids[::-1]
    with scope(event=event, organizer=event.organizer):
        assert list(shirt.variations.values_list('pk', flat=True))[0] == variant.pk
        assert list(ticket.addons.values_list('addon_category_id', flat=True))[0] == category.pk


def test_tax_reorder_only_moves_saved_values(organizer_client, event, team):
    rules = [{'action': 'vat', 'country': country} for country in ('AT', 'DE', 'NL')]
    with scope(event=event, organizer=event.organizer):
        tax = event.tax_rules.create(name='VAT', rate=10, custom_rules=json.dumps(rules))
    path = url(event, 'settings.tax.edit', rule=tax.pk)
    (group,) = lists(organizer_client, path)
    ids = row_ids(group)
    target = group['data-dnd-url']
    assert move(organizer_client, target, ids, ids[::-1]).json() == {'ids': ids[::-1]}
    assert row_ids(lists(organizer_client, path)[0]) == ids[::-1]
    assert move(organizer_client, target, ids, ids[::-1]).status_code == 409
    team.can_change_event_settings = False
    team.save(update_fields=['can_change_event_settings'])
    assert move(organizer_client, target, ids[::-1], ids).status_code == 403
    with scope(event=event, organizer=event.organizer):
        tax.refresh_from_db()
        assert json.loads(tax.custom_rules) == rules[::-1]
        assert tax.rate == 10


@pytest.mark.parametrize('versioned', [True, False])
def test_question_editor_ignores_blank_extras_and_keeps_bound_order(organizer_client, event, catalog, versioned):
    with scope(event=event, organizer=event.organizer):
        question = event.questions.create(question='Color', type=Question.TYPE_CHOICE)
        question.products.add(catalog[0])
        red = question.options.create(answer='Red', position=0)
        green = question.options.create(answer='Green', position=1)
    path = url(event, 'products.questions.edit', question=question.pk)
    response = organizer_client.get(path, secure=True)
    prefix = response.context['formset'].prefix
    data = {
        'question_0': '',
        'type': Question.TYPE_CHOICE,
        'products': [catalog[0].pk],
        f'{prefix}-TOTAL_FORMS': 4,
        f'{prefix}-INITIAL_FORMS': 2,
        f'{prefix}-0-id': red.pk,
        f'{prefix}-0-ORDER': 3,
        f'{prefix}-0-answer_0': 'Red',
        f'{prefix}-1-id': green.pk,
        f'{prefix}-1-ORDER': 2,
        f'{prefix}-1-answer_0': 'Green',
        f'{prefix}-2-ORDER': 1,
        f'{prefix}-2-answer_0': 'Blue',
        f'{prefix}-3-ORDER': 4,
        f'{prefix}-3-answer_0': '',
    }
    if versioned:
        data[f'{prefix}-reorder-version'] = f'{red.pk},{green.pk}'
    invalid = organizer_client.post(path, data, secure=True)
    assert invalid.status_code == 200
    dom = BeautifulSoup(invalid.content, 'lxml')
    hidden = dom.select_one('[data-dnd-version]')
    if versioned:
        assert hidden['value'] == data[f'{prefix}-reorder-version']
    data[hidden['name']] = hidden['value']
    body = dom.select_one('[data-dnd-bound]')
    assert [field['value'] for field in body.select('input[name$="-ORDER"]')] == ['3', '2', '1', '4']

    data['question_0'] = 'Color'
    (group,) = lists(organizer_client, path)
    ids = row_ids(group)
    assert move(organizer_client, group['data-dnd-url'], ids, ids[::-1]).status_code == 204
    stale = organizer_client.post(path, data, secure=True)
    assert stale.status_code == 200
    error = 'The order was changed in another tab.' if versioned else 'The saved order could not be verified.'
    assert error in stale.content.decode()
    with scope(event=event, organizer=event.organizer):
        assert [str(option.answer) for option in question.options.order_by('position')] == ['Green', 'Red']

    reloaded = organizer_client.get(path, secure=True)
    hidden = BeautifulSoup(reloaded.content, 'lxml').select_one('[data-dnd-version]')
    data[hidden['name']] = hidden['value']
    data[f'{prefix}-0-ORDER'], data[f'{prefix}-1-ORDER'] = '1', '2'
    data[f'{prefix}-2-ORDER'] = ''  # Filled extras without an explicit order are appended.
    response = organizer_client.post(path, data, secure=True)
    assert response.status_code == 302
    with scope(event=event, organizer=event.organizer):
        assert [str(option.answer) for option in question.options.order_by('position')] == ['Red', 'Green', 'Blue']


def test_duplicate_tax_conditions_can_be_moved_twice(organizer_client, event):
    first = {'action': 'vat', 'country': 'AT'}
    second = {'action': 'no', 'country': 'DE'}
    with scope(event=event, organizer=event.organizer):
        tax = event.tax_rules.create(name='VAT', rate=10, custom_rules=json.dumps([first, first, second]))
    editor = url(event, 'settings.tax.edit', rule=tax.pk)
    (group,) = lists(organizer_client, editor)
    ids = row_ids(group)
    path = group['data-dnd-url']
    saved = move(organizer_client, path, ids, ids[::-1])
    assert saved.status_code == 200
    canonical = saved.json()['ids']
    assert canonical == [ids[2], ids[0], ids[1]]
    assert move(organizer_client, path, canonical, canonical[::-1]).status_code == 200
    (reloaded,) = lists(organizer_client, editor)
    assert row_ids(reloaded) == ids


def test_list_pages_issue_a_csrf_token_for_reordering(team, event, catalog, user):
    client = Client(enforce_csrf_checks=True)
    client.force_login(user)
    for name in ('products', 'products.categories'):
        response = client.get(url(event, name), secure=True)
        dom = BeautifulSoup(response.content, 'lxml')
        token = dom.select_one('input[name=csrfmiddlewaretoken]')['value']
        group = dom.select_one('[data-dnd-url]')
        ids = row_ids(group)
        saved = client.post(
            group['data-dnd-url'],
            {'previous': ids, 'ids': ids[::-1]},
            content_type='application/json',
            secure=True,
            HTTP_X_CSRFTOKEN=token,
            HTTP_REFERER='https://testserver/',
        )
        assert saved.status_code == 204
