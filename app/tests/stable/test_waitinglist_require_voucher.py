from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.contrib.messages.storage.fallback import FallbackStorage
from django.test import RequestFactory

from eventyay.presale.views.waiting import WaitingView


@patch.object(WaitingView, 'get_index_url', return_value='/event/')
def test_waiting_view_rejects_product_requiring_voucher(mock_index_url):
    rf = RequestFactory()
    request = rf.get('/waiting/?product=1')
    request.session = {}
    request._messages = FallbackStorage(request)
    request.event = MagicMock()
    request.event.settings.waiting_list_enabled = True

    view = WaitingView()
    view.request = request
    with patch.object(
        WaitingView,
        'product_and_variation',
        new=(SimpleNamespace(allow_waitinglist=True, require_voucher=True), None),
    ):
        resp = view.dispatch(request)

    assert resp.status_code == 302
    assert resp.url == '/event/'
