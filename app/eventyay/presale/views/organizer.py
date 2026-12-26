import calendar
from collections import defaultdict
from datetime import MAXYEAR, MINYEAR, UTC, date, datetime, time, timedelta
from urllib.parse import quote, urlencode, urlparse, urlunparse

import isoweek
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models import Max, Min, Q
from django.db.models.functions import Coalesce, Greatest
from django.http import Http404, HttpResponse, HttpResponseRedirect
from django.shortcuts import redirect
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.decorators import method_decorator
from django.utils.formats import date_format, get_format
from django.utils.timezone import get_current_timezone, now
from django.utils.translation import gettext_lazy as _
from django.views import View
from django.views.decorators.cache import cache_page
from django.views.generic import ListView, TemplateView

from eventyay.base.i18n import language
from eventyay.base.models import (
    Event,
    OrganizerFollower,
    Quota,
    SubEvent,
)
from eventyay.base.services.quotas import QuotaAvailability
from eventyay.helpers.compat import date_fromisocalendar
from eventyay.helpers.daterange import daterange
from eventyay.helpers.formats.de.formats import WEEK_FORMAT
from eventyay.multidomain.urlreverse import eventreverse
from eventyay.presale.ical import get_ical
from eventyay.presale.organizer_exports import (
    filter_qs_by_attr,
    get_organizer_export_events,
    organizer_calendar_feed_query,
    render_organizer_export,
)
from eventyay.presale.views import OrganizerViewMixin


def valid_calendar_year(year: int) -> bool:
    """The calendars look one day before and after the shown range, so the first and
    last years Python dates support are out of range too."""
    return MINYEAR < year < MAXYEAR


