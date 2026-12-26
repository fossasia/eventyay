from pathlib import Path


def test_invoice_paragraph_fields_use_nh3_clean():
    src = Path('eventyay/base/invoice.py').read_text(encoding='utf-8')
    assert 'nh3.clean(self.invoice.introductory_text, tags=set())' in src
    assert 'nh3.clean(self.invoice.payment_provider_text, tags=set())' in src
    assert 'nh3.clean(self.invoice.additional_text, tags=set())' in src
    assert "nh3.clean(line.description, tags={'br', 'b', 'i', 'u'})" in src
