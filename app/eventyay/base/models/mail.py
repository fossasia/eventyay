import functools
import logging
from collections import defaultdict
from copy import deepcopy
from importlib import import_module

import rules
from django.conf import settings
from django.db import models, transaction
from django.template.loader import get_template
from django.utils.functional import cached_property
from django.utils.timezone import now
from django.utils.translation import gettext_lazy as _
from django.utils.translation import override, pgettext_lazy
from i18nfield.fields import I18nCharField, I18nTextField

from eventyay.base.operational_logging import OUTCOME_FAILURE, OUTCOME_SUCCESS, log_event
from eventyay.common.exceptions import SendMailException
from eventyay.common.mail import get_reply_to_address
from eventyay.common.urls import EventUrls
from eventyay.helpers.i18n import is_rtl
from eventyay.helpers.placeholders import escape_stray_braces
from eventyay.mail.context import get_available_placeholders, get_mail_context, get_used_placeholders
from eventyay.mail.placeholders import SimpleFunctionalMailTextPlaceholder
from eventyay.mail.signals import queuedmail_post_send, queuedmail_pre_send
from eventyay.talk_rules.submission import orga_can_change_submissions

from .mixins import PretalxModel


logger = logging.getLogger(__name__)


_missing_placeholder_warning_seen = {}


def _should_warn_missing_placeholders(template_pk, missing) -> bool:
    """Returns True once per unique (template_pk, missing) combination,
    bounded to 128 entries so long-running workers don't leak memory."""
    key = (template_pk, missing)
    if key in _missing_placeholder_warning_seen:
        return False

    _missing_placeholder_warning_seen[key] = None
    if len(_missing_placeholder_warning_seen) > 128:
        _missing_placeholder_warning_seen.pop(next(iter(_missing_placeholder_warning_seen)))
    return True


def get_prefixed_subject(event, subject):
    prefix = (
        event.settings.get('mail_prefix')
        or event.mail_settings.get('subject_prefix', '')
    )
    if not prefix:
        return subject
    if not (prefix.startswith('[') and prefix.endswith(']')):
        prefix = f'[{prefix}]'
    if subject.startswith(prefix):
        return subject
    return f'{prefix} {subject}'


class MailTemplateRoles(models.TextChoices):
    NEW_SUBMISSION = 'submission.new', _('Acknowledge proposal submission')
    NEW_SUBMISSION_INTERNAL = 'submission.new.internal', _('New proposal (organiser notification)')
    SUBMISSION_WITHDRAWN = 'submission.withdrawn', _('Talk withdrawn (organiser notification)')
    SUBMISSION_ACCEPT = 'submission.state.accepted', _('Proposal accepted')
    SUBMISSION_REJECT = 'submission.state.rejected', _('Proposal rejected')
    NEW_SPEAKER_INVITE = 'speaker.invite', _('Add a speaker to a proposal (new account)')
    EXISTING_SPEAKER_INVITE = 'speaker.invite.existing', _('Add a speaker to a proposal (existing account)')
    QUESTION_REMINDER = 'question.reminder', _('Custom fields reminder')
    NEW_SCHEDULE = 'schedule.new', _('New schedule published')
    SPEAKER_VOUCHER = 'speaker.voucher', _('Speaker voucher')
    EVENT_CREATED = 'event.created', _('Event created (organiser notification)')
    CFP_CLOSED = 'event.cfp.closed', _('CfP closed (organiser notification)')
    EVENT_OVER = 'event.over', _('Event over (organiser notification)')


