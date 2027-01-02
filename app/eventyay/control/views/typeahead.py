import sys
from collections import defaultdict
from datetime import datetime, time
from functools import cache

from zoneinfo import ZoneInfo
from dateutil.parser import parse
from django.core.exceptions import PermissionDenied
from django.db.models import Max, Min, Q
from django.db.models.functions import Coalesce, Greatest
from django.http import JsonResponse
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.utils.formats import date_format, get_format
from django.utils.timezone import make_aware
from django.utils.translation import gettext as _
from django.utils.translation import pgettext

from eventyay.base.models import (
    EventMetaProperty,
    EventMetaValue,
    ProductMetaProperty,
    ProductMetaValue,
    ProductVariation,
    Order,
    Organizer,
    User,
    Voucher,
)
from eventyay.control.forms.event import EventWizardCopyForm
from eventyay.control.forms.vouchers import ALL_PRODUCTS
from eventyay.control.permissions import event_permission_required
from eventyay.helpers.daterange import daterange
from eventyay.helpers.i18n import i18ncomp

# Searches shorter than this only return exact name or slug matches when the caller
# asks for it with ``exact_short=1`` (used by the admin message center), so short
# names stay findable without listing every record that merely contains the text.
SHORT_QUERY_LENGTH = 3
EMPTY_SELECT2_RESPONSE = {'results': [], 'pagination': {'more': False}}


def wants_exact_short_match(request):
    return request.GET.get('exact_short') == '1'


@cache
def casefold_sources():
    """Map each case-folded form to the characters that fold to it.

    ``ß`` and ``ẞ`` both fold to ``ss``, and ``ſ`` folds to ``s``, so this map
    leads from a folded query back to every character that spells it.
    """
    sources = defaultdict(set)
    for code in range(sys.maxunicode + 1):
        char = chr(code)
        folded = char.casefold()
        if folded != char:
            sources[folded].add(char)
    return sources


def case_spellings(text):
    """Every spelling of ``text`` that has the same Unicode case folding.

    Case folding covers titlecase letters (``ǆ``, ``ǅ``, ``Ǆ``), letters with
    more than one lower case form (``σ``, ``ς``, ``Σ``) and letters whose case
    forms have a different length (``ß``, ``ẞ``, ``ss``, ``SS``). The folded
    text is split into folded forms, and each form is replaced by every
    character that folds to it.
    """
    folded = text.casefold()
    sources = casefold_sources()
    longest = max(map(len, sources))

    @cache
    def spellings_from(start):
        if start == len(folded):
            return frozenset({''})
        result = set()
        for end in range(start + 1, min(len(folded), start + longest) + 1):
            form = folded[start:end]
            chars = sources.get(form, set()) | ({form} if len(form) == 1 else set())
            for char in chars:
                result.update(char + rest for rest in spellings_from(end))
        return frozenset(result)

    return spellings_from(0)


def i18n_exact_q(field, query):
    """Case-insensitive exact match on any language value of an I18nCharField.

    Translated values are stored as JSON such as ``{"de": "Foo", "en": "Bar"}``,
    so a value is matched by its ``: "value"`` part, which keeps language keys
    like ``en`` from matching. Plain string values are matched directly, and the
    ``{"`` prefix keeps a plain name such as ``Note: "A"`` from matching ``A``.

    Non-ASCII letters are stored as escapes (``Ä`` as ``\\u00c4``), which the
    database cannot compare case-insensitively, so every case spelling of the
    query is tried (see :func:`case_spellings`). Callers only use this for short
    queries.
    """
    spellings = case_spellings(query)
    translated = Q()
    for spelling in spellings:
        translated |= Q(**{f'{field}__icontains': f': "{i18ncomp(spelling)}"'})
    return Q(**{f'{field}__in': spellings}) | (Q(**{f'{field}__startswith': '{"'}) & translated)


def serialize_user(u):
    return {
        'id': u.pk,
        'type': 'user',
        'name': str(u),
        'text': str(u),
        'url': reverse('control:index'),
    }


def serialize_orga(o):
    return {
        'id': o.pk,
        'slug': o.slug,
        'type': 'organizer',
        'name': str(o.name),
        'text': str(o.name),
        'url': reverse('control:organizer', kwargs={'organizer': o.slug}),
    }


