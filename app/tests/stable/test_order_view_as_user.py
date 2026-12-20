from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, override_settings
from django.urls import reverse
from django.utils.timezone import now
from django_scopes import scope

from eventyay.base.models import (
    CachedCombinedTicket,
    CachedTicket,
    Event,
    Invoice,
    Order,
    OrderPosition,
    Organizer,
    Product,
    ProductVariation,
    Question,
    QuestionAnswer,
    Quota,
    Team,
    User,
)
from eventyay.base.models.auth import StaffSession
from eventyay.helpers.safedownload import get_token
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
    order, position = create_order_fixture(organizer, event, email=buyer.email, attendee_email=buyer.email)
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


@pytest.mark.django_db
def test_non_owner_organizer_does_not_see_video_join_actions_and_cannot_join(organizer, event):
    buyer = User.objects.create_user('video-buyer@example.com', 'testpass123')
    orga_user = User.objects.create_user('video-orga@example.com', 'testpass123')
    order, position = create_order_fixture(organizer, event, email=buyer.email, attendee_email=buyer.email)

    with scope(organizer=organizer, event=event):
        order.status = Order.STATUS_PAID
        order.save(update_fields=['status'])
        position.product.admission = True
        position.product.save(update_fields=['admission'])
        event.settings.set('venueless_secret', 'test-venueless-secret')
        event.settings.set('venueless_show_public_link', True)
        event.settings.set('venueless_all_products', True)
        event.settings.set('venueless_talk_schedule_url', 'https://example.com/schedule')
        team = Team.objects.create(
            organizer=organizer,
            name='Video Order Viewers',
            all_events=True,
            can_view_orders=True,
        )
        team.members.add(orga_user)

    order_url = eventreverse(event, 'presale:event.order', kwargs={'order': order.code, 'secret': order.secret})
    pos_url = eventreverse(
        event,
        'presale:event.order.position',
        kwargs={'order': order.code, 'secret': position.web_secret, 'position': position.positionid},
    )
    join_url = eventreverse(
        event,
        'presale:event.venueless.join',
        kwargs={
            'order': order.code,
            'position': position.positionid,
            'secret': position.web_secret,
            'view_schedule': False,
        },
    )

    buyer_client = client_for_user(buyer)
    buyer_order_body = buyer_client.get(order_url).content.decode('utf-8')
    assert 'Join online event stream' in buyer_order_body
    assert 'View schedule' in buyer_order_body
    buyer_pos_body = buyer_client.get(pos_url).content.decode('utf-8')
    assert 'Join online event stream' in buyer_pos_body
    assert 'View schedule' in buyer_pos_body

    orga_client = client_for_user(orga_user)
    orga_order_resp = orga_client.get(order_url)
    assert orga_order_resp.status_code == 200
    orga_order_body = orga_order_resp.content.decode('utf-8')
    assert 'Join online event stream' not in orga_order_body
    assert 'View schedule' not in orga_order_body

    orga_pos_resp = orga_client.get(pos_url)
    assert orga_pos_resp.status_code == 200
    orga_pos_body = orga_pos_resp.content.decode('utf-8')
    assert 'Join online event stream' not in orga_pos_body
    assert 'View schedule' not in orga_pos_body

    assert orga_client.post(join_url, data={}).status_code == 403


@pytest.mark.django_db
def test_organizer_download_access_and_permission_enforcement(organizer, event):
    order, position = create_order_fixture(organizer, event)
    orga_user = User.objects.create_user('download-orga@example.com', 'testpass123')
    no_perm_user = User.objects.create_user('download-noperm@example.com', 'testpass123')

    with scope(organizer=organizer, event=event):
        event.plugins = 'eventyay.plugins.banktransfer,eventyay.plugins.ticketoutputpdf'
        event.settings.set('ticketoutput_pdf__enabled', True)
        event.settings.set('ticket_download', True)
        event.save(update_fields=['plugins'])

        order.status = Order.STATUS_PAID
        order.save(update_fields=['status'])
        position.product.admission = True
        position.product.save(update_fields=['admission'])

        question = Question.objects.create(
            event=event,
            question='Upload document',
            type=Question.TYPE_FILE,
        )
        answer = QuestionAnswer.objects.create(
            orderposition=position,
            question=question,
            answer='file://note.txt',
            file=SimpleUploadedFile('abc.note.txt', b'answer-file-bytes', content_type='text/plain'),
        )
        CachedTicket.objects.create(
            order_position=position,
            provider='pdf',
            type='application/pdf',
            extension='.pdf',
            file=SimpleUploadedFile('ticket.pdf', b'%PDF-single-ticket', content_type='application/pdf'),
        )
        CachedCombinedTicket.objects.create(
            order=order,
            provider='pdf',
            type='application/pdf',
            extension='.pdf',
            file=SimpleUploadedFile('combined.pdf', b'%PDF-combined-ticket', content_type='application/pdf'),
        )
        invoice = Invoice.objects.create(
            organizer=organizer,
            event=event,
            order=order,
            invoice_no='00001',
            invoice_from='Organizer',
            invoice_to='Buyer',
            date=now().date(),
            locale='en',
            file=SimpleUploadedFile('invoice.pdf', b'%PDF-invoice-bytes', content_type='application/pdf'),
        )

        allowed_team = Team.objects.create(
            organizer=organizer,
            name='Download Viewers',
            all_events=True,
            can_view_orders=True,
        )
        allowed_team.members.add(orga_user)

        denied_team = Team.objects.create(
            organizer=organizer,
            name='No Order Access',
            all_events=True,
            can_view_orders=False,
            can_view_vouchers=True,
        )
        denied_team.members.add(no_perm_user)

    orga_client = client_for_user(orga_user)
    denied_client = client_for_user(no_perm_user)

    orga_token = get_token(SimpleNamespace(session=orga_client.session), answer)
    denied_token = get_token(SimpleNamespace(session=denied_client.session), answer)

    answer_url = eventreverse(
        event,
        'presale:event.order.download.answer',
        kwargs={'order': order.code, 'secret': order.secret, 'answer': answer.pk},
    )
    single_ticket_url = eventreverse(
        event,
        'presale:event.order.download',
        kwargs={'order': order.code, 'secret': order.secret, 'position': position.pk, 'output': 'pdf'},
    )
    combined_ticket_url = eventreverse(
        event,
        'presale:event.order.download.combined',
        kwargs={'order': order.code, 'secret': order.secret, 'output': 'pdf'},
    )
    pos_ticket_url = eventreverse(
        event,
        'presale:event.order.position.download',
        kwargs={
            'order': order.code,
            'position': position.positionid,
            'secret': position.web_secret,
            'pid': position.pk,
            'output': 'pdf',
        },
    )
    invoice_url = eventreverse(
        event,
        'presale:event.invoice.download',
        kwargs={'order': order.code, 'secret': order.secret, 'invoice': invoice.pk},
    )

    answer_resp = orga_client.get(f'{answer_url}?token={orga_token}')
    assert answer_resp.status_code == 200
    assert b''.join(answer_resp.streaming_content) == b'answer-file-bytes'

    single_resp = orga_client.get(single_ticket_url)
    assert single_resp.status_code == 200
    assert b''.join(single_resp.streaming_content) == b'%PDF-single-ticket'

    combined_resp = orga_client.get(combined_ticket_url)
    assert combined_resp.status_code == 200
    assert b''.join(combined_resp.streaming_content) == b'%PDF-combined-ticket'

    pos_resp = orga_client.get(pos_ticket_url)
    assert pos_resp.status_code == 200
    assert b''.join(pos_resp.streaming_content) == b'%PDF-single-ticket'

    invoice_resp = orga_client.get(invoice_url)
    assert invoice_resp.status_code == 200
    assert b''.join(invoice_resp.streaming_content) == b'%PDF-invoice-bytes'

    for denied_url in (
        f'{answer_url}?token={denied_token}',
        single_ticket_url,
        combined_ticket_url,
        pos_ticket_url,
        invoice_url,
    ):
        assert denied_client.get(denied_url).status_code == 403


