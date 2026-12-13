from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils.timezone import now
from django_scopes import scope

from eventyay.base.models import Order, OrderPosition, Product
from eventyay.plugins.sendmail.models import ComposingFor, EmailQueue, EmailQueueFilter


@pytest.fixture(autouse=True)
def set_authenticated_client_host(authenticated_client, settings):
    settings.SITE_URL = 'https://testserver'
    settings.SITE_NETLOC = 'testserver'
    authenticated_client.defaults['HTTP_HOST'] = 'testserver'


@pytest.fixture
def attendee_mail_order(event):
    with scope(event=event, organizer=event.organizer):
        product = Product.objects.create(name='Ticket', event=event, default_price=13)
        order = Order.objects.create(
            event=event,
            status=Order.STATUS_PAID,
            expires=now() + timedelta(hours=1),
            total=13,
            code='ABCDE',
            email='buyer@example.org',
            datetime=now(),
            locale='en',
        )
    return order, product


def attendees_select2_url(event):
    return reverse(
        'control:event.mail.attendees.select2',
        kwargs={'event': event.slug, 'organizer': event.organizer.slug},
    )


@pytest.mark.django_db
def test_attendees_select2_searches_name_email_order_email_and_code(
    authenticated_client, team, event, attendee_mail_order
):
    order, product = attendee_mail_order
    with scope(event=event, organizer=event.organizer):
        attendee_position = OrderPosition.objects.create(
            order=order,
            product=product,
            price=13,
            attendee_name_parts={'_legacy': 'Ada Lovelace'},
            attendee_email='ada@example.org',
        )
        buyer_position = OrderPosition.objects.create(order=order, product=product, price=13)
        empty_attendee_email_position = OrderPosition.objects.create(
            order=order,
            product=product,
            price=13,
            attendee_email='',
        )

    url = attendees_select2_url(event)
    response = authenticated_client.get(url, {'query': 'ada@example.org'})
    assert response.status_code == 200
    assert response.json()['results'] == [
        {
            'id': attendee_position.pk,
            'text': 'ada@example.org (ABCDE)',
            'attendee_name': 'Ada Lovelace',
            'email': 'ada@example.org',
            'order_code': 'ABCDE',
            'ticket_type': 'Ticket',
        }
    ]

    response = authenticated_client.get(url, {'query': 'Lovelace'})
    assert [result['id'] for result in response.json()['results']] == [attendee_position.pk]

    response = authenticated_client.get(url, {'query': 'buyer@example.org'})
    assert {result['id'] for result in response.json()['results']} == {
        buyer_position.pk,
        empty_attendee_email_position.pk,
    }

    response = authenticated_client.get(url, {'query': 'ABCDE'})
    assert {result['id'] for result in response.json()['results']} == {
        attendee_position.pk,
        buyer_position.pk,
        empty_attendee_email_position.pk,
    }


@pytest.mark.django_db
def test_attendees_select2_name_search_returns_each_matching_position(
    authenticated_client, team, event, attendee_mail_order
):
    order, product = attendee_mail_order
    emails = (None, '', ' buyer@example.org ', 'BUYER@example.org')
    positions = []
    with scope(event=event, organizer=event.organizer):
        for index, email in enumerate(emails, start=1):
            positions.append(
                OrderPosition.objects.create(
                    order=order,
                    product=product,
                    price=13,
                    attendee_name_parts={'_legacy': f'Taylor {index}'},
                    attendee_email=email,
                )
            )

    url = attendees_select2_url(event)
    for position, query in zip(positions, ('Taylor 1', 'Taylor 2', 'Taylor 3', 'Taylor 4')):
        response = authenticated_client.get(url, {'query': query})
        assert response.status_code == 200
        email = (position.attendee_email or '').strip() or order.email
        assert response.json()['results'] == [
            {
                'id': position.pk,
                'text': f'{email} (ABCDE)',
                'attendee_name': query,
                'email': email,
                'order_code': 'ABCDE',
                'ticket_type': 'Ticket',
            }
        ]


@pytest.mark.django_db
def test_attendees_select2_searches_positions_without_any_email(
    authenticated_client, team, event, attendee_mail_order
):
    order, product = attendee_mail_order
    with scope(event=event, organizer=event.organizer):
        order.email = None
        order.save(update_fields=['email'])
        OrderPosition.objects.create(
            order=order,
            product=product,
            price=13,
            attendee_name_parts={'_legacy': 'No Contact One'},
        )
        OrderPosition.objects.create(
            order=order,
            product=product,
            price=13,
            attendee_name_parts={'_legacy': 'No Contact Two'},
        )

    url = attendees_select2_url(event)
    for query in ('No Contact Two', 'ABCDE'):
        response = authenticated_client.get(url, {'query': query})
        assert response.status_code == 200
        assert response.json()['results'] == []


