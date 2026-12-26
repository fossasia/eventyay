from pathlib import Path


def test_invoice_dates_use_event_timezone():
    src = Path('eventyay/base/services/invoices.py').read_text(encoding='utf-8')
    assert 'cancellation.date = timezone.now().astimezone(invoice.event.timezone).date()' in src
    assert 'timezone.now().date()' not in src
