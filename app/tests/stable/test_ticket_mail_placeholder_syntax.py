import json
from datetime import timedelta
from urllib.parse import urlsplit

import pytest
from django.core import mail as djmail
from django.utils import timezone
from django.utils.safestring import SafeData
from django_scopes import scope, scopes_disabled

from eventyay.base.email import get_available_placeholders, get_email_context
from eventyay.base.models import Order, OrderPosition, Product, Team
from eventyay.control.forms.orders import OrderMailForm
from eventyay.helpers.placeholders import escape_stray_braces, find_malformed_placeholders, find_placeholders
from eventyay.multidomain.urlreverse import build_join_video_url
from eventyay.plugins.sendmail import views as sendmail_views
from eventyay.plugins.sendmail.forms import EmailQueueEditForm, TeamMailForm, TicketMailTemplateForm
from eventyay.plugins.sendmail.models import EmailQueue, EmailQueueFilter, EmailQueueToUser, Recipients


# The subject and message from the #6251 review recording.
REVIEW_SUBJECT = 'TEST "{"    Chai ki Tapri "}"'
REVIEW_MESSAGE = 'TEST {} {event_name}'


@pytest.fixture
def order(event):
    with scope(event=event):
        return Order.objects.create(
            event=event,
            code='BRACE',
            email='buyer@example.org',
            status=Order.STATUS_PAID,
            datetime=timezone.now(),
            expires=timezone.now() + timedelta(days=1),
            total=10,
            locale='en',
        )


@pytest.fixture
def mail_client(client, user, event, settings):
    settings.SITE_URL = 'https://testserver'
    settings.SITE_NETLOC = 'testserver'
    with scopes_disabled():
        team = Team.objects.create(
            organizer=event.organizer,
            name='Mail senders',
            can_change_event_settings=True,
            can_change_orders=True,
            can_view_orders=True,
        )
        team.limit_events.add(event)
        team.members.add(user)
    client.force_login(user)
    return client


def event_url(event, path):
    return f'/control/event/{event.organizer.slug}/{event.slug}/{path}'


@pytest.mark.parametrize(
    ('template', 'rendered'),
    [
        (REVIEW_SUBJECT, REVIEW_SUBJECT),
        ('TEST {} {event_name}', 'TEST {} Test Event'),
        ('Volunteer briefing {draft', 'Volunteer briefing {draft'),
        ('See you there :}', 'See you there :}'),
        ('{{literal}} {event_name}', '{literal} Test Event'),
        ('{event.name} {0} }{', '{event.name} {0} }{'),
        ('{event_name:>12}|', '  Test Event|'),
        ('{event_name!r}', "'Test Event'"),
        ('{note: see below} {event_name:>5d}', '{note: see below} {event_name:>5d}'),
    ],
)
def test_escape_stray_braces_keeps_only_placeholders(template, rendered):
    assert escape_stray_braces(template).format_map({'event_name': 'Test Event'}) == rendered


def test_find_placeholders_ignores_literal_braces():
    assert find_placeholders('{" x "} {} {{y}} {event_name} {join\\_online\\_event} {code:>8} {note: x}') == [
        '{event_name}',
        '{join_online_event}',
        '{code:>8}',
    ]


def test_find_malformed_placeholders_flags_only_known_names():
    template = (
        'Briefing {event_name for { event_name } and {event_name!x} {event_name:>5d} {join\\_online\\_event '
        '{draft {} { } {{ event_name }} {event_name} {note: x}'
    )
    assert find_malformed_placeholders(template, {'event_name', 'join_online_event'}) == [
        '{event_name',
        '{ event_name }',
        '{event_name!x}',
        '{event_name:>5d}',
        '{join\\_online\\_event',
    ]


