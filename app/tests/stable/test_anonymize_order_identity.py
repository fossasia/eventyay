import json
import re
from datetime import timedelta
from decimal import Decimal

import pytest
from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.core.management import call_command
from django.db import transaction
from django.test import override_settings
from django.utils.timezone import now
from django_scopes import scope, scopes_disabled
from i18nfield.strings import LazyI18nString

from eventyay.base.anonymizer import anonymize_line_description
from eventyay.base.models import (
    CachedFile,
    Checkin,
    CheckinList,
    EventAnonymizationRun,
    Invoice,
    InvoiceAddress,
    InvoiceLine,
    Order,
    OrderPayment,
    OrderPosition,
    Product,
    Question,
    QuestionAnswer,
    QuestionOption,
    Quota,
    Team,
    User,
)
from eventyay.base.models.event import AnonymizationFileDeletion
from eventyay.base.models.organizer import TeamAPIToken
from eventyay.base.services.anonymization_files import flush_deletions, retry_deletions
from eventyay.base.services.anonymize import anonymize_order
from eventyay.base.services.event_anonymization import anonymize_event, restore_snapshot
from eventyay.base.services.mail import mail, mail_send_task
from eventyay.base.services.orders import OrderChangeManager, OrderError
from eventyay.base.shredder import QuestionAnswerShredder
from eventyay.helpers.anonymization import is_anonymized_email
from eventyay.plugins.badges.tasks import badges_create_pdf
from eventyay.plugins.banktransfer.models import BankImportJob, BankTransaction


ATTENDEE = 'John Doe'
EMAIL = 'customer@example.com'
ORDER_PLACEHOLDER = re.compile(r'^order\.[a-z0-9]{10}@eventyay\.invalid$')
ATTENDEE_PLACEHOLDER = re.compile(r'^attendee\.[a-z0-9]{10}@eventyay\.invalid$')


@pytest.fixture
def past_event(event):
    event.date_from = now() - timedelta(days=3)
    event.date_to = now() - timedelta(days=2)
    event.plugins = 'eventyay.plugins.banktransfer'
    event.save()
    return event


@pytest.fixture
def customer(db):
    return User.objects.create_user(EMAIL, 'customer')


@pytest.fixture
def data(past_event, customer):
    with scope(organizer=past_event.organizer, event=past_event):
        product = Product.objects.create(event=past_event, name='Ticket', default_price=Decimal('23.00'))
        order = Order.objects.create(
            code='ANON1',
            event=past_event,
            email=EMAIL,
            phone='+491234567890',
            status=Order.STATUS_PAID,
            datetime=now() - timedelta(days=10),
            expires=now() - timedelta(days=5),
            total=Decimal('23.00'),
            comment='Called about the invoice',
            meta_info=json.dumps({'contact_form_data': {'email': EMAIL}, 'other': 'kept'}),
        )
        position = OrderPosition.objects.create(
            order=order,
            product=product,
            price=Decimal('23.00'),
            attendee_name_parts={'_scheme': 'full', 'full_name': ATTENDEE},
            attendee_email=EMAIL,
            company='ACME Corp',
            street='123 Main St',
            zipcode='12345',
            city='Tech City',
            country='DE',
            job_title='Head of Things',
            meta_info=json.dumps(
                {
                    'question_form_data': {
                        'badge_field_overrides': {'attendee_name': 'Johnny D.'},
                        'badge_hidden_fields': ['company'],
                        'plugin_field': ATTENDEE,
                    },
                    'seat_note': 'kept',
                }
            ),
        )
        address = InvoiceAddress.objects.create(
            order=order,
            name_parts={'_scheme': 'full', 'full_name': ATTENDEE},
            company='ACME Corp',
            street='123 Main St',
            zipcode='12345',
            city='Tech City',
            country='DE',
            vat_id='DE123456789',
            custom_field='PO-42',
        )
        text_question = Question.objects.create(event=past_event, question='Dietary needs', type=Question.TYPE_STRING)
        text_answer = QuestionAnswer.objects.create(orderposition=position, question=text_question, answer='Vegan')
        choice_question = Question.objects.create(event=past_event, question='Size', type=Question.TYPE_CHOICE)
        option = QuestionOption.objects.create(question=choice_question, answer='L', identifier='L')
        choice_answer = QuestionAnswer.objects.create(orderposition=position, question=choice_question, answer='L')
        choice_answer.options.add(option)
        invoice = Invoice.objects.create(
            order=order,
            event=past_event,
            organizer=past_event.organizer,
            prefix='INV-',
            invoice_no='00001',
            full_invoice_no='INV-00001',
            date=now().date(),
            invoice_to=f'ACME Corp\n{ATTENDEE}\n123 Main St',
            invoice_to_name=ATTENDEE,
            invoice_to_company='ACME Corp',
            invoice_to_street='123 Main St',
            invoice_to_zipcode='12345',
            invoice_to_city='Tech City',
            invoice_to_country='DE',
            invoice_to_vat_id='DE123456789',
            introductory_text='Thanks, Jane Doe',
            additional_text='Jane Doe',
            payment_provider_text='jane@example.org',
        )
        invoice.file.save('invoice.pdf', ContentFile(b'%PDF fake'))
        line = InvoiceLine.objects.create(
            invoice=invoice,
            description=f'Ticket<br />Attendee: {ATTENDEE}',
            attendee_name=ATTENDEE,
            gross_value=Decimal('23.00'),
            tax_value=Decimal('0.00'),
            tax_rate=Decimal('0.00'),
        )
        payment = order.payments.create(
            state=OrderPayment.PAYMENT_STATE_CONFIRMED,
            amount=Decimal('23.00'),
            payment_date=now() - timedelta(days=9),
            provider='banktransfer',
            info=json.dumps({'payer': ATTENDEE, 'iban': 'DE89370400440532013000', 'reference': 'ANON1'}),
        )
        checkin_list = CheckinList.objects.create(event=past_event, name='Entrance')
        Checkin.objects.create(position=position, list=checkin_list)
        order.log_action(
            'eventyay.event.order.modified',
            data={
                'data': [
                    {
                        'position': position.pk,
                        'attendee_name': ATTENDEE,
                        'attendee_email': EMAIL,
                        'company': 'ACME Corp',
                        f'question_{text_question.pk}': 'Vegan',
                    }
                ],
                'invoice_data': {'name_cached': ATTENDEE, 'street': '123 Main St'},
            },
        )
        order.log_action(
            'eventyay.event.order.email.order_paid',
            data={'recipient': EMAIL, 'subject': 'Paid', 'message': f'Hello {ATTENDEE}, see /order/ANON1/secret/'},
        )
        order.log_action('eventyay.event.order.paid', data={'provider': 'banktransfer'})
    with scope(organizer=past_event.organizer, event=past_event):
        job = BankImportJob.objects.create(event=past_event)
        transaction = BankTransaction.objects.create(
            event=past_event,
            import_job=job,
            state=BankTransaction.STATE_VALID,
            message='',
            checksum='abc',
            payer=ATTENDEE,
            reference='ANON1 thanks',
            amount=Decimal('23.00'),
            date='2026-01-01',
            iban='DE89370400440532013000',
            bic='COBADEFFXXX',
            order=order,
        )
    return {
        'event': past_event,
        'order': order,
        'position': position,
        'address': address,
        'text_answer': text_answer,
        'choice_answer': choice_answer,
        'invoice': invoice,
        'line': line,
        'payment': payment,
        'transaction': transaction,
    }