class EventListMixin:
    def _get_event_queryset(self):
        query = Q(is_public=True) & Q(live=True)
        qs = self.request.organizer.events.using(settings.DATABASE_REPLICA).filter(query)
        qs = qs.filter(sales_channels__contains=self.request.sales_channel.identifier)
        qs = qs.annotate(
            min_from=Min('subevents__date_from'),
            min_to=Min('subevents__date_to'),
            max_from=Max('subevents__date_from'),
            max_to=Max('subevents__date_to'),
            max_fromto=Greatest(Max('subevents__date_to'), Max('subevents__date_from')),
        )
        if 'old' in self.request.GET:
            qs = (
                qs.filter(
                    Q(
                        Q(has_subevents=False)
                        & Q(Q(date_to__lt=now()) | Q(Q(date_to__isnull=True) & Q(date_from__lt=now())))
                    )
                    | Q(Q(has_subevents=True) & Q(Q(min_to__lt=now()) | Q(min_from__lt=now())))
                )
                .annotate(
                    order_to=Coalesce('max_fromto', 'max_to', 'max_from', 'date_to', 'date_from'),
                )
                .order_by('-order_to')
            )
        else:
            qs = (
                qs.filter(
                    Q(
                        Q(has_subevents=False)
                        & Q(Q(date_to__gte=now()) | Q(Q(date_to__isnull=True) & Q(date_from__gte=now())))
                    )
                    | Q(Q(has_subevents=True) & Q(Q(max_to__gte=now()) | Q(max_from__gte=now())))
                )
                .annotate(
                    order_from=Coalesce('min_from', 'date_from'),
                )
                .order_by('order_from')
            )
        qs = Event.annotated(filter_qs_by_attr(qs, self.request))
        return qs

    def _set_month_to_next_subevent(self):
        tz = ZoneInfo(self.request.event.settings.timezone)
        is_old = 'old' in self.request.GET
        qs = self.request.event.subevents.using(settings.DATABASE_REPLICA).filter(
            active=True, is_public=True
        ).select_related('event')

        if is_old:
            next_sev = qs.filter(date_from__lt=now()).order_by('-date_from').first()
        else:
            next_sev = qs.filter(date_from__gte=now()).order_by('date_from').first()

        if next_sev:
            datetime_from = next_sev.date_from
            self.year = datetime_from.astimezone(tz).year
            self.month = datetime_from.astimezone(tz).month
        else:
            self.year = now().year
            self.month = now().month

    def _set_month_to_next_event(self):
        is_old = 'old' in self.request.GET
        ev_qs = Event.objects.using(settings.DATABASE_REPLICA).filter(
            organizer=self.request.organizer,
            live=True,
            is_public=True,
            has_subevents=False,
        )
        sev_qs = SubEvent.objects.using(settings.DATABASE_REPLICA).filter(
            event__organizer=self.request.organizer,
            event__is_public=True,
            event__live=True,
            active=True,
            is_public=True,
        )
        if is_old:
            next_ev = (
                filter_qs_by_attr(ev_qs.filter(date_from__lt=now()), self.request)
                .order_by('-date_from')
                .first()
            )
            next_sev = (
                filter_qs_by_attr(sev_qs.filter(date_from__lt=now()), self.request)
                .select_related('event')
                .order_by('-date_from')
                .first()
            )
        else:
            next_ev = (
                filter_qs_by_attr(ev_qs.filter(date_from__gte=now()), self.request)
                .order_by('date_from')
                .first()
            )
            next_sev = (
                filter_qs_by_attr(sev_qs.filter(date_from__gte=now()), self.request)
                .select_related('event')
                .order_by('date_from')
                .first()
            )

        datetime_from = None
        if next_ev and next_sev:
            if is_old:
                if next_sev.date_from > next_ev.date_from:
                    datetime_from = next_sev.date_from
                    next_ev = next_sev.event
                else:
                    datetime_from = next_ev.date_from
            else:
                if next_sev.date_from < next_ev.date_from:
                    datetime_from = next_sev.date_from
                    next_ev = next_sev.event
                else:
                    datetime_from = next_ev.date_from
        elif next_sev:
            datetime_from = next_sev.date_from
            next_ev = next_sev.event
        elif next_ev:
            datetime_from = next_ev.date_from

        if datetime_from:
            tz_name = next_ev.settings.timezone or settings.TIME_ZONE
            try:
                tz = ZoneInfo(tz_name)
            except ZoneInfoNotFoundError:
                tz = ZoneInfo(settings.TIME_ZONE)
            self.year = datetime_from.astimezone(tz).year
            self.month = datetime_from.astimezone(tz).month
        else:
            self.year = now().year
            self.month = now().month

    def _set_month_year(self):
        if hasattr(self.request, 'event') and self.subevent:
            tz = ZoneInfo(self.request.event.settings.timezone)
            self.year = self.subevent.date_from.astimezone(tz).year
            self.month = self.subevent.date_from.astimezone(tz).month
        if 'year' in self.request.GET and 'month' in self.request.GET:
            try:
                self.year = int(self.request.GET.get('year'))
                self.month = int(self.request.GET.get('month'))
                if not (valid_calendar_year(self.year) and 1 <= self.month <= 12):
                    raise ValueError
            except ValueError:
                self.year = now().year
                self.month = now().month
        else:
            if hasattr(self.request, 'event'):
                self._set_month_to_next_subevent()
            else:
                self._set_month_to_next_event()

    def _set_week_to_next_subevent(self):
        tz = ZoneInfo(self.request.event.settings.timezone)
        is_old = 'old' in self.request.GET
        qs = self.request.event.subevents.using(settings.DATABASE_REPLICA).filter(
            active=True, is_public=True
        ).select_related('event')

        if is_old:
            next_sev = qs.filter(date_from__lt=now()).order_by('-date_from').first()
        else:
            next_sev = qs.filter(date_from__gte=now()).order_by('date_from').first()

        if next_sev:
            datetime_from = next_sev.date_from
            self.year = datetime_from.astimezone(tz).isocalendar()[0]
            self.week = datetime_from.astimezone(tz).isocalendar()[1]
        else:
            self.year = now().isocalendar()[0]
            self.week = now().isocalendar()[1]

    def _set_week_to_next_event(self):
        is_old = 'old' in self.request.GET
        ev_qs = Event.objects.using(settings.DATABASE_REPLICA).filter(
            organizer=self.request.organizer,
            live=True,
            is_public=True,
            has_subevents=False,
        )
        sev_qs = SubEvent.objects.using(settings.DATABASE_REPLICA).filter(
            event__organizer=self.request.organizer,
            event__is_public=True,
            event__live=True,
            active=True,
            is_public=True,
        )
        if is_old:
            next_ev = (
                filter_qs_by_attr(ev_qs.filter(date_from__lt=now()), self.request)
                .order_by('-date_from')
                .first()
            )
            next_sev = (
                filter_qs_by_attr(sev_qs.filter(date_from__lt=now()), self.request)
                .select_related('event')
                .order_by('-date_from')
                .first()
            )
        else:
            next_ev = (
                filter_qs_by_attr(ev_qs.filter(date_from__gte=now()), self.request)
                .order_by('date_from')
                .first()
            )
            next_sev = (
                filter_qs_by_attr(sev_qs.filter(date_from__gte=now()), self.request)
                .select_related('event')
                .order_by('date_from')
                .first()
            )

        datetime_from = None
        if next_ev and next_sev:
            if is_old:
                if next_sev.date_from > next_ev.date_from:
                    datetime_from = next_sev.date_from
                    next_ev = next_sev.event
                else:
                    datetime_from = next_ev.date_from
            else:
                if next_sev.date_from < next_ev.date_from:
                    datetime_from = next_sev.date_from
                    next_ev = next_sev.event
                else:
                    datetime_from = next_ev.date_from
        elif next_sev:
            datetime_from = next_sev.date_from
            next_ev = next_sev.event
        elif next_ev:
            datetime_from = next_ev.date_from

        if datetime_from:
            tz_name = next_ev.settings.timezone or settings.TIME_ZONE
            try:
                tz = ZoneInfo(tz_name)
            except ZoneInfoNotFoundError:
                tz = ZoneInfo(settings.TIME_ZONE)
            self.year = datetime_from.astimezone(tz).isocalendar()[0]
            self.week = datetime_from.astimezone(tz).isocalendar()[1]
        else:
            self.year = now().isocalendar()[0]
            self.week = now().isocalendar()[1]

    def _set_week_year(self):
        if hasattr(self.request, 'event') and self.subevent:
            tz = ZoneInfo(self.request.event.settings.timezone)
            self.year = self.subevent.date_from.astimezone(tz).year
            self.month = self.subevent.date_from.astimezone(tz).month
        if 'year' in self.request.GET and 'week' in self.request.GET:
            try:
                self.year = int(self.request.GET.get('year'))
                self.week = int(self.request.GET.get('week'))
                if not (valid_calendar_year(self.year) and 1 <= self.week <= 53):
                    raise ValueError
            except ValueError:
                self.year = now().isocalendar()[0]
                self.week = now().isocalendar()[1]
        else:
            if hasattr(self.request, 'event'):
                self._set_week_to_next_subevent()
            else:
                self._set_week_to_next_event()


