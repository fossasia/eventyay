from decimal import Decimal
from types import SimpleNamespace

import pytest
from django.core.exceptions import ValidationError

from eventyay.control.views.vouchers import _validate_voucher_group_budget


def test_validate_voucher_group_budget_rejects_mixed_budget_with_included_addons():
    vouchers = [
        SimpleNamespace(
            value=Decimal('0.00'),
            price_mode='none',
            budget=None,
            all_addons_included=False,
            all_bundles_included=False,
        ),
        SimpleNamespace(
            value=Decimal('0.00'),
            price_mode='none',
            budget=Decimal('25.00'),
            all_addons_included=False,
            all_bundles_included=False,
        ),
    ]
    form = SimpleNamespace(cleaned_data={'all_addons_included': True})

    with pytest.raises(ValidationError):
        _validate_voucher_group_budget(vouchers, form, {'all_addons_included'})


def test_validate_voucher_group_budget_rejects_budget_when_voucher_has_included_bundles():
    vouchers = [
        SimpleNamespace(
            value=Decimal('0.00'),
            price_mode='none',
            budget=None,
            all_addons_included=False,
            all_bundles_included=True,
        ),
    ]
    form = SimpleNamespace(cleaned_data={'budget': Decimal('10.00')})

    with pytest.raises(ValidationError):
        _validate_voucher_group_budget(vouchers, form, {'budget'})
