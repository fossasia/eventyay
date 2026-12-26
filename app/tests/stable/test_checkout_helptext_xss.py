from pathlib import Path


def test_form_renderer_escapes_help_text():
    src = Path('eventyay/presale/forms/renderers.py').read_text(encoding='utf-8')
    assert 'text=conditional_escape(text)' in src