class OrganizerIndex(OrganizerViewMixin, EventListMixin, ListView):
    model = Event
    context_object_name = 'events'
    template_name = 'pretixpresale/organizers/index.html'
    paginate_by = 30

    def get(self, request, *args, **kwargs):
        style = request.GET.get('style', request.organizer.settings.event_list_type)
        if style == 'calendar':
            return CalendarView.as_view()(request, *args, **kwargs)
        if style == 'week':
            return WeekCalendarView.as_view()(request, *args, **kwargs)
        return super().get(request, *args, **kwargs)

    def get_queryset(self):
        return self._get_event_queryset()

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        for event in ctx['events']:
            tz_name = event.cache.get_or_set(
                'timezone', lambda e=event: e.settings.timezone or settings.TIME_ZONE
            ) or settings.TIME_ZONE
            event.tzname = ZoneInfo(tz_name)
            if event.has_subevents:
                event.daterange = daterange(
                    event.min_from.astimezone(event.tzname),
                    (event.max_fromto or event.max_to or event.max_from).astimezone(event.tzname),
                )
        return ctx


def has_before_after(eventqs, subeventqs, before, after):
    eqs = eventqs.filter(is_public=True, live=True, has_subevents=False)
    sqs = subeventqs.filter(active=True, is_public=True)
    return (
        eqs.filter(Q(date_from__lte=before)).exists() or sqs.filter(Q(date_from__lte=before)).exists(),
        eqs.filter(Q(date_to__gte=after) | Q(date_from__gte=after)).exists()
        or sqs.filter(Q(date_to__gte=after) | Q(date_from__gte=after)).exists(),
    )


