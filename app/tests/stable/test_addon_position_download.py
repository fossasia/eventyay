from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from bs4 import BeautifulSoup
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils.timezone import now
from django_scopes import scope

from eventyay.base.models import CachedTicket, Order, OrderPosition, Product, User
from eventyay.multidomain.urlreverse import eventreverse


pytestmark = pytest.mark.django_db


@pytest.fixture
def tickets(event, user, settings):
    settings.SITE_URL = 'https://testserver'
    settings.SITE_NETLOC = 'testserver'
    settings.COMPRESS_ENABLED = False
    settings.COMPRESS_OFFLINE = False
    settings.HAS_CELERY = False
    event.tickets_published = True
    event.plugins = 'eventyay.plugins.ticketoutputpdf'
    event.save(update_fields=['tickets_published', 'plugins'])
    event.settings.ticket_download = True
    event.settings.ticket_download_addons = True
    event.settings.ticketoutput_pdf__enabled = True

    with scope(organizer=event.organizer, event=event):
        order = Order.objects.create(
            event=event,
            email='buyer@example.com',
            status=Order.STATUS_PAID,
            datetime=now(),
            expires=now() + timedelta(days=7),
            total=Decimal('30.00'),
            locale='en',
            email_known_to_work=True,
        )

        def add_position(positionid, **kwargs):
            product = Product.objects.create(
                event=event, name=f'Product {positionid}', default_price=Decimal('10.00'), admission=True
            )
            position = OrderPosition.objects.create(
                order=order, product=product, price=Decimal('10.00'), positionid=positionid, **kwargs
            )
            CachedTicket.objects.create(
                order_position=position,
                provider='pdf',
                type='application/pdf',
                extension='.pdf',
                file=SimpleUploadedFile('ticket.pdf', f'%PDF-{positionid}'.encode(), content_type='application/pdf'),
            )
            return position

        parent = add_position(1, attendee_email=user.email)
        addon = add_position(2, addon_to=parent)
        sibling = add_position(3, addon_to=parent)
        yield SimpleNamespace(event=event, order=order, parent=parent, addon=addon, sibling=sibling)


def page_url(tickets, position):
    return eventreverse(
        tickets.event,
        'presale:event.order.position',
        kwargs={'order': tickets.order.code, 'position': position.positionid, 'secret': position.web_secret},
    )


def download_url(tickets, position, target=None, output='pdf', secret=None):
    return eventreverse(
        tickets.event,
        'presale:event.order.position.download',
        kwargs={
            'order': tickets.order.code,
            'position': position.positionid,
            'secret': secret or position.web_secret,
            'pid': (target or position).pk,
            'output': output,
        },
    )


def rendered_downloads(client, url, selector):
    response = client.get(url)
    assert response.status_code == 200
    soup = BeautifulSoup(response.content, 'html.parser')
    return [form['action'] for form in soup.select(f'{selector} form.download-btn-form')]


def assert_downloads(client, url, position):
    response = client.post(url)
    assert response.status_code == 200
    assert b''.join(response.streaming_content) == f'%PDF-{position.positionid}'.encode()


def test_parent_attendee_can_follow_rendered_download_links(authenticated_client, tickets):
    links = rendered_downloads(authenticated_client, page_url(tickets, tickets.parent), '.download-desktop')
    positions = (tickets.parent, tickets.addon, tickets.sibling)
    assert links == [download_url(tickets, position) for position in positions]
    for link, position in zip(links, positions):
        assert_downloads(authenticated_client, link, position)


def test_banner_download_link_uses_addon_credentials(authenticated_client, tickets):
    Product.objects.filter(pk__in=[tickets.parent.product_id, tickets.sibling.product_id]).update(
        generate_tickets=False
    )
    links = rendered_downloads(authenticated_client, page_url(tickets, tickets.parent), '.info-download')
    assert links == [download_url(tickets, tickets.addon)]
    assert_downloads(authenticated_client, links[0], tickets.addon)


def test_addon_credentials_only_grant_access_to_that_addon(authenticated_client, tickets):
    for other in (tickets.parent, tickets.sibling):
        assert authenticated_client.post(download_url(tickets, tickets.addon, target=other)).status_code == 404
    wrong_secret = download_url(tickets, tickets.addon, secret=tickets.parent.web_secret)
    assert authenticated_client.post(wrong_secret).status_code == 404
    assert authenticated_client.get(page_url(tickets, tickets.addon)).status_code == 404


def test_legacy_addon_link_with_parent_credentials_still_works(authenticated_client, tickets):
    assert_downloads(authenticated_client, download_url(tickets, tickets.parent, target=tickets.addon), tickets.addon)


def test_buyer_and_unrelated_user_access_to_addon_download(client, tickets):
    url = download_url(tickets, tickets.addon)
    client.force_login(User.objects.create_user('stranger@example.com', 'testpass123'))
    assert client.post(url).status_code == 403
    client.force_login(User.objects.create_user(tickets.order.email, 'testpass123'))
    assert_downloads(client, url, tickets.addon)


@pytest.mark.parametrize('guest', (False, True))
def test_addon_download_error_returns_to_visited_parent_page(client, user, tickets, guest):
    if guest:
        tickets.event.settings.require_registered_account_for_tickets = False
    else:
        client.force_login(user)
    parent_url = page_url(tickets, tickets.parent)
    assert client.get(parent_url).status_code == 200

    error_url = download_url(tickets, tickets.addon, output='unknown')
    response = client.post(error_url, {'ajax': '1'})
    assert response.json()['success'] is False
    assert response.json()['redirect'] == parent_url

    response = client.post(error_url, follow=True)
    assert response.redirect_chain == [(parent_url, 302)]
    assert 'You requested an invalid ticket output type.' in response.content.decode()


def test_addon_download_error_does_not_reveal_parent_secret(client, tickets):
    tickets.event.settings.require_registered_account_for_tickets = False
    response = client.post(download_url(tickets, tickets.addon, output='unknown'))
    assert response.status_code == 302
    assert response.url == eventreverse(tickets.event, 'presale:event.index')
    assert tickets.parent.web_secret not in response.url

    response = client.post(download_url(tickets, tickets.parent, output='unknown'))
    assert response.url == page_url(tickets, tickets.parent)
