from pathlib import Path


def test_oauth_authorization_view_checks_session_validity():
    src = Path('eventyay/api/views/oauth.py').read_text(encoding='utf-8')
    assert 'assert_session_valid(request)' in src
    assert 'except (SessionInvalid, SessionReauthRequired):' in src
