from unittest.mock import patch

from eventyay.control.forms import CachedFileInput


@patch('eventyay.base.models.CachedFile.objects.filter')
def test_cachedfile_input_returns_none_without_session_key(mock_filter):
    widget = CachedFileInput()
    assert widget.value_from_datadict({'f-cachedfile': 'uuid-1'}, {}, 'f') is None
    mock_filter.assert_not_called()


@patch('eventyay.base.models.CachedFile.objects.filter')
def test_cachedfile_input_filters_by_session_key(mock_filter):
    mock_filter.return_value.first.return_value = 'cf-obj'
    widget = CachedFileInput()
    widget.session_key = 'sess-1'
    assert widget.value_from_datadict({'f-cachedfile': 'uuid-1'}, {}, 'f') == 'cf-obj'
    mock_filter.assert_called_once_with(id='uuid-1', session_key='sess-1')
