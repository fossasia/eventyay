import base64
import inspect
import logging
import os
import re
import smtplib
import ssl
import warnings
from collections.abc import Sequence
from email.mime.image import MIMEImage
from email.utils import formataddr
from typing import Any
from urllib.parse import urljoin, urlparse

import datetime
from zoneinfo import ZoneInfo
import nh3
import requests
from bs4 import BeautifulSoup
from celery import chain
from celery.exceptions import MaxRetriesExceededError
from django.conf import settings
from django.core.mail import (
    EmailMultiAlternatives,
    SafeMIMEMultipart,
    get_connection,
)
from django.core.mail.message import SafeMIMEText
from django.db import IntegrityError, transaction
from django.template import TemplateDoesNotExist
from django.template.defaultfilters import linebreaksbr
from django.template.loader import get_template
from django.utils.html import escape
from django.utils.safestring import SafeString
from django.utils.timezone import now, override
from django.utils.translation import gettext as _
from django.utils.translation import pgettext
from django_scopes import scope, scopes_disabled
from i18nfield.strings import LazyI18nString

from eventyay.base.email import ClassicMailRenderer
from eventyay.base.gmail.errors import (
    GmailDailyLimitError,
    GmailPermanentError,
    GmailRateLimitError,
    GmailTemporaryError,
)
from eventyay.base.i18n import language
from eventyay.base.models import (
    CachedFile,
    Event,
    Invoice,
    InvoiceAddress,
    MailDeliveryReceipt,
    Order,
    OrderPosition,
    User,
)
from eventyay.base.operational_logging import OUTCOME_FAILURE, OUTCOME_SUCCESS, log_event
from eventyay.base.services.invoices import invoice_pdf_task
from eventyay.base.services.tasks import TransactionAwareTask
from eventyay.base.services.tickets import get_tickets_for_order
from eventyay.base.settings import GlobalSettingsObject
from eventyay.base.signals import email_filter, global_email_filter
from eventyay.base.templatetags.rich_text import (
    MARKDOWN_PLACEHOLDERS,
    email_html_to_plain_text,
    is_tiptap_email_html,
    markdown_compile_email,
)
from eventyay.celery_app import app
from eventyay.common.mail import get_reply_to_address
from eventyay.consts import SizeKey
from eventyay.helpers.anonymization import is_anonymized_email, without_anonymized_emails
from eventyay.helpers.http import smtp_reachable
from eventyay.helpers.placeholders import escape_stray_braces
from eventyay.multidomain.urlreverse import build_absolute_uri
from eventyay.presale.ical import get_ical


logger = logging.getLogger(__name__)
INVALID_ADDRESS = 'invalid-eventyay-mail-address'


class TolerantDict(dict):
    def __missing__(self, key):
        if isinstance(key, str) and '\\_' in key:
            clean_key = key.replace('\\_', '_')
            if clean_key in self:
                return super().__getitem__(clean_key)
        # Keep brace syntax so unresolved placeholders stay recognizable in
        # sent mail (e.g. "{order_qr}" instead of the bare name "order_qr").
        if isinstance(key, str):
            return f'{{{key}}}'
        return key


class SendMailException(Exception):  # NOQA: N818
    def __init__(self, *args, already_logged=False):
        super().__init__(*args)
        if not already_logged:
            log_event('mail', 'mail.send', OUTCOME_FAILURE, error_code='send_failed')


