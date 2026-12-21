import shutil
import subprocess
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import pytest
from bs4 import BeautifulSoup
from django.db import DatabaseError
from django.test import Client
from django.urls import reverse
from django.utils.timezone import now
from django_scopes import scope
from redis.exceptions import RedisError

from eventyay.base.models import (
    Event,
    Event_SettingsStore,
    Organizer,
    Product,
    ProductCategory,
    ProductVariation,
    Question,
    QuestionOption,
    Quota,
    TaxRule,
    Team,
    User,
)
from eventyay.base.models.product import ProductAddOn
from eventyay.base.services.tickets import (
    PENDING_REORDER_CACHE_CLEAR_KEY,
    clear_event_cache_safe,
    retry_pending_reorder_cache_clears,
)


@pytest.fixture
def drag_drop_env(settings):
    settings.SITE_URL = 'https://testserver'
    settings.SITE_NETLOC = 'testserver'
    settings.CACHES = {
        **settings.CACHES,
        'default': {
            'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
            'LOCATION': 'drag-drop-reordering-test',
        },
    }
    organizer = Organizer.objects.create(name='Reorder Org', slug='reorder-org')
    event = Event.objects.create(
        organizer=organizer,
        name='Reorder Event',
        slug='reorder-event',
        date_from=now() + timedelta(days=30),
        date_to=now() + timedelta(days=32),
        currency='USD',
        locale='en',
        live=True,
        tickets_published=True,
        plugins='eventyay.plugins.manualpayment',
    )
    event.settings.set('payment_manual__enabled', True)
    editor = User.objects.create_user(
        email='reorder-editor@example.org',
        fullname='Reorder Editor',
        password='password',
    )
    editor_team = Team.objects.create(
        organizer=organizer,
        name='Product Editors',
        all_events=True,
        can_change_items=True,
        can_change_event_settings=True,
    )
    editor_team.members.add(editor)

    readonly_user = User.objects.create_user(
        email='reorder-viewer@example.org',
        fullname='Order Viewer',
        password='password',
    )
    readonly_team = Team.objects.create(
        organizer=organizer,
        name='Order Viewers',
        all_events=True,
        can_view_orders=True,
        can_change_items=False,
    )
    readonly_team.members.add(readonly_user)

    editor_client = Client(HTTP_HOST='testserver')
    editor_client.force_login(editor)
    readonly_client = Client(HTTP_HOST='testserver')
    readonly_client.force_login(readonly_user)

    with scope(organizer=organizer, event=event):
        yield editor_client, readonly_client, event


def control_url(event, name, **extra):
    return reverse(
        name,
        kwargs={'organizer': event.organizer.slug, 'event': event.slug, **extra},
    )


def presale_index_url(event):
    return reverse(
        'presale:event.index',
        kwargs={'organizer': event.organizer.slug, 'event': event.slug},
    )


def make_purchasable_product(event, name, category=None, position=0):
    product = Product.objects.create(
        event=event,
        name=name,
        category=category,
        default_price=Decimal('20.00'),
        position=position,
        active=True,
        admission=True,
    )
    quota = Quota.objects.create(event=event, name=f'Quota {name}', size=100)
    quota.products.add(product)
    return product


@pytest.mark.django_db
def test_categories_page_uses_left_drag_handle_and_keeps_actions(drag_drop_env):
    client, _readonly, event = drag_drop_env
    cat_a = ProductCategory.objects.create(event=event, name='Workshops', position=0)
    cat_b = ProductCategory.objects.create(event=event, name='Main Passes', position=1)

    response = client.get(control_url(event, 'control:event.products.categories'))
    assert response.status_code == 200
    soup = BeautifulSoup(response.content.decode(), 'lxml')

    tbody = soup.select_one('tbody[data-dnd-url]')
    assert tbody is not None
    assert tbody['data-dnd-url'] == control_url(event, 'control:event.products.categories.reorder')
    rows = tbody.select('tr[data-dnd-id]')
    assert [row['data-dnd-id'] for row in rows] == [str(cat_a.pk), str(cat_b.pk)]

    for row in rows:
        first_cell = row.find('td')
        assert 'dragsort-handle-column' in first_cell.get('class', [])
        handle = first_cell.select_one('button.dragsort-handle.dragsort-button')
        assert handle is not None
        assert handle.find('svg') is not None
        assert row.select('.fa-edit')
        assert row.select('.fa-copy')
        assert row.select('.fa-trash')

    assert soup.select('.fa-arrow-up') == []
    assert soup.select('.fa-arrow-down') == []
    assert soup.select('td.list-reorder') == []


@pytest.mark.django_db
def test_single_category_renders_disabled_drag_handle(drag_drop_env):
    client, _readonly, event = drag_drop_env
    ProductCategory.objects.create(event=event, name='Only Category', position=0)

    response = client.get(control_url(event, 'control:event.products.categories'))
    assert response.status_code == 200
    soup = BeautifulSoup(response.content.decode(), 'lxml')

    assert soup.select('span.dragsort-handle.disabled')
    assert soup.select('button.dragsort-handle.dragsort-button') == []


