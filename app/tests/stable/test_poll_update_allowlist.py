from pathlib import Path


def test_update_poll_uses_field_allowlist():
    src = Path('eventyay/base/services/poll.py').read_text(encoding='utf-8')
    assert 'ALLOWED_POLL_UPDATE_FIELDS' in src
    assert 'if key in ALLOWED_POLL_UPDATE_FIELDS:' in src
