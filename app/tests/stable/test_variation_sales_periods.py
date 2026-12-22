import datetime
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest
from bs4 import BeautifulSoup
from django.urls import reverse
from django.utils import translation
from django.utils.timezone import now
from django_scopes import scope

from eventyay.base.models import (
    CartPosition,
    Product,
    ProductAddOn,
    ProductBundle,
    ProductCategory,
    ProductVariation,
    Quota,
    TaxRule,
    Voucher,
)
from eventyay.base.services.cart import CartError, CartManager
from eventyay.base.services.quotas import QuotaAvailability
from eventyay.helpers.daterange import format_variation_sales_date


@dataclass
class VariationCartSetup:
    shirt: Product
    shirt_red: ProductVariation
    shirt_blue: ProductVariation
    ticket: Product


def _extract_form_fields(form):
    data = {}
    for field in form.find_all('input'):
        field_type = field.get('type', 'text')
        if field_type in ('submit', 'image') and not field.has_attr('name'):
            continue

        if field_type in ('checkbox', 'radio'):
            if field.has_attr('checked') and field.has_attr('name'):
                name = field['name']
                value = field.get('value', 'on')
                if name in data:
                    if not isinstance(data[name], list):
                        data[name] = [data[name]]
                    data[name].append(value)
                else:
                    data[name] = value
        elif field.has_attr('name'):
            name = field['name']
            value = field.get('value', '')
            if name in data:
                if not isinstance(data[name], list):
                    data[name] = [data[name]]
                data[name].append(value)
            else:
                data[name] = value

    for textarea in form.find_all('textarea'):
        if not textarea.has_attr('name'):
            continue
        name = textarea['name']
        value = textarea.text or ''
        if name in data:
            if not isinstance(data[name], list):
                data[name] = [data[name]]
            data[name].append(value)
        else:
            data[name] = value

    for select in form.find_all('select'):
        if not select.has_attr('name'):
            continue
        name = select['name']
        options = select.find_all('option')
        is_multiple = select.has_attr('multiple')
        selected_options = [option for option in options if option.has_attr('selected')]
        if not selected_options and options and not is_multiple:
            selected_options = [options[0]]

        if is_multiple:
            value = [option['value'] for option in selected_options]
        elif len(selected_options) == 1:
            value = selected_options[0]['value']
        else:
            value = ''

        if name in data:
            if not isinstance(data[name], list):
                data[name] = [data[name]]
            data[name].append(value)
        else:
            data[name] = value

    return data


@pytest.fixture
def variation_cart_setup(event, settings) -> VariationCartSetup:
    settings.SITE_URL = 'https://testserver'
    settings.SITE_NETLOC = 'testserver'
    settings.CELERY_TASK_ALWAYS_EAGER = True
    event.tickets_published = True
    event.sales_channels = ['web', 'bar']
    event.save(update_fields=['tickets_published', 'sales_channels'])
    event.settings.set('require_registered_account_for_tickets', False)
    event.settings.set('redirect_to_checkout_directly', False)

    with scope(organizer=event.organizer, event=event):
        tr19 = event.tax_rules.create(rate=Decimal('19.00'))
        category = ProductCategory.objects.create(event=event, name='Everything', position=0)
        quota_shirts = Quota.objects.create(event=event, name='Shirts', size=2)
        shirt = Product.objects.create(
            event=event,
            name='T-Shirt',
            category=category,
            default_price=Decimal('12.00'),
            tax_rule=tr19,
        )
        quota_shirts.products.add(shirt)
        shirt_red = ProductVariation.objects.create(product=shirt, default_price=Decimal('14.00'), value='Red')
        shirt_blue = ProductVariation.objects.create(product=shirt, value='Blue')
        quota_shirts.variations.add(shirt_red, shirt_blue)

        quota_tickets = Quota.objects.create(event=event, name='Tickets', size=5)
        ticket = Product.objects.create(
            event=event,
            name='Early-bird ticket',
            category=category,
            default_price=Decimal('23.00'),
            tax_rule=tr19,
        )
        quota_tickets.products.add(ticket)

        quota_all = Quota.objects.create(event=event, name='All', size=None)
        quota_all.products.add(ticket, shirt)
        quota_all.variations.add(shirt_blue, shirt_red)

    return VariationCartSetup(
        shirt=shirt,
        shirt_red=shirt_red,
        shirt_blue=shirt_blue,
        ticket=ticket,
    )


@pytest.mark.django_db
def test_variation_is_available(event):
    with scope(organizer=event.organizer, event=event):
        product = Product.objects.create(event=event, name='Ticket', default_price=23, active=True)
        variation = ProductVariation.objects.create(product=product, value='Early Bird', active=True)
        assert variation.is_available()

        variation.available_from = now() - timedelta(days=1)
        variation.available_until = now() + timedelta(days=1)
        assert variation.is_available()

        variation.available_from = now() + timedelta(days=1)
        variation.available_until = None
        assert not variation.is_available()

        variation.available_from = None
        variation.available_until = now() - timedelta(days=1)
        assert not variation.is_available()

        variation.available_until = None
        variation.active = False
        assert not variation.is_available()


@pytest.mark.django_db
def test_variation_sellout_opens_next_early(event):
    with scope(organizer=event.organizer, event=event):
        product = Product.objects.create(
            event=event,
            name='Ticket',
            default_price=23,
            active=True,
            start_next_variation_on_sellout=True,
        )
        early = ProductVariation.objects.create(product=product, value='Early Bird', active=True, position=0)
        regular = ProductVariation.objects.create(
            product=product,
            value='Regular',
            active=True,
            position=1,
            available_from=now() + timedelta(days=7),
        )
        q_early = Quota.objects.create(event=event, name='Early', size=0)
        q_early.products.add(product)
        q_early.variations.add(early)
        q_regular = Quota.objects.create(event=event, name='Regular', size=10)
        q_regular.products.add(product)
        q_regular.variations.add(regular)

        assert early.check_quotas()[0] < Quota.AVAILABILITY_RESERVED
        assert regular.is_available()

        product.start_next_variation_on_sellout = False
        product.save()
        assert not regular.is_available()