def mail(
    email: str | Sequence[str],
    subject: str,
    template: str | LazyI18nString,
    context: dict[str, Any] = None,
    event: Event = None,
    locale: str = None,
    order: Order = None,
    position: OrderPosition = None,
    *,
    headers: dict = None,
    sender: str = None,
    event_bcc: str = None,
    event_reply_to: str = None,
    invoices: Sequence = None,
    attach_tickets=False,
    auto_email=True,
    user=None,
    attach_ical=False,
    attach_cached_files: Sequence = None,
    sync_send: bool = False,
    idempotency_key: str | None = None,
):
    """
    Sends out an email to a user. The mail will be sent synchronously or asynchronously depending on the installation.

    :param email: The email address of the recipient

    :param subject: The email subject. Should be localized to the recipients's locale or a lazy object that will be
        localized by being casted to a string.

    :param template: The filename of a template to be used. It will be rendered with the locale given in the locale
        argument and the context given in the next argument. Alternatively, you can pass a LazyI18nString and
        ``context`` will be used as the argument to a  Python ``.format_map()`` call on the template.

    :param context: The context for rendering the template (see ``template`` parameter)

    :param event: The event this email is related to (optional). If set, this will be used to determine the sender,
        a possible prefix for the subject and the SMTP server that should be used to send this email.

    :param order: The order this email is related to (optional). If set, this will be used to include a link to the
        order below the email.

    :param order: The order position this email is related to (optional). If set, this will be used to include a link
        to the order position instead of the order below the email.

    :param headers: A dict of custom mail headers to add to the mail

    :param locale: The locale to be used while evaluating the subject and the template

    :param sender: Set the sender email address. If not set and ``event`` is set, the event's default will be used,
        otherwise the system default.

    :param invoices: A list of invoices to attach to this email.

    :param attach_tickets: Whether to attach tickets to this email, if they are available to download.

    :param attach_ical: Whether to attach relevant ``.ics`` files to this email

    :param auto_email: Whether this email is auto-generated

    :param user: The user this email is sent to

    :param attach_cached_files: A list of cached file to attach to this email.

    :raises MailOrderException: on obvious, immediate failures. Not raising an exception does not necessarily mean
        that the email has been sent, just that it has been queued by the email backend.
    """
    if email == INVALID_ADDRESS:
        return
    if isinstance(email, str):
        if is_anonymized_email(email):
            return
    else:
        recipients = without_anonymized_emails(email)
        if email and not recipients:
            return
        email = recipients

    headers = headers or {}
    if auto_email:
        headers['X-Auto-Response-Suppress'] = 'OOF, NRN, AutoReply, RN'
        headers['Auto-Submitted'] = 'auto-generated'

    with language(locale):
        if isinstance(context, dict) and event:
            for k, v in event.meta_data.items():
                context['meta_' + k] = v

        if isinstance(context, dict) and order:
            try:
                context.update(
                    {
                        'invoice_name': order.invoice_address.name,
                        'invoice_company': order.invoice_address.company,
                    }
                )
            except InvoiceAddress.DoesNotExist:
                context.update({'invoice_name': '', 'invoice_company': ''})
        renderer = ClassicMailRenderer(None)
        content_plain = body_plain = render_mail(template, context)
        if is_tiptap_email_html(content_plain):
            # Editor bodies are HTML; the text/plain part needs its own rendering.
            body_plain = email_html_to_plain_text(content_plain)
        subject = escape_stray_braces(str(subject)).format_map(TolerantDict(_stringify_mail_context(context)))
        sender = sender or (event.settings.get('mail_from') if event else settings.DEFAULT_FROM_EMAIL) or settings.DEFAULT_FROM_EMAIL
        sender_email_raw = sender
        if event:
            sender_name = str(event.name)
            if len(sender_name) > 75:
                sender_name = sender_name[:75] + '...'
            sender_name = event.settings.mail_from_name or sender_name
            sender = formataddr((sender_name, sender))
        else:
            sender = formataddr((settings.INSTANCE_NAME, sender))

        subject = raw_subject = str(subject)
        signature = ''

        bcc = []

        if event:
            timezone = event.settings.timezone
            renderer = event.get_html_mail_renderer()
            if not auto_email:
                if event_bcc:  # Use custom BCC if specified
                    for bcc_mail in event_bcc.split(','):
                        bcc.append(bcc_mail.strip())
            elif event.settings.mail_bcc:
                for bcc_mail in event.settings.mail_bcc.split(','):
                    bcc.append(bcc_mail.strip())

            if not headers.get('Reply-To'):
                reply_to_override = (event_reply_to if event_reply_to else None) if not auto_email else None
                reply_to = get_reply_to_address(
                    event,
                    override=reply_to_override,
                    sender_email=sender_email_raw
                )

                if reply_to:
                    headers['Reply-To'] = reply_to

            prefix = event.settings.get('mail_prefix')
            if prefix and prefix.startswith('[') and prefix.endswith(']'):
                prefix = prefix[1:-1]
            if prefix:
                subject = f'[{prefix}] {subject}'

            body_plain += '\r\n\r\n-- \r\n'

            signature = str(event.settings.get('mail_text_signature'))
            if signature:
                signature = signature.format(event=event.name)
                body_plain += signature
                body_plain += '\r\n\r\n-- \r\n'
            if order and order.testmode:
                subject = '[TESTMODE] ' + subject

            if order and position:
                body_plain += _(
                    'You are receiving this email because someone placed an order for {event} for you.'
                ).format(event=event.name)
                body_plain += '\r\n'
                body_plain += (
                    _('You can view your order details at the following URL:\n{orderurl}.')
                    .replace('\n', '\r\n')
                    .format(
                        event=event.name,
                        orderurl=build_absolute_uri(
                            order.event,
                            'presale:event.order.position',
                            kwargs={
                                'order': order.code,
                                'secret': position.web_secret,
                                'position': position.positionid,
                            },
                        ),
                    )
                )
            elif order:
                body_plain += _('You are receiving this email because you placed an order for {event}.').format(
                    event=event.name
                )
                body_plain += '\r\n'
                body_plain += (
                    _('You can view your order details at the following URL:\n{orderurl}.')
                    .replace('\n', '\r\n')
                    .format(
                        event=event.name,
                        orderurl=build_absolute_uri(
                            order.event,
                            'presale:event.order.open',
                            kwargs={
                                'order': order.code,
                                'secret': order.secret,
                                'hash': order.email_confirm_hash(),
                            },
                        ),
                    )
                )
            body_plain += '\r\n'
        elif user:
            timezone = ZoneInfo(user.timezone)
        else:
            timezone = ZoneInfo(settings.TIME_ZONE)

        with override(timezone):
            try:
                if 'position' in inspect.signature(renderer.render).parameters:
                    body_html = renderer.render(content_plain, signature, raw_subject, order, position)
                else:
                    # Backwards compatibility
                    warnings.warn(
                        'E-mail renderer called without position argument because position argument is not supported.',
                        DeprecationWarning,
                    )
                    body_html = renderer.render(content_plain, signature, raw_subject, order)
            except (TemplateDoesNotExist, TypeError, ValueError):
                # Fall back to plain-text email if the HTML body can't be rendered.
                logger.exception('Could not render HTML body')
                log_event('mail', 'mail.template.render', OUTCOME_FAILURE, error_code='html_render', event_id=event.id if event else None, order_id=order.pk if order else None)
                body_html = None

        send_task = mail_send_task.si(
            to=[email] if isinstance(email, str) else list(email),
            bcc=bcc,
            subject=subject,
            body=body_plain,
            html=body_html,
            sender=sender,
            event=event.id if event else None,
            headers=headers,
            invoices=[i.pk for i in invoices] if invoices and not position else [],
            order=order.pk if order else None,
            position=position.pk if position else None,
            attach_tickets=attach_tickets,
            attach_ical=attach_ical,
            user=user.pk if user else None,
            attach_cached_files=[(cf.id if isinstance(cf, CachedFile) else cf) for cf in attach_cached_files]
            if attach_cached_files
            else [],
            idempotency_key=idempotency_key,
        )

        if invoices:
            task_chain = [invoice_pdf_task.si(i.pk).on_error(send_task) for i in invoices if not i.file]
        else:
            task_chain = []

        task_chain.append(send_task)

        if sync_send:
            # Run synchronously in the current process when callers need an immediate and reliable send result.
            chain(*task_chain).apply(throw=True)
        elif 'locmem' in settings.EMAIL_BACKEND:
            # This clause is triggered during unit tests, because transaction.on_commit never fires due to the nature
            # Django's unit tests work
            chain(*task_chain).apply_async()
        else:
            transaction.on_commit(lambda: chain(*task_chain).apply_async())