@pytest.mark.django_db
def test_category_reorder_persists_invalidates_cache_and_updates_public_shop(
    drag_drop_env, django_capture_on_commit_callbacks
):
    client, readonly_client, event = drag_drop_env
    cat_a = ProductCategory.objects.create(event=event, name='Alpha Category', position=0)
    cat_b = ProductCategory.objects.create(event=event, name='Beta Category', position=1)
    cat_c = ProductCategory.objects.create(event=event, name='Gamma Category', position=2)
    make_purchasable_product(event, 'Alpha Ticket', category=cat_a, position=0)
    make_purchasable_product(event, 'Beta Ticket', category=cat_b, position=0)
    make_purchasable_product(event, 'Gamma Ticket', category=cat_c, position=0)

    reorder_url = control_url(event, 'control:event.products.categories.reorder')

    # Permissions and method enforcement
    assert client.get(reorder_url).status_code == 405
    assert (
        readonly_client.post(
            reorder_url,
            data={'ids': [cat_c.pk, cat_a.pk, cat_b.pk]},
            content_type='application/json',
        ).status_code
        in (403, 404)
    )

    # Load public shop before reordering and seed an event cache entry
    before_html = client.get(presale_index_url(event)).content.decode()
    assert before_html.index('Alpha Category') < before_html.index('Beta Category') < before_html.index('Gamma Category')
    event.cache.set('presale_order_sentinel', 'cached-before', 60)
    assert event.cache.get('presale_order_sentinel') == 'cached-before'

    # Reorder categories directly to desired positions
    with django_capture_on_commit_callbacks(execute=True):
        response = client.post(
            reorder_url,
            data={'ids': [str(cat_c.pk), str(cat_a.pk), str(cat_b.pk)]},
            content_type='application/json',
        )
    assert response.status_code == 200
    assert response.json() == {'ok': True}

    # Cache invalidated for fresh requests and DB order persisted
    assert Event.objects.get(pk=event.pk).cache.get('presale_order_sentinel') is None
    assert list(event.categories.order_by('position', 'id').values_list('pk', flat=True)) == [
        cat_c.pk,
        cat_a.pk,
        cat_b.pk,
    ]

    # Reloading organizer page reflects new order
    org_soup = BeautifulSoup(client.get(control_url(event, 'control:event.products.categories')).content.decode(), 'lxml')
    assert [r['data-dnd-id'] for r in org_soup.select('tr[data-dnd-id]')] == [
        str(cat_c.pk),
        str(cat_a.pk),
        str(cat_b.pk),
    ]

    # Public ticket shop reflects updated order after reload
    after_html = client.get(presale_index_url(event)).content.decode()
    assert after_html.index('Gamma Category') < after_html.index('Alpha Category') < after_html.index('Beta Category')

    # Partial/paginated slice preserves unrelated categories' slots
    partial_resp = client.post(
        reorder_url,
        data={'ids': [cat_b.pk, cat_a.pk]},
        content_type='application/json',
    )
    assert partial_resp.status_code == 200
    assert list(event.categories.order_by('position', 'id').values_list('pk', flat=True)) == [
        cat_c.pk,
        cat_b.pk,
        cat_a.pk,
    ]


@pytest.mark.django_db
def test_category_reorder_rejects_invalid_and_cross_event_payloads(drag_drop_env):
    client, _readonly, event = drag_drop_env
    cat_a = ProductCategory.objects.create(event=event, name='Cat A', position=0)
    cat_b = ProductCategory.objects.create(event=event, name='Cat B', position=1)

    other_event = Event.objects.create(
        organizer=event.organizer,
        name='Other Event',
        slug='other-reorder-event',
        date_from=now() + timedelta(days=40),
        currency='USD',
        locale='en',
    )
    with scope(organizer=event.organizer, event=other_event):
        foreign_cat = ProductCategory.objects.create(event=other_event, name='Foreign Cat', position=0)

    reorder_url = control_url(event, 'control:event.products.categories.reorder')
    for bad_payload in (
        {'ids': []},
        {'ids': [cat_a.pk, cat_a.pk]},
        {'ids': [True]},
        {'ids': ['not-a-number']},
        {'ids': ['²']},
        {'ids': [10**30]},
        {'ids': ['99999999999999999999999']},
        {'ids': [cat_a.pk, foreign_cat.pk]},
        {'move_id': cat_a.pk, 'direction': 'sideways'},
        {},
    ):
        resp = client.post(reorder_url, data=bad_payload, content_type='application/json')
        assert resp.status_code == 400

    # Stale expected_ids returns 409 Conflict without overwriting the current order
    stale_resp = client.post(
        reorder_url,
        data={'ids': [cat_b.pk, cat_a.pk], 'expected_ids': [cat_b.pk, cat_a.pk]},
        content_type='application/json',
    )
    assert stale_resp.status_code == 409

    assert list(event.categories.order_by('position', 'id').values_list('pk', flat=True)) == [
        cat_a.pk,
        cat_b.pk,
    ]


@pytest.mark.django_db
def test_products_page_groups_tbody_per_category_with_left_drag_handles(drag_drop_env):
    client, _readonly, event = drag_drop_env
    cat_a = ProductCategory.objects.create(event=event, name='Tickets', position=0)
    cat_b = ProductCategory.objects.create(event=event, name='Single Cat', position=1)
    p1 = make_purchasable_product(event, 'Early Bird', category=cat_a, position=0)
    p2 = make_purchasable_product(event, 'Regular Pass', category=cat_a, position=1)
    p3 = make_purchasable_product(event, 'Solo Addon', category=cat_b, position=0)

    response = client.get(control_url(event, 'control:event.products'))
    assert response.status_code == 200
    soup = BeautifulSoup(response.content.decode(), 'lxml')

    tbodies = soup.select('tbody[data-dnd-url]')
    assert len(tbodies) == 2
    reorder_url = control_url(event, 'control:event.products.reorder')
    assert tbodies[0]['data-dnd-url'] == reorder_url
    assert tbodies[0]['data-dnd-category'] == str(cat_a.pk)
    assert [r['data-dnd-id'] for r in tbodies[0].select('tr[data-dnd-id]')] == [str(p1.pk), str(p2.pk)]

    for row in tbodies[0].select('tr[data-dnd-id]'):
        first_cell = row.find('td')
        assert 'dragsort-handle-column' in first_cell.get('class', [])
        assert first_cell.select_one('button.dragsort-handle.dragsort-button') is not None
        assert row.select('.fa-edit')
        assert row.select('.fa-copy')
        assert row.select('.fa-trash')

    # Single-product category disables the handle
    assert tbodies[1]['data-dnd-category'] == str(cat_b.pk)
    assert [r['data-dnd-id'] for r in tbodies[1].select('tr[data-dnd-id]')] == [str(p3.pk)]
    assert tbodies[1].select('span.dragsort-handle.disabled')
    assert tbodies[1].select('button.dragsort-handle.dragsort-button') == []

    assert soup.select('.fa-arrow-up') == []
    assert soup.select('.fa-arrow-down') == []
    assert soup.select('td.list-reorder') == []