@pytest.mark.django_db
def test_update_variation_sales_period(organizer_client, organizer, event, settings):
    settings.SITE_URL = 'https://testserver'
    settings.SITE_NETLOC = 'testserver'
    with scope(organizer=organizer, event=event):
        product = Product.objects.create(
            event=event,
            name='Business',
            default_price=0,
            active=True,
            admission=True,
        )
        var1 = ProductVariation.objects.create(product=product, value='Silver')
        var2 = ProductVariation.objects.create(product=product, value='Gold')

    url = reverse(
        'control:event.product',
        kwargs={'organizer': organizer.slug, 'event': event.slug, 'product': product.id},
    )
    get_resp = organizer_client.get(url, secure=True)
    assert get_resp.status_code == 200
    doc = BeautifulSoup(get_resp.content, 'lxml')
    assert 'Available from' in doc.text
    assert 'Check-in validity' in doc.text
    assert 'Edit check-in settings' in doc.text

    data = _extract_form_fields(doc.select_one('form.form-horizontal'))
    data.update(
        {
            'variations-TOTAL_FORMS': '2',
            'variations-INITIAL_FORMS': '2',
            'variations-MIN_NUM_FORMS': '0',
            'variations-MAX_NUM_FORMS': '1000',
            'variations-0-id': str(var1.pk),
            'variations-0-value_0': 'Bronze',
            'variations-0-active': 'yes',
            'variations-0-available_until_0': '2026-12-15',
            'variations-0-available_until_1': '23:59:00',
            'variations-1-id': str(var2.pk),
            'variations-1-value_0': 'Gold',
            'variations-1-active': 'yes',
            'start_next_variation_on_sellout': 'on',
            'admission': 'on',
        }
    )
    post_resp = organizer_client.post(url, data, secure=True)
    assert post_resp.status_code == 302

    with scope(organizer=organizer, event=event):
        var1.refresh_from_db()
        product.refresh_from_db()
        assert str(var1.value) == 'Bronze'
        assert var1.available_until is not None
        assert var1.available_until.astimezone(ZoneInfo(event.settings.timezone)).date() == datetime.date(2026, 12, 15)
        assert product.start_next_variation_on_sellout


@pytest.mark.django_db
def test_add_variation_with_existing_does_not_recurse(organizer_client, organizer, event, settings):
    """Regression: constructing a new variation must not read self.forms."""
    settings.SITE_URL = 'https://testserver'
    settings.SITE_NETLOC = 'testserver'
    with scope(organizer=organizer, event=event):
        product = Product.objects.create(
            event=event,
            name='Business',
            default_price=0,
            active=True,
            admission=True,
        )
        var1 = ProductVariation.objects.create(product=product, value='Silver')
        var2 = ProductVariation.objects.create(product=product, value='Gold')

    url = reverse(
        'control:event.product',
        kwargs={'organizer': organizer.slug, 'event': event.slug, 'product': product.id},
    )
    get_resp = organizer_client.get(url, secure=True)
    assert get_resp.status_code == 200
    doc = BeautifulSoup(get_resp.content, 'lxml')
    data = _extract_form_fields(doc.select_one('form.form-horizontal'))
    data.update(
        {
            'variations-TOTAL_FORMS': '3',
            'variations-INITIAL_FORMS': '2',
            'variations-MIN_NUM_FORMS': '0',
            'variations-MAX_NUM_FORMS': '1000',
            'variations-0-id': str(var1.pk),
            'variations-0-value_0': 'Silver',
            'variations-0-active': 'yes',
            'variations-1-id': str(var2.pk),
            'variations-1-value_0': 'Gold',
            'variations-1-active': 'yes',
            'variations-2-id': '',
            'variations-2-value_0': 'Platinum',
            'variations-2-active': 'yes',
            'admission': 'on',
        }
    )
    response = organizer_client.post(url, data, secure=True)
    assert response.status_code == 302
    with scope(organizer=organizer, event=event):
        assert product.variations.count() == 3
        assert any(str(v.value) == 'Platinum' for v in product.variations.all())


@pytest.mark.django_db
@pytest.mark.parametrize(
    ('from_delta', 'until_delta'),
    [
        (timedelta(days=-2), timedelta(days=2)),
        (timedelta(days=-2), None),
        (None, timedelta(days=2)),
    ],
)
def test_variation_in_time_available(client, event, variation_cart_setup, from_delta, until_delta):
    with scope(organizer=event.organizer, event=event):
        variation_cart_setup.shirt_red.available_from = now() + from_delta if from_delta else None
        variation_cart_setup.shirt_red.available_until = now() + until_delta if until_delta else None
        variation_cart_setup.shirt_red.save()

    client.get(f'/{event.organizer.slug}/{event.slug}/', secure=True)
    client.post(
        f'/{event.organizer.slug}/{event.slug}/cart/add',
        {f'variation_{variation_cart_setup.shirt.id}_{variation_cart_setup.shirt_red.id}': '1'},
        follow=True,
        secure=True,
    )
    cart_id = client.session.get(f'current_cart_event_{event.pk}')
    with scope(organizer=event.organizer, event=event):
        assert CartPosition.objects.filter(cart_id=cart_id, event=event).count() == 1


@pytest.mark.django_db
def test_variation_no_longer_available(client, event, variation_cart_setup):
    with scope(organizer=event.organizer, event=event):
        variation_cart_setup.shirt_red.available_until = now() - timedelta(days=2)
        variation_cart_setup.shirt_red.save()

    client.get(f'/{event.organizer.slug}/{event.slug}/', secure=True)
    client.post(
        f'/{event.organizer.slug}/{event.slug}/cart/add',
        {f'variation_{variation_cart_setup.shirt.id}_{variation_cart_setup.shirt_red.id}': '1'},
        follow=True,
        secure=True,
    )
    with scope(organizer=event.organizer, event=event):
        assert CartPosition.objects.filter(event=event).count() == 0


