from eventyay.control.forms.server_management import ProfileForm


def test_profile_form_meta_fields_excludes_password():
    assert 'password' not in ProfileForm.Meta.fields
