from pathlib import Path


def test_profile_form_meta_fields_excludes_password():
    src = Path('eventyay/control/forms/server_management.py').read_text(encoding='utf-8')
    idx = src.index('class ProfileForm(')
    end = src.index('class EventForm(', idx)
    body = src[idx:end]
    assert 'fields = ("email",)' in body
    assert 'fields = ("email", "password")' not in body
