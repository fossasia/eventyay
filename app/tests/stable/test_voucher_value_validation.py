from datetime import timedelta
from decimal import Decimal

import pytest
from django.core.exceptions import ValidationError
from django.utils.timezone import now
from django_scopes import scope

from eventyay.api.serializers.voucher import VoucherSerializer
from eventyay.base.models import Event, Organizer, Product, Voucher
from eventyay.base.models.choices import PriceModeChoices
from eventyay.base.models.vouchers import InvoiceVoucher
from eventyay.control.forms.admin.vouchers import InvoiceVoucherForm
from eventyay.control.forms.vouchers import VoucherBulkForm, VoucherForm, VoucherGroupForm


@pytest.fixture
def event():
    organizer = Organizer.objects.create(name='Dummy', slug='dummy')
    event = Event.objects.create(
        organizer=organizer,
        name='Dummy',
        slug='dummy',
        date_from=now() + timedelta(days=30),
    )
    with scope(organizer=organizer):
        yield event


@pytest.fixture
def product(event):
    product = Product.objects.create(event=event, name='Ticket', default_price=Decimal('50.00'))
    event.quotas.create(name='Q', size=10).products.add(product)
    return product


@pytest.mark.parametrize(
    'price_mode',
    [PriceModeChoices.SET, PriceModeChoices.SUBTRACT, PriceModeChoices.PERCENT, 'set', 'subtract', 'percent'],
)
def test_clean_value_and_budget_requires_value_for_price_effects(price_mode):
    with pytest.raises(ValidationError) as exc_info:
        Voucher.clean_value_and_budget({'price_mode': price_mode, 'value': None})
    assert 'value' in exc_info.value.message_dict


@pytest.mark.parametrize(
    'data',
    [
        {'price_mode': PriceModeChoices.NONE, 'value': None},
        {'price_mode': 'none', 'value': None},
        {'value': None},
        {'price_mode': PriceModeChoices.SET, 'value': Decimal('0.00')},
        {'price_mode': PriceModeChoices.SUBTRACT, 'value': Decimal('0.00')},
        {'price_mode': PriceModeChoices.PERCENT, 'value': Decimal('0.00')},
    ],
)
def test_clean_value_and_budget_allows_none_mode_and_zero_value(data):
    Voucher.clean_value_and_budget(data)


@pytest.mark.django_db
@pytest.mark.parametrize('price_mode', [PriceModeChoices.SET, PriceModeChoices.SUBTRACT, PriceModeChoices.PERCENT])
def test_voucher_model_full_clean_rejects_empty_value_for_price_effect(event, price_mode):
    voucher = Voucher(event=event, code='SPEAKER2027', price_mode=price_mode, value=None)
    with pytest.raises(ValidationError) as exc_info:
        voucher.full_clean()
    assert 'value' in exc_info.value.message_dict


@pytest.mark.django_db
def test_voucher_model_full_clean_allows_none_mode_with_empty_value(event):
    voucher = Voucher(event=event, code='NOEFFECT1', price_mode=PriceModeChoices.NONE, value=None)
    voucher.full_clean()


@pytest.mark.django_db
@pytest.mark.parametrize('price_mode', [PriceModeChoices.SET, PriceModeChoices.SUBTRACT, PriceModeChoices.PERCENT])
def test_invoice_voucher_model_full_clean_rejects_empty_value_for_price_effect(price_mode):
    voucher = InvoiceVoucher(code='FEEVOUCHER1', price_mode=price_mode, value=None)
    with pytest.raises(ValidationError) as exc_info:
        voucher.full_clean()
    assert 'value' in exc_info.value.message_dict


@pytest.mark.django_db
def test_invoice_voucher_model_full_clean_allows_none_mode_with_empty_value():
    voucher = InvoiceVoucher(code='FEEVOUCHER2', price_mode=PriceModeChoices.NONE, value=None)
    voucher.full_clean()


@pytest.mark.django_db
@pytest.mark.parametrize('price_mode', ['set', 'subtract', 'percent'])
def test_voucher_form_rejects_empty_value_for_price_effect(event, product, price_mode):
    form = VoucherForm(
        data={
            'code': 'SPEAKER2027',
            'max_usages': '1',
            'price_mode': price_mode,
            'value': '',
            'productvar': str(product.pk),
            'show_hidden_products': 'on',
        },
        instance=Voucher(event=event),
    )
    assert not form.is_valid()
    assert 'value' in form.errors
    assert len(form.errors['value']) == 1


@pytest.mark.django_db
@pytest.mark.parametrize(
    ('price_mode', 'value'),
    [
        ('none', ''),
        ('set', '0.00'),
        ('subtract', '10.00'),
        ('percent', '25.00'),
    ],
)
def test_voucher_form_accepts_valid_price_mode_and_value(event, product, price_mode, value):
    form = VoucherForm(
        data={
            'code': 'VALIDCODE1',
            'max_usages': '1',
            'price_mode': price_mode,
            'value': value,
            'productvar': str(product.pk),
            'show_hidden_products': 'on',
        },
        instance=Voucher(event=event),
    )
    assert form.is_valid(), form.errors


