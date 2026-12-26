from pathlib import Path


def test_order_invoice_create_locks_order():
    src = Path('eventyay/control/views/orders.py').read_text(encoding='utf-8')
    idx = src.index('class OrderInvoiceCreate(')
    end = src.index('def get(self, *args, **kwargs):', idx)
    body = src[idx:end]
    assert 'Order.objects.select_for_update().get(pk=self.order.pk)' in body