def serialize_event(e):
    dr = e.get_date_range_display()
    if e.has_subevents:
        if e.min_from is None:
            dr = pgettext('subevent', 'No dates')
        else:
            tz = ZoneInfo(e.settings.timezone)
            dr = (
                _('Series:')
                + ' '
                + daterange(
                    e.min_from.astimezone(tz),
                    (e.max_fromto or e.max_to or e.max_from).astimezone(tz),
                )
            )
    return {
        'id': e.pk,
        'slug': e.slug,
        'type': 'event',
        'organizer': str(e.organizer.name),
        'name': str(e.name),
        'text': str(e.name),
        'date_range': dr,
        'icon': e.visible_logo_url,
        'url': reverse(
            'eventyay_common:event.index',
            kwargs={'event': e.slug, 'organizer': e.organizer.slug},
        ),
    }


def serialize_order(o):
    return {
        'type': 'order',
        'event': str(o.event),
        'title': _('Order {}').format(str(o.code)),
        'url': reverse(
            'control:event.order',
            kwargs={
                'event': o.event.slug,
                'organizer': o.event.organizer.slug,
                'code': o.code,
            },
        ),
    }


def serialize_voucher(v):
    return {
        'type': 'voucher',
        'event': str(v.event),
        'title': _('Voucher {}').format(str(v.code)),
        'url': reverse(
            'control:event.voucher',
            kwargs={
                'event': v.event.slug,
                'organizer': v.event.organizer.slug,
                'voucher': v.pk,
            },
        ),
    }


def event_list(request):
    query = request.GET.get('query', '')
    exact_short = wants_exact_short_match(request)
    if exact_short:
        query = query.strip()
        if not query:
            return JsonResponse(EMPTY_SELECT2_RESPONSE)
    try:
        page = int(request.GET.get('page', '1'))
    except ValueError:
        page = 1

    if 'can_copy' in request.GET:
        qs = EventWizardCopyForm.copy_from_queryset(request.user, request.session)
    else:
        qs = request.user.get_events_with_any_permission(request)

    if exact_short and len(query) < SHORT_QUERY_LENGTH:
        query_filter = (
            i18n_exact_q('name', query)
            | Q(slug__iexact=query)
            | Q(organizer__name__iexact=query)
            | Q(organizer__slug__iexact=query)
        )
    else:
        query_filter = (
            Q(name__icontains=i18ncomp(query))
            | Q(slug__icontains=query)
            | Q(organizer__name__icontains=i18ncomp(query))
            | Q(organizer__slug__icontains=query)
        )

    qs = (
        qs.filter(query_filter)
        .annotate(
            min_from=Min('subevents__date_from'),
            max_from=Max('subevents__date_from'),
            max_to=Max('subevents__date_to'),
            max_fromto=Greatest(Max('subevents__date_to'), Max('subevents__date_from')),
        )
        .annotate(
            order_from=Coalesce('min_from', 'date_from'),
        )
        .order_by('-order_from')
    )

    total = qs.count()
    pagesize = 20
    offset = (page - 1) * pagesize
    doc = {
        'results': [serialize_event(e) for e in qs.select_related('organizer')[offset : offset + pagesize]],
        'pagination': {'more': total >= (offset + pagesize)},
    }
    return JsonResponse(doc)