@pytest.mark.django_db
def test_variation_not_yet_available(client, event, variation_cart_setup):
    with scope(organizer=event.organizer, event=event):
        variation_cart_setup.shirt_red.available_from = now() + timedelta(days=2)
        variation_cart_setup.shirt_red.save()

    client.get(f'/{event.organizer.slug}/{event.slug}/', secure=True)
    client.post(
        f'/{event.organizer.slug}/{event.slug}/cart/add',
        {f'variation_{variation_cart_setup.shirt.id}_{variation_cart_setup.shirt_red.id}': '1'},
        follow=True,
        secure=True,
    )
    with scope(organizer=event.organizer, event=event):
        assert CartPosition.objects.filter(event=event).count() == 0


@pytest.mark.django_db
@pytest.mark.parametrize(('min_count', 'ticket_count'), [(0, 2), (1, 1)])
def test_checkout_keeps_reserved_ended_addon(client, event, variation_cart_setup, min_count, ticket_count):
    setup = variation_cart_setup
    event_url = f'/{event.organizer.slug}/{event.slug}/'
    with scope(organizer=event.organizer, event=event):
        addon_category = event.categories.create(name='Add-ons', is_addon=True)
        setup.shirt.category = addon_category
        setup.shirt.save(update_fields=['category'])
        ProductAddOn.objects.create(
            base_product=setup.ticket,
            addon_category=addon_category,
            min_count=min_count,
            max_count=1,
        )
    client.post(f'{event_url}cart/add', {f'item_{setup.ticket.pk}': str(ticket_count)}, secure=True)
    cart_id = client.session[f'current_cart_event_{event.pk}']
    with scope(organizer=event.organizer, event=event):
        base_positions = list(
            CartPosition.objects.filter(event=event, cart_id=cart_id, product=setup.ticket).order_by('pk')
        )
        assert len(base_positions) == ticket_count
        base_position = base_positions[0]
        reserved = CartPosition.objects.create(
            event=event,
            cart_id=cart_id,
            product=setup.shirt,
            variation=setup.shirt_red,
            addon_to=base_position,
            expires=base_position.expires,
            price=Decimal('14.00'),
        )
        setup.shirt.variations.update(available_until=now() - timedelta(minutes=1))

    url = f'{event_url}checkout/addons/'
    response = client.get(url, secure=True)
    assert response.status_code == 200
    soup = BeautifulSoup(response.content, 'html.parser')
    prefix = f'cp_{base_position.pk}_variation_{setup.shirt.pk}'
    field = soup.select_one(f'input[name="{prefix}_{setup.shirt_red.pk}"]')
    assert field is not None and field.has_attr('checked')
    assert soup.select_one(f'input[name="{prefix}_{setup.shirt_blue.pk}"]') is None
    if ticket_count == 2:
        unreserved = f'cp_{base_positions[1].pk}_variation_{setup.shirt.pk}_{setup.shirt_red.pk}'
        assert soup.select_one(f'input[name="{unreserved}"]') is None

    response = client.post(url, {field['name']: field['value']}, secure=True)
    assert response.status_code == 302
    assert response.url == f'{event_url}checkout/questions/'
    with scope(organizer=event.organizer, event=event):
        assert CartPosition.objects.filter(pk=reserved.pk).exists()


@pytest.mark.django_db
def test_extend_expired_removes_unavailable_variation(event, variation_cart_setup):
    """Expired cart lines past variation available_until are removed, not aborting commit."""
    cart_id = 'test-cart-expired-variation'
    with scope(organizer=event.organizer, event=event):
        variation_cart_setup.shirt_red.available_until = now() - timedelta(days=2)
        variation_cart_setup.shirt_red.save()
        CartPosition.objects.create(
            expires=now() - timedelta(minutes=10),
            product=variation_cart_setup.shirt,
            variation=variation_cart_setup.shirt_red,
            price=Decimal('14.00'),
            event=event,
            cart_id=cart_id,
        )
        ticket_cp = CartPosition.objects.create(
            expires=now() - timedelta(minutes=10),
            product=variation_cart_setup.ticket,
            price=Decimal('23.00'),
            event=event,
            cart_id=cart_id,
        )
        cm = CartManager(event=event, cart_id=cart_id)
        try:
            cm.commit()
        except CartError:
            pass
        assert not CartPosition.objects.filter(
            cart_id=cart_id,
            variation=variation_cart_setup.shirt_red,
        ).exists()
        ticket_cp.refresh_from_db()
        assert ticket_cp.expires > now()


@pytest.mark.django_db
def test_extend_expired_removes_bundle_when_child_unavailable(event, variation_cart_setup):
    """Unavailable bundled child must drop the whole expired bundle, not renew the parent alone."""
    cart_id = 'test-cart-expired-bundle'
    with scope(organizer=event.organizer, event=event):
        trans = Product.objects.create(
            event=event,
            name='Public Transport Ticket',
            default_price=Decimal('2.50'),
            require_bundling=True,
            available_until=now() - timedelta(days=2),
        )
        trans_quota = Quota.objects.create(event=event, name='Transport', size=5)
        trans_quota.products.add(trans)
        ProductBundle.objects.create(
            base_product=variation_cart_setup.ticket,
            bundled_product=trans,
            designated_price=Decimal('1.50'),
            count=1,
        )
        cp = CartPosition.objects.create(
            expires=now() - timedelta(minutes=10),
            product=variation_cart_setup.ticket,
            price=Decimal('21.50'),
            event=event,
            cart_id=cart_id,
        )
        CartPosition.objects.create(
            expires=now() - timedelta(minutes=10),
            product=trans,
            price=Decimal('1.50'),
            event=event,
            cart_id=cart_id,
            addon_to=cp,
            is_bundled=True,
        )
        cm = CartManager(event=event, cart_id=cart_id)
        try:
            cm.commit()
        except CartError:
            pass
        assert not CartPosition.objects.filter(cart_id=cart_id, event=event).exists()


