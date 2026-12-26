from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from django.contrib.messages.storage.fallback import FallbackStorage
from django.core.exceptions import PermissionDenied
from django.http import Http404
from django.test import RequestFactory
from rest_framework import status

from eventyay.api.views.exporters import EventExportersViewSet
from eventyay.base.views.cachedfiles import DownloadView
from eventyay.base.views.tasks import ASYNC_SESSION_KEY, AsyncAction, AsyncMixin
from eventyay.control.forms import CachedFileInput


def test_async_task_poll_rejects_unbound_and_malformed_ids():
    rf = RequestFactory()
    mixin = AsyncMixin()
    for q in ('12345678-1234-1234-1234-1234567890ab', 'bad!!id'):
        req = rf.get(f'/task/?async_id={q}')
        req.session = {}
        mixin.request = req
        with pytest.raises(PermissionDenied):
            mixin.get_result(req)


@patch('eventyay.base.views.tasks.AsyncResult')
def test_async_task_poll_allows_session_bound_id(mock_res):
    tid = '12345678-1234-1234-1234-1234567890ab'
    mock_res.return_value = MagicMock(id=tid, ready=lambda: True, successful=lambda: True, info={'ok': True})
    req = RequestFactory().get(f'/task/?async_id={tid}&ajax=1')
    req.session = {ASYNC_SESSION_KEY: [tid]}
    req._messages = FallbackStorage(req)
    act = AsyncAction()
    act.request = req
    act.success_url = '/done/'
    assert act.get_result(req).status_code == 200


@patch('eventyay.api.views.exporters.get_object_or_404')
def test_api_export_download_enforces_principal_and_event_scope(mock_get):
    def make_view(uid, eid):
        v = EventExportersViewSet()
        v.request = SimpleNamespace(
            user=SimpleNamespace(is_authenticated=True, pk=uid),
            auth=None, event=SimpleNamespace(pk=eid), organizer=SimpleNamespace(pk=1),
        )
        return v
    owner = make_view(1, 10)
    mock_get.return_value = MagicMock(session_key=owner._get_export_session_key(), file=MagicMock())
    assert make_view(2, 10).download(cfid='00000000-0000-0000-0000-000000000001', asyncid='a').status_code == status.HTTP_410_GONE
    assert make_view(1, 20).download(cfid='00000000-0000-0000-0000-000000000001', asyncid='a').status_code == status.HTTP_410_GONE


@patch('eventyay.base.views.cachedfiles.get_object_or_404')
def test_cachedfile_download_requires_matching_session_key(mock_get):
    mock_get.return_value = SimpleNamespace(session_key='')
    req = RequestFactory().get('/download/1/')
    req.session = SimpleNamespace(session_key='sess-1')
    v = DownloadView()
    v.request = req
    v.kwargs = {'id': '00000000-0000-0000-0000-000000000001'}
    with pytest.raises(Http404):
        _ = v.object


@patch('eventyay.base.models.CachedFile.objects.filter')
def test_cachedfile_input_requires_and_filters_by_session_key(mock_filter):
    w = CachedFileInput()
    assert w.value_from_datadict({'f-cachedfile': 'u1'}, {}, 'f') is None
    mock_filter.assert_not_called()
    w.session_key = 'sess-1'
    w.value_from_datadict({'f-cachedfile': 'u1'}, {}, 'f')
    mock_filter.assert_called_once_with(id='u1', session_key='sess-1')
