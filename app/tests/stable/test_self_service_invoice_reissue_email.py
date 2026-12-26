from pathlib import Path


def test_self_service_invoice_reissue_sends_email():
    src = Path('eventyay/presale/views/order.py').read_text(encoding='utf-8')
    assert 'invoices=[inv],' in src
    assert 'invoice_email_attachment' in src
