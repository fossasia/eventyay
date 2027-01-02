from decimal import ROUND_HALF_UP, Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MinLengthValidator, MinValueValidator
from django.db import models
from django.db.models import F, OuterRef, Q, Subquery, Sum
from django.db.models.functions import Coalesce
from django.utils.crypto import get_random_string
from django.utils.timezone import now
from django.utils.translation import gettext_lazy as _
from django.utils.translation import pgettext_lazy
from django_scopes import ScopedManager, scopes_disabled

from eventyay.base.banlist import banned
from eventyay.base.models import Seat, SeatCategoryMapping

from ..decimal import round_decimal
from .base import LoggedModel
from .choices import PriceModeChoices
from .event import Event, SubEvent
from .orders import Order, OrderPosition
from .product import Product, ProductVariation, Quota


def _generate_random_code(prefix=None):
    charset = list('ABCDEFGHKLMNPQRSTUVWXYZ23456789')
    rnd = None
    while not rnd or banned(rnd):
        rnd = get_random_string(length=settings.ENTROPY['voucher_code'], allowed_chars=charset)
    if prefix:
        return prefix + rnd
    return rnd


@scopes_disabled()
def generate_code(prefix=None):
    while True:
        code = _generate_random_code(prefix=prefix)
        if not Voucher.objects.filter(code__iexact=code).exists():
            return code


