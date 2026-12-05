from datetime import timedelta

from django.core.files import File
from django.utils.crypto import get_random_string
from django.utils.timezone import now
from django.utils.translation import gettext, gettext_lazy
from rest_framework import serializers
from rest_framework.exceptions import ValidationError

from eventyay.api.serializers.i18n import I18nAwareModelSerializer
from eventyay.api.serializers.order import (
    AnswerCreateSerializer,
    AnswerSerializer,
    InlineSeatSerializer,
)
from eventyay.base.models import Quota, Seat
from eventyay.base.models.orders import CartPosition
from eventyay.base.services.cart import error_messages
from eventyay.base.services.pricing import get_price
from eventyay.base.settings import GlobalSettingsObject


class CartPositionSerializer(I18nAwareModelSerializer):
    """Serializer for representing CartPosition instances with nested answers and seat details."""

    answers = AnswerSerializer(many=True)
    seat = InlineSeatSerializer()

    class Meta:
        model = CartPosition
        fields = (
            'id',
            'cart_id',
            'product',
            'variation',
            'price',
            'attendee_name',
            'attendee_name_parts',
            'attendee_email',
            'voucher',
            'addon_to',
            'subevent',
            'datetime',
            'expires',
            'includes_tax',
            'answers',
            'seat',
        )


