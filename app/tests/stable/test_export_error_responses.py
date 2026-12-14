from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from reportlab.platypus.doctemplate import LayoutError

from eventyay.base.services import export as export_module


@pytest.mark.parametrize(
    ('error', 'message'),
    [
        (RuntimeError('internal provider detail'), 'An error occurred while generating your export.'),
        (LayoutError('internal reportlab detail'), 'Your data table is too big for a PDF page.'),
    ],
)
def test_event_export_provides_safe_failure_message(monkeypatch, error, message):
    event = SimpleNamespace(settings=SimpleNamespace(locale='en', region=None, timezone='UTC'))
    exporter = Mock(identifier='example')
    exporter.render.side_effect = error
    monkeypatch.setattr(export_module.CachedFile.objects, 'get', Mock())
    monkeypatch.setattr(
        export_module.register_data_exporters, 'send', Mock(return_value=[(None, lambda *_: exporter)])
    )

    with pytest.raises(export_module.ExportError) as raised:
        export_module.export.run(event, 'file', 'example', {})

    assert str(raised.value).startswith(message)
    assert str(error) not in str(raised.value)
    assert raised.value.__cause__ is error
