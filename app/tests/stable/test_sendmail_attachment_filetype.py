from types import SimpleNamespace

import pytest
from django.core.exceptions import ValidationError

from eventyay.plugins.sendmail.forms import _validate_attachment_extension


def test_sendmail_attachment_allows_safe_extensions():
    _validate_attachment_extension(SimpleNamespace(name='ticket.pdf'))
    _validate_attachment_extension(SimpleNamespace(name='event.ics'))


def test_sendmail_attachment_rejects_unsafe_extensions():
    with pytest.raises(ValidationError):
        _validate_attachment_extension(SimpleNamespace(name='payload.html'))
    with pytest.raises(ValidationError):
        _validate_attachment_extension(SimpleNamespace(name='script.exe'))