PLACEHOLDER_KWARGS = {
    MailTemplateRoles.NEW_SUBMISSION: ['submission', 'event', 'user', 'slot'],
    MailTemplateRoles.NEW_SUBMISSION_INTERNAL: ['submission', 'event'],
    MailTemplateRoles.SUBMISSION_WITHDRAWN: ['submission', 'event', 'user'],
    MailTemplateRoles.SUBMISSION_ACCEPT: ['submission', 'event', 'user'],
    MailTemplateRoles.SUBMISSION_REJECT: ['submission', 'event', 'user'],
    MailTemplateRoles.NEW_SPEAKER_INVITE: ['submission', 'event', 'user'],
    MailTemplateRoles.EXISTING_SPEAKER_INVITE: ['submission', 'event', 'user'],
    MailTemplateRoles.QUESTION_REMINDER: ['event', 'user'],
    MailTemplateRoles.NEW_SCHEDULE: ['event', 'user'],
    MailTemplateRoles.SPEAKER_VOUCHER: ['event', 'user'],
    MailTemplateRoles.EVENT_CREATED: ['event'],
    MailTemplateRoles.CFP_CLOSED: ['event'],
    MailTemplateRoles.EVENT_OVER: ['event'],
}


def _withdraw_orga_placeholders():
    return {
        'speaker': SimpleFunctionalMailTextPlaceholder(
            'speaker',
            ['submission', 'user'],
            lambda submission, user: submission.speaker_event_name(user),
            'Jane Smith',
            _('The speaker who withdrew'),
        ),
        'state': SimpleFunctionalMailTextPlaceholder(
            'state',
            [],
            None,
            _('confirmed'),
            _('Proposal state when withdrawn (submitted, accepted, or confirmed)'),
            is_visible=False,
        ),
        'title': SimpleFunctionalMailTextPlaceholder(
            'title',
            ['submission'],
            lambda submission: submission.title,
            _('This Is a Proposal Title'),
            _('The session title'),
        ),
        'session_link': SimpleFunctionalMailTextPlaceholder(
            'session_link',
            ['submission'],
            lambda submission: submission.orga_urls.base.full(),
            'https://eventyay.example.com/orga/event/org/event/submissions/AB12/',
            _('Link to the organizer session page'),
        ),
        'schedule_link': SimpleFunctionalMailTextPlaceholder(
            'schedule_link',
            ['event'],
            lambda event: event.orga_urls.schedule.full(),
            'https://eventyay.example.com/orga/event/org/event/schedule/',
            _('Link to the organizer schedule page'),
        ),
        'schedule_paragraph': SimpleFunctionalMailTextPlaceholder(
            'schedule_paragraph',
            [],
            None,
            '',
            _('Paragraph about releasing a new schedule version; empty when not in the public schedule'),
            is_visible=False,
        ),
        'other_speakers_line': SimpleFunctionalMailTextPlaceholder(
            'other_speakers_line',
            [],
            None,
            '',
            _('Line listing remaining speakers; empty for a sole speaker'),
            is_visible=False,
        ),
    }


def _orga_lifecycle_placeholders():
    url_map = {
        'event_dashboard': ('base', 'https://eventyay.example.com/orga/event/org/event/'),
        'event_submissions': ('submissions', 'https://eventyay.example.com/orga/event/org/event/submissions/'),
        'event_schedule': ('schedule', 'https://eventyay.example.com/orga/event/org/event/schedule/'),
        'event_review': ('reviews', 'https://eventyay.example.com/orga/event/org/event/reviews/'),
        'event_team': ('team_settings', 'https://eventyay.example.com/orga/event/org/event/settings/team/'),
    }
    result = {}
    for key, (attr, sample) in url_map.items():
        result[key] = SimpleFunctionalMailTextPlaceholder(
            key,
            ['event'],
            lambda event, _attr=attr: getattr(event.orga_urls, _attr).full(),
            sample,
            is_visible=False,
        )
    for key in ('submission_count', 'talk_count', 'review_count', 'schedule_count', 'mail_count'):
        result[key] = SimpleFunctionalMailTextPlaceholder(
            key,
            [],
            None,
            '0',
            is_visible=False,
        )
    return result


