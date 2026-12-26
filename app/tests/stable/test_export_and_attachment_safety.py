from types import SimpleNamespace

import pytest
from django.core.exceptions import ValidationError

from eventyay.features.analytics.graphs.tasks import _safe_xlsx_cell
from eventyay.plugins.sendmail.forms import _validate_attachment_extension


def test_attachment_extension_validation():
    _validate_attachment_extension(SimpleNamespace(name='ticket.pdf'))
    with pytest.raises(ValidationError):
        _validate_attachment_extension(SimpleNamespace(name='evil.html'))


def test_analytics_xlsx_cell_formula_neutralization():
    assert _safe_xlsx_cell('=CMD()') == "'=CMD()"
    assert _safe_xlsx_cell('normal') == 'normal'