class CustomEmail(EmailMultiAlternatives):
    def _create_mime_attachment(self, content, mimetype):
        """
        Convert the content, mimetype pair into a MIME attachment object.

        If the mimetype is message/rfc822, content may be an
        email.Message or EmailMessage object, as well as a str.
        """
        basetype, subtype = mimetype.split('/', 1)
        if basetype == 'multipart' and isinstance(content, SafeMIMEMultipart):
            return content
        if basetype == 'text' and isinstance(content, SafeMIMEText):
            return content
        return super()._create_mime_attachment(content, mimetype)

    def _add_bodies(self, msg):
        from django.core.mail.message import EmailMessage
        from django.utils.encoding import force_bytes
        
        # Call EmailMessage._add_bodies to handle the plain text body
        EmailMessage._add_bodies(self, msg)

        if self.alternatives:
            if hasattr(self, "alternative_subtype"):
                raise AttributeError(
                    "EmailMultiAlternatives no longer supports the"
                    " undocumented `alternative_subtype` attribute"
                )
            msg.make_alternative()
            encoding = self.encoding or settings.DEFAULT_CHARSET
            for alternative in self.alternatives:
                if isinstance(alternative, tuple) and not hasattr(alternative, 'content'):
                    content, mimetype = alternative[0], alternative[1]
                else:
                    content, mimetype = alternative.content, alternative.mimetype

                if isinstance(content, (SafeMIMEMultipart, SafeMIMEText)):
                    msg.attach(content)
                else:
                    maintype, subtype = mimetype.split("/", 1)
                    if maintype == "text":
                        if isinstance(content, bytes):
                            content = content.decode()
                        msg.add_alternative(content, subtype=subtype, charset=encoding)
                    else:
                        content = force_bytes(content, encoding=encoding, strings_only=True)
                        msg.add_alternative(content, maintype=maintype, subtype=subtype)
        return msg


MAIL_DELIVERY_LEASE_TTL = datetime.timedelta(seconds=120)