@pytest.fixture
def rendered_invoices(monkeypatch):
    calls = []
    monkeypatch.setattr('eventyay.base.anonymizer.invoice_pdf', calls.append)
    return calls


def event_scope(event):
    return scope(organizer=event.organizer, event=event)


def refresh(event, *objects):
    with event_scope(event):
        for obj in objects:
            obj.refresh_from_db()


@pytest.mark.django_db
def test_identity_is_removed_from_order_and_attendees(data, rendered_invoices):
    order, position, address = data['order'], data['position'], data['address']
    old_secret, old_web_secret = order.secret, position.web_secret
    anonymize_order(order)
    refresh(data['event'], order, position, address)

    assert ORDER_PLACEHOLDER.match(order.email)
    assert order.phone is None
    assert order.secret != old_secret
    assert position.web_secret != old_web_secret
    assert order.meta_info_data == {'other': 'kept'}
    assert order.comment == 'Anonymized order ticketing data'

    assert position.attendee_name == 'Anonymized'
    assert position.attendee_name_cached == 'Anonymized'
    assert ATTENDEE_PLACEHOLDER.match(position.attendee_email)
    assert position.company is None
    assert position.street is None
    assert position.zipcode is None
    assert position.city is None
    assert not position.country
    assert position.job_title is None
    assert position.meta_info_data == {
        'question_form_data': {'badge_hidden_fields': ['company']},
        'seat_note': 'kept',
    }

    assert address.name_cached == 'Anonymized'
    assert address.name_parts == {'_legacy': 'Anonymized'}
    assert address.company == ''
    assert address.street == ''
    assert address.vat_id == ''
    assert address.custom_field == ''


@pytest.mark.django_db
def test_records_are_kept_and_only_safe_answers_stay(data, rendered_invoices):
    order, position = data['order'], data['position']
    anonymize_order(order)
    refresh(data['event'], order, position, data['text_answer'], data['choice_answer'])

    assert order.status == Order.STATUS_PAID
    assert order.total == Decimal('23.00')
    with event_scope(data['event']):
        assert order.all_positions.count() == 1
        assert position.price == Decimal('23.00')
        assert position.checkins.count() == 1
        assert order.payments.get().amount == Decimal('23.00')
    assert data['text_answer'].answer == '█'
    assert data['choice_answer'].answer == 'L'
    with event_scope(data['event']):
        assert list(data['choice_answer'].options.values_list('identifier', flat=True)) == ['L']


@pytest.mark.django_db
def test_invoice_keeps_number_and_amounts_but_loses_buyer(data, rendered_invoices):
    invoice, line = data['invoice'], data['line']
    anonymize_order(data['order'])
    refresh(data['event'], invoice, line)

    assert invoice.full_invoice_no == 'INV-00001'
    assert invoice.introductory_text == invoice.additional_text == invoice.payment_provider_text == ''
    assert not invoice.shredded
    assert invoice.invoice_to == 'Anonymized'
    assert invoice.invoice_to_name == 'Anonymized'
    assert invoice.invoice_to_company is None
    assert invoice.invoice_to_street is None
    assert invoice.invoice_to_vat_id is None
    assert not invoice.invoice_to_country
    assert line.gross_value == Decimal('23.00')
    assert line.attendee_name == 'Anonymized'
    assert line.description == 'Ticket<br />Attendee: Anonymized'
    assert not invoice.file
    assert rendered_invoices == [invoice.pk]


@pytest.mark.django_db
def test_payment_details_are_reduced(data, rendered_invoices):
    payment, transaction = data['payment'], data['transaction']
    anonymize_order(data['order'])
    refresh(data['event'], payment, transaction)

    assert payment.info_data['payer'] == '█'
    assert payment.info_data['reference'] == '█'
    assert payment.info_data['iban'] == '█'
    assert payment.info_data['_shredded'] is True
    assert transaction.payer == '█'
    assert transaction.reference == '█'
    assert transaction.iban == ''
    assert transaction.bic == ''
    assert transaction.amount == Decimal('23.00')
    assert transaction.checksum == 'abc'
    assert transaction.state == BankTransaction.STATE_VALID


@pytest.mark.django_db
def test_logs_lose_identity_and_answers(data, rendered_invoices):
    order = data['order']
    anonymize_order(order)

    with event_scope(data['event']):
        modified = order.all_logentries().get(action_type='eventyay.event.order.modified')
        email = order.all_logentries().get(action_type='eventyay.event.order.email.order_paid')
        paid = order.all_logentries().get(action_type='eventyay.event.order.paid')
        assert order.all_logentries().filter(action_type='eventyay.event.order.anonymized').exists()

    row = modified.parsed_data['data'][0]
    assert modified.shredded
    assert row['attendee_name'] == '█'
    assert row['attendee_email'] == '█'
    assert row['company'] == '█'
    assert row[f'question_{data["text_answer"].question_id}'] == '█'
    assert modified.parsed_data['invoice_data'] == {'name_cached': '█', 'street': '█'}

    assert email.shredded
    assert email.parsed_data['recipient'] == '█'
    assert email.parsed_data['message'] == '█'
    assert email.parsed_data['subject'] == '█'

    assert not paid.shredded
    assert paid.parsed_data == {'provider': 'banktransfer'}


@pytest.mark.django_db
def test_order_is_unlinked_from_account_and_gets_no_mail(data, customer, rendered_invoices, mailoutbox):
    order = data['order']
    anonymize_order(order)
    refresh(data['event'], order, customer)

    assert customer.is_active
    assert customer.email == EMAIL
    # Accounts find their orders across all events, so this lookup is deliberately not scoped to one event.
    with scopes_disabled():
        assert not Order.objects.filter(email__iexact=customer.email).exists()
        assert not OrderPosition.objects.filter(attendee_email__iexact=customer.email).exists()
    with event_scope(data['event']):
        order.send_mail('Subject', LazyI18nString('Body'), {})
        data['position'].refresh_from_db()
        data['position'].send_mail('Subject', 'Body', {})
    assert mailoutbox == []


@pytest.mark.django_db
def test_running_twice_is_safe(data, rendered_invoices):
    order, position, line = data['order'], data['position'], data['line']
    anonymize_order(order)
    refresh(data['event'], order, position)
    placeholders = (order.email, position.attendee_email)
    anonymize_order(order)
    refresh(data['event'], order, position, line, data['text_answer'])
    assert (order.email, position.attendee_email) == placeholders
    assert line.description == 'Ticket<br />Attendee: Anonymized'
    assert data['text_answer'].answer == '█'


