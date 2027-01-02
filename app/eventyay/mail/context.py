from contextlib import contextmanager
from contextvars import ContextVar

from django.dispatch import receiver
from django.template.defaultfilters import date as _date
from django.utils.timezone import now
from django.utils.translation import get_language, override
from django.utils.translation import gettext_lazy as _

from eventyay.helpers.formats.variants import get_notification_date_format
from eventyay.helpers.placeholders import find_malformed_placeholders, find_placeholder_names
from eventyay.mail.signals import talk_register_mail_placeholders
from eventyay.schedule.notifications import (
    get_current_notifications,
    get_full_notifications,
    render_notifications,
)

from .placeholders import SimpleFunctionalMailTextPlaceholder


def get_mail_context(**kwargs):
    # Explicit None is equivalent to missing context for callable placeholders.
    kwargs = {key: value for key, value in kwargs.items() if value is not None}
    event = kwargs.get('event')
    if 'submission' in kwargs and 'slot' not in kwargs:
        slot = kwargs['submission'].slot
        if slot and slot.start and slot.room:
            kwargs['slot'] = kwargs['submission'].slot
    context = {}
    for _recv, placeholders in talk_register_mail_placeholders.send(sender=event):
        if not isinstance(placeholders, (list, tuple)):
            placeholders = [placeholders]
        for placeholder in placeholders:
            if all(required in kwargs for required in placeholder.required_context):
                context[placeholder.identifier] = placeholder.render(kwargs)
    return context


def get_available_placeholders(event, kwargs):
    params = {}
    for _recv, placeholders in talk_register_mail_placeholders.send(sender=event):
        if not isinstance(placeholders, (list, tuple)):
            placeholders = [placeholders]
        for placeholder in placeholders:
            if all(required in kwargs for required in placeholder.required_context):
                params[placeholder.identifier] = placeholder
    return params


def get_used_placeholders(text):
    """Return the placeholder names in a string, i18n string or dict of translations.

    Braces that are not a ``{placeholder}`` slot are plain text, see ``escape_stray_braces()``.
    """
    if not text:
        return set()
    if isinstance(text, str):
        return set(find_placeholder_names(text))
    if getattr(text, 'data', None):
        return get_used_placeholders(text.data)
    if isinstance(text, dict):
        placeholders = set()
        for lang in text.values():
            placeholders |= get_used_placeholders(lang)
        return placeholders
    return set()


def get_invalid_placeholders(text, valid_placeholders):
    return get_used_placeholders(text) - set(valid_placeholders)


def get_malformed_placeholders(text, valid_placeholders):
    """Mistyped placeholders such as ``{ event_name }`` that would otherwise be sent as plain text."""
    if not text:
        return []
    if isinstance(text, str):
        malformed = find_malformed_placeholders(text, set(valid_placeholders))
    elif getattr(text, 'data', None):
        return get_malformed_placeholders(text.data, valid_placeholders)
    elif isinstance(text, dict):
        malformed = [token for lang in text.values() for token in get_malformed_placeholders(lang, valid_placeholders)]
    else:
        return []
    # The same typo repeated in the text or in several languages is reported once.
    return list(dict.fromkeys(malformed))


def get_all_reviews(submission):
    reviews = submission.reviews.all().filter(text__isnull=False)
    if not reviews:
        return ''
    texts = [review.text.strip() for review in reviews if review.text.strip()]
    if not texts:
        return ''
    return '\n\n--------------\n\n'.join(texts)


def account_name(user) -> str:
    """Account name for mail, never None and never blank whitespace.

    A blank ``fullname`` falls back to ``get_display_name()``. A real user
    whose display name is that same whitespace then falls back to ``str(user)``,
    which is the email or another account identity.
    """
    fullname = getattr(user, 'fullname', None)
    if isinstance(fullname, str) and fullname.strip():
        return fullname.strip()
    get_display_name = getattr(user, 'get_display_name', None)
    if callable(get_display_name):
        display = get_display_name() or ''
        if isinstance(display, str) and display.strip():
            return display.strip()
    rendered = str(user).strip() if user is not None else ''
    if not rendered or rendered.lower() == 'none':
        return ''
    if isinstance(fullname, str) and rendered == fullname.strip():
        return ''
    return rendered


def current_preloaded_speaker_names():
    """Event-name map for the bulk send in progress, or ``None``."""
    return _preloaded_speaker_names.get()


_preloaded_speaker_names: ContextVar[dict | None] = ContextVar('preloaded_speaker_names', default=None)


@contextmanager
def preloaded_speaker_names(names):
    """Reuse one event-name lookup while several mails are rendered."""
    token = _preloaded_speaker_names.set(names)
    try:
        yield
    finally:
        _preloaded_speaker_names.reset(token)