@pytest.mark.django_db
def test_product_reorder_enforces_category_boundary_and_updates_public_shop(
    drag_drop_env, django_capture_on_commit_callbacks
):
    client, readonly_client, event = drag_drop_env
    cat_a = ProductCategory.objects.create(event=event, name='Passes', position=0)
    cat_b = ProductCategory.objects.create(event=event, name='Swag', position=1)
    p1 = make_purchasable_product(event, 'Pass First', category=cat_a, position=0)
    p2 = make_purchasable_product(event, 'Pass Second', category=cat_a, position=1)
    p3 = make_purchasable_product(event, 'Pass Third', category=cat_a, position=2)
    swag_1 = make_purchasable_product(event, 'Shirt One', category=cat_b, position=0)
    swag_2 = make_purchasable_product(event, 'Shirt Two', category=cat_b, position=1)
    uncat_1 = make_purchasable_product(event, 'Loose One', category=None, position=0)
    uncat_2 = make_purchasable_product(event, 'Loose Two', category=None, position=1)

    reorder_url = control_url(event, 'control:event.products.reorder')

    # Permission & method checks
    assert client.get(reorder_url).status_code == 405
    assert (
        readonly_client.post(
            reorder_url,
            data={'ids': [p3.pk, p1.pk, p2.pk], 'category': cat_a.pk},
            content_type='application/json',
        ).status_code
        in (403, 404)
    )

    # Cross-category, mismatched-category, and non-ASCII digit category requests are rejected with 400
    assert (
        client.post(
            reorder_url,
            data={'ids': [p1.pk, swag_1.pk], 'category': cat_a.pk},
            content_type='application/json',
        ).status_code
        == 400
    )
    assert (
        client.post(
            reorder_url,
            data={'ids': [p1.pk, p2.pk], 'category': cat_b.pk},
            content_type='application/json',
        ).status_code
        == 400
    )
    assert (
        client.post(
            reorder_url,
            data={'ids': [p1.pk, p2.pk], 'category': '²'},
            content_type='application/json',
        ).status_code
        == 400
    )
    assert (
        client.post(
            reorder_url,
            data={'ids': [p1.pk, p2.pk], 'category': 10**30},
            content_type='application/json',
        ).status_code
        == 400
    )

    # Stale expected_ids returns 409 Conflict and leaves DB order untouched
    stale_product_resp = client.post(
        reorder_url,
        data={'ids': [p3.pk, p1.pk, p2.pk], 'expected_ids': [p2.pk, p1.pk, p3.pk], 'category': cat_a.pk},
        content_type='application/json',
    )
    assert stale_product_resp.status_code == 409
    assert list(
        event.products.filter(category=cat_a).order_by('position', 'id').values_list('pk', flat=True)
    ) == [p1.pk, p2.pk, p3.pk]

    # Verify public shop order before reordering + cache sentinel
    before_html = client.get(presale_index_url(event)).content.decode()
    assert before_html.index('Pass First') < before_html.index('Pass Second') < before_html.index('Pass Third')
    event.cache.set('product_order_sentinel', 'cached-before', 60)
    assert event.cache.get('product_order_sentinel') == 'cached-before'

    # Reorder within cat_a
    with django_capture_on_commit_callbacks(execute=True):
        resp = client.post(
            reorder_url,
            data={'ids': [p3.pk, p1.pk, p2.pk], 'category': cat_a.pk},
            content_type='application/json',
        )
    assert resp.status_code == 200
    assert resp.json() == {'ok': True}
    assert Event.objects.get(pk=event.pk).cache.get('product_order_sentinel') is None

    # cat_a reordered, category assignments unchanged, cat_b untouched
    assert list(
        event.products.filter(category=cat_a).order_by('position', 'id').values_list('pk', flat=True)
    ) == [p3.pk, p1.pk, p2.pk]
    assert list(
        event.products.filter(category=cat_b).order_by('position', 'id').values_list('pk', flat=True)
    ) == [swag_1.pk, swag_2.pk]
    for prod in (p1, p2, p3):
        prod.refresh_from_db()
        assert prod.category_id == cat_a.pk

    # Public shop reflects new product order within cat_a
    after_html = client.get(presale_index_url(event)).content.decode()
    assert after_html.index('Pass Third') < after_html.index('Pass First') < after_html.index('Pass Second')

    # Uncategorized products (category=None) can also be reordered without affecting categorized products
    uncat_resp = client.post(
        reorder_url,
        data={'ids': [uncat_2.pk, uncat_1.pk], 'category': None},
        content_type='application/json',
    )
    assert uncat_resp.status_code == 200
    assert list(
        event.products.filter(category__isnull=True).order_by('position', 'id').values_list('pk', flat=True)
    ) == [uncat_2.pk, uncat_1.pk]