@pytest.mark.django_db
def test_placeholders_are_unique_per_order(data, rendered_invoices):
    order = data['order']
    with event_scope(data['event']):
        other = Order.objects.create(
            code='ANON2',
            event=order.event,
            email=EMAIL,
            status=Order.STATUS_PAID,
            datetime=order.datetime,
            expires=order.expires,
            total=Decimal('0.00'),
        )
    anonymize_order(order)
    anonymize_order(other)
    refresh(data['event'], order, other)
    assert ORDER_PLACEHOLDER.match(other.email)
    assert order.email != other.email


PLACEHOLDER = 'order.abcdefghij@eventyay.invalid'


def send_task(**kwargs):
    base = {'subject': 'S', 'body': 'B', 'html': None, 'sender': 'x@example.com'}
    return mail_send_task.apply(kwargs={**base, **kwargs})


@pytest.mark.parametrize(
    ('address', 'expected'),
    [
        (PLACEHOLDER, True),
        (' Order.X@EVENTYAY.INVALID ', True),
        ('Anonymous <order.abcdefghij@eventyay.invalid>', True),
        ('"Doe, John" <order.abcdefghij@eventyay.invalid>', True),
        ('Real Person <real@example.com>', False),
        ('real@example.com', False),
        ('x@sub.eventyay.invalid', False),
        ('x@eventyay.invalid.example.com', False),
        ('eventyay.invalid', False),
        ('', False),
        (None, False),
    ],
)
def test_placeholder_detection(address, expected):
    assert is_anonymized_email(address) is expected


@pytest.mark.django_db
def test_mail_is_never_sent_to_placeholder_addresses(mailoutbox):
    mail(PLACEHOLDER, 'Subject', 'Body', {}, sync_send=True)
    mail([PLACEHOLDER, 'Order.X@EVENTYAY.INVALID'], 'Subject', 'Body', {}, sync_send=True)
    mail('Anonymous <order.abcdefghij@eventyay.invalid>', 'Subject', 'Body', {}, sync_send=True)
    assert mailoutbox == []
    send_task(to=[PLACEHOLDER, 'Anonymous <order.klmnopqrst@eventyay.invalid>', 'real@example.com'])
    assert [m.to for m in mailoutbox] == [['real@example.com']]


@pytest.mark.django_db
def test_bcc_recipients_are_filtered_and_bcc_only_mail_is_kept(mailoutbox):
    send_task(to=['real@example.com'], bcc=[PLACEHOLDER, 'copy@example.com'])
    assert (mailoutbox[-1].to, mailoutbox[-1].bcc) == (['real@example.com'], ['copy@example.com'])

    send_task(to=[], bcc=['copy@example.com'])
    assert (mailoutbox[-1].to, mailoutbox[-1].bcc) == ([], ['copy@example.com'])
    assert len(mailoutbox) == 2

    # Addressed only to placeholders: dropped, even though a blind copy would be deliverable.
    send_task(to=[PLACEHOLDER], bcc=['copy@example.com'])
    # Blind copies that are all placeholders and nobody else to send to: dropped.
    send_task(to=[], bcc=[PLACEHOLDER])
    assert len(mailoutbox) == 2


@pytest.mark.django_db
def test_order_mail_goes_to_the_real_attendee_when_only_the_order_email_is_a_placeholder(
    data, rendered_invoices, mailoutbox, django_capture_on_commit_callbacks
):
    order, position, event = data['order'], data['position'], data['event']
    with event_scope(event):
        order.email = PLACEHOLDER
        order.save()
        position.attendee_email = 'attendee@example.com'
        position.save()
        with django_capture_on_commit_callbacks(execute=True):
            order.send_mail('Subject', LazyI18nString('Body'), {}, position=position)
    assert [m.to for m in mailoutbox] == [['attendee@example.com']]


@pytest.mark.django_db
def test_order_mail_is_dropped_when_the_chosen_recipient_is_a_placeholder(
    data, rendered_invoices, mailoutbox, django_capture_on_commit_callbacks
):
    order, position, event = data['order'], data['position'], data['event']
    with event_scope(event):
        order.email = 'buyer@example.com'
        order.save()
        position.attendee_email = PLACEHOLDER
        position.save()
        with django_capture_on_commit_callbacks(execute=True):
            order.send_mail('Subject', LazyI18nString('Body'), {}, position=position)
            order.send_mail('Subject', LazyI18nString('Body'), {})
    assert [m.to for m in mailoutbox] == [['buyer@example.com']]


@pytest.mark.django_db
def test_refused_before_event_end(data, rendered_invoices):
    event, order = data['event'], data['order']
    event.date_from = now() + timedelta(days=1)
    event.date_to = now() + timedelta(days=2)
    event.save()
    with pytest.raises(ValidationError):
        anonymize_order(order)
    refresh(data['event'], order)
    assert order.email == EMAIL


@pytest.mark.django_db
def test_core_and_plugin_anonymizers_are_registered(data):
    identifiers = list(data['event'].get_ticketing_anonymizers())
    assert identifiers[:8] == [
        'order_contact',
        'attendees',
        'question_answers',
        'invoice_address',
        'invoices',
        'payment_info',
        'cached_tickets',
        'order_logs',
    ]
    assert 'bank_transactions' in identifiers


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_control_view_anonymizes(data, client, rendered_invoices, allow_all_entitlements):
    event, order = data['event'], data['order']
    user = User.objects.create_user('orga@example.com', 'orga')
    team = Team.objects.create(organizer=event.organizer, name='Orga', all_events=True, can_change_orders=True)
    team.members.add(user)
    client.force_login(user)
    url = f'/control/event/{event.organizer.slug}/{event.slug}/orders/{order.code}/anonymize'

    response = client.get(url)
    assert response.status_code == 200
    assert 'answers to ticket questions' in response.content.decode()

    response = client.post(url)
    assert response.status_code == 302
    refresh(data['event'], order)
    assert ORDER_PLACEHOLDER.match(order.email)


@pytest.mark.django_db
def test_api_anonymizes(data, client, rendered_invoices, allow_all_entitlements):
    event, order = data['event'], data['order']
    team = Team.objects.create(organizer=event.organizer, name='API', all_events=True, can_change_orders=True)
    token = TeamAPIToken.objects.create(team=team, name='Token')
    response = client.post(
        f'/api/v1/organizers/{event.organizer.slug}/events/{event.slug}/orders/{order.code}/anonymize/',
        HTTP_AUTHORIZATION=f'Token {token.token}',
    )
    assert response.status_code == 200
    assert ORDER_PLACEHOLDER.match(response.data['email'])
    assert response.data['phone'] is None