def nav_context_list(request):
    query = request.GET.get('query', '').strip()
    organizer = request.GET.get('organizer', None)

    try:
        page = int(request.GET.get('page', '1'))
    except ValueError:
        page = 1

    qs_events = (
        request.user.get_events_with_any_permission(request)
        .filter(Q(name__icontains=i18ncomp(query)) | Q(slug__icontains=query))
        .annotate(
            min_from=Min('subevents__date_from'),
            max_from=Max('subevents__date_from'),
            max_to=Max('subevents__date_to'),
            max_fromto=Greatest(Max('subevents__date_to'), Max('subevents__date_from')),
        )
        .annotate(
            order_from=Coalesce('min_from', 'date_from'),
        )
        .order_by('-order_from')
    )

    if request.user.has_active_staff_session(request.session.session_key):
        qs_orga = Organizer.objects.all()
    else:
        qs_orga = Organizer.objects.filter(pk__in=request.user.teams.values_list('organizer', flat=True))
    if query:
        qs_orga = qs_orga.filter(Q(name__icontains=query) | Q(slug__icontains=query))

    if query:
        qs_orders = (
            Order.objects.filter(code__icontains=query)
            .select_related('event', 'event__organizer')
            .only('event', 'code', 'pk')
            .order_by()
        )
        if not request.user.has_active_staff_session(request.session.session_key):
            qs_orders = qs_orders.filter(
                Q(
                    event__organizer_id__in=request.user.teams.filter(
                        all_events=True, can_view_orders=True
                    ).values_list('organizer', flat=True)
                )
                | Q(
                    event_id__in=request.user.teams.filter(can_view_orders=True).values_list(
                        'limit_events__id', flat=True
                    )
                )
            )

        qs_vouchers = (
            Voucher.objects.filter(code__icontains=query)
            .select_related('event', 'event__organizer')
            .only('event', 'code', 'pk')
            .order_by()
        )
        if not request.user.has_active_staff_session(request.session.session_key):
            qs_vouchers = qs_vouchers.filter(
                Q(
                    event__organizer_id__in=request.user.teams.filter(
                        all_events=True, can_view_vouchers=True
                    ).values_list('organizer', flat=True)
                )
                | Q(
                    event_id__in=request.user.teams.filter(can_view_vouchers=True).values_list(
                        'limit_events__id', flat=True
                    )
                )
            )
    else:
        qs_vouchers = Voucher.objects.none()
        qs_orders = Order.objects.none()

    show_user = (
        not query
        or (query and request.user.email and query.lower() in request.user.email.lower())
        or (query and request.user.fullname and query.lower() in request.user.fullname.lower())
    )
    total = qs_events.count() + qs_orga.count()
    pagesize = 20
    offset = (page - 1) * pagesize
    results = (
        ([serialize_user(request.user)] if show_user else [])
        + [serialize_orga(e) for e in qs_orga[offset : offset + (pagesize if query else 5)]]
        + [
            serialize_event(e)
            for e in qs_events.select_related('organizer')[offset : offset + (pagesize if query else 5)]
        ]
        + [serialize_order(e) for e in qs_orders[offset : offset + (pagesize if query else 5)]]
        + [serialize_voucher(e) for e in qs_vouchers[offset : offset + (pagesize if query else 5)]]
    )

    if show_user and organizer:
        try:
            organizer = Organizer.objects.get(pk=organizer)
        except Organizer.DoesNotExist:
            pass
        else:
            if request.user.has_organizer_permission(organizer, request=request):
                organizer = serialize_orga(organizer)
                if organizer in results:
                    results.remove(organizer)
                results.insert(1, organizer)

    doc = {'results': results, 'pagination': {'more': total >= (offset + pagesize)}}
    return JsonResponse(doc)


@event_permission_required(None)
def subevent_select2(request, **kwargs):
    query = request.GET.get('query', '')
    try:
        page = int(request.GET.get('page', '1'))
    except ValueError:
        page = 1

    qf = Q(name__icontains=i18ncomp(query)) | Q(location__icontains=query)
    tz = ZoneInfo(request.event.settings.timezone)

    dt = None
    for f in get_format('DATE_INPUT_FORMATS'):
        try:
            dt = datetime.strptime(query, f)
            break
        except (ValueError, TypeError):
            continue

    if dt:
        dt_start = make_aware(datetime.combine(dt.date(), time(hour=0, minute=0, second=0)), tz)
        dt_end = make_aware(datetime.combine(dt.date(), time(hour=23, minute=59, second=59)), tz)
        qf |= Q(date_from__gte=dt_start) & Q(date_from__lte=dt_end)

    qs = request.event.subevents.filter(qf).order_by('-date_from', 'name', 'pk')

    total = qs.count()
    pagesize = 20
    offset = (page - 1) * pagesize
    doc = {
        'results': [
            {
                'id': e.pk,
                'name': str(e.name),
                'date_range': e.get_date_range_display()
                + (' ' + date_format(e.date_from.astimezone(tz), 'TIME_FORMAT') if e.settings.show_times else ''),
                'text': str(e),
            }
            for e in qs[offset : offset + pagesize]
        ],
        'pagination': {'more': total >= (offset + pagesize)},
    }
    return JsonResponse(doc)


