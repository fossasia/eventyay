from datetime import date

from django.utils import translation

from eventyay.helpers.daterange import daterange


def test_daterange_without_active_language():
    with translation.override(None):
        assert daterange(date(2026, 2, 1), date(2026, 2, 1)) == 'Feb. 1, 2026'
        assert daterange(date(2026, 2, 1), date(2026, 2, 3)) == 'Feb. 1, 2026 – Feb. 3, 2026'
