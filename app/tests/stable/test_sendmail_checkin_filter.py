from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils.timezone import now
from django_scopes import scope

from eventyay.base.models import Checkin, Order, OrderPosition, Product
from eventyay.plugins.sendmail.mixins import calculate_attendee_recipient_count
from eventyay.plugins.sendmail.models import ComposingFor, EmailQueue


ASHA = 'asha@example.org'
RAVI = 'ravi@example.org'
NIA = 'nia@example.org'
BUYER = 'buyer@example.org'


@pytest.fixture(autouse=True)
def set_authenticated_client_host(authenticated_client, settings):
    settings.SITE_URL = 'https://testserver'
    settings.SITE_NETLOC = 'testserver'
    authenticated_client.defaults['HTTP_HOST'] = 'testserver'


@pytest.fixture
def checkin_order(event):
    """Asha is checked in on list A, Ravi on list B, Nia is not checked in."""
    event.settings.attendee_emails_asked = True
    with scope(event=event, organizer=event.organizer):
        product = Product.objects.create(name='Ticket', event=event, default_price=13)
        list_a = event.checkin_lists.create(name='A', all_products=True)
        list_b = event.checkin_lists.create(name='B', all_products=True)
        order = Order.objects.create(
            event=event,
            status=Order.STATUS_PAID,
            expires=now() + timedelta(hours=1),
            total=39,
            code='CHECK',
            email=BUYER,
            datetime=now(),
            locale='en',
        )
        positions = {
            email: OrderPosition.objects.create(order=order, product=product, price=13, attendee_email=email)
            for email in (ASHA, RAVI, NIA)
        }
        Checkin.objects.create(position=positions[ASHA], list=list_a)
        Checkin.objects.create(position=positions[RAVI], list=list_b)
    return order, product, list_a, positions


@pytest.mark.django_db
@pytest.mark.parametrize(
    'use_list_a, not_checked_in, expected',
    [
        (True, '', {ASHA}),
        (False, 'yes', {NIA}),
        (False, '', {ASHA, RAVI}),
    ],
    ids=['selected-list', 'not-checked-in', 'no-list-selected'],
)
def test_checkin_filter_preview_and_send(
    authenticated_client, allow_all_entitlements, team, event, checkin_order, use_list_a, not_checked_in, expected
):
    order, product, list_a, positions = checkin_order
    url_kwargs = {'event': event.slug, 'organizer': event.organizer.slug}
    data = {
        'recipients': 'both',
        'order_status': [order.status],
        'products': [product.pk],
        'has_filter_checkins': 'yes',
        'not_checked_in': not_checked_in,
    }
    if use_list_a:
        data['checkin_lists'] = [list_a.pk]

    preview = authenticated_client.get(reverse('control:event.mail.recipients', kwargs=url_kwargs), data)
    assert preview.status_code == 200
    assert {recipient['email'] for recipient in preview.json()['recipients']} == expected | {BUYER}

    response = authenticated_client.post(
        reverse('control:event.mail.send', kwargs=url_kwargs),
        {**data, 'subject_0': 'Check-in', 'text_0': 'Hello'},
    )
    assert response.status_code == 302

    with scope(event=event, organizer=event.organizer):
        mail = EmailQueue.objects.get(event=event, composing_for=ComposingFor.ATTENDEES)
        queued = {recipient.email: set(recipient.positions) for recipient in mail.recipients.all()}
        count = calculate_attendee_recipient_count(event, mail.filters_data)

    expected_positions = {email: {positions[email].pk} for email in expected}
    expected_positions[BUYER] = {positions[email].pk for email in expected}
    assert queued == expected_positions
    assert count == len(expected_positions)