@pytest.mark.django_db
def test_ticket_page_shows_compact_upcoming_and_buyable_variants(client, event, variation_cart_setup):
    """Upcoming variants appear without a quantity field; buyable ones keep one."""
    with scope(organizer=event.organizer, event=event):
        variation_cart_setup.shirt_red.available_from = now() - timedelta(days=1)
        variation_cart_setup.shirt_red.available_until = now() + timedelta(days=5)
        variation_cart_setup.shirt_red.description = 'Buyable red shirt details'
        variation_cart_setup.shirt_red.save()
        variation_cart_setup.shirt_blue.available_from = now() + timedelta(days=6)
        variation_cart_setup.shirt_blue.available_until = None
        variation_cart_setup.shirt_blue.description = 'Upcoming blue shirt should stay hidden'
        variation_cart_setup.shirt_blue.save()
        red_id = variation_cart_setup.shirt_red.id
        blue_id = variation_cart_setup.shirt_blue.id
        shirt_id = variation_cart_setup.shirt.id

    response = client.get(f'/{event.organizer.slug}/{event.slug}/', secure=True)
    assert response.status_code == 200
    html = response.content.decode()
    assert f'name="variation_{shirt_id}_{red_id}"' in html
    assert f'name="variation_{shirt_id}_{blue_id}"' not in html
    assert 'variation-upcoming' in html
    assert 'variation-active' in html
    assert 'variation-compact' in html
    assert 'variation-sales-date--active' in html
    assert 'input-product-count--compact' not in html
    assert 'input-product-count' in html
    assert 'variation-toggle' in html
    assert 'Buyable red shirt details' in html
    assert 'Upcoming blue shirt should stay hidden' not in html


def _phase_spans_multiple_years(tz, boundaries) -> bool:
    years = {now().astimezone(tz).year}
    for avail_from, avail_until in boundaries:
        if avail_from:
            years.add(avail_from.astimezone(tz).year)
        if avail_until:
            local_until = avail_until.astimezone(tz)
            if local_until.hour == 0 and local_until.minute == 0:
                years.add((local_until.date() - timedelta(days=1)).year)
            else:
                years.add(local_until.year)
    return len(years) > 1


@pytest.mark.django_db
def test_ticket_page_sales_date_format_day_month_and_midnight(client, event, variation_cart_setup):
    """Sale labels use day+month; until at 00:00 shows the previous day without time."""
    with scope(organizer=event.organizer, event=event):
        event.settings.set('timezone', 'Europe/Berlin')
        tz = ZoneInfo('Europe/Berlin')
        # Pick a future local midnight so the buyable label stays "On sale until"
        until_midnight = (now().astimezone(tz) + timedelta(days=40)).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        from_with_time = until_midnight + timedelta(days=2, hours=9)
        red_from = now() - timedelta(days=1)
        variation_cart_setup.shirt_red.available_from = red_from
        variation_cart_setup.shirt_red.available_until = until_midnight
        variation_cart_setup.shirt_red.save()
        variation_cart_setup.shirt_blue.available_from = from_with_time
        variation_cart_setup.shirt_blue.available_until = None
        variation_cart_setup.shirt_blue.save()
        include_year = _phase_spans_multiple_years(
            tz, [(red_from, until_midnight), (from_with_time, None)]
        )
        expected_until = format_variation_sales_date(
            until_midnight, tz, until=True, include_year=include_year
        )
        expected_from = format_variation_sales_date(
            from_with_time, tz, until=False, include_year=include_year
        )

    response = client.get(f'/{event.organizer.slug}/{event.slug}/', secure=True)
    assert response.status_code == 200
    html = response.content.decode()
    assert f'On sale until {expected_until}' in html
    assert f'From {expected_from}' in html
    assert ':' in expected_from  # time shown for 09:00
    assert ':' not in expected_until  # midnight → date only, previous day


def _compact_row_by_name(soup, name: str):
    for article in soup.select('article.variation-compact'):
        heading = article.select_one('h5')
        if heading and heading.get_text(strip=True) == name:
            return article
    return None


def _row_sales_label(article) -> str:
    el = article.select_one('.variation-sales-date') if article else None
    return ' '.join(el.stripped_strings) if el else ''


def _row_has_quantity(article, product_id: int, var_id: int) -> bool:
    if article is None:
        return False
    return article.select_one(f'input[name="variation_{product_id}_{var_id}"]') is not None