def add_events_for_days(request, baseqs, before, after, ebd, timezones):
    qs = (
        baseqs.filter(is_public=True, live=True, has_subevents=False)
        .filter(
            Q(Q(date_to__gte=before) & Q(date_from__lte=after))
            | Q(Q(date_from__lte=after) & Q(date_to__gte=before))
            | Q(Q(date_to__isnull=True) & Q(date_from__gte=before) & Q(date_from__lte=after))
        )
        .order_by('date_from')
        .prefetch_related('_settings_objects', 'organizer___settings_objects')
    )
    if hasattr(request, 'organizer'):
        qs = filter_qs_by_attr(qs, request)
    for event in qs:
        tz_name = event.settings.timezone or settings.TIME_ZONE
        timezones.add(tz_name)
        tz = ZoneInfo(tz_name)
        datetime_from = event.date_from.astimezone(tz)
        date_from = datetime_from.date()
        if event.settings.show_date_to and event.date_to:
            datetime_to = event.date_to.astimezone(tz)
            date_to = event.date_to.astimezone(tz).date()
            d = max(date_from, before.date())
            while d <= date_to and d <= after.date():
                first = d == date_from
                ebd[d].append(
                    {
                        'event': event,
                        'continued': not first,
                        'time': datetime_from.time().replace(tzinfo=None)
                        if first and event.settings.show_times
                        else None,
                        'time_end': (
                            datetime_to.time().replace(tzinfo=None)
                            if (
                                date_to == date_from
                                or (
                                    date_to == date_from + timedelta(days=1)
                                    and datetime_to.time() < datetime_from.time()
                                )
                            )
                            and event.settings.show_times
                            else None
                        ),
                        'url': eventreverse(event, 'presale:event.index'),
                        'timezone': event.settings.timezone,
                    }
                )
                d += timedelta(days=1)

        else:
            ebd[date_from].append(
                {
                    'event': event,
                    'continued': False,
                    'time': datetime_from.time().replace(tzinfo=None) if event.settings.show_times else None,
                    'url': eventreverse(event, 'presale:event.index'),
                    'timezone': event.settings.timezone,
                }
            )