@pytest.mark.parametrize('identity_edit', ['email', 'phone', 'invoice_address', 'comment'])
def test_api_rejects_identity_edits_after_anonymization(event, team, client, identity_edit, allow_all_entitlements):
    with event_scope(event):
        order = Order.objects.create(
            event=event,
            email='anonymous@eventyay.invalid',
            total=0,
            expires=now(),
            is_anonymized=True,
        )
    token = TeamAPIToken.objects.create(team=team, name='Token')
    url = f'/api/v1/organizers/{event.organizer.slug}/events/{event.slug}/orders/{order.code}/'
    values = {
        'email': 'new@example.com',
        'phone': '+12025550123',
        'invoice_address': {'name': 'New Buyer'},
        'comment': 'New Buyer',
    }
    response = client.patch(
        url,
        {identity_edit: values[identity_edit]},
        content_type='application/json',
        HTTP_AUTHORIZATION=f'Token {token.token}',
    )
    assert response.status_code == 400
    assert 'Personal data cannot be edited' in str(response.json())

    response = client.patch(
        url,
        {'checkin_attention': True},
        content_type='application/json',
        HTTP_AUTHORIZATION=f'Token {token.token}',
    )
    assert response.status_code == 200
    refresh(event, order)
    assert order.is_anonymized and order.checkin_attention
    assert order.email == 'anonymous@eventyay.invalid' and not order.phone


@override_settings(SITE_URL='https://testserver')
def test_control_rejects_contact_edits_after_anonymization(event, team, authenticated_client, allow_all_entitlements):
    with event_scope(event):
        order = Order.objects.create(
            event=event,
            email='anonymous@eventyay.invalid',
            total=0,
            expires=now(),
            is_anonymized=True,
        )
    url = f'/control/event/{event.organizer.slug}/{event.slug}/orders/{order.code}/contact'
    response = authenticated_client.post(url, {'email': 'new@example.com', 'phone': '+12025550123'})
    assert response.status_code == 302
    refresh(event, order)
    assert order.email == 'anonymous@eventyay.invalid' and not order.phone
    assert order.is_anonymized


@pytest.mark.django_db
def test_api_rejects_attendee_edits_after_anonymization(data, client, rendered_invoices, allow_all_entitlements):
    event, order, position = data['event'], data['order'], data['position']
    anonymize_order(order)
    team = Team.objects.create(organizer=event.organizer, name='API', all_events=True, can_change_orders=True)
    token = TeamAPIToken.objects.create(team=team, name='Token')
    response = client.patch(
        f'/api/v1/organizers/{event.organizer.slug}/events/{event.slug}/orderpositions/{position.pk}/',
        {'attendee_email': 'new@example.com'},
        content_type='application/json',
        HTTP_AUTHORIZATION=f'Token {token.token}',
    )
    assert response.status_code == 400
    assert 'Personal data cannot be edited' in str(response.json())
    refresh(event, position)
    assert position.attendee_email.endswith('@eventyay.invalid')


def test_line_description_keeps_product_text_that_contains_the_attendee_name():
    description = 'Annual pass<br />Attendee: Ann<br />Dietary needs: Ann is vegan'
    result = anonymize_line_description(description, 'Ann', has_subevent=False)
    assert result == 'Annual pass<br />Attendee: Anonymized'
    assert anonymize_line_description('Ann Arbor ticket', 'Ann', has_subevent=False) == 'Ann Arbor ticket'


@pytest.mark.django_db
def test_invoice_line_keeps_product_name_that_contains_the_attendee_name(data, rendered_invoices):
    line = data['line']
    with event_scope(data['event']):
        line.attendee_name = 'Ann'
        line.description = 'Annual pass<br />Attendee: Ann'
        line.save()
    anonymize_order(data['order'])
    refresh(data['event'], line)
    assert line.description == 'Annual pass<br />Attendee: Anonymized'


@pytest.mark.django_db
def test_stored_invoice_file_is_deleted_only_after_commit(data, rendered_invoices, django_capture_on_commit_callbacks):
    invoice = data['invoice']
    old_name = invoice.file.name
    assert default_storage.exists(old_name)
    with django_capture_on_commit_callbacks(execute=False) as callbacks:
        anonymize_order(data['order'])
    refresh(data['event'], invoice)
    assert not invoice.file
    assert default_storage.exists(old_name)
    for callback in callbacks:
        callback()
    assert not default_storage.exists(old_name)


@pytest.mark.django_db
def test_invoice_file_survives_a_rollback(data, monkeypatch, django_capture_on_commit_callbacks):
    invoice = data['invoice']
    old_name = invoice.file.name

    def fail(info):
        raise RuntimeError('provider failed')

    monkeypatch.setattr('eventyay.base.anonymizer.anonymize_unknown_payment_info', fail)
    with django_capture_on_commit_callbacks(execute=False) as callbacks:
        with pytest.raises(RuntimeError):
            anonymize_order(data['order'])
    refresh(data['event'], invoice, data['order'])
    # Neither the file deletion nor the PDF task is queued, and nothing was changed.
    assert callbacks == []
    assert invoice.file.name == old_name
    assert default_storage.exists(old_name)
    assert data['order'].email == EMAIL


@pytest.mark.django_db
def test_payment_info_of_an_unavailable_provider_keeps_reconciliation_ids(data, rendered_invoices):
    with event_scope(data['event']):
        gone = data['order'].payments.create(
            state=OrderPayment.PAYMENT_STATE_CONFIRMED,
            amount=Decimal('5.00'),
            provider='plugin_that_was_disabled',
            info=json.dumps(
                {'id': 'tx_123', 'status': 'paid', 'amount': '5.00', 'payer_email': EMAIL, 'card': {'last4': '4242'}}
            ),
        )
        opaque = data['order'].payments.create(
            state=OrderPayment.PAYMENT_STATE_CONFIRMED,
            amount=Decimal('5.00'),
            provider='plugin_that_was_disabled',
            info='not json: John Doe',
        )
    anonymize_order(data['order'])
    refresh(data['event'], gone, opaque)
    assert json.loads(gone.info) == {
        'id': 'tx_123',
        'status': 'paid',
        'amount': '5.00',
        'payer_email': '█',
        'card': '█',
        '_shredded': True,
    }
    assert opaque.info == '{}'


@pytest.mark.django_db
def test_bank_transactions_are_anonymized_after_the_plugin_was_disabled(data, rendered_invoices):
    event = data['event']
    event.plugins = ''
    event.save()
    assert 'bank_transactions' in event.get_ticketing_anonymizers()
    assert 'banktransfer' not in event.get_payment_providers()
    anonymize_order(data['order'])
    refresh(event, data['transaction'], data['payment'])
    assert data['transaction'].payer == '█'
    assert data['transaction'].iban == ''
    assert data['transaction'].amount == Decimal('23.00')
    assert json.loads(data['payment'].info)['payer'] == '█'
    assert json.loads(data['payment'].info)['iban'] == '█'



@pytest.mark.parametrize('initial,total,difference,expected', [
    (Order.STATUS_PAID, 10, 10, Order.STATUS_PENDING),
    (Order.STATUS_PENDING, 0, -10, Order.STATUS_PAID),
])
def test_price_change_preserves_concurrently_anonymized_identity(event, initial, total, difference, expected):
    with event_scope(event):
        order = Order.objects.create(event=event, email=EMAIL, total=total, status=initial, expires=now())
        manager = OrderChangeManager(order)
        manager._totaldiff = difference
        Order.objects.filter(pk=order.pk).update(email='anonymous@eventyay.invalid', is_anonymized=True)
        manager._check_paid_price_change()
        order.refresh_from_db()
        assert order.status == expected
        assert order.is_anonymized and order.email == 'anonymous@eventyay.invalid'


