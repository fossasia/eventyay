from types import SimpleNamespace
from unittest.mock import patch

import pytest
from django.http import Http404
from django.test import RequestFactory

from eventyay.base.views.cachedfiles import DownloadView


@patch('eventyay.base.views.cachedfiles.get_object_or_404')
def test_download_rejects_empty_session_key(mock_get):
    mock_get.return_value = SimpleNamespace(session_key='')
    req = RequestFactory().get('/download/1/')
    req.session = SimpleNamespace(session_key='abc')
    view = DownloadView()
    view.request = req
    view.kwargs = {'id': '00000000-0000-0000-0000-000000000001'}
    with pytest.raises(Http404):
        _ = view.object


@patch('eventyay.base.views.cachedfiles.get_object_or_404')
def test_download_allows_matching_session_key(mock_get):
    cf = SimpleNamespace(session_key='abc')
    mock_get.return_value = cf
    req = RequestFactory().get('/download/1/')
    req.session = SimpleNamespace(session_key='abc')
    view = DownloadView()
    view.request = req
    view.kwargs = {'id': '00000000-0000-0000-0000-000000000001'}
    assert view.object is cf