@pytest.mark.django_db
def test_formset_pages_replace_up_down_buttons_with_left_drag_handles(drag_drop_env):
    client, _readonly, event = drag_drop_env
    addon_cat = ProductCategory.objects.create(event=event, name='Workshop Addons', is_addon=True, position=0)
    product = Product.objects.create(
        event=event,
        name='Conference Ticket',
        default_price=Decimal('50.00'),
        active=True,
        admission=True,
    )
    ProductVariation.objects.create(product=product, value='Standard', position=0)
    ProductVariation.objects.create(product=product, value='VIP', position=1)
    ProductAddOn.objects.create(base_product=product, addon_category=addon_cat, position=0)
    tax_rule = TaxRule.objects.create(event=event, name='VAT', rate=Decimal('19.00'))
    question = Question.objects.create(
        event=event,
        question='T-shirt size',
        type=Question.TYPE_CHOICE,
        position=0,
    )
    QuestionOption.objects.create(question=question, answer='Small', position=0)
    QuestionOption.objects.create(question=question, answer='Large', position=1)

    pages = [
        control_url(event, 'control:event.settings.tax.edit', rule=tax_rule.pk),
        control_url(event, 'control:event.product', product=product.pk),
        control_url(event, 'control:event.products.questions.edit', question=question.pk),
    ]
    for url in pages:
        resp = client.get(url)
        assert resp.status_code == 200, url
        soup = BeautifulSoup(resp.content.decode(), 'lxml')
        sortable_bodies = soup.select('[data-formset-body][data-formset-sortable]')
        assert sortable_bodies, url
        assert soup.select('[data-formset-move-up-button]') == [], url
        assert soup.select('[data-formset-move-down-button]') == [], url
        assert soup.select('.fa-arrow-up') == [], url
        assert soup.select('.fa-arrow-down') == [], url
        # Every rendered formset row has the shared drag handle and keeps delete
        for body in sortable_bodies:
            for row in body.select(':scope > [data-formset-form]'):
                assert row.select_one('button.dragsort-handle.dragsort-button') is not None, url
                assert row.select_one('[data-formset-delete-button]') is not None, url

    # Reordering via formset ORDER inputs persists on save
    edit_q_url = control_url(event, 'control:event.products.questions.edit', question=question.pk)
    opts = list(question.options.order_by('position', 'id'))
    post_resp = client.post(
        edit_q_url,
        data={
            'question_0': 'T-shirt size',
            'type': Question.TYPE_CHOICE,
            'identifier': question.identifier,
            'products': [str(product.pk)],
            'form-TOTAL_FORMS': '2',
            'form-INITIAL_FORMS': '2',
            'form-MIN_NUM_FORMS': '0',
            'form-MAX_NUM_FORMS': '1000',
            'form-0-id': str(opts[0].pk),
            'form-0-answer_0': 'Small',
            'form-0-ORDER': '2',
            'form-1-id': str(opts[1].pk),
            'form-1-answer_0': 'Large',
            'form-1-ORDER': '1',
        },
    )
    assert post_resp.status_code == 302
    assert list(question.options.order_by('position', 'id').values_list('pk', flat=True)) == [
        opts[1].pk,
        opts[0].pk,
    ]

    # Submitting a blank untouched extra answer option does not insert an empty QuestionOption
    blank_opt_resp = client.post(
        edit_q_url,
        data={
            'question_0': 'T-shirt size',
            'type': Question.TYPE_CHOICE,
            'identifier': question.identifier,
            'products': [str(product.pk)],
            'form-TOTAL_FORMS': '3',
            'form-INITIAL_FORMS': '2',
            'form-MIN_NUM_FORMS': '0',
            'form-MAX_NUM_FORMS': '1000',
            'form-0-id': str(opts[1].pk),
            'form-0-answer_0': 'Large',
            'form-0-ORDER': '1',
            'form-1-id': str(opts[0].pk),
            'form-1-answer_0': 'Small',
            'form-1-ORDER': '2',
            'form-2-id': '',
            'form-2-answer_0': '',
            'form-2-ORDER': '',
        },
    )
    assert blank_opt_resp.status_code == 302
    assert list(question.options.order_by('position', 'id').values_list('pk', flat=True)) == [
        opts[1].pk,
        opts[0].pk,
    ]


@pytest.mark.django_db
def test_paginated_categories_and_products_support_cross_page_reordering(drag_drop_env):
    client, _readonly, event = drag_drop_env
    categories = [
        ProductCategory.objects.create(event=event, name=f'Category {idx:02d}', position=idx)
        for idx in range(26)
    ]

    # Page 2 has only 1 category, yet its drag handle remains enabled and exposes prev-page navigation
    cat_list_url = control_url(event, 'control:event.products.categories')
    page2_resp = client.get(f'{cat_list_url}?page=2')
    assert page2_resp.status_code == 200
    page2_soup = BeautifulSoup(page2_resp.content.decode(), 'lxml')
    cat_tbody = page2_soup.select_one('tbody[data-dnd-url]')
    assert cat_tbody is not None
    assert cat_tbody.get('data-dnd-has-prev') == 'true'
    assert cat_tbody.get('data-dnd-prev-id') == str(categories[24].pk)
    assert cat_tbody.select('button.dragsort-handle.dragsort-button')
    assert page2_soup.select('span.dragsort-handle.disabled') == []
    assert any('page_size=all' in a.get('href', '') for a in page2_soup.select('a[href]'))

    # Show all renders all 26 categories on a single page without storing 'all' in the integer session key
    all_cats_resp = client.get(f'{cat_list_url}?page_size=all')
    assert all_cats_resp.status_code == 200
    all_cats_soup = BeautifulSoup(all_cats_resp.content.decode(), 'lxml')
    assert len(all_cats_soup.select('tr[data-dnd-id]')) == 26
    assert client.session.get('stored_page_size_event.products.categories') != 'all'
    assert client.session.get('stored_page_size_event.products.categories_show_all') is True
    # Switching back to an integer page size clears the _show_all flag
    assert client.get(f'{cat_list_url}?page_size=25').status_code == 200
    assert client.session.get('stored_page_size_event.products.categories') == 25
    assert 'stored_page_size_event.products.categories_show_all' not in client.session

    # Stale boundary neighbor on cross-page move is rejected with 409 Conflict
    cat_reorder_url = control_url(event, 'control:event.products.categories.reorder')
    stale_neighbor_resp = client.post(
        cat_reorder_url,
        data={
            'move_id': categories[25].pk,
            'direction': 'prev',
            'expected_ids': [categories[25].pk],
            'expected_neighbor_id': categories[0].pk,
        },
        content_type='application/json',
    )
    assert stale_neighbor_resp.status_code == 409

    # Cross-page step move with matching boundary neighbor swaps category #26 ahead of category #25
    move_resp = client.post(
        cat_reorder_url,
        data={
            'move_id': categories[25].pk,
            'direction': 'prev',
            'expected_ids': [categories[25].pk],
            'expected_neighbor_id': categories[24].pk,
        },
        content_type='application/json',
    )
    assert move_resp.status_code == 200
    reordered_cat_pks = list(event.categories.order_by('position', 'id').values_list('pk', flat=True))
    assert reordered_cat_pks[24] == categories[25].pk
    assert reordered_cat_pks[25] == categories[24].pk

    # Products in a single category spanning pages also keep handle enabled and allow cross-page move
    big_cat = categories[0]
    products = [
        make_purchasable_product(event, f'Ticket {idx:02d}', category=big_cat, position=idx)
        for idx in range(26)
    ]
    prod_list_url = control_url(event, 'control:event.products')
    prod_page2 = client.get(f'{prod_list_url}?page=2')
    assert prod_page2.status_code == 200
    prod_page2_soup = BeautifulSoup(prod_page2.content.decode(), 'lxml')
    prod_tbody = prod_page2_soup.select_one('tbody[data-dnd-url]')
    assert prod_tbody is not None
    assert prod_tbody.get('data-dnd-has-prev') == 'true'
    assert prod_tbody.get('data-dnd-prev-id') == str(products[24].pk)
    assert prod_tbody.select('button.dragsort-handle.dragsort-button')
    assert prod_page2_soup.select('span.dragsort-handle.disabled') == []

    prod_reorder_url = control_url(event, 'control:event.products.reorder')
    assert (
        client.post(
            prod_reorder_url,
            data={
                'move_id': products[25].pk,
                'direction': 'prev',
                'category': big_cat.pk,
                'expected_ids': [products[25].pk],
                'expected_neighbor_id': products[0].pk,
            },
            content_type='application/json',
        ).status_code
        == 409
    )
    prod_move_resp = client.post(
        prod_reorder_url,
        data={
            'move_id': products[25].pk,
            'direction': 'prev',
            'category': big_cat.pk,
            'expected_ids': [products[25].pk],
            'expected_neighbor_id': products[24].pk,
        },
        content_type='application/json',
    )
    assert prod_move_resp.status_code == 200
    reordered_prod_pks = list(
        event.products.filter(category=big_cat).order_by('position', 'id').values_list('pk', flat=True)
    )
    assert reordered_prod_pks[24] == products[25].pk
    assert reordered_prod_pks[25] == products[24].pk

    # Show all renders all 26 products on one page
    all_prods_resp = client.get(f'{prod_list_url}?page_size=all')
    assert all_prods_resp.status_code == 200
    all_prods_soup = BeautifulSoup(all_prods_resp.content.decode(), 'lxml')
    assert len(all_prods_soup.select('tr[data-dnd-id]')) == 26


