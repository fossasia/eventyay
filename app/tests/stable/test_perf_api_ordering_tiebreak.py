from unittest.mock import MagicMock, patch

from eventyay.api.views import RichOrderingFilter


def test_rich_ordering_filter_appends_pk_tiebreak():
    flt = RichOrderingFilter()
    qs = MagicMock()
    with patch.object(RichOrderingFilter, 'get_ordering', return_value=['name']):
        flt.filter_queryset(MagicMock(), qs, MagicMock(spec=[]))
    qs.order_by.assert_called_once_with('name', 'pk')