@pytest.mark.django_db
@pytest.mark.parametrize('expanded', [False, True])
def test_ticket_page_variation_sales_state_matrix(client, event, expanded, monkeypatch):
    """
    Available from/until → label, colour class, and quantity (Hong Phuc matrix).

    Seen as of "today"; times use the event timezone.
    """
    with scope(organizer=event.organizer, event=event):
        event.tickets_published = True
        event.sales_channels = ['web', 'bar']
        event.save(update_fields=['tickets_published', 'sales_channels'])
        event.settings.set('require_registered_account_for_tickets', False)
        event.settings.set('timezone', 'Europe/Berlin')
        event.settings.show_variations_expanded = expanded
        tz = ZoneInfo('Europe/Berlin')

        past_until = (now().astimezone(tz) - timedelta(days=7)).replace(
            hour=23, minute=59, second=0, microsecond=0
        )
        future_until_midnight = (now().astimezone(tz) + timedelta(days=40)).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        future_from = (now().astimezone(tz) + timedelta(days=50)).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        future_until_later = future_from + timedelta(days=12)

        product = Product.objects.create(
            event=event,
            name='Phased ticket',
            default_price=Decimal('10.00'),
            active=True,
            start_next_variation_on_sellout=True,
        )
        quota = Quota.objects.create(event=event, name='Phased', size=50)
        quota.products.add(product)

        ended_product = event.products.create(name='Ended phased ticket', default_price=10)
        ended_variant = ended_product.variations.create(value='Ended phase', available_until=past_until)
        ended_single = event.products.create(name='Ended single ticket', default_price=10, available_until=past_until)
        quota.products.add(ended_product, ended_single)
        quota.variations.add(ended_variant)

        specs = [
            ('Row1', None, None),
            ('Row2', None, future_until_midnight),
            ('Row3', None, past_until),
            ('Row4', now() - timedelta(days=2), None),
            ('Row5', now() - timedelta(days=2), future_until_midnight),
            ('Row6', now() - timedelta(days=30), past_until),
            ('Row7', future_from, None),
            ('Row8', future_from, future_until_later),
            # Row9: opens early after sold-out previous while from is still future
            ('Early Bird sold out', None, past_until),
            ('Row9', future_from, future_until_midnight),
        ]

        created = {}
        for position, (value, avail_from, avail_until) in enumerate(specs):
            var = ProductVariation.objects.create(
                product=product,
                value=value,
                active=True,
                position=position,
                available_from=avail_from,
                available_until=avail_until,
            )
            quota.variations.add(var)
            created[value] = var

        # Sell out previous so Row9 opens early via start_next_variation_on_sellout
        prev_name = 'Early Bird sold out'
        quota.variations.remove(created[prev_name])
        q_prev = Quota.objects.create(event=event, name='Early Bird sold out', size=0)
        q_prev.products.add(product)
        q_prev.variations.add(created[prev_name])

        include_year = _phase_spans_multiple_years(
            tz, [(start, end) for _name, start, end in specs if end != past_until]
        )
        expected_until = format_variation_sales_date(
            future_until_midnight, tz, until=True, include_year=include_year
        )
        expected_from = format_variation_sales_date(
            future_from, tz, until=False, include_year=include_year
        )
        product_id = product.id
        row_ids = {name: var.id for name, var in created.items()}

    computed_batches = []
    compute = QuotaAvailability.compute

    def record_batch(availability, *args, **kwargs):
        compute(availability, *args, **kwargs)
        computed_batches.append(set(availability.results))

    monkeypatch.setattr(QuotaAvailability, 'compute', record_batch)
    response = client.get(f'/{event.organizer.slug}/{event.slug}/', secure=True)
    assert response.status_code == 200
    assert any({quota, q_prev} <= batch for batch in computed_batches)
    soup = BeautifulSoup(response.content, 'html.parser')

    assert soup.select_one(f'#item-{product_id}').name == ('div' if expanded else 'details')
    assert soup.select_one(f'#item-{ended_product.pk}') is None
    assert soup.select_one(f'#item-{ended_single.pk}') is None
    assert _compact_row_by_name(soup, 'Row3') is None
    assert _compact_row_by_name(soup, 'Row6') is None
    assert _compact_row_by_name(soup, prev_name) is None

    cases = [
        ('Row1', '', True, None),
        ('Row2', f'On sale until {expected_until}', True, 'variation-sales-date--active'),
        ('Row4', '', True, None),
        ('Row5', f'On sale until {expected_until}', True, 'variation-sales-date--active'),
        ('Row7', f'From {expected_from}', False, 'variation-upcoming'),
        ('Row8', f'From {expected_from}', False, 'variation-upcoming'),
        ('Row9', f'On sale until {expected_until}', True, 'variation-sales-date--active'),
    ]
    for name, label, has_qty, css in cases:
        row = _compact_row_by_name(soup, name)
        assert row is not None, name
        assert _row_sales_label(row) == label, name
        assert _row_has_quantity(row, product_id, row_ids[name]) is has_qty, name
        if css == 'variation-sales-date--active':
            assert row.select_one('.variation-sales-date--active') is not None, name
        elif css:
            assert css in row.get('class', []), name
        # Upcoming variants show the opening date.
        if name == 'Row8':
            assert 'On sale until' not in _row_sales_label(row)


@pytest.mark.django_db
def test_ticket_page_headline_price_ignores_expired_phases(client, event, variation_cart_setup):
    """Headline min/max uses buyable phases only, not historical expired prices."""
    with scope(organizer=event.organizer, event=event):
        variation_cart_setup.shirt_red.default_price = Decimal('50.00')
        variation_cart_setup.shirt_red.available_from = now() - timedelta(days=1)
        variation_cart_setup.shirt_red.available_until = now() + timedelta(days=5)
        variation_cart_setup.shirt_red.save()
        variation_cart_setup.shirt_blue.default_price = Decimal('10.00')
        variation_cart_setup.shirt_blue.available_from = None
        variation_cart_setup.shirt_blue.available_until = now() - timedelta(days=1)
        variation_cart_setup.shirt_blue.save()

    response = client.get(f'/{event.organizer.slug}/{event.slug}/', secure=True)
    assert response.status_code == 200
    soup = BeautifulSoup(response.content, 'html.parser')
    shirt_article = soup.select_one(f'#item-{variation_cart_setup.shirt.id}')
    assert shirt_article is not None
    headline_price = shirt_article.select_one('summary .price, .headline .price')
    assert headline_price is not None
    price_text = ' '.join(headline_price.stripped_strings)
    assert '50.00' in price_text
    assert '10.00' not in price_text


