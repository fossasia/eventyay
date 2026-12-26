from pathlib import Path


def test_organizer_export_checks_giftcard_permission():
    src = Path('eventyay/control/views/organizer.py').read_text(encoding='utf-8')
    assert "can_manage_gift_cards" in src
    assert "('giftcardlist', 'giftcardredemptionlist')" in src