@override_settings(SITE_URL='https://testserver')
def test_regenerating_secrets_invalidates_cache_after_commit(
    event, team, authenticated_client, allow_all_entitlements, mocker, django_capture_on_commit_callbacks
):
    with event_scope(event):
        order = Order.objects.create(event=event, email=EMAIL, total=0, expires=now())
    invalidate = mocker.patch('eventyay.control.views.orders.tickets.invalidate_cache.apply_async')
    url = f'/control/event/{event.organizer.slug}/{event.slug}/orders/{order.code}/contact'
    with django_capture_on_commit_callbacks(execute=True):
        response = authenticated_client.post(url, {'email': EMAIL, 'regenerate_secrets': 'on'})
        assert response.status_code == 302
        invalidate.assert_not_called()
    invalidate.assert_called_once_with(kwargs={'event': event.pk, 'order': order.pk})


def test_product_change_does_not_restore_attendee_data_from_a_stale_position(event):
    with event_scope(event):
        old = Product.objects.create(event=event, name='Old', default_price=10)
        new = Product.objects.create(event=event, name='New', default_price=10)
        quota = Quota.objects.create(event=event, name='All', size=10)
        quota.products.add(old, new)
        order = Order.objects.create(event=event, email=EMAIL, total=10, status=Order.STATUS_PENDING, expires=now())
        position = OrderPosition.objects.create(
            order=order, product=old, price=10, attendee_email='attendee@example.org', attendee_name_cached='Alice'
        )
        manager = OrderChangeManager(order)
        manager.change_product(position, new, None)
        # The run anonymizes the order after the position was loaded; only the order is refreshed.
        Order.objects.filter(pk=order.pk).update(email='anonymous@eventyay.invalid', is_anonymized=True)
        OrderPosition.all.filter(pk=position.pk).update(attendee_email=None, attendee_name_cached=None)
        order.refresh_from_db()
        manager.commit(check_quotas=False)
        stored = OrderPosition.all.get(pk=position.pk)
        assert stored.product_id == new.pk
        assert stored.attendee_email is None and stored.attendee_name_cached is None



def test_event_trash_restores_attendee_invoice_and_payment_identity(
    data, rendered_invoices, settings, tmp_path, django_capture_on_commit_callbacks
):
    settings.DATA_DIR = tmp_path
    event = data['event']
    event.date_to = event.date_from = now() - timedelta(days=30)
    event.save()
    order = data['order']
    position = data['position']
    invoice = data['invoice']
    address = data['address']
    line = data['line']
    payment = data['payment']
    with scope(event=event, organizer=event.organizer):
        original_web_secret = position.web_secret
        original_invoice = invoice.file.name
        original_payment_info = payment.info
        run = EventAnonymizationRun.objects.create(event=event, trigger='manual', keep_trash=True)
        anonymize_event.apply(args=(event.pk, 'manual'), throw=True)
        invoice.refresh_from_db()
        assert invoice.invoice_to_name != ATTENDEE
        assert not invoice.file.storage.exists(original_invoice)
        invoice.file.save('redacted.pdf', ContentFile(b'%PDF anonymized'))
        redacted_invoice = invoice.file.name
        admin = User.objects.create_user('admin@example.org', is_staff=True)
        with django_capture_on_commit_callbacks(execute=True):
            restore_snapshot(event, run.pk, admin)
        for record in (position, address, invoice, line, payment):
            record.refresh_from_db()
        assert position.attendee_email == EMAIL and position.attendee_name == ATTENDEE
        assert position.web_secret != original_web_secret
        assert str(position.country) == str(address.country) == str(invoice.invoice_to_country) == 'DE'
        assert address.vat_id == invoice.invoice_to_vat_id == 'DE123456789'
        assert invoice.invoice_to_name == line.attendee_name == ATTENDEE
        assert line.description == f'Ticket<br />Attendee: {ATTENDEE}'
        assert payment.info == original_payment_info
        assert not invoice.file and not invoice.file.storage.exists(redacted_invoice)
        assert order.positions.get().answers.get(pk=data['text_answer'].pk).answer == 'Vegan'


# Answers to questions, logs, invoices and caches (issue #8513)


def make_answer(position, question_type, answer, **kwargs):
    question = Question.objects.create(
        event=position.order.event, question=f'Question {question_type}', type=question_type, **kwargs
    )
    return QuestionAnswer.objects.create(orderposition=position, question=question, answer=answer)


@pytest.mark.django_db
@pytest.mark.parametrize(
    ('question_type', 'answer', 'kept'),
    [
        (Question.TYPE_BOOLEAN, 'True', True),
        (Question.TYPE_BOOLEAN, 'Jane Doe', False),
        (Question.TYPE_CHOICE, 'Jane Doe', False),
        (Question.TYPE_CHOICE, 'Large', True),
        (Question.TYPE_CHOICE_DROPDOWN, 'Large', True),
        (Question.TYPE_CHOICE_MULTIPLE, 'Large, Small', True),
        (Question.TYPE_NUMBER, '4711', False),
        (Question.TYPE_STRING, 'Jane Doe', False),
        (Question.TYPE_TEXT, 'Emergency contact: Jane Doe, +49 30 123', False),
        (Question.TYPE_DATE, '1990-04-01', False),
        (Question.TYPE_TIME, '10:30', False),
        (Question.TYPE_DATETIME, '1990-04-01T10:30:00+00:00', False),
        (Question.TYPE_COUNTRYCODE, 'DE', False),
        (Question.TYPE_PHONENUMBER, '+4930123456', False),
        (Question.TYPE_URL, 'https://jane.example.org', False),
        (Question.TYPE_DESCRIPTION, 'unexpected', False),
        ('ZZ', 'answer of a type added later', False),
    ],
)
def test_answers_are_kept_or_removed_by_question_type(data, rendered_invoices, question_type, answer, kept):
    with event_scope(data['event']):
        stored = make_answer(data['position'], question_type, answer)
        if question_type in Question.OPTION_TYPES and kept:
            for label in answer.split(', '):
                stored.options.add(QuestionOption.objects.create(question=stored.question, answer=label))
    anonymize_order(data['order'])
    refresh(data['event'], stored)
    assert stored.answer == (answer if kept else '█')


@pytest.mark.django_db
def test_other_answer_text_is_removed_and_selected_options_stay(data, rendered_invoices):
    with event_scope(data['event']):
        mixed = make_answer(data['position'], Question.TYPE_CHOICE_MULTIPLE, 'Workshop, Jane Doe', allow_other=True)
        option = QuestionOption.objects.create(question=mixed.question, answer='Workshop', identifier='WS')
        mixed.options.add(option)
        QuestionAnswer.objects.filter(pk=mixed.pk).update(other_answer='Jane Doe')
        only_other = make_answer(data['position'], Question.TYPE_CHOICE, 'Jane Doe', allow_other=True)
        QuestionAnswer.objects.filter(pk=only_other.pk).update(other_answer='Jane Doe')

    anonymize_order(data['order'])
    refresh(data['event'], mixed, only_other)

    assert (mixed.answer, mixed.other_answer) == ('Workshop', '')
    with event_scope(data['event']):
        assert list(mixed.options.values_list('identifier', flat=True)) == ['WS']
    assert (only_other.answer, only_other.other_answer) == ('█', '')