@pytest.mark.django_db
@pytest.mark.parametrize(
    ('subject', 'message'),
    [
        (REVIEW_SUBJECT, REVIEW_MESSAGE),
        ('Volunteer briefing {draft', 'See you there :}'),
        ('Briefing {{internal}} for {event_name}', 'Use {{name}} literally, {name}'),
    ],
)
def test_team_mail_form_accepts_braces_as_text(event, subject, message):
    with scope(event=event):
        form = TeamMailForm(event=event, data={'subject_0': subject, 'message_0': message})
        form.is_valid()
    assert 'subject' not in form.errors
    assert 'message' not in form.errors


@pytest.mark.django_db
@pytest.mark.parametrize(
    'subject',
    ['Volunteer briefing for {event_name', 'Briefing for { event_name }', 'Briefing for {event_name!x}'],
)
def test_team_mail_form_rejects_mistyped_placeholder(event, subject):
    with scope(event=event):
        form = TeamMailForm(event=event, data={'subject_0': subject, 'message_0': 'Hi'})
        assert not form.is_valid()
    assert 'Invalid placeholder syntax' in str(form.errors['subject'])
    assert 'write {{ and }}' in str(form.errors['subject'])


@pytest.mark.django_db
def test_order_mail_form_rejects_mistyped_placeholder(event, order):
    with scope(event=event):
        form = OrderMailForm(
            order=order,
            data={'subject': 'Your order { code }', 'message': 'Hi', 'sendto': order.email},
        )
        assert not form.is_valid()
    assert 'Invalid placeholder syntax: { code }' in str(form.errors['subject'])


@pytest.mark.django_db
def test_team_mail_form_still_rejects_misspelled_placeholder(event):
    with scope(event=event):
        form = TeamMailForm(event=event, data={'subject_0': 'Briefing for {evnt_name}', 'message_0': 'Hi'})
        assert not form.is_valid()
    assert 'Invalid placeholder(s): {evnt_name}' in str(form.errors['subject'])


@pytest.mark.django_db
def test_ticket_mail_template_accepts_attendee_name_placeholder(event):
    with scope(event=event):
        form = TicketMailTemplateForm(
            event=event,
            data={
                'subject_0': 'Hello {attendee_name}',
                'text_0': 'Hello {attendee_name}',
            },
        )
        assert form.is_valid(), form.errors


@pytest.mark.django_db
@pytest.mark.parametrize(
    ('video_url', 'expected_host', 'custom_token'),
    [
        ('https://eventyay.example/', 'eventyay.example', False),
        ('https://video.example.com/', 'video.example.com', False),
        ('https://video.example.com/custom/join?token={token}', 'video.example.com', True),
    ],
)
def test_ticket_mail_preview_includes_online_event_button(
    event, settings, order, video_url, expected_host, custom_token
):
    settings.SITE_URL = 'https://eventyay.example/'
    with scope(organizer=event.organizer, event=event):
        event.settings.set('venueless_url', video_url)
        event.settings.set('venueless_issuer', 'issuer')
        event.settings.set('venueless_audience', 'audience')
        event.settings.set('venueless_secret', 'a-test-secret-that-is-at-least-32-bytes')
        event.settings.set('venueless_all_products', True)
        product = Product.objects.create(event=event, name='Ticket', default_price=10, active=True)
        OrderPosition.all.create(order=order, product=product, price=10, attendee_email=order.email)

        preview = get_available_placeholders(event, ['event', 'order'])['join_online_event'].render_sample(event)
        runtime = build_join_video_url(event, order)

        if custom_token:
            prefix = f'https://{expected_host}/custom/join?token='
        else:
            prefix = f'https://{expected_host}/{event.organizer.slug}/{event.slug}/video/#token='
        assert isinstance(preview, SafeData)
        assert f'<a href="{prefix}' in preview
        assert 'class="button"' in preview
        assert 'Join online event' in preview
        assert runtime.startswith(prefix)
        sample = str(preview).split('href="', 1)[1].split('"', 1)[0]
        assert urlsplit(sample).path == urlsplit(runtime).path
        assert sample != runtime  # Preview does not reveal a signed attendee token.


