from datetime import timedelta
from decimal import Decimal

import pytest
from django.test import Client
from django.utils.timezone import now
from django_scopes import scope

from eventyay.base.models import (
    Event,
    Order,
    OrderPosition,
    Organizer,
    Product,
    ProductVariation,
    Quota,
    Team,
    User,
)
from eventyay.base.models.auth import StaffSession
from eventyay.multidomain.urlreverse import eventreverse


def create_order_fixture(organizer, event, *, email='buyer@example.com', attendee_email='attendee@example.com'):
    with scope(organizer=organizer, event=event):
        event.live = True
        event.tickets_published = True
        event.plugins = 'eventyay.plugins.banktransfer'
        event.settings.set('payment_banktransfer__enabled', True)
        event.settings.set('cancel_allow_user', True)
        event.settings.set('change_allow_user_variation', True)
        event.save(update_fields=['live', 'tickets_published', 'plugins'])

        product = Product.objects.create(
            event=event,
            name='Conference Ticket',
            default_price=Decimal('50.00'),
        )
        var_standard = ProductVariation.objects.create(product=product, value='Standard')
        var_vip = ProductVariation.objects.create(product=product, value='VIP')
        quota = Quota.objects.create(event=event, name='All Tickets', size=100)
        quota.products.add(product)
        quota.variations.add(var_standard, var_vip)

        order = Order.objects.create(
            event=event,
            status=Order.STATUS_PENDING,
            email=email,
            datetime=now(),
            expires=now() + timedelta(days=7),
            total=Decimal('100.00'),
            locale='en',
        )
        position = OrderPosition.objects.create(
            order=order,
            product=product,
            variation=var_standard,
            price=Decimal('50.00'),
            attendee_name_parts={'full_name': 'Attendee Person'},
            attendee_email=attendee_email,
        )
        OrderPosition.objects.create(
            order=order,
            product=product,
            variation=var_standard,
            price=Decimal('50.00'),
            attendee_name_parts={'full_name': 'Second Attendee'},
            attendee_email=attendee_email,
        )
    return order, position


def client_for_user(user):
    client = Client()
    client.force_login(user)
    return client


def start_staff_session(client, staff_user):
    session = client.session
    if not session.session_key:
        session.save()
    return StaffSession.objects.create(
        user=staff_user,
        session_key=session.session_key,
        comment='',
    )


@pytest.mark.django_db
def test_organizer_with_view_orders_permission_can_view_order_and_position_pages(organizer, event):
    order, position = create_order_fixture(organizer, event)
    orga_user = User.objects.create_user('orga-viewer@example.com', 'testpass123')
    with scope(organizer=organizer):
        team = Team.objects.create(
            organizer=organizer,
            name='Order Viewers',
            all_events=True,
            can_view_orders=True,
        )
        team.members.add(orga_user)

    client = client_for_user(orga_user)
    order_url = eventreverse(event, 'presale:event.order', kwargs={'order': order.code, 'secret': order.secret})
    pos_url = eventreverse(
        event,
        'presale:event.order.position',
        kwargs={'order': order.code, 'secret': position.web_secret, 'position': position.positionid},
    )

    order_resp = client.get(order_url)
    assert order_resp.status_code == 200
    body = order_resp.content.decode('utf-8')
    assert order.code in body
    assert 'View in backend' in body
    assert 'Pay now' not in body
    assert 'Change order' not in body
    assert 'Change details' not in body
    assert 'Cancel order' not in body
    assert 'Cancel selected tickets' not in body

    pos_resp = client.get(pos_url)
    assert pos_resp.status_code == 200