@pytest.mark.django_db
def test_uploaded_answer_file_is_deleted_after_commit(data, rendered_invoices, django_capture_on_commit_callbacks):
    with event_scope(data['event']):
        upload = make_answer(data['position'], Question.TYPE_FILE, '')
        upload.file.save('cv-jane-doe.pdf', ContentFile(b'%PDF Jane Doe'), save=False)
        QuestionAnswer.objects.filter(pk=upload.pk).update(file=upload.file.name, answer=f'file://{upload.file.name}')
    stored = upload.file.name

    with django_capture_on_commit_callbacks(execute=False) as callbacks:
        anonymize_order(data['order'])
    assert default_storage.exists(stored)
    for callback in callbacks:
        callback()

    refresh(data['event'], upload)
    assert not default_storage.exists(stored)
    assert not upload.file
    assert upload.answer == '█'


@pytest.mark.django_db
def test_badge_text_and_job_title_are_removed_but_layout_choices_stay(data, rendered_invoices):
    position = data['position']
    anonymize_order(data['order'])
    refresh(data['event'], position)
    assert position.job_title is None
    form_data = position.meta_info_data['question_form_data']
    assert form_data == {'badge_hidden_fields': ['company']}


@pytest.mark.django_db
def test_logged_comments_notes_and_answers_are_removed(data, rendered_invoices):
    order = data['order']
    with event_scope(data['event']):
        order.log_action('eventyay.event.order.comment', data={'new_comment': f'{ATTENDEE} called'})
        order.log_action('eventyay.event.order.denied', data={'comment': f'Sorry {ATTENDEE}'})
        order.log_action('eventyay.event.order.refund.note', data={'note': f'Refund to {ATTENDEE}'})
        order.log_action(
            'eventyay.event.order.modified',
            data={'data': [{'position': data['position'].pk, 'job_title': 'CEO', 'question_9999': 'x'}]},
        )
    anonymize_order(order)
    with event_scope(data['event']):
        logs = list(order.all_logentries().values_list('data', flat=True))
    assert not any(ATTENDEE in entry or 'CEO' in entry for entry in logs)


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
@pytest.mark.parametrize('prefix', ['eventyay', 'pretix'])
def test_buyer_account_is_removed_from_logs_and_email_history(
    data, customer, client, rendered_invoices, allow_all_entitlements, prefix
):
    event, order = data['event'], data['order']
    customer.fullname = 'Customer Fullname'
    customer.save()
    orga = User.objects.create_user('orga@example.com', 'orga', fullname='Organizer Person')
    team = Team.objects.create(organizer=event.organizer, name='Orga', all_events=True, can_view_orders=True)
    team.members.add(orga)
    former = User.objects.create_user('former@example.com', 'former', fullname='Former Member')
    archived = Team.objects.create(organizer=event.organizer, name='Archived')
    archived.log_action(f'{prefix}.team.member.removed', data={'email': former.email, 'user': former.pk})
    archived.delete()
    with event_scope(event):
        order.log_action('eventyay.event.order.email.order_changed', user=customer, data={'subject': 'Changed'})
        order.log_action('eventyay.event.order.changed.item', user=customer, data={'position': 1})
        order.log_action('eventyay.event.order.email.custom_sent', user=orga, data={'subject': 'Hello'})
        order.log_action('eventyay.event.order.comment', user=former, data={'new_comment': 'Checked'})

    anonymize_order(order, user=orga)

    with event_scope(event):
        users = set(order.all_logentries().values_list('user_id', flat=True))
    assert customer.pk not in users
    assert {orga.pk, former.pk} <= users
    client.force_login(orga)
    for url in (
        f'/control/event/{event.organizer.slug}/{event.slug}/orders/{order.code}/mail_history',
        f'/control/event/{event.organizer.slug}/{event.slug}/orders/{order.code}/',
    ):
        response = client.get(url)
        assert response.status_code == 200
        assert 'Customer Fullname' not in response.content.decode()


@pytest.mark.django_db
def test_invoice_lines_lose_printed_answers_and_plugin_text_but_keep_amounts(data, rendered_invoices):
    event, invoice = data['event'], data['invoice']
    with event_scope(event):
        product = Product.objects.create(event=event, name='Workshop', default_price=Decimal('10.00'))
        no_attendee = InvoiceLine.objects.create(
            invoice=invoice,
            product=product,
            description=f'Workshop<br/>Seat for {ATTENDEE}<br />Dietary needs: {ATTENDEE} is vegan',
            gross_value=Decimal('10.00'),
            tax_value=Decimal('1.60'),
            tax_rate=Decimal('19.00'),
        )
        fee = InvoiceLine.objects.create(
            invoice=invoice,
            description='Payment fee',
            gross_value=Decimal('2.00'),
            tax_value=Decimal('0.00'),
            tax_rate=Decimal('0.00'),
        )
        cancellation = Invoice.objects.create(
            order=data['order'],
            event=event,
            organizer=event.organizer,
            prefix='INV-',
            invoice_no='00002',
            full_invoice_no='INV-00002',
            date=now().date(),
            is_cancellation=True,
            refers=invoice,
            invoice_to=ATTENDEE,
        )
        credit = InvoiceLine.objects.create(
            invoice=cancellation,
            product=product,
            description=f'Workshop<br />Attendee: {ATTENDEE}<br />Dietary needs: vegan',
            attendee_name=ATTENDEE,
            gross_value=Decimal('-10.00'),
            tax_value=Decimal('-1.60'),
            tax_rate=Decimal('19.00'),
        )
        accounting = {
            line.pk: (line.gross_value, line.tax_value, line.tax_rate, line.product_id)
            for line in InvoiceLine.objects.filter(invoice__order=data['order'])
        }
        numbers = set(Invoice.objects.filter(order=data['order']).values_list('full_invoice_no', 'date'))

    anonymize_order(data['order'])
    refresh(event, no_attendee, fee, credit, cancellation)

    assert no_attendee.description == 'Workshop'
    assert fee.description == 'Payment fee'
    assert credit.description == 'Workshop<br />Attendee: Anonymized'
    assert credit.attendee_name == 'Anonymized'
    assert cancellation.invoice_to == 'Anonymized'
    with event_scope(event):
        assert {
            line.pk: (line.gross_value, line.tax_value, line.tax_rate, line.product_id)
            for line in InvoiceLine.objects.filter(invoice__order=data['order'])
        } == accounting
        assert set(Invoice.objects.filter(order=data['order']).values_list('full_invoice_no', 'date')) == numbers