class MailTemplate(PretalxModel):
    """MailTemplates can be used to create.

    :class:`~pretalx.mail.models.QueuedMail` objects.

    The process does not come with variable substitution except for
    special cases, for now.
    """

    log_prefix = 'eventyay.mail_template'

    event = models.ForeignKey(
        to='Event',
        on_delete=models.PROTECT,
        related_name='mail_templates',
    )
    role = models.CharField(
        choices=MailTemplateRoles.choices,
        max_length=30,
        null=True,
        default=None,
        editable=False,
    )
    internal_name = models.CharField(
        max_length=200,
        blank=True,
        default='',
        # db_default keeps a PostgreSQL column default in place, so workers
        # still running the previous release can insert rows without this
        # column while the migration is rolling out.
        db_default='',
        verbose_name=_('Name'),
        help_text=_('Only visible to organizers. Not sent in the email.'),
    )
    subject = I18nCharField(
        max_length=200,
        verbose_name=pgettext_lazy('email subject', 'Subject'),
    )
    text = I18nTextField(
        verbose_name=_('Text'),
    )
    reply_to = models.CharField(
        max_length=200,
        blank=True,
        null=True,
        verbose_name=_('Reply-To'),
        help_text=_('Change the Reply-To address if you do not want to use the default organiser address'),
    )
    bcc = models.CharField(
        max_length=1000,
        blank=True,
        null=True,
        verbose_name=_('BCC'),
        help_text=_(
            'Enter comma separated addresses. Will receive a blind copy of every mail sent from this template. '
            'This may be a LOT!'
        ),
    )
    # Auto-created templates are created when mass emails are sent out. They are only used to re-create similar
    # emails, and are never shown in a list of email templates or anywhere else.
    is_auto_created = models.BooleanField(default=False)

    class Meta:
        unique_together = (('event', 'role'),)
        rules_permissions = {
            'list': orga_can_change_submissions,
            'view': orga_can_change_submissions,
            'create': orga_can_change_submissions,
            'update': orga_can_change_submissions,
            'delete': orga_can_change_submissions,
        }

    class urls(EventUrls):
        """URL patterns for mail template views."""
        base = edit = '{self.event.orga_urls.mail_templates}{self.pk}/'
        delete = '{base}delete/'

    def __str__(self):
        """Help with debugging."""
        return f'MailTemplate(event={self.event.slug}, subject={self.subject})'

    def save(self, *args, **kwargs):
        """Normalise the organiser-set name before it reaches the database.

        Every writer passes through here - the orga form, the API serializer,
        and any later caller - so the list, the edit title and a later ``GET``
        all read back the same value. Normalising at render time instead left
        ``'   '`` and ``'  Visa letter  '`` sitting in the column.
        """
        if self.role:
            # Default templates are named after their role everywhere they are
            # shown, and MailTemplateForm does not offer the input at all, so a
            # stored name would be invisible and unclearable. The API accepts
            # one, so drop it here rather than keep a value nobody can see.
            self.internal_name = ''
        else:
            self.internal_name = (self.internal_name or '').strip()
        super().save(*args, **kwargs)

    @property
    def display_name(self):
        """The organiser-facing label for this template.

        Templates with a role are named after their role. Custom templates use
        the organiser-supplied name, falling back to a generic label when the
        optional name is empty, as it is for every template created before the
        name field existed.
        """
        if self.role:
            return str(self.get_role_display())
        return self.internal_name or str(_('Custom Mail'))

    @property
    def log_parent(self):
        return self.event

    def to_mail(
        self,
        user,
        event,
        locale: str = None,
        context: dict = None,
        context_kwargs: dict = None,
        skip_queue: bool = False,
        commit: bool = True,
        allow_empty_address: bool = False,
        submissions: list = None,
        attachments: list = False,
        is_system_notice: bool = False,
    ):
        """Creates a :class:`~pretalx.mail.models.QueuedMail` object from a
        MailTemplate.

        :param user: Either a :class:`~pretalx.person.models.user.User` or an
            email address as a string.
        :param submissions: A list of submissions to which this email belongs.
            This is handled as an addition to any `submission` object present
            in ``context_kwargs``.
        :param event: The event to which this email belongs. May be ``None``.
        :param locale: The locale will be set via the event and the recipient,
            but can be overridden with this parameter.
        :param context: Context to be used when rendering the template. Merged with
            all context available via get_mail_context.
        :param context_kwargs: Passed to get_mail_context to retrieve the correct
            context when rendering the template.
        :param skip_queue: Send directly. If combined with commit=False, this will
            remove any logging and traces.
        :param commit: Set ``False`` to return an unsaved object.
        """
        from eventyay.base.models import User

        if isinstance(user, str):
            address = user
            users = None
        elif isinstance(user, User):
            address = None
            users = [user]
            locale = locale or user.locale
        elif not user and allow_empty_address:
            address = None
            users = None
        else:
            raise TypeError('First argument to to_mail must be a string or a User, not ' + str(type(user)))
        if users and not commit:
            addresses = [
                email for user in users if (email := (user.email or '').strip())
            ]
            if not addresses:
                if skip_queue:
                    raise SendMailException(
                        'Cannot create mail without at least one valid recipient email address.',
                        already_logged=True,
                    )
                address = None
            else:
                address = ','.join(addresses)
            users = None
        event = event or self.event

        with override(locale):
            context_kwargs = context_kwargs or {}
            context_kwargs['event'] = event
            default_context = get_mail_context(**context_kwargs)
            # Role-specific placeholders are declared on the template itself, not via
            # talk_register_mail_placeholders, so render the callable ones here too.
            role_placeholders = self.valid_placeholders if self.event_id else {}
            for identifier, placeholder in role_placeholders.items():
                if identifier in default_context or not callable(getattr(placeholder, '_func', None)):
                    continue
                if all(required in context_kwargs for required in placeholder.required_context):
                    default_context[identifier] = placeholder.render(context_kwargs)
            default_context.update(context or {})
            context = default_context
            used = get_used_placeholders(self.subject) | get_used_placeholders(self.text)
            missing = used - set(context.keys())
            if missing and _should_warn_missing_placeholders(self.pk, frozenset(missing)):
                log_event('mail', 'mail.template.render', OUTCOME_FAILURE, error_code='missing_placeholders', event_id=event.pk if event else None, object_id=self.pk)
                logger.warning('Mail template (pk=%s, role=%s) uses placeholders not available in this context', self.pk, self.role)
            try:
                rich_text = import_module('eventyay.base.templatetags.rich_text')
                subject = escape_stray_braces(str(self.subject)).format_map(defaultdict(str, context))
                text = escape_stray_braces(str(self.text)).format_map(defaultdict(str, context))
                text = rich_text.unwrap_resolved_email_chips(text)
            except (KeyError, IndexError, ValueError):
                log_event('mail', 'mail.template.render', OUTCOME_FAILURE, error_code='render_error', event_id=event.pk if event else None, object_id=self.pk)
                raise SendMailException('Experienced error when rendering email text.', already_logged=True)

            if len(subject) > 200:
                subject = subject[:198] + '…'

            sender = event.settings.get('mail_from') if event else settings.DEFAULT_FROM_EMAIL
            sender = sender or settings.DEFAULT_FROM_EMAIL

            resolved_reply_to = (
                get_reply_to_address(event, template=self, sender_email=sender)
                if event
                else self.reply_to
            )

            mail = QueuedMail(
                event=event,
                template=self,
                to=address,
                reply_to=resolved_reply_to,
                bcc=self.bcc,
                subject=subject,
                text=text,
                locale=locale,
                attachments=attachments,
                is_system_notice=is_system_notice,
            )
            if commit:
                mail.save()
                log_event('mail', 'mail.enqueue', OUTCOME_SUCCESS, event_id=event.pk if event else None, object_id=mail.pk, mail_type=self.role)
                submissions = set(submissions or [])
                if submission := context_kwargs.get('submission'):
                    submissions.add(submission)
                if submissions:
                    mail.submissions.set(submissions)
                if users:
                    mail.to_users.set(users)
            if skip_queue:
                mail.send()
        return mail

    to_mail.alters_data = True

    @cached_property
    def valid_placeholders(self):
        placeholders = {}
        if self.role == MailTemplateRoles.QUESTION_REMINDER:
            placeholders['questions'] = SimpleFunctionalMailTextPlaceholder(
                'questions',
                ['user'],
                None,
                _('- First missing field\n- Second missing field'),
                _('The list of custom fields that the user has not responded to, as bullet points'),
            )
            placeholders['url'] = SimpleFunctionalMailTextPlaceholder(
                'url',
                ['event', 'user'],
                None,
                'https://eventyay.example.com/org/democon/me/submissions/',
                is_visible=False,
            )
        elif self.role == MailTemplateRoles.NEW_SPEAKER_INVITE:
            placeholders['invitation_link'] = SimpleFunctionalMailTextPlaceholder(
                'invitation_link',
                ['event', 'user'],
                None,
                'https://eventyay.example.com/org/democon/invite/123abc/',
            )
        elif self.role == MailTemplateRoles.NEW_SUBMISSION_INTERNAL:
            placeholders['orga_url'] = SimpleFunctionalMailTextPlaceholder(
                'orga_url',
                ['submission'],
                lambda submission: submission.orga_urls.base.full(),
                'https://eventyay.example.com/orga/event/org/democon/submissions/124ABCD/',
            )
        elif self.role == MailTemplateRoles.NEW_SUBMISSION:
            placeholders['full_submission_content'] = SimpleFunctionalMailTextPlaceholder(
                'full_submission_content',
                [],
                None,
                _('The proposal details'),
                _('The full proposal content'),
            )
        elif self.role == MailTemplateRoles.SUBMISSION_WITHDRAWN:
            placeholders.update(_withdraw_orga_placeholders())
        elif self.role == MailTemplateRoles.EVENT_CREATED:
            placeholders.update(_orga_lifecycle_placeholders())
        elif self.role in (MailTemplateRoles.CFP_CLOSED, MailTemplateRoles.EVENT_OVER):
            placeholders.update(_orga_lifecycle_placeholders())
        elif self.role == MailTemplateRoles.SPEAKER_VOUCHER:
            placeholders['voucher_code'] = SimpleFunctionalMailTextPlaceholder(
                'voucher_code',
                ['event', 'user'],
                None,
                'SPEAKER-EXAMPLE',
                _('The unique ticket voucher code for this speaker'),
            )
            placeholders['voucher_url'] = SimpleFunctionalMailTextPlaceholder(
                'voucher_url',
                ['event', 'user'],
                None,
                'https://eventyay.example.com/org/democon/redeem/?voucher=SPEAKER-EXAMPLE',
                _('Link to the ticket shop with this voucher applied'),
            )

        kwargs = ['event', 'user', 'submission', 'slot']
        if self.role:
            kwargs = PLACEHOLDER_KWARGS[self.role]
        placeholders |= get_available_placeholders(event=self.event, kwargs=kwargs)
        return placeholders


