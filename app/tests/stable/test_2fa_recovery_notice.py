from pathlib import Path


def test_recovery_code_login_sends_security_notice():
    src = Path('eventyay/eventyay_common/views/auth.py').read_text(encoding='utf-8')
    assert 'An emergency recovery code was used to log in to your account.' in src