def test_line_description_keeps_the_event_date_and_is_stable():
    description = 'Ticket<br />Attendee: Ann<br/>Plugin: Ann<br />Size: L<br />Date: Berlin, May 1'
    once = anonymize_line_description(description, 'Ann', has_subevent=True)
    assert once == 'Ticket<br />Attendee: Anonymized<br />Date: Berlin, May 1'
    assert anonymize_line_description(once, 'Anonymized', has_subevent=True) == once
    assert anonymize_line_description('Ticket<br />Date: May 1', None, has_subevent=True) == 'Ticket<br />Date: May 1'


@pytest.mark.django_db
def test_regenerated_invoice_pdf_contains_no_identity(data, rendered_invoices):
    from io import BytesIO

    from pypdf import PdfReader

    event, invoice = data['event'], data['invoice']
    with event_scope(event):
        data['text_answer'].question.print_on_invoice = True
        data['text_answer'].question.save()
        line = data['line']
        line.description = f'Ticket<br />Attendee: {ATTENDEE}<br />Dietary needs: Vegan for {ATTENDEE}'
        line.save()
    anonymize_order(data['order'])
    with event_scope(event):
        invoice.refresh_from_db()
        _, _, content = event.invoice_renderer.generate(invoice)
    text = ''.join(page.extract_text() for page in PdfReader(BytesIO(content)).pages)
    assert invoice.number in text
    for original in (ATTENDEE, 'ACME Corp', '123 Main St', 'Tech City', 'DE123456789', 'PO-42', 'Vegan'):
        assert original not in text


@pytest.mark.django_db
def test_badge_downloads_of_the_order_are_deleted_after_commit(
    data, rendered_invoices, django_capture_on_commit_callbacks
):
    event, order = data['event'], data['order']
    own = CachedFile.objects.create(filename=f'badges-v2-{event.pk}_{order.pk}_{order.code}.pdf')
    own_positions = CachedFile.objects.create(filename=f'badges-v2-{event.pk}_{order.pk}_{order.code}_1.pdf')
    legacy = CachedFile.objects.create(filename=f'badges_{event.slug}_{order.code}.pdf')
    other = CachedFile.objects.create(filename=f'badges-v2-{event.pk + 1}_{order.pk}_{order.code}.pdf')
    with django_capture_on_commit_callbacks(execute=True):
        anonymize_order(order)
    ids = [own.pk, own_positions.pk, legacy.pk, other.pk]
    remaining = set(CachedFile.objects.filter(pk__in=ids).values_list('pk', flat=True))
    assert remaining == {other.pk}


@pytest.mark.django_db
def test_mass_email_recipients_are_replaced_once_all_their_orders_are_anonymized(data, rendered_invoices):
    from eventyay.plugins.sendmail.models import EmailQueue, EmailQueueToUser

    event, order = data['event'], data['order']
    with event_scope(event):
        other = Order.objects.create(
            code='KEEP1', event=event, email=EMAIL, total=0, datetime=now(), expires=now(), status=Order.STATUS_PAID
        )
    alone = EmailQueueToUser.objects.create(
        mail=EmailQueue.objects.create(event=event), email=EMAIL, orders=[order.pk]
    )
    shared = EmailQueueToUser.objects.create(
        mail=EmailQueue.objects.create(event=event), email=EMAIL, orders=[order.pk, other.pk]
    )

    anonymize_order(order)

    alone.refresh_from_db()
    shared.refresh_from_db()
    assert is_anonymized_email(alone.email)
    assert shared.email == EMAIL


@pytest.mark.django_db
def test_order_api_shows_no_identity_after_anonymization(data, client, rendered_invoices, allow_all_entitlements):
    event, order = data['event'], data['order']
    team = Team.objects.create(organizer=event.organizer, name='API', all_events=True, can_view_orders=True)
    token = TeamAPIToken.objects.create(team=team, name='Token')
    anonymize_order(order)
    response = client.get(
        f'/api/v1/organizers/{event.organizer.slug}/events/{event.slug}/orders/{order.code}/?pdf_data=true',
        HTTP_AUTHORIZATION=f'Token {token.token}',
    )
    assert response.status_code == 200
    body = response.content.decode()
    for original in (ATTENDEE, EMAIL, 'ACME Corp', '123 Main St', 'Head of Things', 'Johnny D.', 'Vegan'):
        assert original not in body


# What the application shows and outputs after anonymization (issue #8513)

IDENTITY = (ATTENDEE, EMAIL, 'ACME Corp', '123 Main St', 'Tech City', 'DE123456789', 'PO-42', 'Vegan', 'Johnny D.')
IDENTITY_CONTENTS = ('attendee_name', 'attendee_company', 'attendee_job_title', 'attendee_address', 'attendee_email')


def output_text(content: bytes) -> str:
    """The text of an export, ticket or badge, whether it is a PDF, a ZIP or XLSX archive, or plain text."""
    from io import BytesIO
    from zipfile import BadZipFile, ZipFile

    from pypdf import PdfReader

    if content.startswith(b'%PDF'):
        return ''.join(page.extract_text() or '' for page in PdfReader(BytesIO(content)).pages)
    try:
        with ZipFile(BytesIO(content)) as archive:
            return '\n'.join(output_text(archive.read(name)) for name in archive.namelist())
    except BadZipFile:
        return content.decode('utf-8', errors='replace')


def text_layout(contents):
    return [
        {
            'type': 'textarea',
            'left': '10.00',
            'bottom': f'{200 - 15 * index:.2f}',
            'fontsize': '9.0',
            'color': [0, 0, 0, 1],
            'fontfamily': 'Open Sans',
            'bold': False,
            'italic': False,
            'width': '180.00',
            'content': content,
            'text': '',
            'align': 'left',
        }
        for index, content in enumerate(contents)
    ]


def found(text, values=IDENTITY):
    return [value for value in values if value in text]


@pytest.mark.django_db
def test_data_exports_contain_no_identity(data, rendered_invoices):
    from tests.stable.test_event_exporters import registered_exporters, render_export

    event = data['event']

    def render_all():
        outputs = {}
        with event_scope(event):
            for identifier, exporter in registered_exporters(event).items():
                result = render_export(exporter)
                if result and result[2]:
                    content = result[2]
                    outputs[identifier] = output_text(content if isinstance(content, bytes) else content.encode())
        return outputs

    before = render_all()
    assert found('\n'.join(before.values())), 'the exports printed no identity even before anonymizing'
    anonymize_order(data['order'])
    leaks = {identifier: found(text) for identifier, text in render_all().items() if found(text)}
    assert leaks == {}


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_checkin_lists_show_and_find_no_identity(data, client, rendered_invoices, allow_all_entitlements):
    event = data['event']
    with event_scope(event):
        checkin_list = CheckinList.objects.get(event=event)
    team = Team.objects.create(
        organizer=event.organizer, name='Checkin', all_events=True, can_view_orders=True, can_change_orders=True
    )
    token = TeamAPIToken.objects.create(team=team, name='Token')
    user = User.objects.create_user('orga@example.com', 'orga')
    team.members.add(user)
    client.force_login(user)
    api = f'/api/v1/organizers/{event.organizer.slug}/events/{event.slug}/checkinlists/{checkin_list.pk}/positions/'
    control = f'/control/event/{event.organizer.slug}/{event.slug}/checkinlists/{checkin_list.pk}/'

    def pages(search=''):
        api_response = client.get(f'{api}?search={search}', HTTP_AUTHORIZATION=f'Token {token.token}')
        control_response = client.get(f'{control}?user={search}')
        assert api_response.status_code == 200 and control_response.status_code == 200
        return api_response, control_response.content.decode()

    api_before, control_before = pages()
    assert found(api_before.content.decode()) and ATTENDEE in control_before
    assert pages('John')[0].data['count'] == 1

    anonymize_order(data['order'])

    api_after, control_after = pages()
    assert api_after.data['count'] == 1
    assert found(api_after.content.decode()) == [] and found(control_after) == []
    assert pages('John')[0].data['count'] == 0


