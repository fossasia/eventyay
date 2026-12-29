import pytest
from django.utils.timezone import now
from django_scopes import scopes_disabled

from eventyay.base.models import Event, Organizer


@pytest.fixture
def product():
    with scopes_disabled():
        organizer = Organizer.objects.create(name='Org', slug='org')
        event = Event.objects.create(
            organizer=organizer,
            name='Series',
            slug='series',
            date_from=now(),
            live=True,
            tickets_published=True,
            has_subevents=True,
            sales_channels=['web'],
            plugins='',
        )
        event.settings.waiting_list_enabled = True
        product = event.products.create(name='Ticket', default_price=1, allow_waitinglist=True)
        quota = event.quotas.create(name='Quota', size=0)
        quota.products.add(product)
    return product


@pytest.mark.django_db
@pytest.mark.parametrize('path', ['waitinglist/?product={product}&', 'redeem/?voucher=test&'])
@pytest.mark.parametrize('subevent', ['abc', '-1', '99999999999999999999', '999999'])
def test_invalid_subevent_returns_404(client, product, path, subevent):
    url = f'/org/series/{path.format(product=product.pk)}subevent={subevent}'

    response = client.get(url)

    assert response.status_code == 404