@pytest.mark.django_db
def test_queued_ticket_mail_edit_accepts_position_placeholders(event, user):
    with scope(event=event):
        queued = EmailQueue.objects.create(
            event=event,
            user=user,
            subject='Original {attendee_name}',
            message='Original ticket: {ticket_url}',
        )
        EmailQueueToUser.objects.create(mail=queued, email='attendee@example.org')
        form = EmailQueueEditForm(
            instance=queued,
            event=event,
            data={
                'emails': 'attendee@example.org',
                'subject_0': 'Hello {attendee_name}',
                'text_0': 'Your ticket: {ticket_url}',
            },
        )
        assert form.is_valid(), form.errors
        form.save()
        queued.refresh_from_db()
        assert str(queued.subject) == 'Hello {attendee_name}'
        assert str(queued.message) == 'Your ticket: {ticket_url}'


@pytest.mark.django_db
def test_queued_ticket_mail_preview_renders_position_placeholders(mail_client, event, user):
    with scope(event=event):
        queued = EmailQueue.objects.create(
            event=event,
            user=user,
            subject='Hello {attendee_name}',
            message='Your ticket: {ticket_url}',
        )
        EmailQueueToUser.objects.create(mail=queued, email='attendee@example.org')

    response = mail_client.post(
        event_url(event, f'mails/{queued.pk}/'),
        {
            'action': 'preview',
            'emails': 'attendee@example.org',
            'subject_0': 'Hello {attendee_name}',
            'text_0': 'Your ticket: {ticket_url}',
        },
        HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        secure=True,
    )

    assert response.status_code == 200
    html = response.json()['html']
    assert 'John Doe' in html
    assert '{attendee_name}' not in html
    assert '{ticket_url}' not in html
    assert '/ticket/F8VVL/123/' in html


@pytest.mark.django_db
@pytest.mark.parametrize('action', ['preview', 'test'])
def test_ticket_mail_preview_and_test_include_position_context(mail_client, event, monkeypatch, action):
    preview_context = sendmail_views.build_email_preview_context
    calls = []

    def capture_context(*args):
        calls.append(args[1])
        return preview_context(*args)

    monkeypatch.setattr(sendmail_views, 'build_email_preview_context', capture_context)
    data = {
        'order_status': 'na',
        'recipients': 'orders',
        'subject_0': 'Hello {attendee_name}',
        'text_0': 'Your ticket: {ticket_url}',
        'action': action,
    }
    if action == 'test':
        data['test_email'] = 'test@example.org'

    # The preview button is submitted by mail-preview.js as an AJAX request. Without
    # that header and with no matching orders, the view returns before building the preview.
    extra = {'HTTP_X_REQUESTED_WITH': 'XMLHttpRequest'} if action == 'preview' else {}
    response = mail_client.post(event_url(event, 'sendmail/'), data, secure=True, **extra)

    assert response.status_code == 200
    assert calls == [['event', 'order', 'position', 'position_or_address']]
    if action == 'test':
        # A failed send is caught by the view and still returns HTTP 200, so check the delivered email.
        assert len(djmail.outbox) == 1
        sent = djmail.outbox[0]
        assert sent.to == ['test@example.org']
        assert sent.subject == 'Hello John Doe'
        assert '{attendee_name}' not in sent.body
        assert '{ticket_url}' not in sent.body
        assert '/ticket/F8VVL/123/' in sent.body
    if action == 'preview':
        html = response.json()['html']
        assert 'John Doe' in html
        assert '{attendee_name}' not in html
        assert '{ticket_url}' not in html
        assert '/ticket/F8VVL/123/' in html


