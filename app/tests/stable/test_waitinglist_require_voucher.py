import pytest
from django.contrib.messages import get_messages
from django_scopes import scope


@pytest.fixture
def sold_out_waitinglist_url(event, settings):
    """Return a factory for the waiting list URL of a sold-out product."""
    settings.SITE_URL = 'https://testserver'
    settings.SITE_NETLOC = 'testserver'
    event.tickets_published = True
    event.save(update_fields=['tickets_published'])

    def create(*, require_voucher: bool, with_variation: bool) -> str:
        with scope(organizer=event.organizer, event=event):
            event.settings.waiting_list_enabled = True
            product = event.products.create(
                name='Ticket', default_price=23, allow_waitinglist=True, require_voucher=require_voucher
            )
            quota = event.quotas.create(name='Sold out', size=0)
            quota.products.add(product)
            url = f'/{event.organizer.slug}/{event.slug}/waitinglist/?product={product.pk}'
            if with_variation:
                variation = product.variations.create(value='Large')
                quota.variations.add(variation)
                url += f'&var={variation.pk}'
        return url

    return create


@pytest.mark.parametrize('with_variation', [False, True], ids=['product', 'variation'])
@pytest.mark.parametrize('method', ['get', 'post'])
def test_attendee_cannot_join_waiting_list_when_voucher_required(
    client, event, sold_out_waitinglist_url, method, with_variation
):
    url = sold_out_waitinglist_url(require_voucher=True, with_variation=with_variation)

    response = getattr(client, method)(url, {'email': 'guest@example.test'} if method == 'post' else None, secure=True)

    with scope(organizer=event.organizer, event=event):
        assert not event.waitinglistentries.exists()
    assert response.status_code == 302
    assert response['Location'] == f'/{event.organizer.slug}/{event.slug}/'
    assert [str(message) for message in get_messages(response.wsgi_request)] == [
        'The waiting list is disabled for this product.'
    ]


@pytest.mark.parametrize('with_variation', [False, True], ids=['product', 'variation'])
def test_attendee_can_join_waiting_list_when_no_voucher_required(
    client, event, sold_out_waitinglist_url, with_variation
):
    url = sold_out_waitinglist_url(require_voucher=False, with_variation=with_variation)

    assert client.get(url, secure=True).status_code == 200
    response = client.post(url, {'email': 'guest@example.test'}, secure=True)

    assert response.status_code == 302
    with scope(organizer=event.organizer, event=event):
        assert event.waitinglistentries.get().email == 'guest@example.test'
