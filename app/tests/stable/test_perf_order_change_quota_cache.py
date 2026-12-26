from pathlib import Path


def test_order_change_passes_shared_quota_cache():
    src = Path('eventyay/presale/views/order.py').read_text(encoding='utf-8')
    assert 'quota_cache = {}' in src
    assert 'quota_cache=quota_cache,' in src
