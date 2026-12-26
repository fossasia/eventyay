from pathlib import Path


def test_reserve_voucher_does_not_refresh_event_again():
    src = Path('eventyay/base/models/waitinglist.py').read_text(encoding='utf-8')
    idx = src.index('def reserve_voucher(')
    end = src.index('remaining = target.check_quotas(', idx)
    assert 'self.event.refresh_from_db()' not in src[idx:end]