class Voucher(LoggedModel):
    """
    A Voucher can reserve ticket quota or allow special prices.

    :param event: The event this voucher is valid for
    :type event: Event
    :param subevent: The date in the event series, if event series are enabled
    :type subevent: SubEvent
    :param code: The secret voucher code
    :type code: str
    :param max_usages: The number of times this voucher can be redeemed
    :type max_usages: int
    :param redeemed: The number of times this voucher already has been redeemed
    :type redeemed: int
    :param valid_until: The expiration date of this voucher (optional)
    :type valid_until: datetime.datetime
    :param block_quota: If set to true, this voucher will reserve quota for its holder
    :type block_quota: bool
    :param allow_ignore_quota: If set to true, this voucher can be redeemed even if the event is sold out
    :type allow_ignore_quota: bool
    :param price_mode: Sets how this voucher affects a product's price. Can be ``none``, ``set``, ``subtract``
                       or ``percent``.
    :type price_mode: str
    :param value: The value by which the price should be modified in the way specified by ``price_mode``.
    :type value: decimal.Decimal
    :param product: If set, the product to sell
    :type product: Product
    :param variation: If set, the variation to sell
    :type variation: ProductVariation
    :param quota: If set, the quota to choose an product from
    :type quota: Quota
    :param limit_products: If set, the voucher applies only to this subset of products
    :type limit_products: list of Product
    :param limit_variations: If set, the voucher applies only to these specific variations
    :type limit_variations: list of ProductVariation
    :param comment: An internal comment that will only be visible to staff, and never displayed to the user
    :type comment: str
    :param tag: Use this field to group multiple vouchers together. If you enter the same value for multiple
                vouchers, you can get statistics on how many of them have been redeemed etc.
    :type tag: str

    Various constraints apply:

    * You need to either select a quota or a product (or leave both empty for all products)
    * You cannot combine a quota with product limits
    * If you select an product that has variations but do not select a variation, you cannot set block_quota
    """

    event = models.ForeignKey(
        Event,
        on_delete=models.CASCADE,
        related_name='vouchers',
        verbose_name=_('Event'),
    )
    subevent = models.ForeignKey(
        SubEvent,
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        verbose_name=pgettext_lazy('subevent', 'Date'),
    )
    code = models.CharField(
        verbose_name=_('Voucher code'),
        max_length=255,
        default=generate_code,
        db_index=True,
        validators=[MinLengthValidator(5)],
    )
    max_usages = models.PositiveIntegerField(
        verbose_name=_('Maximum usages'),
        help_text=_('Number of times this voucher can be redeemed.'),
        default=1,
    )
    redeemed = models.PositiveIntegerField(verbose_name=_('Redeemed'), default=0)
    budget = models.DecimalField(
        verbose_name=_('Maximum discount budget'),
        help_text=_(
            'This is the maximum monetary amount that will be discounted using this voucher across all usages. '
            'If this is sum reached, the voucher can no longer be used.'
        ),
        decimal_places=2,
        max_digits=10,
        null=True,
        blank=True,
        validators=[MinValueValidator(Decimal('0.00'))],
    )
    valid_until = models.DateTimeField(blank=True, null=True, db_index=True, verbose_name=_('Valid until'))
    block_quota = models.BooleanField(
        default=False,
        verbose_name=_('Reserve ticket from quota'),
        help_text=_(
            "If activated, this voucher will be substracted from the affected product's quotas, such that it is "
            'guaranteed that anyone with this voucher code does receive a ticket.'
        ),
    )
    allow_ignore_quota = models.BooleanField(
        default=False,
        verbose_name=_('Allow to bypass quota'),
        help_text=_('If activated, a holder of this voucher code can buy tickets, even if there are none left.'),
    )
    allow_ignore_approval = models.BooleanField(
        default=False,
        verbose_name=_('Allow to bypass approval'),
        help_text=_(
            'If activated, a holder of this voucher code can buy tickets without awaiting approval by the '
            'organiser. This is applicable for products that require approval.'
        ),
    )
    all_addons_included = models.BooleanField(
        default=False,
        verbose_name=_('Offer all add-on products for free when redeeming this voucher'),
    )
    all_bundles_included = models.BooleanField(
        default=False,
        verbose_name=_('Include all bundled products without a designated price when redeeming this voucher'),
    )
    price_mode = models.CharField(
        verbose_name=_('Price mode'),
        max_length=100,
        choices=PriceModeChoices.choices,
        default=PriceModeChoices.NONE,
    )
    value = models.DecimalField(
        verbose_name=_('Voucher value'),
        decimal_places=2,
        max_digits=10,
        null=True,
        blank=True,
        validators=[MinValueValidator(Decimal('0.00'))],
    )
    product = models.ForeignKey(
        Product,
        related_name='vouchers',
        verbose_name=_('Product'),
        null=True,
        blank=True,
        on_delete=models.PROTECT,  # We use a fake version of SET_NULL in Product.delete()
        help_text=_("This product is added to the user's cart if the voucher is redeemed."),
    )
    variation = models.ForeignKey(
        ProductVariation,
        related_name='vouchers',
        null=True,
        blank=True,
        # We use a fake version of SET_NULL in ProductVariation.delete() to avoid the semantic change
        # that would happen if we just set variation to None
        on_delete=models.PROTECT,
        verbose_name=_('Product variation'),
        help_text=_('This variation of the product select above is being used.'),
    )
    quota = models.ForeignKey(
        Quota,
        related_name='vouchers',
        null=True,
        blank=True,
        on_delete=models.PROTECT,  # We use a fake version of SET_NULL in Quota.delete()
        verbose_name=_('Quota'),
        help_text=_('If enabled, the voucher is valid for any product affected by this quota.'),
    )
    limit_products = models.ManyToManyField(
        Product,
        blank=True,
        related_name='limiting_vouchers',
        verbose_name=_('Limited products'),
        help_text=_('If set, the voucher only applies to these products (any variation unless a variation is listed).'),
    )
    limit_variations = models.ManyToManyField(
        ProductVariation,
        blank=True,
        related_name='limiting_vouchers',
        verbose_name=_('Limited variations'),
        help_text=_('If set, the voucher only applies to these specific product variations.'),
    )
    seat = models.ForeignKey(
        Seat,
        related_name='vouchers',
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        verbose_name=_('Specific seat'),
    )
    tag = models.CharField(
        max_length=255,
        verbose_name=_('Tag'),
        blank=True,
        db_index=True,
        help_text=_(
            'You can use this field to group multiple vouchers together. If you enter the same value for '
            'multiple vouchers, you can get statistics on how many of them have been redeemed etc.'
        ),
    )
    comment = models.TextField(
        blank=True,
        verbose_name=_('Comment'),
        help_text=_(
            'The text entered in this field will not be visible to the user and is available for your convenience.'
        ),
    )
    show_hidden_products = models.BooleanField(
        verbose_name=_('Shows hidden products that match this voucher'), default=True
    )

    objects = ScopedManager(organizer='event__organizer')

    class Meta:
        verbose_name = _('Voucher')
        verbose_name_plural = _('Vouchers')
        unique_together = (('event', 'code'),)
        ordering = ('code',)
        constraints = [
            models.CheckConstraint(
                condition=models.Q(budget__isnull=True) | models.Q(budget__gte=Decimal('0.00')),
                name='voucher_budget_gte_zero',
            ),
            models.CheckConstraint(
                condition=models.Q(value__isnull=True) | models.Q(value__gte=Decimal('0.00')),
                name='voucher_value_gte_zero',
            ),
            models.CheckConstraint(
                condition=(
                    ~models.Q(price_mode='percent')
                    | models.Q(value__isnull=True)
                    | models.Q(value__lte=Decimal('100.00'))
                ),
                name='voucher_percent_value_lte_100',
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(budget__isnull=True)
                    | models.Q(all_addons_included=False, all_bundles_included=False)
                ),
                name='voucher_budget_not_with_included_products',
            ),
        ]

    def __str__(self):
        return self.code

    def allow_delete(self):
        return self.redeemed == 0 and not self.orderposition_set.exists()

    def clean(self):
        Voucher.clean_product_properties(
            {
                'block_quota': self.block_quota,
            },
            self.event,
            self.quota,
            self.product,
            self.variation,
            seats_given=bool(self.seat),
            limit_products=list(self.limit_products.all()) if self.pk else [],
            limit_variations=list(self.limit_variations.all()) if self.pk else [],
        )
        Voucher.clean_value_and_budget(
            {
                'value': self.value,
                'price_mode': self.price_mode,
                'budget': self.budget,
                'all_addons_included': self.all_addons_included,
                'all_bundles_included': self.all_bundles_included,
            }
        )
        try:
            Voucher.clean_subevent(
                {
                    'block_quota': self.block_quota,
                    'subevent': self.subevent,
                },
                self.event,
            )
        except ValidationError as exc:
            raise ValidationError({'subevent': exc.messages}) from exc

    @staticmethod
    def clean_value_and_budget(data):
        value = data.get('value')
        price_mode = data.get('price_mode')
        budget = data.get('budget')

        if value is not None:
            if value < Decimal('0.00'):
                raise ValidationError({'value': _('Voucher value cannot be negative.')})
            if (price_mode == 'percent' or price_mode == PriceModeChoices.PERCENT) and value > Decimal('100.00'):
                raise ValidationError({'value': _('Voucher discount percentage cannot exceed 100%.')})

        if budget is not None and budget < Decimal('0.00'):
            raise ValidationError({'budget': _('Voucher budget cannot be negative.')})

        if budget is not None and (data.get('all_addons_included') or data.get('all_bundles_included')):
            raise ValidationError(
                {
                    'budget': _(
                        'A discount budget cannot be combined with free add-on or included bundle products, '
                        'since those discounts are not tracked against the budget.'
                    )
                }
            )

    @staticmethod
    def clean_product_properties(
        data,
        event,
        quota,
        product,
        variation,
        block_quota=False,
        seats_given=False,
        limit_products=None,
        limit_variations=None,
    ):
        limit_products = list(limit_products or [])
        limit_variations = list(limit_variations or [])
        if quota and (product or limit_products or limit_variations):
            raise ValidationError(_('You cannot select a quota and a specific product at the same time.'))
        if quota:
            if quota.event != event:
                raise ValidationError(_('You cannot select a quota that belongs to a different event.'))
        elif limit_products or limit_variations:
            for p in limit_products:
                if p.event_id != event.pk:
                    raise ValidationError(_('You cannot select an product that belongs to a different event.'))
                if p.category and p.category.is_addon:
                    raise ValidationError(_('It is currently not possible to create vouchers for add-on products.'))
            for v in limit_variations:
                if v.product.event_id != event.pk:
                    raise ValidationError(_('You cannot select an product that belongs to a different event.'))
                if v.product.category and v.product.category.is_addon:
                    raise ValidationError(_('It is currently not possible to create vouchers for add-on products.'))
            if data.get('block_quota'):
                variation_product_ids = {v.product_id for v in limit_variations}
                for p in limit_products:
                    if p.has_variations and p.pk not in variation_product_ids:
                        raise ValidationError(
                            _(
                                'You can only block quota if you specify a specific product variation. '
                                'Otherwise it might be unclear which quotas to block.'
                            )
                        )
        elif product:
            if product.event != event:
                raise ValidationError(_('You cannot select an product that belongs to a different event.'))
            if variation and (not product or not product.has_variations):
                raise ValidationError(
                    _('You cannot select a variation without having selected a product that provides variations.')
                )
            if variation and not product.variations.filter(pk=variation.pk).exists():
                raise ValidationError(_('This variation does not belong to this product.'))
            if product.has_variations and not variation and data.get('block_quota'):
                raise ValidationError(
                    _(
                        'You can only block quota if you specify a specific product variation. '
                        'Otherwise it might be unclear which quotas to block.'
                    )
                )
            if product.category and product.category.is_addon:
                raise ValidationError(_('It is currently not possible to create vouchers for add-on products.'))
        elif block_quota:
            raise ValidationError(
                _('You need to select a specific product or quota if this voucher should reserve tickets.')
            )
        elif variation:
            raise ValidationError(
                _('You cannot select a variation without having selected a product that provides variations.')
            )

    @staticmethod
    def clean_max_usages(data, redeemed):
        if data.get('max_usages', 1) < redeemed:
            raise ValidationError(
                _(
                    'This voucher has already been redeemed %(redeemed)s times. '
                    'You cannot reduce the maximum number of usages below this number.'
                ),
                params={'redeemed': redeemed},
            )

    @staticmethod
    def clean_subevent(data, event):
        if event.has_subevents and data.get('block_quota') and not data.get('subevent'):
            raise ValidationError(_('If you want this voucher to block quota, you need to select a specific date.'))
        elif data.get('subevent') and not event.has_subevents:
            raise ValidationError(_('You can not select a subevent if your event is not an event series.'))
        elif data.get('subevent') and data.get('subevent').event_id != event.pk:
            raise ValidationError(_('The subevent does not belong to this event.'))

    @staticmethod
    def clean_quota_needs_checking(data, old_instance, product_changed, creating):
        # We only need to check for quota on vouchers that are now blocking quota and haven't
        # before (or have blocked a different quota before)
        if data.get('allow_ignore_quota', False):
            return False
        if data.get('block_quota', False):
            is_valid = data.get('valid_until') is None or data.get('valid_until') >= now()
            if not is_valid:
                # If the voucher is not valid, it won't block any quota
                return False

            if creating:
                # This is a new voucher
                return True

            if not old_instance.block_quota:
                # Change from nonblocking to blocking
                return True

            if old_instance.valid_until is not None and old_instance.valid_until < now():
                # This voucher has been expired and is now valid again and therefore blocks quota again
                return True

            if product_changed:
                # The voucher has been reassigned to a different product, variation or quota
                return True

            if data.get('subevent') != old_instance.subevent:
                # The voucher has been reassigned to a different subevent
                return True

        return False

    @staticmethod
    def clean_quota_get_ignored(old_instance):
        quotas = set()
        was_valid = old_instance and (old_instance.valid_until is None or old_instance.valid_until >= now())
        if old_instance and old_instance.block_quota and was_valid:
            if old_instance.quota:
                quotas.add(old_instance.quota)
            elif old_instance.pk and (
                old_instance.limit_variations.exists() or old_instance.limit_products.exists()
            ):
                for variation in old_instance.limit_variations.all():
                    quotas |= set(variation.quotas.filter(subevent=old_instance.subevent))
                for product in old_instance.limit_products.all():
                    if not product.has_variations:
                        quotas |= set(product.quotas.filter(subevent=old_instance.subevent))
            elif old_instance.variation:
                quotas |= set(old_instance.variation.quotas.filter(subevent=old_instance.subevent))
            elif old_instance.product:
                quotas |= set(old_instance.product.quotas.filter(subevent=old_instance.subevent))
        return quotas

    @staticmethod
    def clean_quota_check(data, cnt, old_instance, event, quota, product, variation, limit_products=None, limit_variations=None):
        old_quotas = Voucher.clean_quota_get_ignored(old_instance)
        limit_products = list(limit_products or [])
        limit_variations = list(limit_variations or [])

        if event.has_subevents and data.get('block_quota') and not data.get('subevent'):
            raise ValidationError(_('If you want this voucher to block quota, you need to select a specific date.'))

        if quota:
            if quota in old_quotas:
                return
            else:
                avail = quota.availability(count_waitinglist=False)
        elif limit_products or limit_variations:
            targets = list(limit_variations)
            variation_product_ids = {v.product_id for v in limit_variations}
            for p in limit_products:
                if p.has_variations and p.pk not in variation_product_ids:
                    raise ValidationError(
                        _(
                            'You can only block quota if you specify a specific product variation. '
                            'Otherwise it might be unclear which quotas to block.'
                        )
                    )
                if not p.has_variations:
                    targets.append(p)
            for target in targets:
                avail = target.check_quotas(ignored_quotas=old_quotas, subevent=data.get('subevent'))
                if avail[0] != Quota.AVAILABILITY_OK or (avail[1] is not None and avail[1] < cnt):
                    raise ValidationError(
                        _(
                            'You cannot create a voucher that blocks quota as the selected product or '
                            'quota is currently sold out or completely reserved.'
                        )
                    )
            return
        elif product and product.has_variations and not variation:
            raise ValidationError(
                _(
                    'You can only block quota if you specify a specific product variation. '
                    'Otherwise it might be unclear which quotas to block.'
                )
            )
        elif product and variation:
            avail = variation.check_quotas(ignored_quotas=old_quotas, subevent=data.get('subevent'))
        elif product and not product.has_variations:
            avail = product.check_quotas(ignored_quotas=old_quotas, subevent=data.get('subevent'))
        else:
            raise ValidationError(
                _('You need to select a specific product or quota if this voucher should reserve tickets.')
            )

        if avail[0] != Quota.AVAILABILITY_OK or (avail[1] is not None and avail[1] < cnt):
            raise ValidationError(
                _(
                    'You cannot create a voucher that blocks quota as the selected product or '
                    'quota is currently sold out or completely reserved.'
                )
            )

    @staticmethod
    def clean_voucher_code(data, event, pk):
        if (
            'code' in data
            and Voucher.objects.filter(Q(code__iexact=data['code']) & Q(event=event) & ~Q(pk=pk)).exists()
        ):
            raise ValidationError(_('A voucher with this code already exists.'))

    @staticmethod
    def clean_seat_id(data, product, quota, event, pk):
        try:
            if event.has_subevents:
                if not data.get('subevent'):
                    raise ValidationError(_('You need to choose a date if you select a seat.'))
                seat = event.seats.select_related('product').get(
                    seat_guid=data.get('seat'), subevent=data.get('subevent')
                )
            else:
                seat = event.seats.select_related('product').get(seat_guid=data.get('seat'))
        except Seat.DoesNotExist:
            raise ValidationError(
                _('The specified seat ID "{id}" does not exist for this event.').format(id=data.get('seat'))
            )

        if not seat.is_available(ignore_voucher_id=pk, ignore_cart=True):
            raise ValidationError(
                _('The seat "{id}" is currently unavailable (blocked, already sold or a different voucher).').format(
                    id=seat.seat_guid
                )
            )

        if quota:
            raise ValidationError(_('You need to choose a specific product if you select a seat.'))

        if data.get('max_usages', 1) > 1:
            raise ValidationError(_('Seat-specific vouchers can only be used once.'))

        if product and seat.product != product:
            raise ValidationError(_('You need to choose the product "{prod}" for this seat.').format(prod=seat.product))

        if not seat.is_available(ignore_voucher_id=pk):
            raise ValidationError(_('The seat "{id}" is already sold or currently blocked.').format(id=seat.seat_guid))

        return seat

    def save(self, *args, **kwargs):
        self.code = self.code.upper()
        super().save(*args, **kwargs)
        self.event.cache.set('vouchers_exist', True)

    def delete(self, using=None, keep_parents=False):
        super().delete(using, keep_parents)
        self.event.cache.delete('vouchers_exist')

    def is_in_cart(self) -> bool:
        """
        Returns whether a cart position exists that uses this voucher.
        """
        return self.cartposition_set.exists()

    def is_ordered(self) -> bool:
        """
        Returns whether an order position exists that uses this voucher.
        """
        return self.orderposition_set.exists()

    def applies_to(self, product: Product, variation: ProductVariation = None) -> bool:
        """
        returns whether this voucher applies to a given product (and optionally
        a variation).
        """
        if self.quota_id:
            if variation:
                return variation.quotas.filter(pk=self.quota_id).exists()
            return product.quotas.filter(pk=self.quota_id).exists()

        if self.pk:
            # Prefer .all() so prefetched relations are reused (values_list bypasses prefetch).
            limit_variations = list(self.limit_variations.all())
            limit_products = list(self.limit_products.all())
            limit_variation_ids = {v.pk for v in limit_variations}
            limit_product_ids = {p.pk for p in limit_products}
            limit_variation_product_ids = {v.product_id for v in limit_variations}
        else:
            limit_variation_ids = set()
            limit_product_ids = set()
            limit_variation_product_ids = set()

        if limit_product_ids or limit_variation_ids:
            if variation:
                if variation.pk in limit_variation_ids:
                    return True
                # Product listed as "any variation" when no specific variations of it are listed
                return product.pk in limit_product_ids and product.pk not in limit_variation_product_ids
            return product.pk in limit_product_ids or product.pk in limit_variation_product_ids

        if self.product_id and not self.variation_id:
            return self.product_id == product.pk
        if self.product_id:
            return (self.product_id == product.pk) and (variation and self.variation_id == variation.pk)
        return True

    def is_active(self):
        """
        Returns True if a voucher has not yet been redeemed, but is still
        within its validity (if valid_until is set).
        """
        if self.redeemed >= self.max_usages:
            return False
        if self.valid_until and self.valid_until < now():
            return False
        return True

    def calculate_price(self, original_price: Decimal, max_discount: Decimal = None) -> Decimal:
        """
        Returns how the price given in original_price would be modified if this
        voucher is applied, i.e. replaced by a different price or reduced by a
        certain percentage. If the voucher does not modify the price, the
        original price will be returned.
        """
        if self.value is not None:
            if self.price_mode == 'set':
                p = self.value
            elif self.price_mode == 'subtract':
                p = max(original_price - self.value, Decimal('0.00'))
            elif self.price_mode == 'percent':
                p = round_decimal(original_price * (Decimal('100.00') - self.value) / Decimal('100.00'))
            else:
                p = original_price
            places = settings.CURRENCY_PLACES.get(self.event.currency, 2)
            if places < 2:
                p = p.quantize(Decimal('1') / 10**places, ROUND_HALF_UP)
            if max_discount is not None:
                p = max(p, original_price - max_discount)
            return p
        return original_price

    def distinct_orders(self):
        """
        Return the list of orders where this voucher has been used.
        Each order will appear at most once.
        """

        return Order.objects.filter(all_positions__voucher__in=[self]).distinct()

    def seating_available(self, subevent):
        kwargs = {}
        if self.subevent:
            kwargs['subevent'] = self.subevent
        if self.quota_id:
            return SeatCategoryMapping.objects.filter(product__quotas__pk=self.quota_id, **kwargs).exists()
        elif self.product_id:
            return self.product.seat_category_mappings.filter(**kwargs).exists()
        else:
            return bool(subevent.seating_plan) if subevent else self.event.seating_plan

    @classmethod
    def annotate_budget_used_orders(cls, qs):
        opq = (
            OrderPosition.objects.filter(
                voucher_id=OuterRef('pk'),
                price_before_voucher__isnull=False,
                order__status__in=[Order.STATUS_PAID, Order.STATUS_PENDING],
            )
            .order_by()
            .values('voucher_id')
            .annotate(s=Sum(F('price_before_voucher') - F('price')))
            .values('s')
        )
        return qs.annotate(
            budget_used_orders=Coalesce(
                Subquery(
                    opq,
                    output_field=models.DecimalField(max_digits=10, decimal_places=2),
                ),
                Decimal('0.00'),
            )
        )

    def budget_used(self):
        ops = OrderPosition.objects.filter(
            voucher=self,
            price_before_voucher__isnull=False,
            order__status__in=[Order.STATUS_PAID, Order.STATUS_PENDING],
        ).aggregate(s=Sum(F('price_before_voucher') - F('price')))['s'] or Decimal('0.00')
        return ops


