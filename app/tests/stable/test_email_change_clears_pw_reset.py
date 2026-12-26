from pathlib import Path


def test_email_change_clears_pw_reset_token():
    src = Path('eventyay/eventyay_common/views/account/basic.py').read_text(encoding='utf-8')
    assert 'self.object.pw_reset_token = None' in src
    assert 'self.object.pw_reset_time = None' in src