def add_subevents_for_days(qs, before, after, ebd, timezones, event=None, cart_namespace=None, voucher=None):
    qs = (
        qs.filter(active=True, is_public=True)
        .filter(
            Q(Q(date_to__gte=before) & Q(date_from__lte=after))
            | Q(Q(date_from__lte=after) & Q(date_to__gte=before))
            | Q(Q(date_to__isnull=True) & Q(date_from__gte=before) & Q(date_from__lte=after))
        )
        .order_by('date_from')
    )

    quotas_to_compute = []
    for se in qs:
        if se.presale_is_running:
            quotas_to_compute += se.active_quotas

    name = None
    qcache = {}
    if quotas_to_compute:
        qa = QuotaAvailability()
        qa.queue(*quotas_to_compute)
        qa.compute(allow_cache=True)
        qcache.update(qa.results)

    for se in qs:
        if qcache:
            se._quota_cache = qcache
        kwargs = {'subevent': se.pk}
        if cart_namespace:
            kwargs['cart_namespace'] = cart_namespace

        s = event.settings if event else se.event.settings

        if s.event_list_available_only:
            hide = se.presale_has_ended or (
                (not voucher or not voucher.allow_ignore_quota)
                and se.best_availability_state is not None
                and se.best_availability_state < Quota.AVAILABILITY_RESERVED
            )
            if hide:
                continue

        tz_name = s.timezone or settings.TIME_ZONE
        timezones.add(tz_name)
        tz = ZoneInfo(tz_name)
        datetime_from = se.date_from.astimezone(tz)
        date_from = datetime_from.date()
        if name is None:
            name = str(se.name)
        elif str(se.name) != name:
            ebd['_subevents_different_names'] = True
        if s.show_date_to and se.date_to:
            datetime_to = se.date_to.astimezone(tz)
            date_to = se.date_to.astimezone(tz).date()
            d = max(date_from, before.date())
            while d <= date_to and d <= after.date():
                first = d == date_from
                ebd[d].append(
                    {
                        'continued': not first,
                        'timezone': s.timezone,
                        'time': datetime_from.time().replace(tzinfo=None) if first and s.show_times else None,
                        'time_end': (
                            datetime_to.time().replace(tzinfo=None)
                            if (
                                date_to == date_from
                                or (
                                    date_to == date_from + timedelta(days=1)
                                    and datetime_to.time() < datetime_from.time()
                                )
                            )
                            and s.show_times
                            else None
                        ),
                        'event': se,
                        'url': (
                            eventreverse(
                                se.event,
                                'presale:event.redeem',
                                kwargs={k: v for k, v in kwargs.items() if k != 'subevent'},
                            )
                            + f'?subevent={se.pk}&voucher={quote(voucher.code)}'
                            if voucher
                            else eventreverse(se.event, 'presale:event.index', kwargs=kwargs)
                        ),
                    }
                )
                d += timedelta(days=1)

        else:
            ebd[date_from].append(
                {
                    'event': se,
                    'continued': False,
                    'time': datetime_from.time().replace(tzinfo=None) if s.show_times else None,
                    'url': (
                        eventreverse(
                            se.event,
                            'presale:event.redeem',
                            kwargs={k: v for k, v in kwargs.items() if k != 'subevent'},
                        )
                        + f'?subevent={se.pk}&voucher={quote(voucher.code)}'
                        if voucher
                        else eventreverse(se.event, 'presale:event.index', kwargs=kwargs)
                    ),
                    'timezone': s.timezone,
                }
            )


def sort_ev(e):
    return e['time'] or time(0, 0, 0), str(e['event'])


def days_for_template(ebd, week):
    day_format = get_format('WEEK_DAY_FORMAT')
    if day_format == 'WEEK_DAY_FORMAT':
        day_format = 'SHORT_DATE_FORMAT'
    return [
        {
            'day_formatted': date_format(day, day_format),
            'date': day,
            'today': day == now().astimezone(get_current_timezone()).date(),
            'events': sorted(ebd.get(day), key=sort_ev) if day in ebd else [],
        }
        for day in week.days()
    ]


def weeks_for_template(ebd, year, month):
    calendar.setfirstweekday(0)  # TODO: Configurable
    return [
        [
            {
                'day': day,
                'date': date(year, month, day),
                'events': (
                    sorted(ebd.get(date(year, month, day)), key=sort_ev) if date(year, month, day) in ebd else None
                ),
            }
            if day > 0
            else None
            for day in week
        ]
        for week in calendar.monthcalendar(year, month)
    ]


