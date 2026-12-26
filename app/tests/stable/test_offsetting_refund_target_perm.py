from pathlib import Path


def test_offsetting_refund_checks_target_event_permission():
    src = Path('eventyay/control/views/orders.py').read_text(encoding='utf-8')
    assert "Order.objects.select_related('event').get(" in src
    assert "self.request.user.has_event_permission(" in src
    assert "'can_change_orders'," in src