@pytest.mark.django_db
def test_rendered_ticket_contains_no_identity(data, rendered_invoices):
    from eventyay.plugins.ticketoutputpdf.ticketoutput import PdfTicketOutput

    event, position = data['event'], data['position']
    contents = (*IDENTITY_CONTENTS, 'invoice_name', 'invoice_company', f'question_{data["text_answer"].question_id}')

    def render():
        with event_scope(event):
            output = PdfTicketOutput(event, override_layout=text_layout(contents))
            return output_text(output.generate(OrderPosition.objects.get(pk=position.pk))[2])

    assert {ATTENDEE, 'ACME Corp', 'Vegan', 'Head of Things'} <= set(found(render(), (*IDENTITY, 'Head of Things')))
    anonymize_order(data['order'])
    assert found(render(), (*IDENTITY, 'Head of Things')) == []


@pytest.mark.django_db
def test_rendered_badge_contains_no_identity(data, rendered_invoices):
    from eventyay.plugins.badges.providers import BadgeOutputProvider

    event, position = data['event'], data['position']
    with event_scope(event):
        event.badge_layouts.create(
            name='Default',
            default=True,
            allow_customization=True,
            layout=json.dumps(text_layout(IDENTITY_CONTENTS)),
            ask_user_fields=json.dumps(['attendee_name']),
        )

    def render():
        with event_scope(event):
            return output_text(BadgeOutputProvider(event).generate(OrderPosition.objects.get(pk=position.pk))[2])

    # The badge text the attendee chose replaces their name.
    assert 'Johnny D.' in render()
    anonymize_order(data['order'])
    assert found(render(), (*IDENTITY, 'Head of Things')) == []


@pytest.mark.django_db
def test_failed_file_deletion_can_be_retried_after_commit(data, rendered_invoices, monkeypatch):
    event = data['event']
    name = data['invoice'].file.name
    anonymize_order(data['order'])
    with monkeypatch.context() as patch:
        def unavailable(path):
            raise OSError('Storage offline')

        patch.setattr(default_storage, 'delete', unavailable)
        with pytest.raises(OSError):
            flush_deletions(event.pk)
    assert default_storage.exists(name)
    call_command('reapply_ticketing_anonymization', organizer=event.organizer.slug, event=event.slug)
    assert not default_storage.exists(name)


@pytest.mark.django_db
def test_legacy_log_redacts_nested_question_answers(data, rendered_invoices):
    order = data['order']
    with event_scope(data['event']):
        order.log_action('pretix.event.order.modified', data={'data': [{'question_42': 'Jane Doe'}]})
        anonymize_order(order)
        log = order.all_logentries().get(action_type='pretix.event.order.modified')
        assert log.shredded and log.parsed_data['data'][0]['question_42'] == '█'


@pytest.mark.django_db
def test_deleted_badge_is_not_recreated_by_render(data, mocker):
    with event_scope(data['event']):
        badge = CachedFile.objects.create(filename='badge.pdf')
        pk = badge.pk
        render = mocker.patch('eventyay.plugins.badges.tasks.render_pdf', side_effect=lambda *a, **kw: badge.delete())
        save = mocker.spy(default_storage, 'save')
        with pytest.raises(OrderError, match='no longer available'):
            badges_create_pdf.run(data['event'], pk, [data['position'].pk])
        render.assert_called_once()
        save.assert_not_called()
        assert not CachedFile.objects.filter(pk=pk).exists()


@pytest.mark.django_db
def test_export_closes_upload_before_yielding(data, mocker):
    with event_scope(data['event']):
        upload = make_answer(data['position'], Question.TYPE_FILE, '')
        upload.file.save('cv.pdf', ContentFile(b'CV'))
        opened = mocker.spy(default_storage, 'open')
        files = QuestionAnswerShredder(data['event']).generate_files()
        assert next(files)[2] == b'CV'
        assert opened.spy_return.closed


@pytest.mark.django_db
def test_badge_render_persists_existing_download(data, mocker):
    with event_scope(data['event']):
        badge = CachedFile.objects.create(filename='badge.pdf')
        mocker.patch('eventyay.plugins.badges.tasks.render_pdf', return_value=ContentFile(b'%PDF sample'))
        assert badges_create_pdf.run(data['event'], badge.pk, [data['position'].pk]) == badge.pk
        badge.refresh_from_db()
        with badge.file.open('rb') as downloaded:
            assert downloaded.read() == b'%PDF sample'
        badge.delete()


@pytest.mark.django_db
def test_badge_deletion_retries_after_storage_failure(
    data, rendered_invoices, django_capture_on_commit_callbacks, monkeypatch
):
    event, order = data['event'], data['order']
    badge = CachedFile.objects.create(filename=f'badges-v2-{event.pk}_{order.pk}_{order.code}.pdf')
    badge.file.save('badge.pdf', ContentFile(b'%PDF Jane Doe'))
    path = badge.file.name
    delete = default_storage.delete

    def fail_badge(name):
        if name == path:
            raise OSError('storage unavailable')
        delete(name)

    with event_scope(event):
        pending = AnonymizationFileDeletion.objects.filter(event=event, path=path)
        with monkeypatch.context() as patch:
            patch.setattr(default_storage, 'delete', fail_badge)
            with django_capture_on_commit_callbacks(execute=True):
                anonymize_order(order)
                assert not CachedFile.objects.filter(pk=badge.pk).exists()
                assert pending.exists()
        assert default_storage.exists(path) and pending.exists()
        retry_deletions(sender=None)
        assert not default_storage.exists(path) and not pending.exists()


@pytest.mark.django_db
def test_rollback_keeps_badge_download_and_file(data, rendered_invoices, django_capture_on_commit_callbacks):
    event, order = data['event'], data['order']
    badge = CachedFile.objects.create(filename=f'badges-v2-{event.pk}_{order.pk}_{order.code}.pdf')
    badge.file.save('badge.pdf', ContentFile(b'%PDF Jane Doe'))
    with event_scope(event), django_capture_on_commit_callbacks(execute=True):
        with transaction.atomic():
            anonymize_order(order)
            transaction.set_rollback(True)
        badge.refresh_from_db()
        assert default_storage.exists(badge.file.name)
        assert not AnonymizationFileDeletion.objects.filter(path=badge.file.name).exists()
    badge.delete()