def claim_mail_delivery(idempotency_key: str, task_id: str = '') -> str:
    """Claim an idempotency key for outbound email delivery or batch processing.

    Returns ``'already_sent'`` when delivery already completed, ``'in_flight'``
    when another worker holds an unexpired lease, or ``'claimed'`` when the
    caller owns the active lease.
    """
    current_time = now()
    lease_expiry = current_time + MAIL_DELIVERY_LEASE_TTL
    with scopes_disabled():
        try:
            with transaction.atomic():
                receipt, created = MailDeliveryReceipt.objects.select_for_update().get_or_create(
                    idempotency_key=idempotency_key,
                    defaults={
                        'task_id': task_id,
                        'status': MailDeliveryReceipt.Status.SENDING,
                        'locked_until': lease_expiry,
                    },
                )
                if created:
                    return 'claimed'
        except IntegrityError:
            pass

        with transaction.atomic():
            receipt = MailDeliveryReceipt.objects.select_for_update().get(idempotency_key=idempotency_key)
            if receipt.status == MailDeliveryReceipt.Status.SENT:
                return 'already_sent'
            if receipt.locked_until and receipt.locked_until > current_time:
                return 'in_flight'
            receipt.task_id = task_id
            receipt.status = MailDeliveryReceipt.Status.SENDING
            receipt.locked_until = lease_expiry
            receipt.save(update_fields=['task_id', 'status', 'locked_until'])
            return 'claimed'


def mark_mail_delivered(idempotency_key: str, task_id: str = '') -> None:
    """Persist completion of an outbound email delivery."""
    delivered_at = now()
    with scopes_disabled():
        updated = MailDeliveryReceipt.objects.filter(idempotency_key=idempotency_key).update(
            task_id=task_id,
            status=MailDeliveryReceipt.Status.SENT,
            locked_until=None,
            sent_at=delivered_at,
        )
        if not updated:
            MailDeliveryReceipt.objects.update_or_create(
                idempotency_key=idempotency_key,
                defaults={
                    'task_id': task_id,
                    'status': MailDeliveryReceipt.Status.SENT,
                    'locked_until': None,
                    'sent_at': delivered_at,
                },
            )


def release_mail_delivery_claim(idempotency_key: str, task_id: str = '') -> None:
    """Release an incomplete sending lease without clearing a completed delivery."""
    with scopes_disabled():
        queryset = MailDeliveryReceipt.objects.filter(
            idempotency_key=idempotency_key,
            status=MailDeliveryReceipt.Status.SENDING,
        )
        if task_id:
            queryset = queryset.filter(task_id=task_id)
        queryset.delete()


@app.task(base=TransactionAwareTask, bind=True, acks_late=True)
def mail_send_task(
    self,
    *args,
    to: list[str],
    subject: str,
    body: str,
    html: str,
    sender: str,
    event: int = None,
    position: int = None,
    headers: dict = None,
    bcc: list[str] = None,
    invoices: list[int] = None,
    order: int = None,
    attach_tickets=False,
    user=None,
    attach_ical=False,
    attach_cached_files: list[int] = None,
    attach_file_base64: str = None,
    attach_file_name: str = None,
    idempotency_key: str | None = None,
) -> bool:
    # Anonymized orders and attendees keep placeholder addresses that must never receive mail. A message
    # that was addressed only to such recipients is dropped, while one that is sent by BCC only is kept.
    addressed_to, blind_copied = to, bcc
    to = without_anonymized_emails(to)
    bcc = without_anonymized_emails(bcc) if bcc is not None else None
    if addressed_to and not to:
        return False
    if blind_copied and not to and not bcc:
        return False

    task_id = getattr(self.request, 'id', None) or ''
    effective_key = idempotency_key or (f'task:{task_id}' if task_id else None)
    claim_owner = False
    if effective_key:
        claim_state = claim_mail_delivery(effective_key, task_id=task_id)
        if claim_state == 'already_sent':
            logger.info('Skipping duplicate mail_send_task delivery for key %s', effective_key)
            return True
        if claim_state == 'in_flight':
            self.retry(countdown=5, max_retries=5)
        claim_owner = claim_state == 'claimed'

    try:
        return _execute_mail_send(
            self,
            to=to,
            subject=subject,
            body=body,
            html=html,
            sender=sender,
            event=event,
            position=position,
            headers=headers,
            bcc=bcc,
            invoices=invoices,
            order=order,
            attach_tickets=attach_tickets,
            user=user,
            attach_ical=attach_ical,
            attach_cached_files=attach_cached_files,
            attach_file_base64=attach_file_base64,
            attach_file_name=attach_file_name,
            mark_delivered_cb=lambda: _on_mail_delivered(effective_key, task_id),
            release_claim_cb=lambda: release_mail_delivery_claim(effective_key, task_id)
            if claim_owner and effective_key
            else None,
        )
    finally:
        if claim_owner and effective_key:
            # Release incomplete lease if setup or send raised before completion (including task cancellation).
            release_mail_delivery_claim(effective_key, task_id)