@pytest.mark.django_db
def test_ticket_page_hides_sold_out_variants_when_hide_sold_out(client, event, variation_cart_setup):
    """hide_sold_out removes sold-out variation rows, matching classic ticket pages."""
    with scope(organizer=event.organizer, event=event):
        event.settings.hide_sold_out = True
        for quota in Quota.objects.filter(event=event, variations=variation_cart_setup.shirt_red):
            quota.size = 0
            quota.save()
        for quota in Quota.objects.filter(event=event, variations=variation_cart_setup.shirt_blue):
            quota.size = 0
            quota.save()
        shirt_id = variation_cart_setup.shirt.id
        red_id = variation_cart_setup.shirt_red.id
        blue_id = variation_cart_setup.shirt_blue.id

    response = client.get(f'/{event.organizer.slug}/{event.slug}/', secure=True)
    assert response.status_code == 200
    html = response.content.decode()
    assert f'id="item-{shirt_id}"' not in html
    assert 'variation-sold-out' not in html
    assert f'name="variation_{shirt_id}_{red_id}"' not in html
    assert f'name="variation_{shirt_id}_{blue_id}"' not in html


@pytest.mark.django_db
def test_ticket_page_allfree_ignores_expired_paid_variations(client, event, variation_cart_setup):
    """Expired paid phases must not flip Register to Order now when buyable ones are free."""
    with scope(organizer=event.organizer, event=event):
        variation_cart_setup.ticket.delete()
        variation_cart_setup.shirt_red.default_price = Decimal('0.00')
        variation_cart_setup.shirt_red.available_from = now() - timedelta(days=1)
        variation_cart_setup.shirt_red.available_until = now() + timedelta(days=5)
        variation_cart_setup.shirt_red.save()
        variation_cart_setup.shirt_blue.default_price = Decimal('25.00')
        variation_cart_setup.shirt_blue.available_from = None
        variation_cart_setup.shirt_blue.available_until = now() - timedelta(days=1)
        variation_cart_setup.shirt_blue.save()

    response = client.get(f'/{event.organizer.slug}/{event.slug}/', secure=True)
    assert response.status_code == 200
    assert response.context['allfree'] is True


@pytest.mark.django_db
def test_ticket_page_allfree_false_when_no_buyable_paid_variations(client, event, variation_cart_setup):
    """Paid ticket with only sold-out/upcoming phases must not report allfree via all([])."""
    with scope(organizer=event.organizer, event=event):
        variation_cart_setup.ticket.delete()
        variation_cart_setup.shirt_red.default_price = Decimal('50.00')
        variation_cart_setup.shirt_red.available_from = None
        variation_cart_setup.shirt_red.available_until = now() - timedelta(days=1)
        variation_cart_setup.shirt_red.save()
        variation_cart_setup.shirt_blue.default_price = Decimal('100.00')
        variation_cart_setup.shirt_blue.available_from = now() + timedelta(days=6)
        variation_cart_setup.shirt_blue.available_until = None
        variation_cart_setup.shirt_blue.save()

    response = client.get(f'/{event.organizer.slug}/{event.slug}/', secure=True)
    assert response.status_code == 200
    assert response.context['allfree'] is False


@pytest.mark.django_db
def test_ticket_page_allfree_false_with_free_product_and_unbuyable_paid_variations(
    client, event, variation_cart_setup
):
    """A free simple product must not make allfree True when a paid variation product has no buyable phase."""
    with scope(organizer=event.organizer, event=event):
        variation_cart_setup.ticket.default_price = Decimal('0.00')
        variation_cart_setup.ticket.save()
        variation_cart_setup.shirt_red.default_price = Decimal('50.00')
        variation_cart_setup.shirt_red.available_from = None
        variation_cart_setup.shirt_red.available_until = now() - timedelta(days=1)
        variation_cart_setup.shirt_red.save()
        variation_cart_setup.shirt_blue.default_price = Decimal('100.00')
        variation_cart_setup.shirt_blue.available_from = now() + timedelta(days=6)
        variation_cart_setup.shirt_blue.available_until = None
        variation_cart_setup.shirt_blue.save()

    response = client.get(f'/{event.organizer.slug}/{event.slug}/', secure=True)
    assert response.status_code == 200
    assert response.context['allfree'] is False


@pytest.mark.django_db
def test_ticket_page_sold_out_waiting_list_stays_inline(client, event, variation_cart_setup):
    """Sold-out compact rows keep Waiting list inline without a forced line break."""
    with scope(organizer=event.organizer, event=event):
        event.settings.waiting_list_enabled = True
        variation_cart_setup.shirt.allow_waitinglist = True
        variation_cart_setup.shirt.save()
        for quota in Quota.objects.filter(event=event, variations=variation_cart_setup.shirt_red):
            quota.size = 0
            quota.save()
        variation_cart_setup.shirt_blue.available_from = now() + timedelta(days=6)
        variation_cart_setup.shirt_blue.save()
        red_id = variation_cart_setup.shirt_red.id

    response = client.get(f'/{event.organizer.slug}/{event.slug}/', secure=True)
    assert response.status_code == 200
    soup = BeautifulSoup(response.content, 'html.parser')
    sold_out_row = soup.select_one(f'#variation_{variation_cart_setup.shirt.id}_{red_id}')
    # Input is absent; find the sold-out availability box on the compact row
    row = soup.select_one('.variation-sold-out')
    assert row is not None
    box = row.select_one('.availability-box--compact')
    assert box is not None
    assert 'Waiting list' in box.get_text()
    assert box.find('br') is None
    assert row.select_one('.price small') is None


