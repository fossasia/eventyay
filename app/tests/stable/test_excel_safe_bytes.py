from eventyay.base.exporter import excel_safe


def test_excel_safe_decodes_bytes():
    assert excel_safe(b'hello') == 'hello'
    assert excel_safe(b'bad\x00char') == 'badchar'