@event_permission_required(None)
def quotas_select2(request, **kwargs):
    query = request.GET.get('query', '')
    try:
        page = int(request.GET.get('page', '1'))
    except ValueError:
        page = 1

    qf = Q(name__icontains=query) | Q(subevent__name__icontains=i18ncomp(query))
    tz = ZoneInfo(request.event.settings.timezone)

    dt = None
    for f in get_format('DATE_INPUT_FORMATS'):
        try:
            dt = datetime.strptime(query, f)
            break
        except (ValueError, TypeError):
            continue

    if dt and request.event.has_subevents:
        dt_start = make_aware(datetime.combine(dt.date(), time(hour=0, minute=0, second=0)), tz)
        dt_end = make_aware(datetime.combine(dt.date(), time(hour=23, minute=59, second=59)), tz)
        qf |= Q(subevent__date_from__gte=dt_start) & Q(subevent__date_from__lte=dt_end)

    qs = request.event.quotas.filter(qf).order_by('-subevent__date_from', 'name')

    total = qs.count()
    pagesize = 20
    offset = (page - 1) * pagesize
    doc = {
        'results': [{'id': q.pk, 'name': str(q.name), 'text': q.name} for q in qs[offset : offset + pagesize]],
        'pagination': {'more': total >= (offset + pagesize)},
    }
    return JsonResponse(doc)


@event_permission_required(None)
def products_select2(request, **kwargs):
    query = request.GET.get('query', '')
    try:
        page = int(request.GET.get('page', '1'))
    except ValueError:
        page = 1

    qs = request.event.products.filter(name__icontains=i18ncomp(query)).order_by('position')

    total = qs.count()
    pagesize = 20
    offset = (page - 1) * pagesize
    doc = {
        'results': [
            {
                'id': e.pk,
                'text': str(e),
            }
            for e in qs[offset : offset + pagesize]
        ],
        'pagination': {'more': total >= (offset + pagesize)},
    }
    return JsonResponse(doc)


@event_permission_required(None)
def variations_select2(request, **kwargs):
    query = request.GET.get('query', '')
    try:
        page = int(request.GET.get('page', '1'))
    except ValueError:
        page = 1

    q = Q(product__event=request.event)
    for word in query.split():
        q &= Q(value__icontains=i18ncomp(word)) | Q(product__name__icontains=i18ncomp(word))

    qs = (
        ProductVariation.objects.filter(q)
        .order_by('product__position', 'product__name', 'position', 'value')
        .select_related('product')
    )

    total = qs.count()
    pagesize = 20
    offset = (page - 1) * pagesize
    doc = {
        'results': [
            {
                'id': e.pk,
                'text': str(e.product) + ' – ' + str(e),
            }
            for e in qs[offset : offset + pagesize]
        ],
        'pagination': {'more': total >= (offset + pagesize)},
    }
    return JsonResponse(doc)


@event_permission_required(None)
def category_select2(request, **kwargs):
    query = request.GET.get('query', '')
    try:
        page = int(request.GET.get('page', '1'))
    except ValueError:
        page = 1

    qs = request.event.categories.filter(name__icontains=i18ncomp(query)).order_by('name')

    total = qs.count()
    pagesize = 20
    offset = (page - 1) * pagesize
    doc = {
        'results': [
            {
                'id': e.pk,
                'text': str(e),
            }
            for e in qs[offset : offset + pagesize]
        ],
        'pagination': {'more': total >= (offset + pagesize)},
    }
    return JsonResponse(doc)


@event_permission_required(None)
def checkinlist_select2(request, **kwargs):
    query = request.GET.get('query', '')
    try:
        page = int(request.GET.get('page', '1'))
    except ValueError:
        page = 1

    qf = Q(name__icontains=query)

    try:
        dt = parse(query)
    except ValueError:
        pass
    else:
        tz = ZoneInfo(request.event.settings.timezone)
        if dt and request.event.has_subevents:
            dt_start = make_aware(datetime.combine(dt.date(), time(hour=0, minute=0, second=0)), tz)
            dt_end = make_aware(datetime.combine(dt.date(), time(hour=23, minute=59, second=59)), tz)
            qf |= Q(subevent__date_from__gte=dt_start) & Q(subevent__date_from__lte=dt_end)

    qs = request.event.checkin_lists.select_related('subevent').filter(qf).order_by('name')

    total = qs.count()
    pagesize = 20
    offset = (page - 1) * pagesize
    doc = {
        'results': [
            {
                'id': e.pk,
                'text': str(e.name),
                'event': str(e.subevent) if request.event.has_subevents and e.subevent else None,
            }
            for e in qs[offset : offset + pagesize]
        ],
        'pagination': {'more': total >= (offset + pagesize)},
    }
    return JsonResponse(doc)


