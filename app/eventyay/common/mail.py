import logging
from contextlib import suppress
from email.utils import formataddr
from smtplib import SMTPRecipientsRefused, SMTPResponseException, SMTPSenderRefused

from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.core.mail.backends.smtp import EmailBackend

from eventyay.base.models.event import Event
from eventyay.base.operational_logging import OUTCOME_FAILURE, OUTCOME_SUCCESS, log_event
from eventyay.celery_app import app
from eventyay.common.exceptions import SendMailException


logger = logging.getLogger(__name__)


class CustomSMTPBackend(EmailBackend):
    def test(self, from_addr):
        try:  # pragma: no cover
            self.open()
            self.connection.ehlo_or_helo_if_needed()
            (code, resp) = self.connection.mail(from_addr, [])
            if code != 250:
                logger.warning(f'Error testing mail settings, code {code}, resp: {resp}')
                raise SMTPSenderRefused(code, resp, sender=from_addr)
            (code, resp) = self.connection.rcpt('testdummy@pretalx.com')
            if code not in (250, 251):
                logger.warning(f'Error testing mail settings, code {code}, resp: {resp}')
                raise SMTPSenderRefused(code, resp, sender=from_addr)
        finally:
            self.close()


class TolerantDict(dict):
    def __missing__(self, key):
        """Don't fail when formatting strings with a dict with missing keys."""
        if isinstance(key, str) and '\\_' in key:
            clean_key = key.replace('\\_', '_')
            if clean_key in self:
                return super().__getitem__(clean_key)
        return key


DEBUG_DOMAINS = [
    'localhost',
    'example.org',
    'example.com',
]


RETRY_ERRNOS = (101, 111)
RETRY_SMTP_CODES = (421, 422, 431, 442, 447, 451, 452)


def send_mail_now(
    to: list,
    subject: str,
    body: str,
    html: str,
    reply_to: list = None,
    event: int = None,
    cc: list = None,
    bcc: list = None,
    headers: dict = None,
    attachments: list = None,
    sensitive: bool = False,
):
    """Hands an email to the configured backend and waits for the result.

    :raises SendMailException: when the backend could not accept the message.
    """
    if isinstance(to, str):
        to = [to]
    to = [addr for addr in to if addr]

    if not settings.DEBUG and settings.EMAIL_BACKEND != 'django.core.mail.backends.locmem.EmailBackend':
        # We don't want to send emails to localhost or example.org in production,
        # but we'll allow it in development setups for easier testing.
        # However, we do want to "send" mails in test environments where they go
        # to the django test outbox.
        to = [addr for addr in to if not any([addr.endswith(domain) for domain in DEBUG_DOMAINS])]
    if not to:
        return False
    if isinstance(reply_to, str):
        addrs = [addr.strip() for addr in reply_to.split(',') if addr.strip()]
        reply_to = addrs if addrs else None
    elif reply_to is not None:
        reply_to = [addr for addr in reply_to if addr] or None

    if sensitive:
        # Sensitive single-recipient reminders must never copy CC/BCC recipients
        # (including event default BCC), preserving recipient privacy and ensuring
        # backend send_messages() == 1 corresponds solely to the intended recipient.
        cc = None
        bcc = None

    if event:
        event = Event.objects.get(pk=event)
        backend = event.get_mail_backend()

        sender = event.settings.mail_from or settings.DEFAULT_FROM_EMAIL

        if reply_to is None:
            reply_to = get_reply_to_address(event, sender_email=sender)

        if isinstance(reply_to, str):
            reply_to = [formataddr((str(event.name), reply_to))]
        reply_to = reply_to or []

        if not sensitive:
            effective_bcc = [addr for addr in (bcc or []) if addr and addr.strip()]
            if not effective_bcc and event.settings.mail_bcc:
                effective_bcc = [addr.strip() for addr in event.settings.mail_bcc.split(',') if addr.strip()]
            bcc = effective_bcc or None

        sender = formataddr((str(event.name), sender or settings.DEFAULT_FROM_EMAIL))

    else:
        # Mail without an event (e.g. admin messages) uses the mail server and sender address from the
        # admin global settings, like the other platform emails do.
        from eventyay.base.services.mail import get_mail_backend
        from eventyay.base.settings import GlobalSettingsObject

        sender = formataddr(('eventyay', GlobalSettingsObject().settings.mail_from or settings.DEFAULT_FROM_EMAIL))
        backend = get_mail_backend()

    email = EmailMultiAlternatives(
        subject,
        body,
        sender,
        to=to,
        cc=cc,
        bcc=bcc,
        headers=headers or {},
        reply_to=reply_to,
    )
    if html is not None:
        import css_inline

        inliner = css_inline.CSSInliner(style_tags='inline', keep_uninlined_css='none')
        body_html = inliner.inline(html)

        email.attach_alternative(body_html, 'text/html')

    if attachments:
        for attachment in attachments:
            with suppress(Exception):
                email.attach(
                    attachment['name'],
                    attachment['content'],
                    attachment['content_type'],
                )

    try:
        sent_count = backend.send_messages([email])
        if not sent_count:
            log_event(
                'mail',
                'mail.send',
                OUTCOME_FAILURE,
                error_code='zero_sent',
                event_id=event.pk if event else None,
                mail_type='talk',
            )
            raise SendMailException('Mail backend did not send any message.', already_logged=True)
        log_event('mail', 'mail.send', OUTCOME_SUCCESS, event_id=event.pk if event else None, mail_type='talk')
        return True
    except SendMailException:
        raise
    except SMTPRecipientsRefused as exception:
        smtp_codes = [item[0] for item in exception.recipients.values()]
        bounce_code = smtp_codes[0] if smtp_codes else None
        if sensitive:
            logger.error('Error sending email to [REDACTED]: %s', type(exception).__name__)
        else:
            logger.exception('Error sending email to %s', to)
        if bounce_code in (554, 571):
            log_event(
                'mail',
                'mail.complaint',
                OUTCOME_FAILURE,
                error_code='policy_rejected',
                smtp_code=bounce_code,
                event_id=event.pk if event else None,
            )
        else:
            log_event(
                'mail',
                'mail.bounce',
                OUTCOME_FAILURE,
                error_code='recipient_refused',
                smtp_code=bounce_code,
                event_id=event.pk if event else None,
            )
        if sensitive:
            raise SendMailException(
                f'Failed to send an email: {type(exception).__name__}',
                smtp_code=bounce_code,
                already_logged=True,
            ) from None
        raise SendMailException(f'Failed to send an email to {to}: {exception}', already_logged=True) from exception
    except SMTPResponseException as exception:
        if sensitive:
            logger.error('Error sending email to [REDACTED]: %s', type(exception).__name__)
        else:
            logger.exception('Error sending email to %s', to)
        if exception.smtp_code in (554, 571):
            log_event(
                'mail',
                'mail.complaint',
                OUTCOME_FAILURE,
                error_code='policy_rejected',
                smtp_code=exception.smtp_code,
                event_id=event.pk if event else None,
            )
            if sensitive:
                raise SendMailException(
                    f'Failed to send an email: {type(exception).__name__}',
                    smtp_code=exception.smtp_code,
                    already_logged=True,
                ) from None
            raise SendMailException(f'Failed to send an email to {to}: {exception}', already_logged=True) from exception
        if exception.smtp_code >= 500:
            log_event(
                'mail',
                'mail.bounce',
                OUTCOME_FAILURE,
                error_code='recipient_refused',
                smtp_code=exception.smtp_code,
                event_id=event.pk if event else None,
            )
            if sensitive:
                raise SendMailException(
                    f'Failed to send an email: {type(exception).__name__}',
                    smtp_code=exception.smtp_code,
                    already_logged=True,
                ) from None
            raise SendMailException(f'Failed to send an email to {to}: {exception}', already_logged=True) from exception
        if sensitive:
            raise SendMailException(
                f'Failed to send an email: {type(exception).__name__}',
                smtp_code=exception.smtp_code,
            ) from None
        raise SendMailException(f'Failed to send an email to {to}: {exception}') from exception
    except OSError as exception:
        if sensitive:
            logger.error('Error sending email to [REDACTED]: %s', type(exception).__name__)
            raise SendMailException(
                f'Failed to send an email: {type(exception).__name__}',
                errno=getattr(exception, 'errno', None),
                already_logged=True,
            ) from None
        logger.exception('Error sending email to %s', to)
        raise SendMailException(f'Failed to send an email to {to}: {exception}') from exception
    except Exception as exception:
        if sensitive:
            logger.error('Error sending email to [REDACTED]: %s', type(exception).__name__)
            raise SendMailException(
                f'Failed to send an email: {type(exception).__name__}',
                errno=getattr(exception, 'errno', None),
                already_logged=True,
            ) from None
        logger.exception('Error sending email to %s', to)
        raise SendMailException(f'Failed to send an email to {to}: {exception}') from exception


