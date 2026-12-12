"""Event speaker names for organiser screens.

Mail text already uses the name a speaker chose for the event. Lists, mail
recipients and choice widgets should show that same name, and fall back to
the account name when the event has none.
"""

import urllib.parse
from functools import reduce
from operator import or_

from django.db.models import Case, CharField, OuterRef, Q, Subquery, Value, When
from django.db.models.functions import Coalesce, Lower, NullIf, Trim

from eventyay.base.models import SpeakerProfile
from eventyay.base.models.submission import load_speaker_event_names


def load_event_speaker_names(event, user_ids) -> dict:
    """Map user ids to the event name, with ``None`` where the event has none."""
    ids = [pk for pk in user_ids if pk]
    names = load_speaker_event_names(event, ids)
    for pk in ids:
        names.setdefault(pk, None)
    return names


def prime_event_speaker_names(request, user_ids):
    """Load event names once for the users a page is about to render."""
    cache = getattr(request, '_event_speaker_names', None)
    if cache is None:
        cache = {}
        request._event_speaker_names = cache
    missing = [pk for pk in user_ids if pk and pk not in cache]
    if missing and getattr(request, 'event', None) is not None:
        cache.update(load_event_speaker_names(request.event, missing))


def speaker_name_for_request(request, user) -> str:
    """The name to show for ``user`` on the current event's organiser pages."""
    if user is None or request is None:
        return '' if user is None else user.get_display_name()
    event = getattr(request, 'event', None)
    if event is None:
        return user.get_display_name()
    cache = getattr(request, '_event_speaker_names', None)
    if cache is None or user.pk not in cache:
        prime_event_speaker_names(request, [user.pk])
        cache = request._event_speaker_names
    name = cache.get(user.pk)
    return str(name) if name else user.get_display_name()


def event_speaker_sort_key(event, *, user_id_field='pk', account_prefix=''):
    """Sort by the event speaker name, then the account name.

    The newest profile for this event wins. A blank newest name falls through
    to the account name, so an older profile name is not used instead.
    """
    newest_name = (
        SpeakerProfile.objects.filter(user_id=OuterRef(user_id_field), event_id=event.pk)
        .order_by('-pk')
        .annotate(
            sort_name=Case(
                When(removed_at__isnull=False, then=Value(None, output_field=CharField())),
                default=NullIf(Trim('display_name'), Value('')),
                output_field=CharField(),
            )
        )
        .values('sort_name')[:1]
    )
    return Lower(
        Coalesce(
            Subquery(newest_name),
            NullIf(Trim(f'{account_prefix}fullname'), Value('')),
            NullIf(Trim(f'{account_prefix}email'), Value('')),
            NullIf(Trim(f'{account_prefix}nick'), Value('')),
            NullIf(Trim(f'{account_prefix}client_id'), Value('')),
            output_field=CharField(),
        )
    )


def label_users_by_event_name(field, event):
    """Label a user choice field with each person's event speaker name."""
    names = load_event_speaker_names(event, field.queryset.values_list('pk', flat=True))

    def label(user):
        name = names.get(user.pk)
        return str(name) if name else user.get_display_name()

    field.label_from_instance = label


def filter_with_event_speaker_name(view, qs, user_lookup):
    """Search mail lists by the event speaker name as well as the account name.

    A display-name match is limited to this event, so a name used at another
    event does not surface this event's mail.
    """
    if view.filter_fields:
        qs = view._handle_filter(qs)
    if 'q' in view.request.GET:
        query = urllib.parse.unquote(view.request.GET['q'])
        fullname_field = f'{user_lookup}__fullname__icontains'
        fields = [field for field in view.get_default_filters() if field != fullname_field]
        parts = [Q(**{field: query}) for field in fields]
        parts.append(Q(**{fullname_field: query}))
        parts.append(
            Q(
                **{
                    f'{user_lookup}__profiles__event': view.request.event,
                    f'{user_lookup}__profiles__display_name__icontains': query,
                }
            )
        )
        qs = qs.filter(reduce(or_, parts))
    filter_form = view.filter_form
    if filter_form and filter_form.is_valid() and hasattr(filter_form, 'filter_queryset'):
        qs = filter_form.filter_queryset(qs)
    return qs