@pytest.mark.django_db
def test_organizer_attendee_does_not_see_change_details_link_on_order_page(organizer, event):
    orga_user = User.objects.create_user('orga-attendee@example.com', 'testpass123')
    order, _position = create_order_fixture(organizer, event, attendee_email=orga_user.email)
    with scope(organizer=organizer, event=event):
        event.settings.set('allow_modifications', 'attendee')
        team = Team.objects.create(
            organizer=organizer,
            name='Order Viewers Attendee',
            all_events=True,
            can_view_orders=True,
        )
        team.members.add(orga_user)

    client = client_for_user(orga_user)
    kwargs = {'order': order.code, 'secret': order.secret}
    order_resp = client.get(eventreverse(event, 'presale:event.order', kwargs=kwargs))
    assert order_resp.status_code == 200
    assert 'Change details' not in order_resp.content.decode('utf-8')
    assert client.get(eventreverse(event, 'presale:event.order.modify', kwargs=kwargs)).status_code == 403


@pytest.mark.django_db
def test_organizer_cannot_perform_buyer_actions_from_customer_order_page(organizer, event):
    order, _position = create_order_fixture(organizer, event)
    orga_user = User.objects.create_user('orga-full@example.com', 'testpass123')
    with scope(organizer=organizer):
        team = Team.objects.create(
            organizer=organizer,
            name='Full Event Organizers',
            all_events=True,
            can_view_orders=True,
            can_change_orders=True,
        )
        team.members.add(orga_user)

    client = client_for_user(orga_user)
    kwargs = {'order': order.code, 'secret': order.secret}

    get_403_action_urls = [
        'presale:event.order.pay.change',
        'presale:event.order.change',
        'presale:event.order.cancel',
        'presale:event.order.cancel.positions',
    ]
    for url_name in get_403_action_urls:
        resp = client.get(eventreverse(event, url_name, kwargs=kwargs))
        assert resp.status_code == 403, f'Expected 403 for GET {url_name}, got {resp.status_code}'

    post_403_action_urls = [
        'presale:event.order.pay.change',
        'presale:event.order.change',
        'presale:event.order.cancel.do',
        'presale:event.order.cancel.positions.do',
        'presale:event.order.geninvoice',
    ]
    for url_name in post_403_action_urls:
        resp = client.post(eventreverse(event, url_name, kwargs=kwargs), data={})
        assert resp.status_code == 403, f'Expected 403 for POST {url_name}, got {resp.status_code}'

    # OrderModify rejects non-owners before super().dispatch() by redirecting back to the order view.
    order_url = eventreverse(event, 'presale:event.order', kwargs=kwargs)
    modify_url = eventreverse(event, 'presale:event.order.modify', kwargs=kwargs)
    get_modify = client.get(modify_url)
    assert get_modify.status_code == 302
    assert get_modify.url == order_url
    post_modify = client.post(modify_url, data={})
    assert post_modify.status_code == 302
    assert post_modify.url == order_url


@pytest.mark.django_db
def test_team_member_without_view_orders_permission_gets_403(organizer, event):
    order, position = create_order_fixture(organizer, event)
    voucher_only_user = User.objects.create_user('vouchers-only@example.com', 'testpass123')
    with scope(organizer=organizer):
        team = Team.objects.create(
            organizer=organizer,
            name='Voucher Team',
            all_events=True,
            can_view_vouchers=True,
            can_view_orders=False,
        )
        team.members.add(voucher_only_user)

    client = client_for_user(voucher_only_user)
    order_url = eventreverse(event, 'presale:event.order', kwargs={'order': order.code, 'secret': order.secret})
    pos_url = eventreverse(
        event,
        'presale:event.order.position',
        kwargs={'order': order.code, 'secret': position.web_secret, 'position': position.positionid},
    )

    assert client.get(order_url).status_code == 403
    assert client.get(pos_url).status_code == 403