def _on_mail_delivered(effective_key: str | None, task_id: str) -> None:
    if effective_key:
        mark_mail_delivered(effective_key, task_id=task_id)


def _execute_mail_send(
    self,
    *,
    to: list[str],
    subject: str,
    body: str,
    html: str,
    sender: str,
    event: int = None,
    position: int = None,
    headers: dict = None,
    bcc: list[str] = None,
    invoices: list[int] = None,
    order: int = None,
    attach_tickets=False,
    user=None,
    attach_ical=False,
    attach_cached_files: list[int] = None,
    attach_file_base64: str = None,
    attach_file_name: str = None,
    mark_delivered_cb=None,
    release_claim_cb=None,
) -> bool:
    email = CustomEmail(subject, body, sender, to=to, bcc=bcc, headers=headers)
    if html is not None:
        html_with_cid, cid_images = replace_images_with_cid_paths(html)
        if cid_images:
            html_message = SafeMIMEMultipart(_subtype='related', encoding=settings.DEFAULT_CHARSET)
            html_message.attach(SafeMIMEText(html_with_cid, 'html', settings.DEFAULT_CHARSET))
            attached_count = attach_cid_images(html_message, cid_images, verify_ssl=True)
            if attached_count > 0:
                email.attach_alternative(html_message, 'multipart/related')
            else:
                email.attach_alternative(SafeMIMEText(html_with_cid, 'html', settings.DEFAULT_CHARSET), 'text/html')
        else:
            email.attach_alternative(SafeMIMEText(html_with_cid, 'html', settings.DEFAULT_CHARSET), 'text/html')

    if user:
        user = User.objects.get(pk=user)

    if event:
        with scopes_disabled():
            event = Event.objects.get(id=event)
        backend = event.get_mail_backend()

        def cm():
            return scope(organizer=event.organizer)  # noqa
    else:
        backend = get_mail_backend()

        def cm():
            return scopes_disabled()  # noqa

    with cm():
        if event:
            if order:
                try:
                    order = event.orders.get(pk=order)
                except Order.DoesNotExist:
                    order = None
                else:
                    with language(order.locale, event.settings.region):
                        if not event.settings.mail_attach_tickets:
                            attach_tickets = False
                        if position:
                            try:
                                position = order.positions.get(pk=position)
                            except OrderPosition.DoesNotExist:
                                attach_tickets = False
                        if attach_tickets:
                            args = []
                            attach_size = 0
                            for name, ct in get_tickets_for_order(order, base_position=position):
                                content = ct.file.read()
                                args.append((name, content, ct.type))
                                attach_size += len(content)

                            if attach_size < settings.MAX_SIZE_CONFIG[SizeKey.UPLOAD_SIZE_MAIL]:
                                # The maximum attachment size is configurable by overriding
                                # the `upload_size_mail` key in your TOML / size_limit_mb dictionary.
                                # Values above ~4MB are not recommended, as larger emails are more likely to bounce.
                                for a in args:
                                    try:
                                        email.attach(*a)
                                    except (ValueError, TypeError):
                                        pass
                            else:
                                message = (
                                    f'Attachment have not been send because {attach_size} bytes are '
                                    'likely too large to arrive.'
                                )
                                order.log_action(
                                    'eventyay.event.order.email.attachments.skipped',
                                    data={
                                        'subject': 'Attachments skipped',
                                        'message': message,
                                        'recipient': '',
                                        'invoices': [],
                                    },
                                )
                        if attach_ical:
                            ical_events = set()
                            if event.has_subevents:
                                if position:
                                    ical_events.add(position.subevent)
                                else:
                                    for p in order.positions.all():
                                        ical_events.add(p.subevent)
                            else:
                                ical_events.add(order.event)

                            for i, e in enumerate(ical_events):
                                cal = get_ical([e])
                                email.attach(
                                    f'event-{i}.ics',
                                    cal.serialize(),
                                    'text/calendar',
                                )

            email = email_filter.send_chained(event, 'message', message=email, order=order, user=user)

        if invoices:
            invoices = Invoice.objects.filter(pk__in=invoices)
            for inv in invoices:
                if inv.file:
                    try:
                        with language(inv.order.locale):
                            email.attach(
                                pgettext('invoice', 'Invoice {num}').format(num=inv.number).replace(' ', '_') + '.pdf',
                                inv.file.file.read(),
                                'application/pdf',
                            )
                    except (OSError, ValueError, TypeError):
                        logger.exception('Could not attach invoice to email')
                        pass

        if attach_cached_files:
            for cf in CachedFile.objects.filter(id__in=attach_cached_files):
                if cf.file:
                    try:
                        email.attach(
                            cf.filename,
                            cf.file.file.read(),
                            cf.type,
                        )
                    except (OSError, ValueError, TypeError):
                        logger.exception('Could not attach file to email')
                        pass

        email = global_email_filter.send_chained(event, 'message', message=email, user=user, order=order)
        if attach_file_base64:
            attach_file_content = base64.b64decode(attach_file_base64)
            email.attach(attach_file_name, attach_file_content, 'application/pdf')

        try:
            try:
                backend.send_messages([email])
            except BaseException:
                if release_claim_cb is not None:
                    release_claim_cb()
                raise
            if mark_delivered_cb is not None:
                mark_delivered_cb()
            log_event('mail', 'mail.send', OUTCOME_SUCCESS, event_id=event.id if event else None, order_id=order.pk if order else None, mail_type='order' if order else 'transactional')
            return True
        except (
            GmailRateLimitError,
            GmailTemporaryError,
        ) as e:
            countdown = getattr(backend, 'retry_countdown', 60)
            try:
                self.retry(
                    max_retries=5,
                    countdown=min(countdown * (2 ** self.request.retries), 300),
                )
            except MaxRetriesExceededError:
                if order:
                    order.log_action(
                        'eventyay.event.order.email.error',
                        data={
                            'subject': 'Gmail temporary error',
                            'message': str(e),
                            'recipient': '',
                            'invoices': [],
                        },
                    )
                raise SendMailException(f'Failed to send an email to {to}.', already_logged=True) from e
            raise
        except (GmailDailyLimitError, GmailPermanentError) as e:
            logger.warning('Gmail delivery rejected without further retries')
            if order:
                order.log_action(
                    'eventyay.event.order.email.error',
                    data={
                        'subject': 'Gmail delivery rejected',
                        'message': str(e),
                        'recipient': '',
                        'invoices': [],
                    },
                )
            raise SendMailException(f'Failed to send an email to {to}.', already_logged=True) from e
        except (smtplib.SMTPResponseException, smtplib.SMTPSenderRefused) as e:
            logger.debug('Got error %s. Retry...', e)
            if e.smtp_code in (101, 111, 421, 422, 431, 442, 447, 452):
                # Most likely temporary, retry again (but pretty soon)
                try:
                    self.retry(
                        max_retries=5, countdown=2 ** (self.request.retries * 3)
                    )  # max is 2 ** (4*3) = 4096 seconds = 68 minutes
                except MaxRetriesExceededError:
                    if order:
                        order.log_action(
                            'eventyay.event.order.email.error',
                            data={
                                'subject': f'SMTP code {e.smtp_code}, max retries exceeded',
                                'message': e.smtp_error.decode()
                                if isinstance(e.smtp_error, bytes)
                                else str(e.smtp_error),
                                'recipient': '',
                                'invoices': [],
                            },
                        )
                    raise e

            logger.exception('Error sending email')
            if order:
                order.log_action(
                    'eventyay.event.order.email.error',
                    data={
                        'subject': f'SMTP code {e.smtp_code}',
                        'message': e.smtp_error.decode() if isinstance(e.smtp_error, bytes) else str(e.smtp_error),
                        'recipient': '',
                        'invoices': [],
                    },
                )

            raise SendMailException(f'Failed to send an email to {to}.')
        except smtplib.SMTPRecipientsRefused as e:
            smtp_codes = [a[0] for a in e.recipients.values()]

            if not any(c >= 500 for c in smtp_codes):
                # Not a permanent failure (mailbox full, service unavailable), retry later, but with large intervals
                try:
                    self.retry(
                        max_retries=5, countdown=2 ** (self.request.retries * 3) * 4
                    )  # max is 2 ** (4*3) * 4 = 16384 seconds = approx 4.5 hours
                except MaxRetriesExceededError:
                    # ignore and go on with logging the error
                    pass

            logger.exception('Error sending email')
            if order:
                message = []
                for e, val in e.recipients.items():
                    message.append(f'{e}: {val[0]} {val[1].decode()}')

                order.log_action(
                    'eventyay.event.order.email.error',
                    data={
                        'subject': 'SMTP error',
                        'message': '\n'.join(message),
                        'recipient': '',
                        'invoices': [],
                    },
                )

            bounce_code = smtp_codes[0] if smtp_codes else None
            if bounce_code in (554, 571):
                log_event('mail', 'mail.complaint', OUTCOME_FAILURE, error_code='policy_rejected', smtp_code=bounce_code, event_id=event.id if event else None, order_id=order.pk if order else None)
            else:
                log_event('mail', 'mail.bounce', OUTCOME_FAILURE, error_code='recipient_refused', smtp_code=bounce_code, event_id=event.id if event else None, order_id=order.pk if order else None)
            raise SendMailException(f'Failed to send an email to {to}.', already_logged=True)
        except Exception as e:
            if isinstance(
                e,
                (
                    smtplib.SMTPServerDisconnected,
                    smtplib.SMTPConnectError,
                    ssl.SSLError,
                    OSError,
                ),
            ):
                try:
                    self.retry(
                        max_retries=5, countdown=2 ** (self.request.retries * 3)
                    )  # max is 2 ** (4*3) = 4096 seconds = 68 minutes
                except MaxRetriesExceededError:
                    if order:
                        order.log_action(
                            'eventyay.event.order.email.error',
                            data={
                                'subject': 'Internal error',
                                'message': 'Max retries exceeded',
                                'recipient': '',
                                'invoices': [],
                            },
                        )
                    raise e
            if order:
                order.log_action(
                    'eventyay.event.order.email.error',
                    data={
                        'subject': 'Internal error',
                        'message': str(e),
                        'recipient': '',
                        'invoices': [],
                    },
                )
            logger.exception('Error sending email')
            raise SendMailException(f'Failed to send an email to {to}.')


