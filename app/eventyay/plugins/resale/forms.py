from __future__ import annotations

from decimal import Decimal

from django import forms
from django.conf import settings
from django.utils.translation import gettext_lazy as _

from eventyay.base.forms import SettingsForm
from eventyay.base.models import Product
from eventyay.helpers.money import change_decimal_field

from .settings import FEE_MODE_CHOICES, MAX_PRICE_CHOICES, MAX_PRICE_PERCENT


class ResaleSettingsForm(SettingsForm):
    resale_enabled = forms.BooleanField(
        label=_('Enable ticket resale marketplace'),
        required=False,
        help_text=_('When enabled, attendees can list eligible tickets and buyers can purchase them.'),
    )
    resale_suspended = forms.BooleanField(
        label=_('Suspend marketplace'),
        required=False,
        help_text=_('Temporarily close buying and selling without clearing configuration.'),
    )
    resale_products = forms.ModelMultipleChoiceField(
        label=_('Eligible ticket types'),
        required=False,
        queryset=Product.objects.none(),
        widget=forms.CheckboxSelectMultiple,
        help_text=_(
            'Leave empty to allow all admission ticket types. Non-admission products '
            '(merchandise, add-ons) are never eligible.'
        ),
    )
    resale_fee_mode = forms.ChoiceField(
        label=_('Processing fee type'),
        choices=FEE_MODE_CHOICES,
    )
    resale_fee_fixed = forms.DecimalField(
        label=_('Fixed processing fee'),
        min_value=Decimal('0.00'),
        decimal_places=2,
        max_digits=10,
        required=False,
    )
    resale_fee_percent = forms.DecimalField(
        label=_('Percentage processing fee'),
        min_value=Decimal('0.00'),
        max_value=Decimal('100.00'),
        decimal_places=2,
        max_digits=5,
        required=False,
    )
    resale_available_from = forms.SplitDateTimeField(
        label=_('Marketplace opens'),
        required=False,
    )
    resale_available_until = forms.SplitDateTimeField(
        label=_('Marketplace closes'),
        required=False,
    )
    resale_max_price_mode = forms.ChoiceField(
        label=_('Maximum resale price'),
        choices=MAX_PRICE_CHOICES,
        help_text=_('Applies to new listings and relisted tickets only. Existing listings keep their agreed prices.'),
    )
    resale_max_price_percent = forms.DecimalField(
        label=_('Maximum percentage of original purchase price'),
        min_value=Decimal('0.01'),
        max_value=Decimal('100.00'),
        decimal_places=2,
        max_digits=5,
        required=False,
        help_text=_(
            'Required when the percentage limit is selected. The original purchase price is always an upper limit.'
        ),
    )
    resale_reservation_minutes = forms.IntegerField(
        label=_('Buyer reservation period (minutes)'),
        min_value=1,
        max_value=24 * 60,
        help_text=_('How long a reserved listing stays held during checkout.'),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        product_ids = [
            int(p) for p in (self.obj.settings.get('resale_products', as_type=list) or []) if str(p).isdigit()
        ]
        # Keep previously configured products visible even if they were deactivated,
        # so saving unrelated settings cannot silently clear the allow-list.
        active = self.obj.products.filter(admission=True, active=True)
        configured = self.obj.products.filter(pk__in=product_ids)
        self.fields['resale_products'].queryset = (
            (active | configured).distinct().order_by('category__position', 'position', 'name')
        )
        self.initial['resale_products'] = self.fields['resale_products'].queryset.filter(pk__in=product_ids)

    def clean(self):
        cleaned = super().clean()
        if cleaned.get('resale_max_price_mode') == MAX_PRICE_PERCENT:
            if 'resale_max_price_percent' in cleaned and cleaned['resale_max_price_percent'] is None:
                self.add_error('resale_max_price_percent', _('Enter a percentage greater than zero and up to 100.'))
        elif cleaned.get('resale_max_price_percent') is None and 'resale_max_price_percent' in cleaned:
            cleaned['resale_max_price_percent'] = Decimal('100.00')
        opens = cleaned.get('resale_available_from')
        closes = cleaned.get('resale_available_until')
        if opens and closes and closes <= opens:
            raise forms.ValidationError(_('The closing date must be after the opening date.'))
        return cleaned

    def save(self):
        # HierarkeyForm.save() reads every declared field from cleaned_data.
        # Persist product PKs as strings; do not pop the key before super().save().
        products = self.cleaned_data.get('resale_products') or []
        self.cleaned_data['resale_products'] = [str(p.pk) for p in products]
        return super().save()


class ResaleSellForm(forms.Form):
    price = forms.DecimalField(
        label=_('Your asking price'),
        min_value=Decimal('0.01'),
        decimal_places=2,
        max_digits=13,
    )
    confirm = forms.BooleanField(
        label=_('I understand the resale conditions and want to list this ticket.'),
        required=True,
    )

    def __init__(self, *args, max_price=None, currency=None, **kwargs):
        self.max_price = max_price
        super().__init__(*args, **kwargs)
        if currency:
            places = settings.CURRENCY_PLACES.get(currency, 2)
            self.fields['price'].min_value = Decimal(1).scaleb(-places)
            # The declared field's min validator retains its 0.01 bound;
            # enforce the event's precision through the explicit price check.
            change_decimal_field(self.fields['price'], currency)
        if max_price is not None:
            self.fields['price'].max_value = max_price
            self.fields['price'].widget.attrs['max'] = str(max_price)
            self.fields['price'].help_text = _('Maximum: {price}').format(price=max_price)

    def clean_price(self):
        price = self.cleaned_data['price']
        if price < self.fields['price'].min_value:
            raise forms.ValidationError(_('The resale price must be greater than zero.'))
        if self.max_price is not None and price > self.max_price:
            raise forms.ValidationError(
                _('The price cannot exceed the maximum resale price of {price}.').format(price=self.max_price)
            )
        return price
