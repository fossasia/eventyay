from unittest.mock import MagicMock, patch

from django.utils.safestring import mark_safe

from eventyay.common.templatetags.html_signal import html_signal


@patch('eventyay.common.templatetags.html_signal.import_string')
def test_html_signal_escapes_unsafe_strings_and_preserves_safe(mock_import):
    sig = MagicMock()
    sig.send.return_value = [(None, '<script>alert(1)</script>'), (None, mark_safe('<b>ok</b>'))]
    mock_import.return_value = sig
    out = html_signal('fake.signal')
    assert '<script>' not in out
    assert '&lt;script&gt;alert(1)&lt;/script&gt;' in out
    assert '<b>ok</b>' in out