@pytest.mark.django_db
def test_ticket_page_expanded_variants_hide_toggle_and_show_active_tax(
    client, event, variation_cart_setup
):
    """When show_variations_expanded is True: no Hide variants toggle, no duplicate headline price, tax under active priced rows."""
    with scope(organizer=event.organizer, event=event):
        event.settings.set('show_variations_expanded', True)
        tax_rule = TaxRule.objects.create(event=event, name='VAT', rate=Decimal('7.00'))
        variation_cart_setup.shirt.tax_rule = tax_rule
        variation_cart_setup.shirt.save(update_fields=['tax_rule'])
        # Make one variation free and set a non-discounted original_price <= default_price on the other
        variation_cart_setup.shirt_blue.default_price = Decimal('0.00')
        variation_cart_setup.shirt_blue.save(update_fields=['default_price'])
        variation_cart_setup.shirt_red.original_price = Decimal('5.00')
        variation_cart_setup.shirt_red.save(update_fields=['original_price'])

    response = client.get(f'/{event.organizer.slug}/{event.slug}/', secure=True)
    assert response.status_code == 200
    soup = BeautifulSoup(response.content, 'html.parser')

    wrapper = soup.select_one(f'#item-{variation_cart_setup.shirt.id}')
    assert wrapper is not None
    assert wrapper.name == 'div'
    assert 'item-with-variations--permanent' in wrapper.get('class', [])
    assert wrapper.select_one('.variation-toggle') is None
    assert 'Hide variants' not in wrapper.get_text()
    assert wrapper.select_one('.headline > .price') is None
    headline_title = wrapper.select_one('.headline h4')
    assert headline_title is not None
    assert headline_title.find('a') is None
    assert wrapper.select_one('.quota-left') is None
    assert wrapper.select('.variation-group-tax') == []

    var_rows = wrapper.select('article.variation-compact')
    assert len(var_rows) == 2
    for var_row in var_rows:
        assert var_row.select_one('.price del') is None
    tax_notes = [r.select_one('.price small').get_text(strip=True) for r in var_rows if r.select_one('.price small')]
    assert tax_notes == ['incl. 7% VAT']

    # Upcoming priced variation hides tax until it becomes active
    with scope(organizer=event.organizer, event=event):
        variation_cart_setup.shirt_blue.default_price = Decimal('25.00')
        variation_cart_setup.shirt_blue.available_from = now() + timedelta(days=5)
        variation_cart_setup.shirt_blue.save(update_fields=['default_price', 'available_from'])

    response = client.get(f'/{event.organizer.slug}/{event.slug}/', secure=True)
    assert response.status_code == 200
    soup = BeautifulSoup(response.content, 'html.parser')
    wrapper = soup.select_one(f'#item-{variation_cart_setup.shirt.id}')
    active_row = wrapper.select_one('article.variation-active')
    upcoming_row = wrapper.select_one('article.variation-upcoming')
    assert active_row is not None and 'incl. 7% VAT' in active_row.select_one('.price small').get_text()
    assert upcoming_row is not None and upcoming_row.select_one('.price small') is None


def test_variation_sales_date_localization_and_year():
    """Verify full localized date strings with and without year in the CI-executed suite."""
    tz = ZoneInfo('Europe/Berlin')
    dt = datetime.datetime(2026, 2, 13, 18, 0, tzinfo=tz)
    dt_next_year = datetime.datetime(2027, 2, 13, 18, 0, tzinfo=tz)
    dt_next_year_midnight = datetime.datetime(2027, 2, 14, 0, 0, tzinfo=tz)

    with translation.override('en'):
        assert format_variation_sales_date(dt, tz) == '13 February, 18:00'
        assert format_variation_sales_date(dt_next_year, tz, include_year=True) == '13 February 2027, 18:00'
    with translation.override('de'):
        assert format_variation_sales_date(dt, tz) == '13. Februar, 18:00'
        assert format_variation_sales_date(dt_next_year_midnight, tz, until=True, include_year=True) == '13. Februar 2027'
    with translation.override('es'):
        assert format_variation_sales_date(dt, tz) == '13 de febrero, 18:00'


def _voucher_row_by_name(soup, name: str):
    for row in soup.select('.product-row.variation'):
        heading = row.select_one('h5')
        if heading and heading.get_text(strip=True) == name:
            return row
    return None


