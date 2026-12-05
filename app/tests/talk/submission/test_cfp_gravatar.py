import pytest

from eventyay.orga.forms.cfp import CfPBuiltinFieldSettingsForm, CfPSettingsForm


@pytest.mark.django_db
def test_speaker_photo_field_settings_have_no_external_photo_option(event):
    form = CfPBuiltinFieldSettingsForm(event=event, field_key='avatar')

    assert set(form.fields) == {'label', 'help_text'}
    assert not hasattr(event.cfp, 'enable_gravatar')


@pytest.mark.django_db
def test_general_cfp_settings_ignore_legacy_photo_option(event):
    event.cfp.settings['cfp_enable_gravatar'] = False
    event.cfp.save(update_fields=['settings'])
    form = CfPSettingsForm(obj=event, read_only=False)

    assert 'cfp_enable_gravatar' not in form.fields
