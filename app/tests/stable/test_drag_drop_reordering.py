from datetime import timedelta
from decimal import Decimal

import pytest
from bs4 import BeautifulSoup
from django.test import Client
from django.urls import reverse
from django.utils.timezone import now
from django_scopes import scope

from eventyay.base.models import (
    Event,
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


@pytest.fixture
def drag_drop_env(settings):
    settings.SITE_URL = 'https://testserver'
    settings.SITE_NETLOC = 'testserver'
    settings.CACHES = {
        'default': {
            'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
            'LOCATION': 'drag-drop-reordering-test',
        }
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
        {'ids': [cat_a.pk, foreign_cat.pk]},
        {},
    ):
        resp = client.post(reorder_url, data=bad_payload, content_type='application/json')
        assert resp.status_code == 400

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

    # Cross-category and mismatched-category requests are rejected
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
