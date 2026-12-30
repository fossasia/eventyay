import rules

import eventyay.orga.permissions  # noqa: F401


def test_legacy_change_settings_alias_is_removed():
    assert not rules.perm_exists('base.change_settings')
    assert rules.perm_exists('base.orga_view_speaker_emails')