@pytest.mark.django_db
def test_product_edit_with_blank_extra_addon_row_saves_cleanly(drag_drop_env):
    client, _readonly, event = drag_drop_env
    addon_cat = ProductCategory.objects.create(event=event, name='Addon Cat', is_addon=True, position=0)
    product = Product.objects.create(
        event=event,
        name='Base Ticket',
        default_price=Decimal('50.00'),
        active=True,
        admission=True,
    )
    existing_addon = ProductAddOn.objects.create(
        base_product=product,
        addon_category=addon_cat,
        min_count=0,
        max_count=1,
        position=0,
    )

    edit_url = control_url(event, 'control:event.product', product=product.pk)
    get_resp = client.get(edit_url)
    assert get_resp.status_code == 200
    soup = BeautifulSoup(get_resp.content.decode(), 'lxml')
    addon_formset = soup.select_one('[data-formset-prefix="addons"]')
    assert addon_formset is not None
    form = addon_formset.find_parent('form')
    assert form is not None

    # Build a realistic POST payload from the rendered product form and add a blank extra add-on row
    post_data: dict[str, str | list[str]] = {}

    def add_field(field_name: str, field_value: str):
        if field_name in post_data:
            existing = post_data[field_name]
            if isinstance(existing, list):
                existing.append(field_value)
            else:
                post_data[field_name] = [existing, field_value]
        else:
            post_data[field_name] = field_value

    for inp in form.select('input[name], select[name], textarea[name]'):
        name = inp['name']
        if inp.name == 'input':
            itype = (inp.get('type') or 'text').lower()
            if itype in ('submit', 'button', 'reset', 'file'):
                continue
            if itype in ('checkbox', 'radio'):
                if inp.has_attr('checked'):
                    add_field(name, inp.get('value', 'on'))
                continue
            add_field(name, inp.get('value', ''))
        elif inp.name == 'select':
            selected = inp.select('option[selected]')
            if inp.has_attr('multiple'):
                post_data[name] = [opt.get('value', '') for opt in selected]
            elif selected:
                add_field(name, selected[0].get('value', ''))
            else:
                add_field(name, '')
        elif inp.name == 'textarea':
            add_field(name, inp.text)

    # Add an untouched blank extra add-on row with empty ORDER (as preserved by dragndroplist.js)
    addon_prefix = 'addons'
    total = int(post_data[f'{addon_prefix}-TOTAL_FORMS'])
    post_data[f'{addon_prefix}-TOTAL_FORMS'] = str(total + 1)
    post_data[f'{addon_prefix}-{total}-id'] = ''
    post_data[f'{addon_prefix}-{total}-addon_category'] = ''
    post_data[f'{addon_prefix}-{total}-min_count'] = '0'
    post_data[f'{addon_prefix}-{total}-max_count'] = '1'
    post_data[f'{addon_prefix}-{total}-ORDER'] = ''

    post_resp = client.post(edit_url, data=post_data)
    assert post_resp.status_code == 302
    assert list(product.addons.values_list('pk', flat=True)) == [existing_addon.pk]


@pytest.mark.django_db
def test_product_formset_validation_error_retry_preserves_order_and_deletion(drag_drop_env):
    client, _readonly, event = drag_drop_env
    addon_cat_a = ProductCategory.objects.create(event=event, name='Addon A', is_addon=True, position=0)
    addon_cat_b = ProductCategory.objects.create(event=event, name='Addon B', is_addon=True, position=1)
    product = Product.objects.create(
        event=event,
        name='Retry Ticket',
        default_price=Decimal('50.00'),
        active=True,
        admission=True,
    )
    addon_a = ProductAddOn.objects.create(
        base_product=product,
        addon_category=addon_cat_a,
        min_count=0,
        max_count=1,
        position=0,
    )
    addon_b = ProductAddOn.objects.create(
        base_product=product,
        addon_category=addon_cat_b,
        min_count=0,
        max_count=1,
        position=1,
    )

    edit_url = control_url(event, 'control:event.product', product=product.pk)
    soup = BeautifulSoup(client.get(edit_url).content.decode(), 'lxml')
    form = soup.select_one('[data-formset-prefix="addons"]').find_parent('form')

    def extract_post_data(target_form):
        data: dict[str, str | list[str]] = {}
        for inp in target_form.select('input[name], select[name], textarea[name]'):
            name = inp['name']
            if inp.name == 'input':
                itype = (inp.get('type') or 'text').lower()
                if itype in ('submit', 'button', 'reset', 'file'):
                    continue
                if itype in ('checkbox', 'radio'):
                    if inp.has_attr('checked'):
                        existing = data.get(name)
                        val = inp.get('value', 'on')
                        if existing is None:
                            data[name] = val
                        elif isinstance(existing, list):
                            existing.append(val)
                        else:
                            data[name] = [existing, val]
                    continue
                data[name] = inp.get('value', '')
            elif inp.name == 'select':
                selected = inp.select('option[selected]')
                if inp.has_attr('multiple'):
                    data[name] = [opt.get('value', '') for opt in selected]
                elif selected:
                    data[name] = selected[0].get('value', '')
                else:
                    data[name] = ''
            elif inp.name == 'textarea':
                data[name] = inp.text
        return data

    # Swap add-on ORDER values and trigger a validation error via empty product name
    invalid_data = extract_post_data(form)
    invalid_data['name_0'] = ''
    invalid_data['addons-0-ORDER'] = '2'
    invalid_data['addons-1-ORDER'] = '1'
    err_resp = client.post(edit_url, data=invalid_data)
    assert err_resp.status_code == 200
    err_soup = BeautifulSoup(err_resp.content.decode(), 'lxml')
    err_form = err_soup.select_one('[data-formset-prefix="addons"]').find_parent('form')

    # Re-rendered form retains submitted ORDER values and original prefixes for delete inputs
    assert err_form.select_one('input[name="addons-0-ORDER"]')['value'] == '2'
    assert err_form.select_one('input[name="addons-1-ORDER"]')['value'] == '1'
    assert err_form.select_one('input[name="addons-0-DELETE"]') is not None
    assert err_form.select_one('input[name="addons-1-DELETE"]') is not None

    # Retry with valid name and delete addons-0; addons-1 stays saved
    retry_data = extract_post_data(err_form)
    retry_data['name_0'] = 'Retry Ticket Fixed'
    retry_data['addons-0-DELETE'] = 'on'
    retry_resp = client.post(edit_url, data=retry_data)
    assert retry_resp.status_code == 302
    assert list(product.addons.order_by('position', 'id').values_list('pk', flat=True)) == [addon_b.pk]
    assert not ProductAddOn.objects.filter(pk=addon_a.pk).exists()