@pytest.mark.django_db
def test_voucher_form_does_not_stack_missing_value_error_on_invalid_decimal(event, product):
    form = VoucherForm(
        data={
            'code': 'BADDEC1',
            'max_usages': '1',
            'price_mode': 'set',
            'value': 'not-a-number',
            'productvar': str(product.pk),
            'show_hidden_products': 'on',
        },
        instance=Voucher(event=event),
    )
    assert not form.is_valid()
    assert 'value' in form.errors
    assert len(form.errors['value']) == 1


@pytest.mark.django_db
def test_voucher_bulk_form_rejects_empty_value_for_price_effect(event, product):
    form = VoucherBulkForm(
        data={
            'codes': 'BULKCODE1\nBULKCODE2',
            'max_usages': '1',
            'price_mode': 'set',
            'value': '',
            'productvar': str(product.pk),
            'show_hidden_products': 'on',
        },
        instance=Voucher(event=event),
    )
    assert not form.is_valid()
    assert 'value' in form.errors


@pytest.mark.django_db
def test_voucher_group_form_allows_unchanged_mixed_value_and_rejects_new_mode_without_value(event, product):
    voucher = event.vouchers.create(
        code='GROUP01',
        tag='speakers',
        product=product,
        price_mode='percent',
        value=Decimal('10.00'),
    )
    form_unchanged = VoucherGroupForm(
        data={
            'tag': 'speakers',
            'max_usages': '1',
            'price_mode': 'percent',
            'value': '',
            'productvar': str(product.pk),
            'show_hidden_products': 'on',
            'comment': 'Updated note',
        },
        instance=voucher,
        mixed_fields={'value'},
        initial={'value': None},
    )
    assert form_unchanged.is_valid(), form_unchanged.errors

    form_mode_changed = VoucherGroupForm(
        data={
            'tag': 'speakers',
            'max_usages': '1',
            'price_mode': 'set',
            'value': '',
            'productvar': str(product.pk),
            'show_hidden_products': 'on',
        },
        instance=voucher,
        mixed_fields={'value'},
        initial={'value': None},
    )
    assert not form_mode_changed.is_valid()
    assert 'value' in form_mode_changed.errors


@pytest.mark.django_db
def test_voucher_group_form_does_not_stack_error_on_invalid_decimal_with_mixed_value(event, product):
    voucher = event.vouchers.create(
        code='GROUPBAD1',
        tag='speakers',
        product=product,
        price_mode='percent',
        value=None,
    )
    form = VoucherGroupForm(
        data={
            'tag': 'speakers',
            'max_usages': '1',
            'price_mode': 'percent',
            'value': 'not-a-number',
            'productvar': str(product.pk),
            'show_hidden_products': 'on',
        },
        instance=voucher,
        mixed_fields={'value'},
        initial={'value': None},
    )
    assert not form.is_valid()
    assert 'value' in form.errors
    assert len(form.errors['value']) == 1


@pytest.mark.django_db
def test_voucher_group_form_rejects_clearing_uniform_value_when_price_mode_is_mixed(event, product):
    voucher = event.vouchers.create(
        code='GROUPMIX1',
        tag='speakers',
        product=product,
        price_mode='set',
        value=Decimal('10.00'),
    )
    form_cleared = VoucherGroupForm(
        data={
            'tag': 'speakers',
            'max_usages': '1',
            'price_mode': '',
            'value': '',
            'productvar': str(product.pk),
            'show_hidden_products': 'on',
        },
        instance=voucher,
        mixed_fields={'price_mode'},
        initial={'price_mode': None},
    )
    assert not form_cleared.is_valid()
    assert 'value' in form_cleared.errors
    assert len(form_cleared.errors['value']) == 1

    form_zero = VoucherGroupForm(
        data={
            'tag': 'speakers',
            'max_usages': '1',
            'price_mode': '',
            'value': '0.00',
            'productvar': str(product.pk),
            'show_hidden_products': 'on',
        },
        instance=voucher,
        mixed_fields={'price_mode'},
        initial={'price_mode': None},
    )
    assert form_zero.is_valid(), form_zero.errors

    form_invalid_decimal = VoucherGroupForm(
        data={
            'tag': 'speakers',
            'max_usages': '1',
            'price_mode': '',
            'value': 'not-a-number',
            'productvar': str(product.pk),
            'show_hidden_products': 'on',
        },
        instance=voucher,
        mixed_fields={'price_mode'},
        initial={'price_mode': None},
    )
    assert not form_invalid_decimal.is_valid()
    assert 'value' in form_invalid_decimal.errors
    assert len(form_invalid_decimal.errors['value']) == 1

    form_both_mixed = VoucherGroupForm(
        data={
            'tag': 'speakers',
            'max_usages': '1',
            'price_mode': '',
            'value': '',
            'productvar': str(product.pk),
            'show_hidden_products': 'on',
            'comment': 'Keep both unchanged',
        },
        instance=voucher,
        mixed_fields={'price_mode', 'value'},
        initial={'price_mode': None, 'value': None},
    )
    assert form_both_mixed.is_valid(), form_both_mixed.errors


