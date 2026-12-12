import json

import pytest
from django_scopes import scopes_disabled

from eventyay.base.models import Voucher


@pytest.fixture
def voucher_client(client, team, allow_all_entitlements):
    token = team.tokens.create(name='Vouchers')
    client.defaults['HTTP_AUTHORIZATION'] = f'Token {token.token}'
    return client


@pytest.fixture
def workshop(event):
    with scopes_disabled():
        product = event.products.create(name='Workshop', default_price=10)
        quota = event.quotas.create(name='Workshop seats', size=1)
        quota.products.add(product)
    return product


def create_blocking_voucher(client, organizer, event, product, max_usages):
    return client.post(
        f'/api/v1/organizers/{organizer.slug}/events/{event.slug}/vouchers/',
        data=json.dumps({'product': product.pk, 'block_quota': True, 'max_usages': max_usages}),
        content_type='application/json',
    )


@pytest.mark.django_db
def test_blocking_voucher_cannot_reserve_more_uses_than_the_quota_has_left(voucher_client, organizer, event, workshop):
    response = create_blocking_voucher(voucher_client, organizer, event, workshop, max_usages=2)

    assert response.status_code == 400
    assert 'sold out or completely reserved' in response.content.decode()
    with scopes_disabled():
        assert not Voucher.objects.filter(event=event).exists()


@pytest.mark.django_db
def test_blocking_voucher_can_reserve_the_uses_the_quota_has_left(voucher_client, organizer, event, workshop):
    response = create_blocking_voucher(voucher_client, organizer, event, workshop, max_usages=1)

    assert response.status_code == 201
    with scopes_disabled():
        assert Voucher.objects.get(event=event).max_usages == 1