class InvoiceVoucher(LoggedModel):
    STATUS_ACTIVE = 'active'
    STATUS_DISABLED = 'disabled'
    STATUS_DRAFT = 'draft'
    STATUS_CHOICES = [
        (STATUS_ACTIVE, _('Active')),
        (STATUS_DISABLED, _('Disabled')),
        (STATUS_DRAFT, _('Draft')),
    ]

    code = models.CharField(
        verbose_name=_('Voucher code'),
        max_length=255,
        default=generate_code,
        db_index=True,
        validators=[MinLengthValidator(5)],
        unique=True,
    )
    max_usages = models.PositiveIntegerField(
        verbose_name=_('Maximum redemptions'),
        help_text=_('How many times this voucher can be redeemed.'),
        default=1,
    )
    redeemed = models.PositiveIntegerField(verbose_name=_('Redeemed'), default=0)
    budget = models.DecimalField(
        verbose_name=_('Maximum fee waiver budget'),
        help_text=_(
            'Maximum monetary amount that will be waived using this voucher across all usages. '
            'Leave empty for no budget limit.'
        ),
        decimal_places=2,
        max_digits=10,
        null=True,
        blank=True,
        validators=[MinValueValidator(Decimal('0.00'))],
    )
    valid_until = models.DateTimeField(blank=True, null=True, db_index=True, verbose_name=_('Valid until'))
    price_mode = models.CharField(
        verbose_name=_('Waiver type'),
        max_length=100,
        choices=PriceModeChoices.choices,
        default=PriceModeChoices.NONE,
    )
    value = models.DecimalField(
        verbose_name=_('Fee waiver value'),
        decimal_places=2,
        max_digits=10,
        null=True,
        blank=True,
        validators=[MinValueValidator(Decimal('0.00'))],
    )
    status = models.CharField(
        verbose_name=_('Status'),
        max_length=20,
        choices=STATUS_CHOICES,
        default=STATUS_ACTIVE,
        db_index=True,
    )
    comment = models.TextField(
        verbose_name=_('Internal note'),
        help_text=_('Optional note for internal reference. Not shown publicly.'),
        blank=True,
        default='',
    )
    allow_partial_usage = models.BooleanField(
        verbose_name=_('Allow partial usage'),
        help_text=_(
            'If enabled, the voucher can be used multiple times until the budget '
            'or redemption limit is reached.'
        ),
        default=False,
    )
    applies_to_platform_fees = models.BooleanField(
        verbose_name=_('Ticket platform fees'),
        help_text=_('Waive or discount the platform fee charged on ticket sales.'),
        default=True,
    )
    budget_used = models.DecimalField(
        verbose_name=_('Budget used'),
        help_text=_('Total amount already waived or discounted with this voucher.'),
        decimal_places=2,
        max_digits=10,
        default=Decimal('0.00'),
        validators=[MinValueValidator(Decimal('0.00'))],
    )

    limit_events = models.ManyToManyField(
        'Event',
        verbose_name=_('Limit to events'),
        blank=True,
        related_name='invoice_vouchers',
    )

    limit_organizer = models.ManyToManyField(
        'Organizer',
        verbose_name=_('Limit to Organizer'),
        blank=True,
        related_name='invoice_vouchers',
    )

    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.CharField(max_length=50, default='system')
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.CharField(max_length=50, default='system')

    class Meta:
        verbose_name = _('Platform Fee Voucher')
        verbose_name_plural = _('Platform Fee Vouchers')
        ordering = ('-updated_at',)
        constraints = [
            models.CheckConstraint(
                condition=models.Q(budget__isnull=True) | models.Q(budget__gte=Decimal('0.00')),
                name='invoice_voucher_budget_gte_zero',
            ),
            models.CheckConstraint(
                condition=models.Q(value__isnull=True) | models.Q(value__gte=Decimal('0.00')),
                name='invoice_voucher_value_gte_zero',
            ),
            models.CheckConstraint(
                condition=(
                    ~models.Q(price_mode='percent')
                    | models.Q(value__isnull=True)
                    | models.Q(value__lte=Decimal('100.00'))
                ),
                name='invoice_voucher_percent_value_lte_100',
            ),
        ]

    def __str__(self):
        return self.code

    def clean(self):
        super().clean()
        Voucher.clean_value_and_budget(
            {
                'value': self.value,
                'price_mode': self.price_mode,
                'budget': self.budget,
            }
        )

    @property
    def computed_status(self) -> str:
        """Derive the display status from the stored status and runtime state."""
        if self.status == self.STATUS_DRAFT:
            return 'draft'
        if self.status == self.STATUS_DISABLED:
            return 'disabled'
        if self.redeemed >= self.max_usages or self.budget_exhausted():
            return 'used_up'
        if self.valid_until and self.valid_until < now():
            return 'expired'
        return 'active'

    def remaining_budget(self) -> Decimal | None:
        """Return the amount that can still be waived, or ``None`` when there is no budget limit."""
        if self.budget is None:
            return None
        return max(self.budget - self.budget_used, Decimal('0.00'))

    def budget_exhausted(self) -> bool:
        return self.budget is not None and self.budget_used >= self.budget

    def is_usable(self) -> bool:
        """Return whether discounts already granted by this voucher may still be applied."""
        if self.status != self.STATUS_ACTIVE or self.budget_exhausted():
            return False
        return not (self.valid_until and self.valid_until < now())

    def is_active(self) -> bool:
        """Return whether the voucher can be redeemed again."""
        return self.is_usable() and self.redeemed < self.max_usages

    def get_effect_display(self) -> str:
        """Return human-readable platform-fee effect text."""
        if self.price_mode == PriceModeChoices.NONE:
            return str(_('No effect'))
        if self.price_mode == PriceModeChoices.PERCENT:
            if self.value == Decimal('100.00'):
                return str(_('Waives 100%'))
            return str(_('%(pct)s%% discount') % {'pct': self.value})
        if self.price_mode == PriceModeChoices.SUBTRACT:
            return str(_('Fixed credit %(amount)s') % {'amount': f'{self.value:.2f}'})
        if self.price_mode == PriceModeChoices.SET:
            return str(_('Set price to %(amount)s') % {'amount': f'{self.value:.2f}'})
        return str(_('No effect'))

    def get_scope_display(self) -> str:
        """Return human-readable scope summary."""
        events = list(self.limit_events.values_list('name', flat=True))
        organizers = list(self.limit_organizer.values_list('name', flat=True))

        if not events and not organizers:
            return str(_('All events (platform-wide)'))

        parts = []
        if events:
            if len(events) <= 2:
                parts.append(', '.join(str(e) for e in events))
            else:
                parts.append(str(_('%(count)d events') % {'count': len(events)}))
        if organizers:
            if len(organizers) <= 2:
                org_text = ', '.join(str(o) for o in organizers)
                parts.append(str(_('All events by %(orgs)s') % {'orgs': org_text}))
            else:
                parts.append(str(_('%(count)d organisers') % {'count': len(organizers)}))

        return ' and '.join(parts)

    def get_budget_display(self) -> str:
        """Return human-readable budget usage text."""
        if self.budget is None:
            return str(_('No budget limit'))
        return f'{self.budget_used:.2f} / {self.budget:.2f}'

    def allow_delete(self) -> bool:
        return self.redeemed == 0 and self.status == self.STATUS_DRAFT

    def calculate_price(self, original_price: Decimal, max_discount: Decimal = None, event: Event = None) -> Decimal:
        """
        Returns how the price given in original_price would be modified if this
        voucher is applied, i.e. replaced by a different price or reduced by a
        certain percentage. If the voucher does not modify the price, the
        original price will be returned.
        """
        if self.value is not None:
            if self.price_mode == 'set':
                p = self.value
            elif self.price_mode == 'subtract':
                p = max(original_price - self.value, Decimal('0.00'))
            elif self.price_mode == 'percent':
                p = round_decimal(original_price * (Decimal('100.00') - self.value) / Decimal('100.00'))
            else:
                p = original_price
            places = settings.CURRENCY_PLACES.get(event.currency, 2)
            if places < 2:
                p = p.quantize(Decimal('1') / 10**places, ROUND_HALF_UP)
            if max_discount is not None:
                p = max(p, original_price - max_discount)
            return p
        return original_price