@pytest.mark.django_db
@pytest.mark.parametrize(
    'price_mode,discount_value,max_usages,block_quota,expected_active,expected_upcoming',
    [
        ('percent', Decimal('20.00'), 1, False, '80.00', '120.00'),
        ('subtract', Decimal('15.00'), 5, False, '85.00', '135.00'),
        ('percent', Decimal('10.00'), 5, True, '90.00', '135.00'),
    ],
)
def test_voucher_redemption_variation_sales_states(
    client,
    event,
    price_mode,
    discount_value,
    max_usages,
    block_quota,
    expected_active,
    expected_upcoming,
):
    """Voucher redemption matches main ticket page sales-period display and controls."""
    with scope(organizer=event.organizer, event=event):
        event.tickets_published = True
        event.sales_channels = ['web']
        event.save(update_fields=['tickets_published', 'sales_channels'])
        event.settings.set('require_registered_account_for_tickets', False)
        event.settings.set('timezone', 'Europe/Berlin')
        tz = ZoneInfo('Europe/Berlin')

        past_until = (now().astimezone(tz) - timedelta(days=7)).replace(hour=23, minute=59, second=0, microsecond=0)
        future_until = (now().astimezone(tz) + timedelta(days=30)).replace(hour=0, minute=0, second=0, microsecond=0)
        future_from = (now().astimezone(tz) + timedelta(days=40)).replace(hour=9, minute=0, second=0, microsecond=0)

        product = Product.objects.create(
            event=event,
            name='Conference Pass',
            default_price=Decimal('100.00'),
            active=True,
        )
        quota = Quota.objects.create(event=event, name='Pass Quota', size=50)
        quota.products.add(product)

        ended_var = ProductVariation.objects.create(
            product=product,
            value='Ended Phase',
            default_price=Decimal('80.00'),
            available_until=past_until,
            position=0,
        )
        active_var = ProductVariation.objects.create(
            product=product,
            value='Active Phase',
            default_price=Decimal('100.00'),
            available_from=now() - timedelta(days=2),
            available_until=future_until,
            description='Active description',
            position=1,
        )
        upcoming_var = ProductVariation.objects.create(
            product=product,
            value='Upcoming Phase',
            default_price=Decimal('150.00'),
            available_from=future_from,
            description='Upcoming description',
            position=2,
        )
        nodate_var = ProductVariation.objects.create(
            product=product,
            value='Standard Phase',
            default_price=Decimal('100.00'),
            position=3,
        )
        quota.variations.add(ended_var, active_var, upcoming_var, nodate_var)

        voucher = Voucher.objects.create(
            event=event,
            product=product,
            price_mode=price_mode,
            value=discount_value,
            max_usages=max_usages,
            block_quota=block_quota,
            allow_ignore_quota=block_quota,
        )

        include_year = _phase_spans_multiple_years(
            tz,
            [
                (active_var.available_from, active_var.available_until),
                (upcoming_var.available_from, upcoming_var.available_until),
            ],
        )
        expected_until_label = format_variation_sales_date(future_until, tz, until=True, include_year=include_year)
        expected_from_label = format_variation_sales_date(future_from, tz, until=False, include_year=include_year)
        voucher_code = voucher.code
        active_id = active_var.id
        upcoming_id = upcoming_var.id
        nodate_id = nodate_var.id
        product_id = product.id

    response = client.get(
        f'/{event.organizer.slug}/{event.slug}/redeem/?voucher={voucher_code}',
        secure=True,
    )
    assert response.status_code == 200
    soup = BeautifulSoup(response.content, 'html.parser')

    # Ended variant stays hidden
    assert _voucher_row_by_name(soup, 'Ended Phase') is None

    # Active variant: "On sale until", discounted price, strikethrough original price, selection input
    active_row = _voucher_row_by_name(soup, 'Active Phase')
    assert active_row is not None
    assert 'variation-active' in active_row.get('class', [])
    active_label = active_row.select_one('.variation-sales-date--active')
    assert active_label is not None
    assert active_label.get_text(strip=True) == f'On sale until {expected_until_label}'
    assert active_row.select_one('.price del') is not None
    assert '100.00' in active_row.select_one('.price del').get_text()
    assert expected_active in active_row.select_one('.price ins').get_text()
    assert active_row.select_one(f'#variation_{product_id}_{active_id}') is not None
    assert active_row.select_one('.variation-description') is not None

    # Upcoming variant: visible, "From", discounted price, NO strikethrough, NO selection input
    upcoming_row = _voucher_row_by_name(soup, 'Upcoming Phase')
    assert upcoming_row is not None
    assert 'variation-upcoming' in upcoming_row.get('class', [])
    upcoming_label = upcoming_row.select_one('.variation-sales-date')
    assert upcoming_label is not None
    assert upcoming_label.get_text(strip=True) == f'From {expected_from_label}'
    assert upcoming_row.select_one('.price del') is None
    assert expected_upcoming in upcoming_row.select_one('.price').get_text()
    assert upcoming_row.select_one(f'#variation_{product_id}_{upcoming_id}') is None
    assert upcoming_row.select_one('.availability-box') is None
    assert upcoming_row.select_one('.variation-description') is None
    assert upcoming_row.select_one(f'label[for="variation_{product_id}_{upcoming_id}"]') is None

    # Variant without sale dates: no sales date label, discounted price, strikethrough, selection input
    nodate_row = _voucher_row_by_name(soup, 'Standard Phase')
    assert nodate_row is not None
    assert nodate_row.select_one('.variation-sales-date') is None
    assert nodate_row.select_one('.price del') is not None
    assert expected_active in nodate_row.select_one('.price ins').get_text()
    assert nodate_row.select_one(f'#variation_{product_id}_{nodate_id}') is not None


@pytest.mark.django_db
def test_voucher_redemption_restricted_to_single_variation(client, event):
    """Voucher restricted to one active variation displays only that variation with sales info."""
    with scope(organizer=event.organizer, event=event):
        event.tickets_published = True
        event.sales_channels = ['web']
        event.save(update_fields=['tickets_published', 'sales_channels'])
        event.settings.set('require_registered_account_for_tickets', False)
        event.settings.set('timezone', 'Europe/Berlin')
        tz = ZoneInfo('Europe/Berlin')
        future_until = (now().astimezone(tz) + timedelta(days=20)).replace(hour=0, minute=0, second=0, microsecond=0)

        product = Product.objects.create(
            event=event,
            name='Workshop Pass',
            default_price=Decimal('50.00'),
            active=True,
        )
        quota = Quota.objects.create(event=event, name='Workshop Quota', size=20)
        quota.products.add(product)
        active_var = ProductVariation.objects.create(
            product=product,
            value='Restricted Active',
            default_price=Decimal('50.00'),
            available_until=future_until,
        )
        other_var = ProductVariation.objects.create(
            product=product,
            value='Other Variant',
            default_price=Decimal('60.00'),
            available_from=now() + timedelta(days=10),
        )
        quota.variations.add(active_var, other_var)

        voucher = Voucher.objects.create(
            event=event,
            product=product,
            variation=active_var,
            price_mode='subtract',
            value=Decimal('10.00'),
            max_usages=1,
        )
        include_year = _phase_spans_multiple_years(tz, [(None, active_var.available_until)])
        expected_until_label = format_variation_sales_date(future_until, tz, until=True, include_year=include_year)
        voucher_code = voucher.code
        active_id = active_var.id
        product_id = product.id

    response = client.get(
        f'/{event.organizer.slug}/{event.slug}/redeem/?voucher={voucher_code}',
        secure=True,
    )
    assert response.status_code == 200
    soup = BeautifulSoup(response.content, 'html.parser')

    assert _voucher_row_by_name(soup, 'Other Variant') is None
    active_row = _voucher_row_by_name(soup, 'Restricted Active')
    assert active_row is not None
    assert f'On sale until {expected_until_label}' in active_row.select_one('.variation-sales-date--active').get_text()
    assert '50.00' in active_row.select_one('.price del').get_text()
    assert '40.00' in active_row.select_one('.price ins').get_text()
    radio = active_row.select_one(f'#variation_{product_id}_{active_id}')
    assert radio is not None
    assert radio.get('type') == 'radio'
    assert radio.has_attr('checked')
