from unittest.mock import MagicMock, patch

from django.template import Context, Template
from django.utils.safestring import mark_safe

from eventyay.common.templatetags.html_signal import html_signal


def test_position_email_escaping():
    rendered = Template(
        '{% load i18n %}{% blocktrans trimmed with email=order.email %}Managed by <strong>{{ email }}</strong>.{% endblocktrans %}'
    ).render(Context({'order': {'email': '<script>alert(1)</script>@example.com'}}))
    assert '<script>' not in rendered and '&lt;script&gt;' in rendered


@patch('eventyay.common.templatetags.html_signal.import_string')
def test_html_signal_escapes_unsafe_and_keeps_safe_html(mock_import):
    sig = MagicMock()
    sig.send.return_value = [(None, '<script>alert(1)</script>'), (None, mark_safe('<b>ok</b>'))]
    mock_import.return_value = sig
    out = html_signal('fake.signal')
    assert '<script>' not in out and '&lt;script&gt;alert(1)&lt;/script&gt;' in out and '<b>ok</b>' in out