@pytest.mark.django_db
def test_reorder_tolerates_cache_clear_failure_and_concurrent_edit_preserves_position(
    drag_drop_env, django_capture_on_commit_callbacks
):
    client, _readonly, event = drag_drop_env
    cat_a = ProductCategory.objects.create(event=event, name='First Cat', position=0)
    cat_b = ProductCategory.objects.create(event=event, name='Second Cat', position=1)

    reorder_url = control_url(event, 'control:event.products.categories.reorder')
    event.cache.set('stale_order_sentinel', 'before-reorder', 60)
    assert event.cache.get('stale_order_sentinel') == 'before-reorder'
    with (
        patch('eventyay.base.cache.ObjectRelatedCache.clear', side_effect=RedisError('redis down')),
        django_capture_on_commit_callbacks(execute=True),
    ):
        resp = client.post(
            reorder_url,
            data={'ids': [cat_b.pk, cat_a.pk]},
            content_type='application/json',
        )
    assert resp.status_code == 200
    assert resp.json() == {'ok': True}
    assert list(event.categories.order_by('position', 'id').values_list('pk', flat=True)) == [
        cat_b.pk,
        cat_a.pk,
    ]
    # Failed invalidation is retained in Event_SettingsStore for retry
    assert Event_SettingsStore.objects.filter(
        object=event, key=PENDING_REORDER_CACHE_CLEAR_KEY
    ).exists()

    # Once cache recovers, resubmitting the same (no-op) order flushes the pending invalidation
    with django_capture_on_commit_callbacks(execute=True):
        noop_resp = client.post(
            reorder_url,
            data={'ids': [cat_b.pk, cat_a.pk]},
            content_type='application/json',
        )
    assert noop_resp.status_code == 200
    assert Event.objects.get(pk=event.pk).cache.get('stale_order_sentinel') is None
    assert not Event_SettingsStore.objects.filter(
        object=event, key=PENDING_REORDER_CACHE_CLEAR_KEY
    ).exists()

    # Periodic task also retries any pending invalidation markers automatically
    Event.objects.get(pk=event.pk).cache.set('periodic_sentinel', 'stale', 60)
    Event_SettingsStore.objects.update_or_create(
        object=event, key=PENDING_REORDER_CACHE_CLEAR_KEY, defaults={'value': '1'}
    )
    retry_pending_reorder_cache_clears(sender=None)
    assert Event.objects.get(pk=event.pk).cache.get('periodic_sentinel') is None
    assert not Event_SettingsStore.objects.filter(
        object=event, key=PENDING_REORDER_CACHE_CLEAR_KEY
    ).exists()

    # A concurrent newer failure marker written during cache.clear() is not deleted by an older clear
    Event_SettingsStore.objects.update_or_create(
        object=event, key=PENDING_REORDER_CACHE_CLEAR_KEY, defaults={'value': 'older-token'}
    )

    def clear_while_newer_marker_written():
        Event_SettingsStore.objects.update_or_create(
            object=event, key=PENDING_REORDER_CACHE_CLEAR_KEY, defaults={'value': 'newer-token'}
        )

    with patch('eventyay.base.cache.ObjectRelatedCache.clear', side_effect=clear_while_newer_marker_written):
        assert clear_event_cache_safe(event) is True
    assert (
        Event_SettingsStore.objects.filter(object=event, key=PENDING_REORDER_CACHE_CLEAR_KEY)
        .values_list('value', flat=True)
        .first()
        == 'newer-token'
    )
    Event_SettingsStore.objects.filter(object=event, key=PENDING_REORDER_CACHE_CLEAR_KEY).delete()

    # DatabaseError during marker cleanup or lookup does not fail a committed or no-op reorder
    with (
        patch.object(Event_SettingsStore.objects, 'filter', side_effect=DatabaseError('db hiccup')),
        django_capture_on_commit_callbacks(execute=True),
    ):
        cleanup_err_resp = client.post(
            reorder_url,
            data={'ids': [cat_a.pk, cat_b.pk]},
            content_type='application/json',
        )
        lookup_err_resp = client.post(
            reorder_url,
            data={'ids': [cat_a.pk, cat_b.pk]},
            content_type='application/json',
        )
    assert cleanup_err_resp.status_code == 200
    assert lookup_err_resp.status_code == 200
    # Restore [cat_b, cat_a] order so subsequent concurrent-edit assertion checks position=1
    assert (
        client.post(
            reorder_url,
            data={'ids': [cat_b.pk, cat_a.pk]},
            content_type='application/json',
        ).status_code
        == 200
    )

    # Editing a category while/after another editor reordered it preserves the new DB position
    edit_url = control_url(event, 'control:event.products.categories.edit', category=cat_a.pk)
    orig_get_object = ProductCategory.objects.get

    def load_stale_category(*args, **kwargs):
        obj = orig_get_object(*args, **kwargs)
        # Simulate instance loaded before concurrent reorder set position=1
        obj.position = 0
        return obj

    with patch.object(
        event.categories.__class__,
        'get',
        side_effect=lambda *a, **kw: load_stale_category(event=event, *a, **kw),
    ):
        edit_resp = client.post(edit_url, data={'name_0': 'First Cat Renamed'})
    assert edit_resp.status_code == 302
    cat_a.refresh_from_db()
    assert str(cat_a.name) == 'First Cat Renamed'
    assert cat_a.position == 1


