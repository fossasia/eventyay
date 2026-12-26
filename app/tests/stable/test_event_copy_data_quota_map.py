from pathlib import Path


def test_event_copy_data_send_includes_quota_map():
    src = Path('eventyay/base/models/event.py').read_text(encoding='utf-8')
    assert 'quota_map=quota_map,' in src