@pytest.mark.django_db
def test_unrelated_user_and_other_event_organizer_get_403(organizer, event):
    order, position = create_order_fixture(organizer, event)

    other_user = User.objects.create_user('stranger@example.com', 'testpass123')
    other_org = Organizer.objects.create(name='Other Org', slug='other-org-8283')
    with scope(organizer=other_org):
        other_org_user = User.objects.create_user('other-org-admin@example.com', 'testpass123')
        other_team = Team.objects.create(
            organizer=other_org,
            name='Other Org Orders',
            all_events=True,
            can_view_orders=True,
        )
        other_team.members.add(other_org_user)

    with scope(organizer=organizer):
        sibling_event = Event.objects.create(
            organizer=organizer,
            name='Sibling Event',
            slug='sibling-8283',
            date_from=now() + timedelta(days=10),
        )
        sibling_user = User.objects.create_user('sibling-event-orga@example.com', 'testpass123')
        sibling_team = Team.objects.create(
            organizer=organizer,
            name='Sibling Event Only',
            all_events=False,
            can_view_orders=True,
        )
        sibling_team.limit_events.add(sibling_event)
        sibling_team.members.add(sibling_user)

    order_url = eventreverse(event, 'presale:event.order', kwargs={'order': order.code, 'secret': order.secret})
    pos_url = eventreverse(
        event,
        'presale:event.order.position',
        kwargs={'order': order.code, 'secret': position.web_secret, 'position': position.positionid},
    )

    for unauthorized_user in (other_user, other_org_user, sibling_user):
        client = client_for_user(unauthorized_user)
        assert client.get(order_url).status_code == 403
        assert client.get(pos_url).status_code == 403


@pytest.mark.django_db
def test_staff_user_requires_active_staff_session_and_stays_view_only(organizer, event):
    order, position = create_order_fixture(organizer, event)
    staff_user = User.objects.create_user('staff-8283@example.com', 'testpass123', is_staff=True)
    client = client_for_user(staff_user)

    order_url = eventreverse(event, 'presale:event.order', kwargs={'order': order.code, 'secret': order.secret})
    pos_url = eventreverse(
        event,
        'presale:event.order.position',
        kwargs={'order': order.code, 'secret': position.web_secret, 'position': position.positionid},
    )
    cancel_url = eventreverse(event, 'presale:event.order.cancel', kwargs={'order': order.code, 'secret': order.secret})

    assert client.get(order_url).status_code == 403
    assert client.get(pos_url).status_code == 403

    start_staff_session(client, staff_user)
    assert client.get(order_url).status_code == 200
    assert client.get(pos_url).status_code == 200
    assert client.get(cancel_url).status_code == 403


@pytest.mark.django_db
def test_buyer_and_organizer_buyer_retain_full_order_management_access(organizer, event):
    buyer = User.objects.create_user('buyer-owner@example.com', 'testpass123')
    order, position = create_order_fixture(organizer, event, email=buyer.email)
    client = client_for_user(buyer)

    kwargs = {'order': order.code, 'secret': order.secret}
    pos_url = eventreverse(
        event,
        'presale:event.order.position',
        kwargs={'order': order.code, 'secret': position.web_secret, 'position': position.positionid},
    )

    assert client.get(eventreverse(event, 'presale:event.order', kwargs=kwargs)).status_code == 200
    assert client.get(pos_url).status_code == 200
    assert client.get(eventreverse(event, 'presale:event.order.pay.change', kwargs=kwargs)).status_code == 200
    assert client.get(eventreverse(event, 'presale:event.order.modify', kwargs=kwargs)).status_code == 200
    assert client.get(eventreverse(event, 'presale:event.order.change', kwargs=kwargs)).status_code == 200
    assert client.get(eventreverse(event, 'presale:event.order.cancel', kwargs=kwargs)).status_code == 200
    assert client.get(eventreverse(event, 'presale:event.order.cancel.positions', kwargs=kwargs)).status_code == 200

    # If the buyer is also an organizer of the event, they still retain buyer actions on their own order.
    with scope(organizer=organizer):
        team = Team.objects.create(
            organizer=organizer,
            name='Owner Organizers',
            all_events=True,
            can_view_orders=True,
        )
        team.members.add(buyer)

    assert client.get(eventreverse(event, 'presale:event.order.pay.change', kwargs=kwargs)).status_code == 200
    assert client.get(eventreverse(event, 'presale:event.order.cancel', kwargs=kwargs)).status_code == 200
