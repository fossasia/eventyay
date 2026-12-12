from datetime import timedelta
from zoneinfo import ZoneInfo

from django.template.defaultfilters import date as _date
from django.utils.formats import date_format
from django.utils.translation import get_language
from django.utils.translation import gettext_lazy as _


def format_variation_sales_date(dt, tz, *, until=False, include_year=False) -> str:
    """
    Format a variation ``available_from`` / ``available_until`` for the ticket list.

    Uses Django's localized ``MONTH_DAY_FORMAT`` (or ``DATE_FORMAT`` when
    ``include_year`` is True). Times use ``TIME_FORMAT`` and are omitted at
    00:00 and 23:59. For ``until`` values at local midnight, show the previous
    calendar day (last full day to buy).
    """
    if dt is None:
        return ''

    if isinstance(tz, str):
        tz = ZoneInfo(tz)

    local = dt.astimezone(tz)
    is_midnight = local.hour == 0 and local.minute == 0
    is_end_of_day = local.hour == 23 and local.minute == 59

    if until and is_midnight:
        display_date = local.date() - timedelta(days=1)
        show_time = False
    else:
        display_date = local.date()
        show_time = not (is_midnight or is_end_of_day)

    language = get_language() or 'en'
    if language.startswith('de'):
        date_str = _date(display_date, 'j. F Y' if include_year else 'j. F')
    elif language.startswith('en'):
        # Preserve day + full month style ("15 December" / "15 December 2026")
        date_str = _date(display_date, 'j F Y' if include_year else 'j F')
    else:
        fmt = 'DATE_FORMAT' if include_year else 'MONTH_DAY_FORMAT'
        date_str = date_format(display_date, fmt)

    if not show_time:
        return date_str

    time_str = date_format(local, 'TIME_FORMAT')
    return f'{date_str}, {time_str}'


def daterange(df, dt):
    lng = get_language() or ''

    if lng.startswith('de'):
        if df.year == dt.year and df.month == dt.month and df.day == dt.day:
            return '{}'.format(_date(df, 'j. F Y'))
        elif df.year == dt.year and df.month == dt.month:
            return '{}.–{}'.format(_date(df, 'j'), _date(dt, 'j. F Y'))
        elif df.year == dt.year:
            return '{} – {}'.format(_date(df, 'j. F'), _date(dt, 'j. F Y'))
    elif lng.startswith('en'):
        if df.year == dt.year and df.month == dt.month and df.day == dt.day:
            return '{}'.format(_date(df, 'N jS, Y'))
        elif df.year == dt.year and df.month == dt.month:
            return '{} – {}'.format(_date(df, 'N jS'), _date(dt, 'jS, Y'))
        elif df.year == dt.year:
            return '{} – {}'.format(_date(df, 'N jS'), _date(dt, 'N jS, Y'))
    elif lng.startswith('es'):
        if df.year == dt.year and df.month == dt.month and df.day == dt.day:
            return '{}'.format(_date(df, 'DATE_FORMAT'))
        elif df.year == dt.year and df.month == dt.month:
            return '{} - {} de {} de {}'.format(_date(df, 'j'), _date(dt, 'j'), _date(dt, 'F'), _date(dt, 'Y'))
        elif df.year == dt.year:
            return '{} de {} - {} de {} de {}'.format(
                _date(df, 'j'),
                _date(df, 'F'),
                _date(dt, 'j'),
                _date(dt, 'F'),
                _date(dt, 'Y'),
            )

    if df.year == dt.year and df.month == dt.month and df.day == dt.day:
        return _date(df, 'DATE_FORMAT')
    return _('{date_from} – {date_to}').format(date_from=_date(df, 'DATE_FORMAT'), date_to=_date(dt, 'DATE_FORMAT'))