@pytest.mark.django_db
def test_specific_attendees_keep_order_fallback_for_other_positions(
    authenticated_client, allow_all_entitlements, team, user, event, attendee_mail_order
):
    order, product = attendee_mail_order
    with scope(event=event, organizer=event.organizer):
        attendee_position = OrderPosition.objects.create(
            order=order,
            product=product,
            price=13,
            attendee_email='attendee@example.org',
        )
        buyer_position = OrderPosition.objects.create(order=order, product=product, price=13)
        empty_email_position = OrderPosition.objects.create(
            order=order,
            product=product,
            price=13,
            attendee_email='',
        )

    recipients_url = reverse(
        'control:event.mail.recipients',
        kwargs={'event': event.slug, 'organizer': event.organizer.slug},
    )
    response = authenticated_client.get(
        recipients_url,
        {'recipients': 'individual', 'individual_attendees': [attendee_position.pk, buyer_position.pk]},
    )
    assert response.status_code == 200
    assert response.json()['count'] == 2

    sendmail_url = reverse(
        'control:event.mail.send',
        kwargs={'event': event.slug, 'organizer': event.organizer.slug},
    )
    response = authenticated_client.post(
        sendmail_url,
        {
            'recipients': 'individual',
            'individual_attendees': [attendee_position.pk, buyer_position.pk],
            'subject_0': 'Specific attendees',
            'text_0': 'Hello attendee',
        },
    )
    assert response.status_code == 302
    with scope(event=event, organizer=event.organizer):
        queued_mail = EmailQueue.objects.get(event=event, composing_for=ComposingFor.ATTENDEES)
        filters = EmailQueueFilter.objects.get(mail=queued_mail)
        recipients = {recipient.email: set(recipient.positions) for recipient in queued_mail.recipients.all()}

    assert filters.individual_attendees == [attendee_position.pk, buyer_position.pk]
    assert recipients == {
        'attendee@example.org': {attendee_position.pk},
        'buyer@example.org': {buyer_position.pk},
    }

    outbox_url = reverse(
        'control:event.mail.outbox',
        kwargs={'event': event.slug, 'organizer': event.organizer.slug},
    )
    outbox_response = authenticated_client.get(outbox_url)
    assert outbox_response.status_code == 200


@pytest.mark.django_db
def test_attendees_mode_keeps_order_fallback_alongside_attendee_email(
    authenticated_client, allow_all_entitlements, team, user, event, attendee_mail_order
):
    order, product = attendee_mail_order
    event.settings.attendee_emails_asked = True
    with scope(event=event, organizer=event.organizer):
        attendee_position = OrderPosition.objects.create(
            order=order,
            product=product,
            price=13,
            attendee_email='attendee@example.org',
        )
        buyer_position = OrderPosition.objects.create(order=order, product=product, price=13)
        empty_email_position = OrderPosition.objects.create(
            order=order,
            product=product,
            price=13,
            attendee_email='',
        )

    recipients_url = reverse(
        'control:event.mail.recipients',
        kwargs={'event': event.slug, 'organizer': event.organizer.slug},
    )
    preview = authenticated_client.get(
        recipients_url,
        {
            'recipients': 'attendees',
            'order_status': [order.status],
            'products': [product.pk],
        },
    )
    assert preview.status_code == 200
    assert preview.json()['count'] == 2

    sendmail_url = reverse(
        'control:event.mail.send',
        kwargs={'event': event.slug, 'organizer': event.organizer.slug},
    )
    response = authenticated_client.post(
        sendmail_url,
        {
            'recipients': 'attendees',
            'order_status': [order.status],
            'products': [product.pk],
            'subject_0': 'All attendees',
            'text_0': 'Hello attendees',
        },
    )
    assert response.status_code == 302
    with scope(event=event, organizer=event.organizer):
        queued_mail = EmailQueue.objects.get(event=event, composing_for=ComposingFor.ATTENDEES)
        recipients = {recipient.email: set(recipient.positions) for recipient in queued_mail.recipients.all()}

    assert recipients == {
        'attendee@example.org': {attendee_position.pk},
        'buyer@example.org': {buyer_position.pk, empty_email_position.pk},
    }


@pytest.mark.django_db
def test_attendees_select2_clamps_non_positive_page_and_strips_query(
    authenticated_client, team, event, attendee_mail_order
):
    order, product = attendee_mail_order
    with scope(event=event, organizer=event.organizer):
        position = OrderPosition.objects.create(
            order=order,
            product=product,
            price=13,
            attendee_name_parts={'_legacy': 'Grace Hopper'},
            attendee_email='grace@example.org',
        )

    url = attendees_select2_url(event)
    for page in ('0', '-1', 'invalid'):
        response = authenticated_client.get(url, {'query': '  grace@example.org  ', 'page': page})
        assert response.status_code == 200
        assert [result['id'] for result in response.json()['results']] == [position.pk]
@pytest.mark.django_db
def test_reopened_draft_formats_selected_individual_attendee_labels(
    authenticated_client, allow_all_entitlements, team, user, event, attendee_mail_order
):
    order, product = attendee_mail_order
    with scope(event=event, organizer=event.organizer):
        named_position = OrderPosition.objects.create(
            order=order,
            product=product,
            price=13,
            attendee_name_parts={'_legacy': 'Ada Lovelace'},
            attendee_email='ada@example.org',
        )
        unnamed_position = OrderPosition.objects.create(
            order=order,
            product=product,
            price=13,
        )

    sendmail_url = reverse(
        'control:event.mail.send',
        kwargs={'event': event.slug, 'organizer': event.organizer.slug},
    )
    save_response = authenticated_client.post(
        sendmail_url,
        {
            'action': 'draft',
            'recipients': 'individual',
            'individual_attendees': [named_position.pk, unnamed_position.pk],
            'subject_0': 'Draft attendee labels',
            'text_0': 'Hello',
        },
    )
    assert save_response.status_code == 302

    with scope(event=event, organizer=event.organizer):
        draft = EmailQueue.objects.get(
            event=event,
            composing_for=ComposingFor.ATTENDEES,
            is_draft=True,
        )

    reopen_response = authenticated_client.get(sendmail_url, {'draft': draft.pk})
    assert reopen_response.status_code == 200
    html = reopen_response.content.decode()
    assert f'<option value="{named_position.pk}" selected>Ada Lovelace · ABCDE · Ticket</option>' in html
    assert f'<option value="{unnamed_position.pk}" selected>buyer@example.org · ABCDE · Ticket</option>' in html
