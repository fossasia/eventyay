from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from rest_framework import status

from eventyay.api.views.exporters import EventExportersViewSet


def _make_view(user_pk=1, event_pk=10, auth=None):
    view = EventExportersViewSet()
    view.request = SimpleNamespace(
        user=SimpleNamespace(is_authenticated=user_pk is not None, pk=user_pk),
        auth=auth,
        event=SimpleNamespace(pk=event_pk),
        organizer=SimpleNamespace(pk=100),
    )
    return view


@patch('eventyay.api.views.exporters.get_object_or_404')
def test_download_rejects_empty_session_key(mock_get):
    mock_get.return_value = MagicMock(session_key='', file=MagicMock())
    view = _make_view(user_pk=1, event_pk=10)
    resp = view.download(cfid='00000000-0000-0000-0000-000000000001', asyncid='abc')
    assert resp.status_code == status.HTTP_410_GONE
    assert mock_get.call_args.kwargs.get('web_download') is False


@patch('eventyay.api.views.exporters.get_object_or_404')
def test_download_rejects_different_user_or_event(mock_get):
    owner_view = _make_view(user_pk=1, event_pk=10)
    other_user_view = _make_view(user_pk=2, event_pk=10)
    other_event_view = _make_view(user_pk=1, event_pk=20)
    mock_get.return_value = MagicMock(
        session_key=owner_view._get_export_session_key(),
        file=MagicMock(),
    )
    assert other_user_view.download(cfid='00000000-0000-0000-0000-000000000001', asyncid='abc').status_code == status.HTTP_410_GONE
    assert other_event_view.download(cfid='00000000-0000-0000-0000-000000000001', asyncid='abc').status_code == status.HTTP_410_GONE


@patch('eventyay.api.views.exporters.ChunkBasedFileResponse')
@patch('eventyay.api.views.exporters.get_object_or_404')
def test_download_allows_matching_principal_and_event(mock_get, mock_resp):
    view = _make_view(user_pk=1, event_pk=10)
    mock_get.return_value = MagicMock(
        session_key=view._get_export_session_key(),
        file=MagicMock(file=b'data'),
        type='text/csv',
        filename='export.csv',
    )
    mock_resp.return_value = {}
    resp = view.download(cfid='00000000-0000-0000-0000-000000000001', asyncid='abc')
    assert resp['Content-Disposition'] == 'attachment; filename="export.csv"'