class CartPositionCreateSerializer(I18nAwareModelSerializer):
    """Serializer for validating and creating new CartPosition instances."""

    answers = AnswerCreateSerializer(many=True, required=False, allow_null=True)
    expires = serializers.DateTimeField(required=False)
    attendee_name = serializers.CharField(required=False, allow_null=True)
    seat = serializers.CharField(required=False, allow_null=True)
    sales_channel = serializers.CharField(required=False, default='web')

    class Meta:
        model = CartPosition
        fields = (
            'cart_id',
            'product',
            'variation',
            'price',
            'attendee_name',
            'attendee_name_parts',
            'attendee_email',
            'subevent',
            'expires',
            'includes_tax',
            'answers',
            'seat',
            'sales_channel',
        )

    def create(self, validated_data):
        """Create a cart position within an event lock, allocating quotas, seats, and optional answers."""
        answers_data = validated_data.pop('answers', None) or []
        if not validated_data.get('cart_id'):
            cid = f'{get_random_string(48)}@api'
            while CartPosition.objects.filter(cart_id=cid).exists():
                cid = f'{get_random_string(48)}@api'
            validated_data['cart_id'] = cid

        if not validated_data.get('expires'):
            validated_data['expires'] = now() + timedelta(
                minutes=int(GlobalSettingsObject().settings.get('reservation_time', default=30) or 30)
            )

        with self.context['event'].lock():
            new_quotas = (
                validated_data.get('variation').quotas.filter(subevent=validated_data.get('subevent'))
                if validated_data.get('variation')
                else validated_data.get('product').quotas.filter(subevent=validated_data.get('subevent'))
            )
            if len(new_quotas) == 0:
                raise ValidationError(
                    gettext_lazy('The product "{}" is not assigned to a quota.').format(
                        str(validated_data.get('product'))
                    )
                )
            for quota in new_quotas:
                avail = quota.availability()
                if avail[0] != Quota.AVAILABILITY_OK or (avail[1] is not None and avail[1] < 1):
                    raise ValidationError(
                        gettext_lazy(
                            'There is not enough quota available on quota "{}" to perform the operation.'
                        ).format(quota.name)
                    )
            attendee_name = validated_data.pop('attendee_name', '')
            if attendee_name and not validated_data.get('attendee_name_parts'):
                validated_data['attendee_name_parts'] = {'_legacy': attendee_name}

            seated = (
                validated_data.get('product')
                .seat_category_mappings.filter(subevent=validated_data.get('subevent'))
                .exists()
            )
            if validated_data.get('seat'):
                if not seated:
                    raise ValidationError('The specified product does not allow to choose a seat.')
                try:
                    seat = self.context['event'].seats.get(
                        seat_guid=validated_data['seat'],
                        subevent=validated_data.get('subevent'),
                    )
                except Seat.DoesNotExist:
                    raise ValidationError('The specified seat does not exist.')
                except Seat.MultipleObjectsReturned:
                    raise ValidationError('The specified seat ID is not unique.')
                else:
                    validated_data['seat'] = seat
                    if not seat.is_available(
                        sales_channel=validated_data.get('sales_channel', 'web'),
                        distance_ignore_cart_id=validated_data['cart_id'],
                    ):
                        raise ValidationError(
                            gettext_lazy('The selected seat "{seat}" is not available.').format(seat=seat.name)
                        )
            elif seated:
                raise ValidationError('The specified product requires to choose a seat.')

            validated_data.pop('sales_channel', 'web')
            cp = CartPosition.objects.create(event=self.context['event'], **validated_data)

        for answ_data in answers_data:
            options = answ_data.pop('options', [])
            if isinstance(answ_data.get('answer'), File):
                an = answ_data.pop('answer')
                answ = cp.answers.create(**answ_data, answer='')
                answ.file.save(an.name, an, save=False)
                answ.answer = 'file://' + answ.file.name
                answ.save()
            else:
                if answ_data.get('answer') is None:
                    answ_data['answer'] = ''
                answ = cp.answers.create(**answ_data)
                if options:
                    answ.options.add(*options)
        return cp

    def validate_cart_id(self, cid):
        """Ensure cart_id ends in @api or is empty."""
        if cid and not cid.endswith('@api'):
            raise ValidationError('Cart ID should end in @api or be empty.')
        return cid

    def validate_product(self, product):
        """Ensure product belongs to the current event and is active."""
        if product.event != self.context['event']:
            raise ValidationError('The specified product does not belong to this event.')
        if not product.active:
            raise ValidationError('The specified product is not active.')
        return product

    def validate_subevent(self, subevent):
        """Validate subevent presence based on whether event has subevents."""
        if self.context['event'].has_subevents:
            if not subevent:
                raise ValidationError('You need to set a subevent.')
            if subevent.event != self.context['event']:
                raise ValidationError('The specified subevent does not belong to this event.')
        elif subevent:
            raise ValidationError('You cannot set a subevent for this event.')
        return subevent

    def validate(self, data):
        """Validate cross-field requirements including variations and attendee names."""
        if data.get('product'):
            if data.get('product').has_variations:
                if not data.get('variation'):
                    raise ValidationError('You should specify a variation for this product.')
                else:
                    if data.get('variation').product != data.get('product'):
                        raise ValidationError('The specified variation does not belong to the specified product.')
            elif data.get('variation'):
                raise ValidationError('You cannot specify a variation for this product.')
        if data.get('attendee_name') and data.get('attendee_name_parts'):
            raise ValidationError(
                {'attendee_name': ['Do not specify attendee_name if you specified attendee_name_parts.']}
            )
        product = data.get('product')
        if product and product.free_price and data.get('price') is not None:
            try:
                get_price(
                    product,
                    data.get('variation'),
                    voucher=data.get('voucher'),
                    custom_price=data['price'],
                    subevent=data.get('subevent'),
                    custom_price_is_net=not data.get('includes_tax', True),
                )
            except ValueError as e:
                code, *args = e.args
                if code == 'price_too_high':
                    message = gettext(error_messages['price_too_high'])
                elif code in ('price_too_low', 'price_too_high_max') and len(args) >= 3:
                    message = gettext(error_messages[code]) % {'min': args[0], 'max': args[1], 'currency': args[2]}
                elif code == 'price_too_low':
                    message = gettext(error_messages['price_too_low_min_only']) % ' '.join(args)
                else:
                    raise
                raise ValidationError({'price': [message]})
        return data
