from datetime import date, datetime
from zoneinfo import ZoneInfo

from django.utils import translation

from eventyay.helpers.daterange import daterange, format_variation_sales_date


def test_same_day_german():
    with translation.override('de'):
        df = date(2003, 2, 1)
        assert daterange(df, df) == '1. Februar 2003'


def test_same_day_english():
    with translation.override('en'):
        df = date(2003, 2, 1)
        assert daterange(df, df) == 'Feb. 1st, 2003'


def test_same_day_spanish():
    with translation.override('es'):
        df = date(2003, 2, 1)
        assert daterange(df, df) == '1 de febrero de 2003'


def test_same_month_german():
    with translation.override('de'):
        df = date(2003, 2, 1)
        dt = date(2003, 2, 3)
        assert daterange(df, dt) == '1.–3. Februar 2003'


def test_same_month_english():
    with translation.override('en'):
        df = date(2003, 2, 1)
        dt = date(2003, 2, 3)
        assert daterange(df, dt) == 'Feb. 1st – 3rd, 2003'


def test_same_month_spanish():
    with translation.override('es'):
        df = date(2003, 2, 1)
        dt = date(2003, 2, 3)
        assert daterange(df, dt) == '1 - 3 de febrero de 2003'


def test_same_year_german():
    with translation.override('de'):
        df = date(2003, 2, 1)
        dt = date(2003, 4, 3)
        assert daterange(df, dt) == '1. Februar – 3. April 2003'


def test_same_year_english():
    with translation.override('en'):
        df = date(2003, 2, 1)
        dt = date(2003, 4, 3)
        assert daterange(df, dt) == 'Feb. 1st – April 3rd, 2003'


def test_same_year_spanish():
    with translation.override('es'):
        df = date(2003, 2, 1)
        dt = date(2003, 4, 3)
        assert daterange(df, dt) == '1 de febrero - 3 de abril de 2003'


def test_different_dates_german():
    with translation.override('de'):
        df = date(2003, 2, 1)
        dt = date(2005, 4, 3)
        assert daterange(df, dt) == '1. Februar 2003 – 3. April 2005'


def test_different_dates_english():
    with translation.override('en'):
        df = date(2003, 2, 1)
        dt = date(2005, 4, 3)
        assert daterange(df, dt) == 'Feb. 1, 2003 – April 3, 2005'


def test_different_dates_spanish():
    with translation.override('es'):
        df = date(2003, 2, 1)
        dt = date(2005, 4, 3)
        assert daterange(df, dt) == '1 de febrero de 2003 – 3 de abril de 2005'


def test_variation_sales_date_day_month_english():
    tz = ZoneInfo('Europe/Berlin')
    with translation.override('en'):
        dt = datetime(2026, 2, 13, 18, 0, tzinfo=tz)
        assert format_variation_sales_date(dt, tz) == 'February 13, 18:00'
        assert format_variation_sales_date(dt, tz, until=True) == 'February 13, 18:00'


def test_variation_sales_date_day_month_german():
    tz = ZoneInfo('Europe/Berlin')
    with translation.override('de'):
        dt = datetime(2026, 2, 13, 18, 0, tzinfo=tz)
        assert format_variation_sales_date(dt, tz) == '13. Februar, 18:00'


def test_variation_sales_date_day_month_spanish():
    tz = ZoneInfo('Europe/Berlin')
    with translation.override('es'):
        dt = datetime(2026, 2, 13, 18, 0, tzinfo=tz)
        assert format_variation_sales_date(dt, tz) == '13 de febrero, 18:00'


def test_variation_sales_date_omits_midnight_and_end_of_day():
    tz = ZoneInfo('Europe/Berlin')
    with translation.override('en'):
        midnight = datetime(2026, 2, 16, 0, 0, tzinfo=tz)
        end_of_day = datetime(2026, 2, 13, 23, 59, tzinfo=tz)
        assert format_variation_sales_date(midnight, tz) == 'February 16'
        assert format_variation_sales_date(end_of_day, tz, until=True) == 'February 13'


def test_variation_sales_date_until_midnight_uses_previous_day():
    tz = ZoneInfo('Europe/Berlin')
    with translation.override('en'):
        until = datetime(2026, 2, 14, 0, 0, tzinfo=tz)
        assert format_variation_sales_date(until, tz, until=True) == 'February 13'
    with translation.override('de'):
        until = datetime(2026, 2, 14, 0, 0, tzinfo=tz)
        assert format_variation_sales_date(until, tz, until=True) == '13. Februar'


def test_variation_sales_date_uses_event_timezone():
    berlin = ZoneInfo('Europe/Berlin')
    utc = ZoneInfo('UTC')
    # 23:00 UTC on 13 Feb is 00:00 Europe/Berlin on 14 Feb
    until_utc = datetime(2026, 2, 13, 23, 0, tzinfo=utc)
    with translation.override('en'):
        assert format_variation_sales_date(until_utc, berlin, until=True) == 'February 13'


def test_variation_sales_date_include_year():
    tz = ZoneInfo('Europe/Berlin')
    with translation.override('en'):
        dt = datetime(2027, 2, 13, 18, 0, tzinfo=tz)
        result = format_variation_sales_date(dt, tz, include_year=True)
        assert '2027' in result
        assert '18:00' in result
    with translation.override('de'):
        dt = datetime(2027, 2, 13, 0, 0, tzinfo=tz)
        result = format_variation_sales_date(dt, tz, until=True, include_year=True)
        assert '2027' in result
        assert '12' in result