@app.task(bind=True, name='pretalx.common.send_mail')
def mail_send_task(
    self,
    to: list,
    subject: str,
    body: str,
    html: str,
    reply_to: list = None,
    event: int = None,
    cc: list = None,
    bcc: list = None,
    headers: dict = None,
    attachments: list = None,
):
    try:
        send_mail_now(
            to=to,
            subject=subject,
            body=body,
            html=html,
            reply_to=reply_to,
            event=event,
            cc=cc,
            bcc=bcc,
            headers=headers,
            attachments=attachments,
        )
    except SendMailException as exception:  # pragma: no cover
        # Retry on external problems: Connection issues (101, 111), timeouts (421), filled-up mailboxes (422),
        # out of memory (431), network issues (442), another timeout (447), or too many mails sent (452)
        cause = exception.__cause__
        if (isinstance(cause, SMTPResponseException) and cause.smtp_code in RETRY_SMTP_CODES) or (
            isinstance(cause, OSError) and cause.errno in RETRY_ERRNOS
        ):
            self.retry(max_retries=5, countdown=2 ** (self.request.retries * 2))
        raise


def get_reply_to_address(
    event,
    *,
    override=None,
    template=None,
    sender_email=None
):
    """
    Resolve Reply-To with unified precedence:
    override
    → template.reply_to
    → event.settings.mail_reply_to  (canonical common setting for both Tickets and Talks)
    → organizer.settings.contact_mail  (fallback to organizer-level contact address)
    → None
    """
    if override is not None:
        return override

    if template and hasattr(template, 'reply_to') and template.reply_to:
        return template.reply_to

    if event.settings.get('mail_reply_to'):
        return event.settings.mail_reply_to

    use_default_sender = not event.settings.smtp_use_custom
    if use_default_sender and sender_email == settings.DEFAULT_FROM_EMAIL:
        if event.email:
            return event.email
        contact_mail = event.organizer.settings.get('contact_mail')
        if contact_mail:
            return contact_mail

    return None
