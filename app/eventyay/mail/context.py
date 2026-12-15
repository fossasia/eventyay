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
    event = kwargs.get('event')
    if event is None:
        kwargs.pop('event', None)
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