@pytest.mark.django_db
def test_order_mail_form_accepts_braces_as_text(event, order):
    with scope(event=event):
        form = OrderMailForm(
            order=order,
            data={'subject': REVIEW_SUBJECT, 'message': 'See you there :}', 'sendto': order.email},
        )
        form.is_valid()
    assert 'subject' not in form.errors
    assert 'message' not in form.errors


@pytest.mark.django_db
@pytest.mark.parametrize(
    ('subject', 'sent_subject'),
    [
        (REVIEW_SUBJECT, REVIEW_SUBJECT),
        ('Re: {{event_name}} {code}', 'Re: {event_name} BRACE'),
    ],
)
def test_order_send_mail_keeps_braces_in_sent_email(mail_client, event, order, subject, sent_subject):
    djmail.outbox = []
    response = mail_client.post(
        event_url(event, f'orders/{order.code}/sendmail'),
        {'subject': subject, 'message': 'Order {code}. See you there :}', 'sendto': order.email},
        secure=True,
    )
    assert response.status_code == 302
    assert len(djmail.outbox) == 1
    assert djmail.outbox[0].subject == sent_subject
    with scope(event=event):
        log_entry = order.all_logentries().get(action_type='eventyay.event.order.email.custom_sent')
    assert log_entry.parsed_data['subject'] == sent_subject
    assert f'Order {order.code}. See you there :}}' in djmail.outbox[0].body


@pytest.mark.django_db
def test_order_mail_preview_renders_braces_as_text(mail_client, event, order):
    response = mail_client.post(
        event_url(event, f'orders/{order.code}/sendmail/preview'),
        {'content': 'Order {code} {{literal}} {} See you there :}'},
        secure=True,
    )
    assert response.status_code == 200
    html = response.json()['html']
    assert f'Order {order.code} {{literal}} {{}} See you there :}}' in html


@pytest.mark.django_db
@pytest.mark.parametrize('payload_format', ['form', 'json'])
def test_editor_email_preview_renders_braces_as_text(mail_client, event, payload_format):
    url = event_url(event, 'editor/email-preview?context=team')
    body = '<p>TEST {} {event_name} {all_submissions_url} See you there :}</p>'
    if payload_format == 'json':
        response = mail_client.post(
            url, data=json.dumps({'html': body, 'locale': 'en'}), content_type='application/json', secure=True
        )
        html = response.json()['html']
    else:
        response = mail_client.post(url, {'body_en': body}, secure=True)
        html = response.json()['previews']['en']
    assert response.status_code == 200
    assert 'TEST {}' in html
    assert 'See you there :}' in html
    assert '<span class="placeholder"' in html
    assert '/me/submissions/' in html


@pytest.mark.django_db
def test_team_mail_ajax_preview_renders_review_input(mail_client, event):
    response = mail_client.post(
        event_url(event, 'mails/compose/teams/'),
        {'action': 'preview', 'subject_0': REVIEW_SUBJECT, 'message_0': REVIEW_MESSAGE},
        HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        secure=True,
    )
    assert response.status_code == 200
    html = response.json()['html']
    assert 'Chai ki Tapri' in html
    assert 'TEST {}' in html


@pytest.mark.django_db
def test_team_mail_ajax_preview_returns_field_errors(mail_client, event):
    response = mail_client.post(
        event_url(event, 'mails/compose/teams/'),
        {'action': 'preview', 'subject_0': 'Briefing for {evnt_name}', 'message_0': 'Hi'},
        HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        secure=True,
    )
    assert response.status_code == 400
    assert 'Invalid placeholder(s): {evnt_name}' in response.json()['errors']['Subject'][0]


@pytest.mark.django_db
def test_editor_email_preview_has_no_user_outside_team_composer(mail_client, event):
    response = mail_client.post(
        event_url(event, 'editor/email-preview'), {'body_en': '<p>{event_name} {all_submissions_url}</p>'}, secure=True
    )
    assert response.status_code == 200
    html = response.json()['previews']['en']
    assert '{all_submissions_url}' in html
    assert '/me/submissions/' not in html