def speaker_names_for(event, users):
    """Load event speaker names for a bulk send, in one query."""
    from eventyay.base.models.submission import load_speaker_event_names

    user_ids = []
    for user in users:
        if isinstance(user, int):
            user_ids.append(user)
            continue
        pk = getattr(user, 'pk', None)
        if pk is not None:
            user_ids.append(pk)
    return load_speaker_event_names(event, user_ids)


def get_recipient_name(user, event) -> str:
    if event is None:
        return account_name(user)

    preloaded = _preloaded_speaker_names.get()
    if preloaded is not None:
        return preloaded.get(getattr(user, 'pk', None)) or account_name(user)

    # Local import: the submission models are loaded with the mail models.
    from eventyay.base.models.submission import load_speaker_event_names

    event_names = load_speaker_event_names(event, [user.pk])
    return event_names.get(user.pk) or account_name(user)


def placeholder_aliases(identifiers, args, func, sample, explanation=None):
    result = []
    is_visible = True
    for identifier in identifiers:
        result.append(
            SimpleFunctionalMailTextPlaceholder(
                identifier,
                args,
                func,
                sample,
                explanation=explanation,
                is_visible=is_visible,
            )
        )
        is_visible = False
    return result


@receiver(talk_register_mail_placeholders, dispatch_uid='pretalx_register_base_placeholders')
def base_placeholders(sender, **kwargs):
    with override(sender.locale if sender is not None else get_language()):
        date_format = get_notification_date_format()
        time = _date(now().replace(hour=9, minute=0), date_format)
        time2 = _date(now().replace(hour=11, minute=0), date_format)
    placeholders = [
        *placeholder_aliases(
            ['event_name', 'event'],
            ['event'],
            lambda event: event.name,
            lambda event: event.name,
            _('The event’s full name'),
        ),
        SimpleFunctionalMailTextPlaceholder(
            'event_slug',
            ['event'],
            lambda event: event.slug,
            lambda event: event.slug,
            _('The event’s short form, used in URLs'),
        ),
        SimpleFunctionalMailTextPlaceholder(
            'event_url',
            ['event'],
            lambda event: event.urls.base.full(),
            lambda event: f'https://eventyay.com/{event.organizer.slug}/{event.slug}/',
            _('The event’s public base URL'),
        ),
        SimpleFunctionalMailTextPlaceholder(
            'event_schedule_url',
            ['event'],
            lambda event: event.urls.schedule.full(),
            lambda event: f'https://eventyay.com/{event.organizer.slug}/{event.slug}/schedule/',
            _('The event’s public schedule URL'),
        ),
        SimpleFunctionalMailTextPlaceholder(
            'event_cfp_url',
            ['event'],
            lambda event: event.cfp.urls.public.full() if hasattr(event, 'cfp') else '',
            lambda event: f'https://eventyay.com/{event.organizer.slug}/{event.slug}/cfp',
            _('The event\'s public CfP URL'),
        ),
        SimpleFunctionalMailTextPlaceholder(
            'all_submissions_url',
            ['event', 'user'],
            lambda event, user: event.urls.user_submissions.full(),
            'https://eventyay.example.com/org/democon/me/submissions/',
            _('URL to a user’s list of proposals'),
        ),
        SimpleFunctionalMailTextPlaceholder(
            'deadline',
            ['event'],
            lambda event: (
                _date(event.cfp.deadline.astimezone(event.tz), 'SHORT_DATETIME_FORMAT')
                if hasattr(event, 'cfp') and event.cfp.deadline else ''
            ),
            lambda event: (
                _date(event.cfp.deadline.astimezone(event.tz), 'SHORT_DATETIME_FORMAT')
                if hasattr(event, 'cfp') and event.cfp.deadline else ''
            ),
            _('The general CfP deadline'),
        ),
        *placeholder_aliases(
            ['proposal_code', 'session_code', 'code'],
            ['submission'],
            lambda submission: submission.code,
            'F8VVL',
            _('The proposal’s unique ID'),
        ),
        SimpleFunctionalMailTextPlaceholder(
            'talk_url',
            ['slot'],
            lambda slot: slot.submission.urls.public.full(),
            'https://eventyay.example.com/org/democon/talk/F8VVL/',
            _('The proposal’s public URL'),
        ),
        *placeholder_aliases(
            ['proposal_url', 'edit_url', 'submission_url'],
            ['submission'],
            lambda submission: submission.urls.user_base.full(),
            'https://eventyay.example.com/org/democon/me/submissions/F8VVL/',
            _('The speaker’s edit page for the proposal'),
        ),
        SimpleFunctionalMailTextPlaceholder(
            'confirmation_link',
            ['submission'],
            lambda submission: submission.urls.confirm.full(),
            'https://eventyay.example.com/org/democon/me/submissions/F8VVL/confirm',
            _('Link to confirm a proposal after it has been accepted.'),
        ),
        SimpleFunctionalMailTextPlaceholder(
            'withdraw_link',
            ['submission'],
            lambda submission: submission.urls.withdraw.full(),
            'https://eventyay.example.com/org/democon/me/submissions/F8VVL/withdraw',
            _('Link to withdraw the proposal'),
        ),
        *placeholder_aliases(
            ['proposal_title', 'submission_title'],
            ['submission'],
            lambda submission: submission.title,
            _('This Is a Proposal Title'),
            _('The proposal’s title'),
        ),
        SimpleFunctionalMailTextPlaceholder(
            'speakers',
            ['submission'],
            lambda submission: submission.display_speaker_names,
            'Jane Smith, Fred Jones',
            _('The name(s) of all speakers in this proposal.'),
        ),
        *placeholder_aliases(
            ['session_type', 'submission_type'],
            ['submission'],
            lambda submission: str(submission.submission_type.name),
            _('Session Type A'),
            _('The proposal’s session type'),
        ),
        SimpleFunctionalMailTextPlaceholder(
            'track_name',
            ['submission'],
            lambda submission: str(submission.track.name) if submission.track else '',
            _('Track A'),
            _('The track the proposal belongs to'),
        ),
        SimpleFunctionalMailTextPlaceholder(
            'session_duration_minutes',
            ['submission'],
            lambda submission: submission.get_duration(),
            '30',
            _('The session’s duration in minutes'),
        ),
        SimpleFunctionalMailTextPlaceholder(
            'all_reviews',
            ['submission'],
            get_all_reviews,
            _('First review, agreeing with the proposal.\n\n--------- \n\nSecond review, containing heavy criticism!'),
            _('All review texts for this proposal'),
        ),
        SimpleFunctionalMailTextPlaceholder(
            'session_start_date',
            ['slot'],
            lambda slot: _date(slot.local_start, 'SHORT_DATE_FORMAT'),
            _date(now(), 'SHORT_DATE_FORMAT'),
            _('The session’s start date'),
        ),
        SimpleFunctionalMailTextPlaceholder(
            'session_start_time',
            ['slot'],
            lambda slot: _date(slot.local_start, 'TIME_FORMAT'),
            _date(now(), 'TIME_FORMAT'),
            _('The session’s start time'),
        ),
        SimpleFunctionalMailTextPlaceholder(
            'session_end_date',
            ['slot'],
            lambda slot: _date(slot.local_end, 'SHORT_DATE_FORMAT'),
            _date(now(), 'SHORT_DATE_FORMAT'),
            _('The session’s end date'),
        ),
        SimpleFunctionalMailTextPlaceholder(
            'session_end_time',
            ['slot'],
            lambda slot: _date(slot.local_end, 'TIME_FORMAT'),
            _date(now(), 'TIME_FORMAT'),
            _('The session’s end time'),
        ),
        SimpleFunctionalMailTextPlaceholder(
            'session_room',
            ['slot'],
            lambda slot: str(slot.room),
            _('Room 101'),
            _('The session’s room'),
        ),
        SimpleFunctionalMailTextPlaceholder(
            'name',
            ['user'],
            lambda user: get_recipient_name(user, sender),
            _('Jane Doe'),
            _('The addressed user’s full name'),
        ),
        SimpleFunctionalMailTextPlaceholder(
            'email',
            ['user'],
            lambda user: user.email,
            'jane@example.org',
            _('The addressed user’s email address'),
        ),
        *placeholder_aliases(
            # TODO: remove alias in 2026, maybe
            ['speaker_schedule_new', 'notifications'],
            ['user', 'event'],
            lambda user, event: render_notifications(
                get_current_notifications(user, event),
                event,
            ),
            _(
                '- Your session “Title” will take place at {time} in Room 101.\n'
                '- Your session “Other Title” has been moved to {time2} in Room 102.'
            ).format(time=time, time2=time2),
            _('A list of all changes to the user’s schedule in the current schedule version.'),
        ),
        SimpleFunctionalMailTextPlaceholder(
            'speaker_schedule_full',
            ['user', 'event'],
            lambda user, event: render_notifications(
                get_full_notifications(user, event),
                event,
            ),
            _(
                '- Your session “Title” will take place at {time} in Room 101.\n'
                '- Your session “Other Title” will take place at {time2} in Room 102.'
            ).format(time=time, time2=time2),
            _('A list of time and place for this user’s publicly visible sessions.'),
        ),
    ]

    return placeholders