def test_dragndroplist_client_initializer_filled_extra_retry_and_cross_page_lock():
    node = shutil.which('node')
    assert node, 'Node.js is required to test dragndroplist.js client behavior.'

    js_path = Path(__file__).resolve().parents[2] / 'eventyay/static/pretixcontrol/js/ui/dragndroplist.js'
    node_script = r"""
const assert = require('assert');
const fs = require('fs');
const vm = require('vm');

const code = fs.readFileSync(process.argv[1], 'utf8');

function makeControl({ tagName = 'INPUT', type = 'text', name = '', value = '', defaultValue = value, checked = false, defaultChecked = checked }) {
    return {
        tagName,
        type,
        name,
        value,
        defaultValue,
        checked,
        defaultChecked,
        disabled: false,
        multiple: false,
        options: [],
        selectedOptions: [],
    };
}

function makeFormRow({ prefix, idVal = '', orderVal = '', orderDefault = orderVal, addonCat = '', minCount = '0', maxCount = '1' }) {
    const idInput = makeControl({ type: 'hidden', name: `${prefix}-id`, value: idVal, defaultValue: idVal });
    const orderInput = makeControl({ type: 'number', name: `${prefix}-ORDER`, value: orderVal, defaultValue: orderDefault });
    const catSelect = makeControl({ tagName: 'SELECT', type: 'select-one', name: `${prefix}-addon_category`, value: addonCat, defaultValue: addonCat });
    const minInput = makeControl({ type: 'number', name: `${prefix}-min_count`, value: minCount, defaultValue: minCount });
    const maxInput = makeControl({ type: 'number', name: `${prefix}-max_count`, value: maxCount, defaultValue: maxCount });
    const controls = [idInput, orderInput, catSelect, minInput, maxInput];
    const row = {
        prefix,
        parentElement: null,
        dataset: {},
        querySelector(sel) {
            if (sel === 'input[name$="-id"]') return idInput;
            if (sel === 'input[name$="-ORDER"]') return orderInput;
            return null;
        },
        querySelectorAll(sel) {
            if (sel === 'input, select, textarea') return controls;
            return [];
        },
        orderInput,
    };
    return row;
}

// 1. Test bound validation-error retry with initial row + filled extra row + blank extra row
const row0 = makeFormRow({ prefix: 'addons-0', idVal: '10', orderVal: '1', orderDefault: '', addonCat: '1' });
const row1 = makeFormRow({ prefix: 'addons-1', idVal: '', orderVal: '2', orderDefault: '', addonCat: '2' });
const row2 = makeFormRow({ prefix: 'addons-2', idVal: '', orderVal: '3', orderDefault: '', addonCat: '' });
const formsetRows = [row0, row1, row2];

const emptyTemplateScript = {
    textContent: '<select name="addons-__prefix__-addon_category"></select><input type="number" name="addons-__prefix__-min_count" value="0"><input type="number" name="addons-__prefix__-max_count" value="1">',
};
const initialFormsInput = { value: '1' };
const formsetContainer = {
    querySelector(sel) {
        if (sel === 'input[name$="-INITIAL_FORMS"]') return initialFormsInput;
        if (sel === 'script[type="form-template"][data-formset-empty-form]') return emptyTemplateScript;
        return null;
    },
};
const formListeners = {};
const parentForm = {
    addEventListener(type, fn) { formListeners[type] = fn; },
};
const formsetBody = {
    dataset: {},
    closest(sel) {
        if (sel === '[data-formset]') return formsetContainer;
        if (sel === 'form') return parentForm;
        return null;
    },
    querySelectorAll(sel) {
        if (sel.includes('[data-formset-form]')) return formsetRows;
        return [];
    },
    appendChild(row) {
        const idx = formsetRows.indexOf(row);
        if (idx >= 0) formsetRows.splice(idx, 1);
        formsetRows.push(row);
    },
    addEventListener() {},
};
formsetRows.forEach(r => { r.parentElement = formsetBody; });

// 2. Test cross-page move scope locking on an AJAX list [C, D]
const makeDndRow = (id) => {
    const handle = {
        draggable: true,
        disabled: false,
        classList: { contains: () => false },
        focus() {},
        closest(sel) {
            if (sel === '.dragsort-handle') return handle;
            if (sel === '[data-dnd-id]') return row;
            return null;
        },
    };
    const row = {
        dataset: { dndId: id },
        parentElement: null,
        handle,
        matches: (sel) => sel === '[data-dnd-id]',
        insertAdjacentElement() {},
    };
    return row;
};
const dndC = makeDndRow('C');
const dndD = makeDndRow('D');
const dndRows = [dndC, dndD];
let dndKeydownHandler = null;
const dndList = {
    dataset: { dndUrl: '/reorder/', dndHasPrev: 'true', dndPrevId: 'B' },
    closest: () => dndList,
    insertAdjacentElement() {},
    querySelectorAll(sel) {
        if (sel === '.dragsort-handle') return dndRows.map(r => r.handle);
        if (sel === ':scope > [data-dnd-id]') return dndRows;
        return [];
    },
    appendChild(row) {
        const idx = dndRows.indexOf(row);
        if (idx >= 0) dndRows.splice(idx, 1);
        dndRows.push(row);
    },
    addEventListener(type, fn) {
        if (type === 'keydown') dndKeydownHandler = fn;
    },
};
dndRows.forEach(r => { r.parentElement = dndList; });

const sortableInstances = new Map();
global.Sortable = {
    create(el, opts) {
        const inst = { el, opts, disabledHistory: [], disabled: false, option(k, v) { if (k === 'disabled') { this.disabled = v; this.disabledHistory.push(v); } } };
        sortableInstances.set(el, inst);
        return inst;
    },
};
global.DOMParser = class {
    parseFromString(html) {
        if (html && html.includes('data-dnd-url')) {
            const serverList = {
                dataset: { dndUrl: '/reorder/', dndHasPrev: 'true', dndPrevId: 'A' },
                querySelectorAll(sel) {
                    if (sel === ':scope > [data-dnd-id]') {
                        return [{ dataset: { dndId: 'C' } }, { dataset: { dndId: 'D' } }];
                    }
                    return [];
                },
            };
            return {
                querySelectorAll(sel) {
                    if (sel === '[data-dnd-url]') return [serverList];
                    return [];
                },
            };
        }
        return {
            body: {
                querySelectorAll: () => [
                    makeControl({ tagName: 'SELECT', type: 'select-one', name: 'addons-__prefix__-addon_category', value: '' }),
                    makeControl({ type: 'number', name: 'addons-__prefix__-min_count', value: '0' }),
                    makeControl({ type: 'number', name: 'addons-__prefix__-max_count', value: '1' }),
                ],
            },
        };
    }
};
global.MutationObserver = class { observe() {} };
global.AbortSignal = { timeout: () => undefined };

let resolveCrossPageFetch;
let fetchCalls = 0;
const fetchLog = [];
global.fetch = (url, opts = {}) => {
    fetchCalls += 1;
    fetchLog.push({ url, method: opts.method || 'GET', body: opts.body });
    if ((opts.method || 'GET') === 'GET') {
        return Promise.resolve({
            ok: true,
            text: async () => '<tbody data-dnd-url="/reorder/" data-dnd-has-prev="true" data-dnd-prev-id="A"></tbody>',
        });
    }
    return new Promise((resolve) => {
        resolveCrossPageFetch = resolve;
    });
};
global.window = {
    location: { href: 'http://testserver/products/?page=2', reload() {} },
    jQuery: undefined,
};
global.document = {
    readyState: 'complete',
    cookie: '',
    documentElement: { dataset: { formsetsInitialized: 'true' } },
    querySelector: () => null,
    querySelectorAll(sel) {
        if (sel === '[data-dnd-url]') return [dndList];
        if (sel === '[data-formset-body][data-formset-sortable]') return [formsetBody];
        return [];
    },
    createElement() {
        return { className: '', textContent: '', isConnected: true, setAttribute() {}, remove() {} };
    },
    addEventListener() {},
};

vm.runInThisContext(code, { filename: process.argv[1] });

// Untouched blank extra row2 had prefillOrder cleared, while filled extra row1 remains eligible
assert.strictEqual(row2.orderInput.value, '');

// Drag filled extra row1 above initial row0 without editing any fields again
formsetRows.splice(0, formsetRows.length, row1, row0, row2);
sortableInstances.get(formsetBody).opts.onUpdate();
assert.strictEqual(row1.orderInput.value, '1', 'filled bound extra row must get ORDER=1 after drag');
assert.strictEqual(row0.orderInput.value, '2', 'initial row must get ORDER=2 after drag');
assert.strictEqual(row2.orderInput.value, '', 'untouched blank extra row must keep empty ORDER');

// Trigger cross-page ArrowUp on C and verify scope locks immediately while POST is pending
dndKeydownHandler({ key: 'ArrowUp', target: dndC.handle, preventDefault() {} });
const dndSortable = sortableInstances.get(dndList);
assert.strictEqual(dndSortable.disabled, true, 'scope must lock immediately while cross-page POST is pending');

(async () => {
    await Promise.resolve();
    await Promise.resolve();
    assert.strictEqual(fetchCalls, 1, 'cross-page POST should start on microtask');

    // Attempt another keyboard move while pending — must be ignored
    dndKeydownHandler({ key: 'ArrowDown', target: dndC.handle, preventDefault() {} });
    await Promise.resolve();
    assert.strictEqual(fetchCalls, 1, 'moves during pending cross-page POST must be blocked');

    // Reject cross-page POST with HTTP 500 and verify scope unlocks and restores confirmed order
    resolveCrossPageFetch({ ok: false, status: 500, json: async () => ({ error: 'boom' }) });
    await new Promise(resolve => setImmediate(resolve));
    await new Promise(resolve => setImmediate(resolve));
    assert.strictEqual(dndSortable.disabled, false, 'scope must unlock after cross-page failure');
    assert.deepStrictEqual(dndRows.map(r => r.dataset.dndId), ['C', 'D']);

    // Trigger 409 Conflict and verify boundary attributes refresh from server HTML for the next retry
    dndKeydownHandler({ key: 'ArrowUp', target: dndC.handle, preventDefault() {} });
    await Promise.resolve();
    await Promise.resolve();
    // Seed stale boundary attributes while the request is pending so recovery assertions detect regressions
    dndList.dataset.dndHasPrev = 'false';
    dndList.dataset.dndNextId = 'D';
    resolveCrossPageFetch({ ok: false, status: 409, json: async () => ({ error: 'stale' }) });
    await new Promise(resolve => setImmediate(resolve));
    await new Promise(resolve => setImmediate(resolve));
    assert.strictEqual(dndList.dataset.dndPrevId, 'A', 'recovery must refresh data-dnd-prev-id');
    assert.strictEqual(dndList.dataset.dndHasPrev, 'true', 'recovery must refresh data-dnd-has-prev');
    assert.strictEqual(dndList.dataset.dndNextId, undefined, 'recovery must clear omitted data-dnd-next-id');

    // Retry cross-page move and verify it sends the refreshed expected_neighbor_id
    dndKeydownHandler({ key: 'ArrowUp', target: dndC.handle, preventDefault() {} });
    await Promise.resolve();
    await Promise.resolve();
    const retryPayload = JSON.parse(fetchLog[fetchLog.length - 1].body);
    assert.strictEqual(retryPayload.expected_neighbor_id, 'A', 'retry must use refreshed boundary neighbor');
    resolveCrossPageFetch({ ok: true, status: 200, json: async () => ({ ok: true }) });
    await new Promise(resolve => setImmediate(resolve));
})().catch((err) => {
    console.error(err);
    process.exit(1);
});
"""
    subprocess.run([node, '-e', node_script, str(js_path)], check=True)