@pytest.mark.django_db
def test_team_composer_requests_team_preview_context(mail_client, event):
    response = mail_client.get(event_url(event, 'mails/compose/teams/'), secure=True)
    assert response.status_code == 200
    assert 'editor/email-preview?context=team' in response.content.decode()


def _paid_order_with_position(event, product, code):
    order = Order.objects.create(
        event=event,
        code=code,
        email='shared@example.org',
        status=Order.STATUS_PAID,
        datetime=timezone.now(),
        expires=timezone.now() + timedelta(days=1),
        total=10,
        locale='en',
    )
    position = OrderPosition.all.create(order=order, product=product, price=10, attendee_email='shared@example.org')
    return order, position


@pytest.mark.django_db
def test_queued_ticket_mail_pairs_order_with_selected_position(event, user):
    with scopes_disabled():
        product = Product.objects.create(event=event, name='Ticket', default_price=10, active=True)
        order_a, position_a = _paid_order_with_position(event, product, 'ORDAA')
        order_b, position_b = _paid_order_with_position(event, product, 'ORDBB')
        queued = EmailQueue.objects.create(
            event=event,
            user=user,
            subject='Your links',
            message='Order: {order_url} Ticket: {ticket_url}',
        )
        # orders and positions are stored from unordered sets; list the orders so that the
        # first order does not own the first position.
        EmailQueueToUser.objects.create(
            mail=queued,
            email='shared@example.org',
            orders=[order_a.pk, order_b.pk],
            positions=[position_b.pk, position_a.pk],
        )
        djmail.outbox.clear()
        queued.send(async_send=False)

        assert len(djmail.outbox) == 1
        body = djmail.outbox[0].body
        position_b.refresh_from_db()
        assert f'/order/{order_b.code}/{order_b.secret}/' in body
        assert f'/order/{order_a.code}/' not in body
        assert f'/ticket/{order_b.code}/{position_b.positionid}/' in body


@pytest.mark.django_db
def test_combined_context_explicit_urls_and_legacy_alias_preserve_caller_parameters(event, order):
    with scope(organizer=event.organizer, event=event):
        product = Product.objects.create(event=event, name='Ticket', default_price=10, active=True)
        position = OrderPosition.all.create(order=order, product=product, price=10, attendee_email=order.email)
        parameters = ['event', 'order', 'position']
        available = get_available_placeholders(event, parameters)
        assert parameters == ['event', 'order', 'position']
        assert available['url'].required_context == ['event', 'position']
        context = get_email_context(event=event, order=order, position=position)
        assert context['url'] == context['ticket_url']
        assert f'/ticket/{order.code}/{position.positionid}/' in context['ticket_url']
        assert f'/order/{order.code}/{order.secret}/' in context['order_url']
        assert context['order_url'] != context['ticket_url']
        order_only = get_email_context(event=event, order=order)
        assert order_only['url'] == order_only['order_url']
        assert get_available_placeholders(event, ['event', 'order'])['url'].required_context == ['order', 'event']


