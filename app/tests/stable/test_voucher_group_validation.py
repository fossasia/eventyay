from datetime import timedelta
from decimal import Decimal

import pytest
from django.test import Client
from django.urls import reverse
from django.utils.timezone import now
from django_scopes import scope

from eventyay.base.models import Event, Organizer, Team, User, Voucher


@pytest.fixture
def voucher_group_setup(settings):
    settings.SITE_URL = 'https://testserver'
    settings.SITE_NETLOC = 'testserver'
    organizer = Organizer.objects.create(name='Voucher Org', slug='voucher-group-org')
    event = Event.objects.create(
        organizer=organizer,
        name='Voucher Event',
        slug='voucher-group-event',
        date_from=now() + timedelta(days=30),
        currency='USD',
        locale='en',
    )
    user = User.objects.create_user(
        email='voucher-admin@example.org',
        fullname='Voucher Admin',
        password='password',
    )
    team = Team.objects.create(
        organizer=organizer,
        name='Voucher Editors',
        all_events=True,
        can_change_vouchers=True,
    )
    team.members.add(user)
    client = Client(HTTP_HOST='testserver')
    client.force_login(user)
    with scope(organizer=organizer, event=event):
        yield client, event


def _group_edit_url(event, voucher):
    return reverse(
        'control:event.voucher.group_edit',
        kwargs={
            'organizer': event.organizer.slug,
            'event': event.slug,
            'voucher': voucher.pk,
        },
    )


def _base_post_data(tag='Budget Group', **overrides):
    data = {
        'tag': tag,
        'max_usages': '1',
        'price_mode': 'none',
        'value': '',
        'budget': '',
        'comment': '',
    }
    data.update(overrides)
    return data


@pytest.mark.django_db
@pytest.mark.parametrize('flag_field', ['all_addons_included', 'all_bundles_included'])
def test_group_edit_rejects_mixed_budget_with_included_products(voucher_group_setup, flag_field):
    client, event = voucher_group_setup
    no_budget = Voucher.objects.create(event=event, code='MIX-NONE', tag='Budget Group', budget=None)
    with_budget = Voucher.objects.create(
        event=event, code='MIX-25', tag='Budget Group', budget=Decimal('25.00')
    )
    url = _group_edit_url(event, no_budget)
    post_data = _base_post_data(**{flag_field: 'on'})

    ajax_response = client.post(
        url,
        {**post_data, 'ajax_preview': '1'},
        HTTP_X_REQUESTED_WITH='XMLHttpRequest',
    )
    assert ajax_response.status_code == 400
    payload = ajax_response.json()
    assert payload['success'] is False
    assert 'budget' in payload['errors']

    preview_response = client.post(url, post_data)
    assert preview_response.status_code == 200
    assert not preview_response.context.get('preview')
    assert 'budget' in preview_response.context['form'].errors

    confirm_response = client.post(url, {**post_data, 'confirm': '1'})
    assert confirm_response.status_code == 200
    assert 'budget' in confirm_response.context['form'].errors

    no_budget.refresh_from_db()
    with_budget.refresh_from_db()
    assert getattr(no_budget, flag_field) is False
    assert getattr(with_budget, flag_field) is False
    assert with_budget.budget == Decimal('25.00')


@pytest.mark.django_db
@pytest.mark.parametrize('flag_field', ['all_addons_included', 'all_bundles_included'])
def test_group_edit_rejects_budget_with_mixed_included_products_and_allows_explicit_disable(
    voucher_group_setup, flag_field
):
    client, event = voucher_group_setup
    plain = Voucher.objects.create(event=event, code='FLAG-OFF', tag='Flag Group', **{flag_field: False})
    included = Voucher.objects.create(event=event, code='FLAG-ON', tag='Flag Group', **{flag_field: True})
    url = _group_edit_url(event, plain)

    conflict_data = _base_post_data(tag='Flag Group', budget='25.00', **{flag_field: ''})
    ajax_response = client.post(
        url,
        {**conflict_data, 'ajax_preview': '1'},
        HTTP_X_REQUESTED_WITH='XMLHttpRequest',
    )
    assert ajax_response.status_code == 400
    assert 'budget' in ajax_response.json()['errors']

    confirm_conflict = client.post(url, {**conflict_data, 'confirm': '1'})
    assert confirm_conflict.status_code == 200
    assert 'budget' in confirm_conflict.context['form'].errors

    plain.refresh_from_db()
    included.refresh_from_db()
    assert plain.budget is None
    assert included.budget is None

    resolved_data = _base_post_data(tag='Flag Group', budget='25.00', **{flag_field: 'false'})
    resolved_preview = client.post(
        url,
        {**resolved_data, 'ajax_preview': '1'},
        HTTP_X_REQUESTED_WITH='XMLHttpRequest',
    )
    assert resolved_preview.status_code == 200
    assert resolved_preview.json()['success'] is True

    resolved_save = client.post(url, {**resolved_data, 'confirm': '1'})
    assert resolved_save.status_code == 302

    plain.refresh_from_db()
    included.refresh_from_db()
    assert plain.budget == Decimal('25.00')
    assert included.budget == Decimal('25.00')
    assert getattr(plain, flag_field) is False
    assert getattr(included, flag_field) is False