@event_permission_required(None)
def productvarquota_select2(request, **kwargs):
    query = request.GET.get('query', '')
    try:
        page = int(request.GET.get('page', '1'))
    except ValueError:
        page = 1

    choices = []

    all_products_label = str(_('All products'))
    if page == 1 and all_products_label.lower().startswith(query.strip().lower()):
        choices.append((ALL_PRODUCTS, all_products_label, ''))

    if not request.event.has_subevents:
        # We are very unlikely to need pagination
        productqs = request.event.products.prefetch_related('variations').filter(name__icontains=i18ncomp(query))
        quotaqs = request.event.quotas.filter(name__icontains=query)
        more = False
    else:
        # We can't do proper pagination on a UNION-like query, so we hack it.
        if query:
            # Don't paginate
            quotaf = Q(name__icontains=query)
            try:
                dt = parse(query)
            except ValueError:
                pass
            else:
                tz = ZoneInfo(request.event.settings.timezone)
                if dt and request.event.has_subevents:
                    dt_start = make_aware(
                        datetime.combine(dt.date(), time(hour=0, minute=0, second=0)),
                        tz,
                    )
                    dt_end = make_aware(
                        datetime.combine(dt.date(), time(hour=23, minute=59, second=59)),
                        tz,
                    )
                    quotaf |= Q(subevent__date_from__gte=dt_start) & Q(subevent__date_from__lte=dt_end)

            productqs = request.event.products.prefetch_related('variations').filter(
                Q(name__icontains=i18ncomp(query)) | Q(internal_name__icontains=query)
            )
            quotaqs = request.event.quotas.filter(quotaf).select_related('subevent')
            more = False
        else:
            if page == 1:
                productqs = request.event.products.prefetch_related('variations').filter(
                    Q(name__icontains=i18ncomp(query)) | Q(internal_name__icontains=query)
                )
            else:
                productqs = request.event.products.none()
            quotaqs = request.event.quotas.filter(name__icontains=query).select_related('subevent')
            total = quotaqs.count()
            pagesize = 20
            offset = (page - 1) * pagesize
            quotaqs = quotaqs[offset : offset + pagesize]
            more = total >= (offset + pagesize)

    for i in productqs:
        variations = list(i.variations.all())
        if variations:
            choices.append((str(i.pk), _('{product} – Any variation').format(product=i), ''))
            for v in variations:
                choices.append(('%d-%d' % (i.pk, v.pk), '%s – %s' % (i, v.value), ''))
        else:
            choices.append((str(i.pk), str(i), ''))
    for q in quotaqs:
        if request.event.has_subevents:
            choices.append(
                (
                    'q-%d' % q.pk,
                    _('Any product in quota "{quota}"').format(quota=q),
                    str(q.subevent),
                )
            )
        else:
            choices.append(('q-%d' % q.pk, _('Any product in quota "{quota}"').format(quota=q), ''))

    doc = {
        'results': [
            {
                'id': k,
                'text': str(v),
                'event': str(t),
            }
            for k, v, t in choices
        ],
        'pagination': {'more': more},
    }
    return JsonResponse(doc)


def organizer_select2(request):
    term = request.GET.get('query', '')
    exact_short = wants_exact_short_match(request)
    if exact_short:
        term = term.strip()
        if not term:
            return JsonResponse(EMPTY_SELECT2_RESPONSE)
    try:
        page = int(request.GET.get('page', '1'))
    except ValueError:
        page = 1
    qs = Organizer.objects.all()
    if exact_short and len(term) < SHORT_QUERY_LENGTH:
        qs = qs.filter(Q(name__iexact=term) | Q(slug__iexact=term))
    elif term:
        qs = qs.filter(Q(name__icontains=term) | Q(slug__icontains=term))
    if not request.user.has_active_staff_session(request.session.session_key):
        if 'can_create' in request.GET:
            qs = qs.filter(pk__in=request.user.teams.filter(can_create_events=True).values_list('organizer', flat=True))
        else:
            qs = qs.filter(pk__in=request.user.teams.values_list('organizer', flat=True))

    total = qs.count()
    pagesize = 20
    offset = (page - 1) * pagesize

    doc = {
        'results': [{'id': o.pk, 'text': str(o.name)} for o in qs[offset : offset + pagesize]],
        'pagination': {'more': total >= (offset + pagesize)},
    }

    return JsonResponse(doc)


