from decimal import Decimal
from unittest.mock import MagicMock

from eventyay.base.models.orders import Order
from eventyay.base.services.invoices import invoice_qualified


def test_invoice_qualified_excludes_canceled_and_expired_orders():
    for st in (Order.STATUS_CANCELED, Order.STATUS_EXPIRED):
        order = MagicMock(status=st, total=Decimal('50.00'))
        order.event.settings.get.return_value = False
        assert invoice_qualified(order) is False
