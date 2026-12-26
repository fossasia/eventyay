from pathlib import Path


def test_cfp_speaker_lock_runs_unconditionally_for_persisted_user():
    src = Path('eventyay/base/models/cfp.py').read_text(encoding='utf-8')
    assert "if getattr(user, 'pk', None):" in src
    assert "if self.max_proposals_per_speaker and getattr(user, 'pk', None):" not in src
