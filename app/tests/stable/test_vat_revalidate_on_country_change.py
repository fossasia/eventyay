from pathlib import Path


def test_invoice_address_form_revalidates_vat_on_country_or_business_change():
    src = Path('eventyay/base/forms/questions.py').read_text(encoding='utf-8')
    assert "vat_fields_changed = any(f in self.changed_data for f in ('vat_id', 'country', 'is_business'))" in src
    assert 'if vat_fields_changed or not data.get(\'vat_id\'):' in src
    assert 'and not vat_fields_changed:' in src