class CalendarView(OrganizerViewMixin, EventListMixin, TemplateView):
    template_name = 'pretixpresale/organizers/calendar.html'

    def get(self, request, *args, **kwargs):
        self._set_month_year()
        return super().get(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data()

        try:
            _, ndays = calendar.monthrange(self.year, self.month)
        except calendar.IllegalMonthError:
            raise Http404()
        before = datetime(self.year, self.month, 1, 0, 0, 0, tzinfo=UTC) - timedelta(days=1)
        after = datetime(self.year, self.month, ndays, 0, 0, 0, tzinfo=UTC) + timedelta(days=1)

        ctx['date'] = date(self.year, self.month, 1)
        ctx['before'] = before
        ctx['after'] = after
        ebd = self._events_by_day(before, after)

        ctx['has_before'], ctx['has_after'] = has_before_after(
            self.request.organizer.events.filter(sales_channels__contains=self.request.sales_channel.identifier),
            SubEvent.objects.filter(
                event__organizer=self.request.organizer,
                event__is_public=True,
                event__live=True,
                event__sales_channels__contains=self.request.sales_channel.identifier,
            ),
            before,
            after,
        )

        ctx['multiple_timezones'] = self._multiple_timezones
        ctx['weeks'] = weeks_for_template(ebd, self.year, self.month)
        ctx['months'] = [date(self.year, i + 1, 1) for i in range(12)]
        ctx['years'] = range(now().year - 2, now().year + 3)

        return ctx

    def _events_by_day(self, before, after):
        ebd = defaultdict(list)
        timezones = set()
        add_events_for_days(
            self.request,
            Event.annotated(self.request.organizer.events, 'web')
            .using(settings.DATABASE_REPLICA)
            .filter(sales_channels__contains=self.request.sales_channel.identifier),
            before,
            after,
            ebd,
            timezones,
        )
        add_subevents_for_days(
            filter_qs_by_attr(
                SubEvent.annotated(
                    SubEvent.objects.filter(
                        event__organizer=self.request.organizer,
                        event__is_public=True,
                        event__live=True,
                        event__sales_channels__contains=self.request.sales_channel.identifier,
                    ).prefetch_related(
                        'event___settings_objects',
                        'event__organizer___settings_objects',
                    )
                ),
                self.request,
            ).using(settings.DATABASE_REPLICA),
            before,
            after,
            ebd,
            timezones,
        )
        self._multiple_timezones = len(timezones) > 1
        return ebd


class WeekCalendarView(OrganizerViewMixin, EventListMixin, TemplateView):
    template_name = 'pretixpresale/organizers/calendar_week.html'

    def get(self, request, *args, **kwargs):
        self._set_week_year()
        return super().get(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data()

        week = isoweek.Week(self.year, self.week)
        before = datetime(
            week.monday().year,
            week.monday().month,
            week.monday().day,
            0,
            0,
            0,
            tzinfo=UTC,
        ) - timedelta(days=1)
        after = datetime(
            week.sunday().year,
            week.sunday().month,
            week.sunday().day,
            0,
            0,
            0,
            tzinfo=UTC,
        ) + timedelta(days=1)

        ctx['date'] = week.monday()
        ctx['before'] = before
        ctx['after'] = after

        ebd = self._events_by_day(before, after)

        ctx['has_before'], ctx['has_after'] = has_before_after(
            self.request.organizer.events.filter(sales_channels__contains=self.request.sales_channel.identifier),
            SubEvent.objects.filter(
                event__organizer=self.request.organizer,
                event__is_public=True,
                event__live=True,
                event__sales_channels__contains=self.request.sales_channel.identifier,
            ),
            before,
            after,
        )

        ctx['days'] = days_for_template(ebd, week)
        ctx['weeks'] = [
            (
                date_fromisocalendar(self.year, i + 1, 1),
                date_fromisocalendar(self.year, i + 1, 7),
            )
            for i in range(53 if date(self.year, 12, 31).isocalendar()[1] == 53 else 52)
        ]
        ctx['years'] = range(now().year - 2, now().year + 3)
        ctx['week_format'] = get_format('WEEK_FORMAT')
        if ctx['week_format'] == 'WEEK_FORMAT':
            ctx['week_format'] = WEEK_FORMAT
        ctx['multiple_timezones'] = self._multiple_timezones

        return ctx

    def _events_by_day(self, before, after):
        ebd = defaultdict(list)
        timezones = set()
        add_events_for_days(
            self.request,
            Event.annotated(self.request.organizer.events, 'web')
            .using(settings.DATABASE_REPLICA)
            .filter(sales_channels__contains=self.request.sales_channel.identifier),
            before,
            after,
            ebd,
            timezones,
        )
        add_subevents_for_days(
            filter_qs_by_attr(
                SubEvent.annotated(
                    SubEvent.objects.filter(
                        event__organizer=self.request.organizer,
                        event__is_public=True,
                        event__live=True,
                        event__sales_channels__contains=self.request.sales_channel.identifier,
                    ).prefetch_related(
                        'event___settings_objects',
                        'event__organizer___settings_objects',
                    )
                ),
                self.request,
            ).using(settings.DATABASE_REPLICA),
            before,
            after,
            ebd,
            timezones,
        )
        self._multiple_timezones = len(timezones) > 1
        return ebd


def _organizer_ical_url(request):
    ical_path = eventreverse(request.organizer, 'presale:organizer.ical')
    ical_path = f'{ical_path}?{organizer_calendar_feed_query(request, use_session=False)}'
    return request.build_absolute_uri(ical_path)


class OrganizerCalendarExportRedirectView(OrganizerViewMixin, View):
    def get(self, request, export_target, *args, **kwargs):
        ics_url = _organizer_ical_url(request)
        if export_target == 'google-calendar':
            parsed = urlparse(ics_url)
            google_cid = urlunparse(('http',) + parsed[1:]) if parsed.scheme == 'https' else ics_url
            return HttpResponseRedirect(
                f'https://calendar.google.com/calendar/r?{urlencode({"cid": google_cid})}'
            )
        if export_target == 'webcal':
            parsed = urlparse(ics_url)
            webcal_url = urlunparse(('webcal',) + parsed[1:])
            response = HttpResponse(status=302)
            response['Location'] = webcal_url
            return response
        raise Http404()


@method_decorator(cache_page(300), name='dispatch')
class OrganizerExportDownload(OrganizerViewMixin, View):
    def get(self, request, name, *args, **kwargs):
        base_url = request.build_absolute_uri(
            eventreverse(request.organizer, 'presale:organizer.index')
        )
        events = get_organizer_export_events(request)

        def render():
            return render_organizer_export(request.organizer, events, name, base_url)

        if 'locale' in request.GET and request.GET.get('locale') in dict(settings.LANGUAGES):
            with language(request.GET.get('locale'), request.organizer.settings.region):
                result = render()
        else:
            result = render()

        if not result:
            raise Http404()
        filename, content_type, content = result
        resp = HttpResponse(content, content_type=content_type)
        resp['Content-Disposition'] = f'attachment; filename="{filename}"'
        return resp


@method_decorator(cache_page(300), name='dispatch')
class OrganizerIcalDownload(OrganizerViewMixin, View):
    def get(self, request, *args, **kwargs):
        events = get_organizer_export_events(request)

        if 'locale' in request.GET and request.GET.get('locale') in dict(settings.LANGUAGES):
            with language(request.GET.get('locale'), self.request.organizer.settings.region):
                cal = get_ical(events)
        else:
            cal = get_ical(events)

        resp = HttpResponse(cal.serialize(), content_type='text/calendar')
        resp['Content-Disposition'] = 'attachment; filename="{}.ics"'.format(request.organizer.slug)
        return resp


def _safe_redirect_back(request, organizer):
    url = request.POST.get('next') or request.GET.get('next') or request.META.get('HTTP_REFERER', '')
    if url and url_has_allowed_host_and_scheme(url, allowed_hosts=[request.get_host()]):
        return redirect(url)
    return redirect(eventreverse(organizer, 'presale:organizer.index'))


@method_decorator(login_required(login_url='auth.login'), name='dispatch')
class OrganizerFollow(OrganizerViewMixin, View):
    def post(self, request, *args, **kwargs):
        organizer = request.organizer
        if not request.user.is_active:
            messages.error(request, _('Your account is not active.'))
            return redirect(eventreverse(organizer, 'presale:organizer.index'))
        if not organizer.settings.get('community_follow_enabled', as_type=bool, default=True):
            messages.error(request, _('Following is not enabled for this organizer.'))
            return redirect(eventreverse(organizer, 'presale:organizer.index'))

        OrganizerFollower.objects.get_or_create(user=request.user, organizer=organizer)
        messages.success(request, _('You are now following {organizer}.').format(organizer=organizer.name))
        return _safe_redirect_back(request, organizer)


@method_decorator(login_required(login_url='auth.login'), name='dispatch')
class OrganizerUnfollow(OrganizerViewMixin, View):
    def post(self, request, *args, **kwargs):
        organizer = request.organizer
        OrganizerFollower.objects.filter(user=request.user, organizer=organizer).delete()
        messages.success(request, _('You have unfollowed {organizer}.').format(organizer=organizer.name))
        return _safe_redirect_back(request, organizer)