@pytest.mark.django_db
@pytest.mark.parametrize('state', ['no_positions', 'position_cancelled', 'order_cancelled'])
@pytest.mark.parametrize('mode', [Recipients.ORDERS, Recipients.BOTH])
def test_order_contact_mail_without_active_position_renders_safe_empty_fallback(event, user, order, state, mode):
    # Queue data is collected before cancellation; send only to a verified order contact.
    with scope(organizer=event.organizer, event=event):
        if state != 'no_positions':
            product = Product.objects.create(event=event, name='Ticket', default_price=10, active=True)
            position = OrderPosition.all.create(
                order=order,
                product=product,
                price=10,
                attendee_email='attendee@example.org',
                attendee_name_parts={'_legacy': 'Canceled attendee'},
            )
        queued = _queue_position_mail(event, user, order, mode)
        buyer = queued.recipients.get(email=order.email)
        form = TicketMailTemplateForm(
            event=event, data={'subject_0': 'Hello {attendee_name}', 'text_0': 'Ticket: {ticket_url}'}
        )
        assert form.is_valid(), form.errors
        queued.message = 'Order: {order_url} Alias: {url} Name:[{attendee_name}] Ticket:[{ticket_url}] QR:[{ticket_qr}]'
        queued.save(update_fields=['message'])
        if state == 'position_cancelled':
            position.canceled = True
            position.save(update_fields=['canceled'])
        elif state == 'order_cancelled':
            order.status = Order.STATUS_CANCELED
            order.save(update_fields=['status'])
            position.refresh_from_db()
            assert not position.canceled  # Cancelled orders can retain positions.
        queued.scheduled_at = timezone.now() - timedelta(seconds=1)
        queued.save(update_fields=['scheduled_at'])
    # Scheduled jobs can execute outside request scope.
    djmail.outbox.clear()
    queued.send(async_send=False)
    buyer.refresh_from_db()
    assert buyer.sent and not buyer.error
    assert len(djmail.outbox) == 1
    sent = djmail.outbox[0]
    assert sent.to == [order.email]
    assert sent.subject.strip() == 'Hello'
    assert 'Name:[] Ticket:[] QR:[]' in sent.body
    assert f'/order/{order.code}/{order.secret}/' in sent.body
    assert '/ticket/' not in sent.body
    assert 'Canceled attendee' not in sent.body


def _queue_position_mail(event, user, order, mode, positions=()):
    queued = EmailQueue.objects.create(
        event=event,
        user=user,
        subject='Hello {attendee_name}',
        message='Your ticket: {ticket_url}',
        scheduled_at=timezone.now() + timedelta(hours=1),
    )
    EmailQueueFilter.objects.create(
        mail=queued,
        recipients=mode,
        orders=[order.pk],
        individual_attendees=[position.pk for position in positions],
    )
    queued.populate_to_users()
    return queued


@pytest.mark.django_db
@pytest.mark.parametrize('other_ticket', [False, True])
@pytest.mark.parametrize('mode', [Recipients.ATTENDEES, Recipients.INDIVIDUAL, Recipients.BOTH])
def test_scheduled_attendee_mail_skips_cancelled_ticket(event, user, order, other_ticket, mode):
    with scope(organizer=event.organizer, event=event):
        product = Product.objects.create(event=event, name='Ticket', default_price=10, active=True)
        position = OrderPosition.all.create(
            order=order,
            product=product,
            price=10,
            attendee_email='cancelled@example.org',
            attendee_name_parts={'_legacy': 'Cancelled Attendee'},
        )
        if other_ticket:
            other = OrderPosition.all.create(
                order=order,
                product=product,
                price=10,
                attendee_email='remaining@example.org',
                positionid=2,
                attendee_name_parts={'_legacy': 'Remaining Attendee'},
            )
        queued = _queue_position_mail(event, user, order, mode, [position])
        recipient = queued.recipients.get(email='cancelled@example.org')
        assert recipient.positions == [position.pk]
        position.canceled = True
        position.save(update_fields=['canceled'])
        queued.scheduled_at = timezone.now() - timedelta(seconds=1)
        queued.save(update_fields=['scheduled_at'])
        djmail.outbox.clear()
        queued.send(async_send=False)

        recipient.refresh_from_db()
        assert not recipient.sent
        assert 'No matching active ticket' in recipient.error
        assert all('cancelled@example.org' not in sent.to for sent in djmail.outbox)
        if other_ticket and mode != Recipients.INDIVIDUAL:
            sent = next(sent for sent in djmail.outbox if sent.to == ['remaining@example.org'])
            assert sent.subject == 'Hello Remaining Attendee'
            assert '{ticket_url}' not in sent.body
            assert f'/ticket/{order.code}/{other.positionid}/' in sent.body


