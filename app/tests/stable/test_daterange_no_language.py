from datetime import date

from django.utils import translation

from eventyay.helpers.daterange import daterange


def test_daterange_without_active_language_uses_english():
    with translation.override(None):
        assert translation.get_language() is None
        assert daterange(date(2003, 2, 1), date(2003, 2, 3)) == 'Feb. 1st – 3rd, 2003'