def mail_send(*args, **kwargs):
    mail_send_task.apply_async(args=args, kwargs=kwargs)


def _stringify_mail_context(context: dict[str, Any] | None) -> dict[str, str]:
    """Coerce placeholder values to strings for ``str.format_map``."""
    if not context:
        return {}
    return {key: '' if value is None else str(value) for key, value in context.items()}


# Tiptap email chips look like:
#   <span class="tiptap-placeholder-chip" data-variable="order_qr">{order_qr}</span>
# ``format_map`` only replaces the ``{order_qr}`` text node. When chip text is
# missing braces (or was left unresolved), replace the whole span from context.
_DATA_VARIABLE_CHIP_RE = re.compile(
    r'<span\b([^>]*\bdata-variable=["\']([a-zA-Z][a-zA-Z0-9_]*)["\'][^>]*)>(.*?)</span>',
    re.IGNORECASE | re.DOTALL,
)


def expand_email_variable_chips(body: str, context: dict[str, str]) -> str:
    """Replace Tiptap ``data-variable`` chips with resolved context values.

    Runs after ``format_map`` so successfully expanded chips are unwrapped to
    their HTML content, and chips whose visible text never contained
    ``{placeholder}`` braces still resolve when the key is in ``context``.
    """
    if not body or not context:
        return body

    def replace_chip(match: re.Match) -> str:
        key = match.group(2)
        if key not in context:
            return match.group(0)
        value = context[key]
        # Skip empty / still-unresolved tolerant placeholders.
        if value == '' or value == f'{{{key}}}' or value == key:
            return match.group(0)
        return value

    return _DATA_VARIABLE_CHIP_RE.sub(replace_chip, body)