@pytest.mark.django_db
def test_organizer_remains_view_only_on_order_without_email(organizer, event):
    order, position = create_order_fixture(organizer, event, email='', attendee_email='')
    orga_user = User.objects.create_user('emailless-orga@example.com', 'testpass123')
    buyer_user = User.objects.create_user('emailless-buyer@example.com', 'testpass123')

    with scope(organizer=organizer):
        team = Team.objects.create(
            organizer=organizer,
            name='Emailless Order Viewers',
            all_events=True,
            can_view_orders=True,
        )
        team.members.add(orga_user)

    kwargs = {'order': order.code, 'secret': order.secret}
    order_url = eventreverse(event, 'presale:event.order', kwargs=kwargs)
    pos_url = eventreverse(
        event,
        'presale:event.order.position',
        kwargs={'order': order.code, 'secret': position.web_secret, 'position': position.positionid},
    )

    orga_client = client_for_user(orga_user)
    order_resp = orga_client.get(order_url)
    assert order_resp.status_code == 200
    body = order_resp.content.decode('utf-8')
    assert 'View in backend' in body
    assert 'Pay now' not in body
    assert 'Change order' not in body
    assert 'Change details' not in body
    assert 'Cancel order' not in body
    assert 'Cancel selected tickets' not in body
    assert orga_client.get(pos_url).status_code == 200

    for url_name in (
        'presale:event.order.pay.change',
        'presale:event.order.change',
        'presale:event.order.cancel',
        'presale:event.order.cancel.positions',
    ):
        assert orga_client.get(eventreverse(event, url_name, kwargs=kwargs)).status_code == 403

    # Non-organizer signed-in users with the secret link keep existing behavior for emailless orders.
    buyer_client = client_for_user(buyer_user)
    assert buyer_client.get(eventreverse(event, 'presale:event.order.cancel', kwargs=kwargs)).status_code == 200


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_read_only_organizer_sees_and_follows_view_order_as_user_link(organizer, event):
    order, _position = create_order_fixture(organizer, event)
    readonly_orga = User.objects.create_user('readonly-link-orga@example.com', 'testpass123')

    with scope(organizer=organizer):
        team = Team.objects.create(
            organizer=organizer,
            name='Read-Only Order Viewers',
            all_events=True,
            can_view_orders=True,
            can_change_orders=False,
        )
        team.members.add(readonly_orga)

    orga_client = client_for_user(readonly_orga)
    backend_url = reverse(
        'control:event.order',
        kwargs={'organizer': organizer.slug, 'event': event.slug, 'code': order.code},
    )
    customer_url = eventreverse(event, 'presale:event.order', kwargs={'order': order.code, 'secret': order.secret})

    backend_resp = orga_client.get(backend_url)
    assert backend_resp.status_code == 200
    backend_body = backend_resp.content.decode('utf-8')
    assert 'View order as user' in backend_body
    assert customer_url in backend_body
    assert 'Mark as paid' not in backend_body
    assert 'Cancel order' not in backend_body
    assert 'Anonymize ticket data' not in backend_body

    # Following the backend link succeeds in read-only mode.
    customer_resp = orga_client.get(customer_url)
    assert customer_resp.status_code == 200
    customer_body = customer_resp.content.decode('utf-8')
    assert 'View in backend' in customer_body
    assert 'Cancel order' not in customer_body