@pytest.mark.django_db
def test_scheduled_individual_mail_cannot_fall_back_when_attendee_is_buyer(event, user, order):
    with scope(organizer=event.organizer, event=event):
        product = Product.objects.create(event=event, name='Ticket', default_price=10, active=True)
        position = OrderPosition.all.create(order=order, product=product, price=10, attendee_email=order.email)
        OrderPosition.all.create(
            order=order, product=product, price=10, positionid=2, attendee_email='other@example.org'
        )
        queued = _queue_position_mail(event, user, order, Recipients.INDIVIDUAL, [position])
        position.canceled = True
        position.save(update_fields=['canceled'])
        queued.scheduled_at = timezone.now() - timedelta(seconds=1)
        queued.save(update_fields=['scheduled_at'])
        djmail.outbox.clear()
        queued.send(async_send=False)

        assert not djmail.outbox
        recipient = queued.recipients.get()
        assert not recipient.sent
        assert 'No matching active ticket' in recipient.error


@pytest.mark.django_db
@pytest.mark.parametrize('mode', [Recipients.ORDERS, Recipients.BOTH])
def test_scheduled_order_contact_mail_can_use_remaining_ticket(event, user, order, mode):
    with scope(organizer=event.organizer, event=event):
        product = Product.objects.create(event=event, name='Ticket', default_price=10, active=True)
        first = OrderPosition.all.create(
            order=order,
            product=product,
            price=10,
            attendee_email='first@example.org',
            attendee_name_parts={'_legacy': 'First Attendee'},
        )
        remaining = OrderPosition.all.create(
            order=order,
            product=product,
            price=10,
            attendee_email='remaining@example.org',
            positionid=2,
            attendee_name_parts={'_legacy': 'Remaining Attendee'},
        )
        queued = _queue_position_mail(event, user, order, mode)
        first.canceled = True
        first.save(update_fields=['canceled'])
        queued.scheduled_at = timezone.now() - timedelta(seconds=1)
        queued.save(update_fields=['scheduled_at'])
        djmail.outbox.clear()
        queued.send(async_send=False)

        sent = next(sent for sent in djmail.outbox if sent.to == [order.email])
        assert sent.subject == 'Hello Remaining Attendee'
        assert '{ticket_url}' not in sent.body
        assert f'/ticket/{order.code}/{remaining.positionid}/' in sent.body
        assert f'/ticket/{order.code}/{first.positionid}/' not in sent.body
        assert queued.recipients.get(email=order.email).sent


@pytest.mark.django_db
@pytest.mark.parametrize(
    ('subject', 'sent_subject'),
    [
        ('Hello {attendee_name}', 'Hello John Doe'),
        ('Re: {{attendee_name}}', 'Re: {attendee_name}'),
        ('Mix {attendee_name} and {{attendee_name}}', 'Mix John Doe and {attendee_name}'),
        ('Braces "{" x "}"', 'Braces "{" x "}"'),
        ('R&D briefing', 'R&D briefing'),
        ('Reminder <tomorrow>', 'Reminder <tomorrow>'),
        ('R&D <briefing> for {attendee_name}', 'R&D <briefing> for John Doe'),
    ],
)
def test_ticket_mail_test_email_subject_keeps_escaped_braces_literal(mail_client, event, subject, sent_subject):
    djmail.outbox.clear()
    response = mail_client.post(
        event_url(event, 'sendmail/'),
        {
            'order_status': 'na',
            'recipients': 'orders',
            'subject_0': subject,
            'text_0': 'Your ticket: {ticket_url}',
            'action': 'test',
            'test_email': 'test@example.org',
        },
        secure=True,
    )
    assert response.status_code == 200
    assert len(djmail.outbox) == 1
    sent = djmail.outbox[0]
    assert sent.subject == sent_subject
    assert '<span' not in sent.subject