def _html_mail_context(context: dict[str, str]) -> dict[str, str]:
    """Adapt placeholder values for insertion into an editor (Tiptap) HTML body.

    Markdown values (``{orders}``) are compiled and HTML explicitly marked safe
    (QR codes, buttons) is kept. Everything else is escaped so values such as an
    attendee name render as text, with line breaks kept (``{payment_info}``).
    """
    result = {}
    for key, value in context.items():
        if key in MARKDOWN_PLACEHOLDERS:
            value = markdown_compile_email(value)
        elif not (isinstance(value, SafeString) and nh3.is_html(value)):
            value = linebreaksbr(escape(value))
        result[key] = value
    return result


def render_mail(template, context):
    if isinstance(template, LazyI18nString):
        body = str(template)
        if context:
            string_context = _stringify_mail_context(context)
            if is_tiptap_email_html(body):
                string_context = _html_mail_context(string_context)
            body = escape_stray_braces(body).format_map(TolerantDict(string_context))
            body = expand_email_variable_chips(body, string_context)
    else:
        tpl = get_template(template)
        body = tpl.render(context)
    return body


def replace_images_with_cid_paths(body_html: str) -> tuple[str, list[str]]:
    if not body_html:
        return body_html, []
    email = BeautifulSoup(body_html, 'lxml')
    cid_images = []
    for image in email.findAll('img'):
        original_image_src = image['src']

        try:
            cid_id = f'image_{cid_images.index(original_image_src)}'
        except ValueError:
            cid_images.append(original_image_src)
            cid_id = f'image_{len(cid_images) - 1}'

        image['src'] = f'cid:{cid_id}'

    return str(email), cid_images


def attach_cid_images(msg: SafeMIMEMultipart, cid_images: Sequence[str], verify_ssl: bool = True) -> int:
    attached_count = 0
    if cid_images and len(cid_images) > 0:
        msg.mixed_subtype = 'mixed'
        for key, image in enumerate(cid_images):
            cid = f'image_{key}'
            try:
                if mime_image := convert_image_to_cid(image, cid, verify_ssl):
                    msg.attach(mime_image)
                    attached_count += 1
            except (ValueError, IndexError, requests.RequestException, ssl.SSLError):
                logger.exception('ERROR attaching CID image %s[%s]', cid, image)
    return attached_count


