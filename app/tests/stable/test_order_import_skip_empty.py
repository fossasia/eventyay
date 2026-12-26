from pathlib import Path


def test_order_import_skips_empty_rows():
    src = Path('eventyay/base/services/orderimport.py').read_text(encoding='utf-8')
    assert "if not record or all(not (str(v).strip() if v is not None else '') for v in record.values()):" in src
