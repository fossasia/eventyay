from copy import copy
from decimal import Decimal

from django.conf import settings
from django.core.validators import DecimalValidator
from django.forms import NumberInput, TextInput
from django.utils import formats


class DecimalTextInput(TextInput):
    def __init__(self, *args, **kwargs):
        self.places = kwargs.pop('places', 2)
        super().__init__(*args, **kwargs)

    def format_value(self, value):
        """
        Return a value as it should appear when rendered in a template.
        """
        if value == '' or value is None:
            return None
        if isinstance(value, str):
            return value
        if not isinstance(value, Decimal):
            value = Decimal(value)
        return formats.localize_input(value.quantize(Decimal('1') / 10**self.places))


def change_decimal_field(field, currency):
    places = settings.CURRENCY_PLACES.get(currency, 2)
    field.decimal_places = places
    field.localize = True
    if isinstance(field.widget, NumberInput):
        field.widget.attrs['step'] = str(Decimal('1') / 10**places).lower()
        field.widget.attrs.setdefault('min', '0')
    elif isinstance(field.widget, TextInput):
        field.widget = DecimalTextInput(places=places)
    # Django deep-copies fields, but intentionally shares their validator instances.
    for index, validator in enumerate(field.validators):
        if isinstance(validator, DecimalValidator):
            field_validator = copy(validator)
            field_validator.decimal_places = places
            field.validators[index] = field_validator