@pytest.mark.django_db
def test_edit_selected_across_batches_rejects_mixed_budget_with_free_addons(voucher_group_setup):
    client, event = voucher_group_setup
    batch_a = Voucher.objects.create(event=event, code='SEL-A1', tag='Batch A', budget=None)
    batch_b = Voucher.objects.create(event=event, code='SEL-B1', tag='Batch B', budget=Decimal('25.00'))
    url = _group_edit_url(event, batch_a)
    post_data = _base_post_data(
        tag='',
        all_addons_included='on',
        voucher_group=[str(batch_a.pk), str(batch_b.pk)],
    )

    ajax_response = client.post(
        url,
        {**post_data, 'ajax_preview': '1'},
        HTTP_X_REQUESTED_WITH='XMLHttpRequest',
    )
    assert ajax_response.status_code == 400
    assert 'budget' in ajax_response.json()['errors']

    confirm_response = client.post(url, {**post_data, 'confirm': '1'})
    assert confirm_response.status_code == 200
    assert 'budget' in confirm_response.context['form'].errors

    batch_a.refresh_from_db()
    batch_b.refresh_from_db()
    assert batch_a.all_addons_included is False
    assert batch_b.all_addons_included is False


@pytest.mark.django_db
def test_group_edit_ignores_skipped_fully_used_voucher_for_budget_conflict(voucher_group_setup):
    client, event = voucher_group_setup
    eligible = Voucher.objects.create(event=event, code='ELIG-1', tag='Skip Group', budget=None, max_usages=1)
    skipped = Voucher.objects.create(
        event=event, code='SKIP-1', tag='Skip Group', budget=Decimal('25.00'), max_usages=1, redeemed=1
    )
    url = _group_edit_url(event, eligible)
    post_data = _base_post_data(tag='Skip Group', all_addons_included='on')

    ajax_response = client.post(
        url,
        {**post_data, 'ajax_preview': '1'},
        HTTP_X_REQUESTED_WITH='XMLHttpRequest',
    )
    assert ajax_response.status_code == 200
    payload = ajax_response.json()
    assert payload['success'] is True
    assert payload['update_count'] == 1
    assert payload['skip_count'] == 1

    confirm_response = client.post(url, {**post_data, 'confirm': '1'})
    assert confirm_response.status_code == 302

    eligible.refresh_from_db()
    skipped.refresh_from_db()
    assert eligible.all_addons_included is True
    assert skipped.all_addons_included is False
    assert skipped.budget == Decimal('25.00')


@pytest.mark.django_db
def test_group_edit_rejects_mixed_value_over_100_when_switching_to_percent(voucher_group_setup):
    client, event = voucher_group_setup
    low = Voucher.objects.create(
        event=event, code='VAL-50', tag='Value Group', price_mode='subtract', value=Decimal('50.00')
    )
    high = Voucher.objects.create(
        event=event, code='VAL-150', tag='Value Group', price_mode='subtract', value=Decimal('150.00')
    )
    url = _group_edit_url(event, low)
    post_data = _base_post_data(tag='Value Group', price_mode='percent', value='')

    ajax_response = client.post(
        url,
        {**post_data, 'ajax_preview': '1'},
        HTTP_X_REQUESTED_WITH='XMLHttpRequest',
    )
    assert ajax_response.status_code == 400
    assert 'value' in ajax_response.json()['errors']

    confirm_response = client.post(url, {**post_data, 'confirm': '1'})
    assert confirm_response.status_code == 200
    assert 'value' in confirm_response.context['form'].errors

    low.refresh_from_db()
    high.refresh_from_db()
    assert low.price_mode == 'subtract'
    assert high.price_mode == 'subtract'