def users_select2(request):
    if not request.user.has_active_staff_session(request.session.session_key):
        raise PermissionDenied()

    term = request.GET.get('query', '').strip()
    if len(term) < 3:
        return JsonResponse({'results': [], 'pagination': {'more': False}})
    try:
        page = int(request.GET.get('page', '1'))
    except ValueError:
        page = 1
    qs = User.objects.filter(Q(email__icontains=term) | Q(fullname__icontains=term)).order_by('email')

    total = qs.count()
    pagesize = 20
    offset = (page - 1) * pagesize

    doc = {
        'results': [{'id': o.pk, 'text': str(o.email)} for o in qs[offset : offset + pagesize]],
        'pagination': {'more': total >= (offset + pagesize)},
    }

    return JsonResponse(doc)


def meta_values(request):
    q = request.GET.get('q')
    propname = request.GET.get('property')
    organizer = request.GET.get('organizer')

    matches = EventMetaValue.objects.filter(value__icontains=q, property__name=propname)
    defaults = EventMetaProperty.objects.filter(name=propname, default__icontains=q)

    if organizer:
        organizer = get_object_or_404(Organizer, slug=organizer)
        if not request.user.has_organizer_permission(organizer, request=request):
            raise PermissionDenied()

        defaults = defaults.filter(organizer_id=organizer.pk)
        matches = matches.filter(event__organizer_id=organizer.pk)
        all_access = (
            request and request.user.has_active_staff_session(request.session.session_key)
        ) or request.user.teams.filter(all_events=True, organizer=organizer).exists()
        if not all_access:
            matches = matches.filter(event__id__in=request.user.teams.values_list('limit_events__id', flat=True))

    else:
        # We ignore superuser permissions here. This is intentional – we do not want to show super
        # users a form with all meta properties ever assigned.
        defaults = defaults.filter(
            organizer_id__in=request.user.teams.values_list('organizer', flat=True),
        )

        if not (request and request.user.has_active_staff_session(request.session.session_key)):
            matches = matches.filter(
                Q(
                    event__organizer_id__in=request.user.teams.filter(all_events=True).values_list(
                        'organizer', flat=True
                    )
                )
                | Q(event__id__in=request.user.teams.values_list('limit_events__id', flat=True))
            )

    return JsonResponse(
        {
            'results': [
                {'name': v, 'id': v}
                for v in sorted(
                    set(defaults.values_list('default', flat=True)[:10])
                    | set(matches.values_list('value', flat=True)[:10])
                )
            ]
        }
    )


def product_meta_values(request, organizer, event):
    q = request.GET.get('q')
    propname = request.GET.get('property')

    matches = ProductMetaValue.objects.filter(value__icontains=q, property__name=propname)
    defaults = ProductMetaProperty.objects.filter(name=propname, default__icontains=q)

    organizer = get_object_or_404(Organizer, slug=organizer)
    if not request.user.has_organizer_permission(organizer, request=request):
        raise PermissionDenied()

    defaults = defaults.filter(event__organizer_id=organizer.pk)
    matches = matches.filter(product__event__organizer_id=organizer.pk)
    all_access = (
        request.user.has_active_staff_session(request.session.session_key)
        or request.user.teams.filter(all_events=True, organizer=organizer, can_change_items=True).exists()
    )
    if not all_access:
        team_events = request.user.teams.filter(organizer=organizer, can_change_items=True).values_list(
            'limit_events__id', flat=True
        )
        defaults = defaults.filter(
            event__id__in=team_events
        )
        matches = matches.filter(
            product__event__id__in=team_events
        )

    return JsonResponse(
        {
            'results': [
                {'name': v, 'id': v}
                for v in sorted(
                    set(defaults.values_list('default', flat=True)[:10])
                    | set(matches.values_list('value', flat=True)[:10])
                )
            ]
        }
    )