@rules.predicate
def can_edit_mail(user, obj):
    return getattr(obj, 'sent', False) is None


class QueuedMail(PretalxModel):
    """Emails in pretalx are rarely sent directly, hence the name QueuedMail.

    This mechanism allows organisers to make sure they send out the right
    content, and to include personal changes in emails.

    :param sent: ``None`` if the mail has not been sent yet.
    :param to_users: All known users to whom this email is addressed.
    :param to: A comma-separated list of email addresses to whom this email
        is addressed. Does not contain any email addresses known to belong
        to users.
    """

    event = models.ForeignKey(
        to='Event',
        on_delete=models.PROTECT,
        related_name='queued_mails',
        null=True,
        blank=True,
    )
    template = models.ForeignKey(
        to=MailTemplate,
        related_name='mails',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
    )
    to = models.CharField(
        max_length=1000,
        verbose_name=_('To'),
        help_text=_('One email address or several addresses separated by commas.'),
        null=True,
        blank=True,
    )
    to_users = models.ManyToManyField(
        to='User',
        related_name='mails',
    )
    reply_to = models.CharField(
        max_length=1000,
        null=True,
        blank=True,
        verbose_name=_('Reply-To'),
        help_text=_('By default, the organizer email is used as Reply-To when the platform sender is used. With a custom sender, replies go to the sender address unless overridden here.'),
    )
    cc = models.CharField(
        max_length=1000,
        null=True,
        blank=True,
        verbose_name=_('CC'),
        help_text=_('One email address or several addresses separated by commas.'),
    )
    bcc = models.CharField(
        max_length=1000,
        null=True,
        blank=True,
        verbose_name=_('BCC'),
        help_text=_('One email address or several addresses separated by commas.'),
    )
    subject = models.CharField(max_length=200, verbose_name=pgettext_lazy('email subject', 'Subject'))
    text = models.TextField(verbose_name=_('Text'))
    # The rich source and its legacy text stay paired across mixed-version writes.
    outbox_body = models.JSONField(null=True, blank=True, editable=False)
    sent = models.DateTimeField(null=True, blank=True, verbose_name=_('Sent at'))
    is_draft = models.BooleanField(
        default=False,
        verbose_name=_('Draft'),
        help_text=_('Drafts are kept out of the outbox and are never sent until they are moved there.'),
    )
    is_system_notice = models.BooleanField(
        default=False,
        db_default=False,
        verbose_name=_('System notice'),
        help_text=_('Organizer system notices are stored and delivered but hidden from Sent and Outbox.'),
    )
    scheduled_at = models.DateTimeField(
        null=True,
        blank=True,
        db_index=True,
        verbose_name=_('Scheduled for'),
        help_text=_('If set, the email will be sent at this time instead of immediately.'),
    )
    locale = models.CharField(max_length=32, null=True, blank=True)
    attachments = models.JSONField(default=None, null=True, blank=True)
    submissions = models.ManyToManyField(
        to='Submission',
        related_name='mails',
    )

    class Meta:
        rules_permissions = {
            'list': orga_can_change_submissions,
            'view': orga_can_change_submissions,
            'create': orga_can_change_submissions,
            'update': can_edit_mail & orga_can_change_submissions,
            'delete': orga_can_change_submissions,
            'send': orga_can_change_submissions,
        }

    class urls(EventUrls):
        """URL patterns for queued mail views."""
        base = edit = '{self.event.orga_urls.mail}{self.pk}/'
        delete = '{base}delete'
        send = '{base}send'
        to_outbox = '{base}to-outbox'
        copy = '{base}copy'

    def __str__(self):
        """Help with debugging."""
        sent = self.sent.isoformat() if self.sent else None
        return f'OutboxMail(to={self.to}, subject={self.subject}, sent={sent})'

    @property
    def body_source(self) -> str:
        # Older versions and integrations can still edit text directly.
        if isinstance(self.outbox_body, dict):
            text = self.outbox_body.get('text')
            source = self.outbox_body.get('source')
            if isinstance(text, str) and isinstance(source, str) and text == self.text:
                return source
        return self.text

    def make_html(self):
        rich_text = import_module('eventyay.base.templatetags.rich_text')

        event = getattr(self, 'event', None)
        sig = None
        if event:
            sig = (
                str(event.settings.get('mail_text_signature') or '')
                or event.mail_settings.get('signature', '')
            )
            if sig and sig.strip().startswith('-- '):
                sig = sig.strip()[3:].strip()
        body_md = rich_text.compile_email_body(self.body_source, preserve_legacy_structure=True)
        testmode_banner = None
        if event:
            if event.private_testmode_talks_enabled:
                testmode_banner = _(
                    'The talks feature is in test mode, only team member administrators and invited speaker '
                    'can view this page.'
                )
            elif event.settings.get('talks_testmode', False, as_type=bool):
                testmode_banner = _(
                    'Talk pages are currently in test mode. Please do not treat schedules or submissions as final, '
                    'as they may change or be removed without notice.'
                )

        talks_in_testmode = bool(testmode_banner)
        html_context = {
            'body': body_md,
            'event': event,
            'color': (event.visible_primary_color if event else '') or settings.DEFAULT_EVENT_PRIMARY_COLOR,
            'locale': self.locale,
            'rtl': is_rtl(self.locale),
            'subject': self.subject,
            'signature': sig,
            'talks_in_testmode': talks_in_testmode,
            'testmode_banner': testmode_banner,
        }
        return get_template('mail/mailwrapper.html').render(html_context)

    def make_text(self):
        rich_text = import_module('eventyay.base.templatetags.rich_text')

        event = getattr(self, 'event', None)
        sig = None
        if event:
            sig = (
                str(event.settings.get('mail_text_signature') or '')
                or event.mail_settings.get('signature', '')
            ) or None
        text = self.text
        if self.body_source == text and rich_text.is_tiptap_email_html(text):
            text = rich_text.email_html_to_plain_text(text, preserve_legacy_structure=True)
        if event:
            banner_text = None
            if event.private_testmode_talks_enabled:
                banner_text = _(
                    'The talks feature is in test mode, only team member administrators and invited speaker '
                    'can view this page.'
                )
            elif event.settings.get('talks_testmode', False, as_type=bool):
                banner_text = _(
                    'Talk pages are currently in test mode. Please do not treat schedules or submissions as final, '
                    'as they may change or be removed without notice.'
                )
            if banner_text:
                text = f'[{banner_text}]\n\n{text}'
        if not sig:
            return text
        if not sig.strip().startswith('-- '):
            sig = f'-- \n{sig}'
        return f'{text}\n{sig}'

    @cached_property
    def prefixed_subject(self):
        event = getattr(self, 'event', None)
        if not event:
            return self.subject
        return get_prefixed_subject(event, self.subject)

    @transaction.atomic
    def send(self, requestor=None, orga: bool = True, synchronous: bool = False):
        """Sends an email.

        :param requestor: The user issuing the command. Used for logging.
        :type requestor: :class:`~pretalx.person.models.user.User`
        :param orga: Was this email sent as by a privileged user?
        :param synchronous: Hand the email to the mail backend right away
            instead of queueing it, so that delivery problems surface here.
        :raises SendMailException: when ``synchronous`` is set and the mail
            backend rejected the message.
        """
        if self.sent:
            raise Exception(_('This mail has been sent already. It cannot be sent again.'))

        if self.pk:
            # Another request may have sent this row since this instance was
            # loaded (e.g. the outbox while a composer is still dispatching).
            # Lock the row and re-check so it can only be dispatched once.
            sent = QueuedMail.objects.select_for_update().filter(pk=self.pk).values_list('sent', flat=True).first()
            if sent is not None:
                self.sent = sent
                return

        if self.scheduled_at and self.scheduled_at > now():
            raise SendMailException(_('This mail is scheduled for the future and cannot be sent yet.'), already_logged=True)

        has_event = getattr(self, 'event', None)

        to = self.to.split(',') if self.to else []
        if self.id:
            to += [user.email for user in self.to_users.all()]
            if has_event:
                queuedmail_pre_send.send_robust(
                    sender=self.event,
                    mail=self,
                )

        if self.sent is not None:
            # The pre_send signal must have handled the sending already,
            # so there is nothing left for us to do.
            return

        from eventyay.common.mail import mail_send_task, send_mail_now

        text = self.make_text()
        body_html = self.make_html()
        mail_kwargs = {
            'to': to,
            'subject': self.prefixed_subject,
            'body': text,
            'html': body_html,
            'reply_to': (self.reply_to or '').split(','),
            'event': self.event.pk if has_event else None,
            'cc': (self.cc or '').split(','),
            'bcc': (self.bcc or '').split(','),
            'attachments': self.attachments,
        }
        if synchronous:
            send_mail_now(**mail_kwargs)
        else:
            mail_send_task.apply_async(kwargs=mail_kwargs, ignore_result=True)
        log_event('mail', 'mail.outbox', OUTCOME_SUCCESS, event_id=self.event.pk if has_event else None, object_id=self.pk, recipient_count=len(to))
        self.sent = now()

        if self.pk:
            self.log_action(
                'eventyay.mail.sent',
                person=requestor,
                orga=orga,
                data={'to_user_ids': [user.pk for user in self.to_users.all()]},
            )
            self.save()
            queuedmail_post_send.send(
                sender=self.event,
                mail=self,
            )

    send.alters_data = True

    def copy_to_draft(self):
        """Copies an already sent email to a new object and adds it to the
        outbox."""
        new_mail = deepcopy(self)
        new_mail.pk = None
        new_mail.sent = None
        new_mail.save()
        for user in self.to_users.all():
            new_mail.to_users.add(user)
        return new_mail

    copy_to_draft.alters_data = True