@pytest.mark.django_db
@pytest.mark.parametrize('waiver_type', ['percent', 'subtract'])
def test_invoice_voucher_form_keeps_single_specific_error_for_empty_value(waiver_type):
    valid_until = now() + timedelta(days=30)
    form = InvoiceVoucherForm(
        data={
            'code': 'ADMINVOUCH1',
            'status': InvoiceVoucher.STATUS_ACTIVE,
            'valid_until_0': f'{valid_until:%Y-%m-%d}',
            'valid_until_1': '12:00:00',
            'waiver_type': waiver_type,
            'value': '',
            'max_usages': '1',
            'scope_type': 'platform_wide',
        }
    )
    assert not form.is_valid()
    assert 'value' in form.errors
    assert len(form.errors['value']) == 1


@pytest.mark.django_db
@pytest.mark.parametrize('waiver_type', ['percent', 'subtract'])
def test_invoice_voucher_form_accepts_zero_value(waiver_type):
    valid_until = now() + timedelta(days=30)
    form = InvoiceVoucherForm(
        data={
            'code': 'ADMINZERO1',
            'status': InvoiceVoucher.STATUS_ACTIVE,
            'valid_until_0': f'{valid_until:%Y-%m-%d}',
            'valid_until_1': '12:00:00',
            'waiver_type': waiver_type,
            'value': '0.00',
            'max_usages': '1',
            'scope_type': 'platform_wide',
        }
    )
    assert form.is_valid(), form.errors


@pytest.mark.django_db
@pytest.mark.parametrize('waiver_type', ['percent', 'subtract'])
def test_invoice_voucher_form_does_not_stack_error_on_invalid_decimal(waiver_type):
    valid_until = now() + timedelta(days=30)
    form = InvoiceVoucherForm(
        data={
            'code': 'ADMINBAD1',
            'status': InvoiceVoucher.STATUS_ACTIVE,
            'valid_until_0': f'{valid_until:%Y-%m-%d}',
            'valid_until_1': '12:00:00',
            'waiver_type': waiver_type,
            'value': 'not-a-number',
            'max_usages': '1',
            'scope_type': 'platform_wide',
        }
    )
    assert not form.is_valid()
    assert 'value' in form.errors
    assert len(form.errors['value']) == 1


@pytest.mark.django_db
@pytest.mark.parametrize('price_mode', ['set', 'subtract', 'percent'])
@pytest.mark.parametrize('include_value_key', [True, False])
def test_voucher_serializer_rejects_empty_value_for_price_effect(event, price_mode, include_value_key):
    payload = {'code': 'APIVOUCHER1', 'price_mode': price_mode}
    if include_value_key:
        payload['value'] = None
    serializer = VoucherSerializer(data=payload, context={'event': event})
    assert not serializer.is_valid()
    assert 'value' in serializer.errors


@pytest.mark.django_db
@pytest.mark.parametrize(
    'payload',
    [
        {'code': 'APINONE1', 'price_mode': 'none', 'value': None},
        {'code': 'APIZERO1', 'price_mode': 'set', 'value': '0.00'},
    ],
)
def test_voucher_serializer_accepts_none_mode_and_zero_value(event, payload):
    serializer = VoucherSerializer(data=payload, context={'event': event})
    assert serializer.is_valid(), serializer.errors


@pytest.mark.django_db
def test_voucher_serializer_partial_update_validation(event):
    none_voucher = event.vouchers.create(code='PATCHNONE1', price_mode='none', value=None)
    serializer = VoucherSerializer(
        instance=none_voucher,
        data={'price_mode': 'set'},
        partial=True,
        context={'event': event},
    )
    assert not serializer.is_valid()
    assert 'value' in serializer.errors

    set_voucher = event.vouchers.create(code='PATCHSET1', price_mode='set', value=Decimal('10.00'))
    serializer_comment = VoucherSerializer(
        instance=set_voucher,
        data={'comment': 'Keep price'},
        partial=True,
        context={'event': event},
    )
    assert serializer_comment.is_valid(), serializer_comment.errors

    serializer_clear = VoucherSerializer(
        instance=set_voucher,
        data={'value': None},
        partial=True,
        context={'event': event},
    )
    assert not serializer_clear.is_valid()
    assert 'value' in serializer_clear.errors