def encoder_linelength(msg):
    """
    RFC1341 mandates that base64 encoded data may not be longer than 76 characters per line
    https://www.w3.org/Protocols/rfc1341/5_Content-Transfer-Encoding.html section 5.2
    """

    orig = msg.get_payload(decode=True).replace(b'\n', b'').replace(b'\r', b'')
    max_length = 76
    pieces = []
    for i in range(0, len(orig), max_length):
        chunk = orig[i : i + max_length]
        pieces.append(chunk)
    msg.set_payload(b'\r\n'.join(pieces))


# May raise:
# - ValueError (If image_src lacks ",")
# - IndexError (If regex failed)
# - requests.RequestException
# - ssl.SSLError
def convert_image_to_cid(image_src: str, cid_id: str, verify_ssl: bool = True) -> MIMEImage | None:
    if image_src.startswith('data:image/'):
        # Let ValueError bubble up here.
        image_type, image_content = image_src.split(',', 1)
        image_type = re.findall(r'data:image/(\w+);base64', image_type)[0]
        mime_image = MIMEImage(image_content, _subtype=image_type, _encoder=encoder_linelength)
        mime_image.add_header('Content-Transfer-Encoding', 'base64')
        guess_subtype = image_type
    elif image_src.startswith('data:'):
        logger.warning('Non-image MIME element %s[%s]', cid_id, image_src)
        return None
    else:
        image_src = normalize_image_url(image_src)

        path = urlparse(image_src).path
        guess_subtype = os.path.splitext(path)[1][1:]

        try:
            response = requests.get(image_src, verify=verify_ssl, timeout=15)
        except requests.RequestException:
            log_event('mail', 'connection.get', OUTCOME_FAILURE, error_code='request_error', backend='cid_image')
            return None
        if response.status_code >= 500:
            log_event(
                'mail',
                'connection.get',
                OUTCOME_FAILURE,
                error_code='http_error',
                status=response.status_code,
                backend='cid_image',
            )
            return None
        mime_image = MIMEImage(response.content, _subtype=guess_subtype)

    mime_image.add_header('Content-ID', f'<{cid_id}>')

    filename = f"{cid_id}.{guess_subtype}" if guess_subtype else cid_id
    mime_image.add_header('Content-Disposition', 'inline', filename=filename)

    return mime_image


def normalize_image_url(url: str) -> str:
    if '://' not in url:
        """
        If we see a relative URL in an email, we can't know if it is meant to be a media file
        or a static file, so we need to guess. If it is a static file included with the
        ``{% static %}`` template tag (as it should be), then ``STATIC_URL`` is already prepended.
        If ``STATIC_URL`` is absolute, then ``url`` should already be absolute and this
        function should not be triggered. Thus, if we see a relative URL and ``STATIC_URL``
        is absolute *or* ``url`` does not start with ``STATIC_URL``, we can be sure this
        is a media file (or a programmer error …).

        Constructing the URL of either a static file or a media file from settings is still
        not clean, since custom storage backends might very well use more complex approaches
        to build those URLs. However, this is good enough as a best-effort approach. Complex
        storage backends (such as cloud storages) will return absolute URLs anyways so this
        function is not needed in that case.
        """
        if '://' not in settings.STATIC_URL and url.startswith(settings.STATIC_URL):
            url = urljoin(settings.SITE_URL, url)
        else:
            url = urljoin(settings.MEDIA_URL, url)
    return url


def get_mail_backend(timeout=None):
    """
    Returns an email server connection, either by using the system-wide connection
    or by returning a custom one based on the system's settings.
    """
    from eventyay.base.email import CustomSMTPBackend, SendGridEmail
    from eventyay.base.gmail.resolver import get_gmail_mail_backend

    gs = GlobalSettingsObject()
    smtp_host = gs.settings.smtp_host
    smtp_port = gs.settings.smtp_port

    if gs.settings.email_vendor is not None:
        if gs.settings.email_vendor == 'gmail_api':
            backend = get_gmail_mail_backend(timeout=timeout)
            if backend:
                return backend
        if gs.settings.email_vendor == 'sendgrid':
            return SendGridEmail(api_key=gs.settings.send_grid_api_key)
        if smtp_reachable(smtp_host, smtp_port, timeout=timeout):
            return CustomSMTPBackend(
                host=smtp_host,
                port=smtp_port,
                username=gs.settings.smtp_username,
                password=gs.settings.smtp_password,
                use_tls=gs.settings.smtp_use_tls,
                use_ssl=gs.settings.smtp_use_ssl,
                fail_silently=False,
                timeout=timeout,
            )
        logger.warning('Global SMTP %s:%s is not reachable, falling back to system email backend', smtp_host, smtp_port)
    return get_connection(fail_silently=False, timeout=timeout)
