from pathlib import Path


def test_waitinglist_csv_neutralizes_formula_prefixes():
    src = Path('eventyay/control/views/waitinglist.py').read_text(encoding='utf-8')
    assert "c[0] in ('=', '+', '-', '@'," in src
    assert "f\"'{c}\"" in src
