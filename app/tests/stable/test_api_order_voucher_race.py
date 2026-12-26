from pathlib import Path


def test_api_order_create_locks_voucher_before_checking_redemptions():
    src = Path('eventyay/api/serializers/order.py').read_text(encoding='utf-8')
    assert "v = Voucher.objects.select_for_update().get(pk=pos_data['voucher'].pk)" in src
