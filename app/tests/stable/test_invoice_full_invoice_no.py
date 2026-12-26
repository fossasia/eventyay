from pathlib import Path


def test_invoice_save_sets_full_invoice_no_before_insert():
    src = Path('eventyay/base/models/invoices.py').read_text(encoding='utf-8')
    target = src.index('try:\n                    with transaction.atomic():\n                        return super().save(*args, **kwargs)')
    assert 'self.full_invoice_no = self.prefix + self.invoice_no' in src[target - 100 : target]
