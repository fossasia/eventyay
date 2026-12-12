import datetime as dt
from decimal import Decimal

from django.utils.crypto import get_random_string
from django.utils.timezone import now
from django_scopes import scope

from eventyay.base.models import CheckinList, Product, ProductVariation, Quota, Voucher


def create_tickets(event, size, rng):
    """Create ticket products, variations, quotas, a check-in list and vouchers.

    Returns the list of ``(product, variation_or_None, price)`` choices that orders can pick from.
    """
    with scope(organizer=event.organizer, event=event):
        pass_product = Product.objects.create(
            event=event,
            name='Conference pass',
            default_price=Decimal('120.00'),
            admission=True,
            position=1,
            description='Access to all talks and the exhibition.',
        )
        today = now()
        # One ended, one running and one upcoming variation, so that ticket page changes can be demoed.
        early = ProductVariation.objects.create(
            product=pass_product,
            value='Early bird',
            default_price=Decimal('80.00'),
            available_until=today - dt.timedelta(days=20),
            position=1,
        )
        regular = ProductVariation.objects.create(
            product=pass_product, value='Regular', default_price=Decimal('120.00'), position=2
        )
        late = ProductVariation.objects.create(
            product=pass_product,
            value='Late registration',
            default_price=Decimal('160.00'),
            available_from=today + dt.timedelta(days=14),
            position=3,
        )
        student = Product.objects.create(
            event=event,
            name='Student ticket',
            default_price=Decimal('40.00'),
            admission=True,
            position=2,
            description='Please bring a student ID.',
        )
        community = Product.objects.create(
            event=event,
            name='Community ticket',
            default_price=Decimal('0.00'),
            admission=True,
            position=3,
            description='Free ticket for community members.',
        )
        supporter = Product.objects.create(
            event=event,
            name='Supporter ticket',
            default_price=Decimal('300.00'),
            admission=True,
            position=4,
            description='Supports the event and includes a thank-you in the program.',
        )

        # Generous quotas: the demo event should not sell out unless someone wants to test that.
        room_for_all = max(size.orders * 4, 500)
        main_quota = Quota.objects.create(event=event, name='Main hall', size=room_for_all)
        main_quota.products.add(pass_product, student, community, supporter)
        main_quota.variations.add(early, regular, late)

        CheckinList.objects.create(event=event, name='Main entrance', all_products=True)

        for _ in range(size.vouchers):
            Voucher.objects.create(
                event=event,
                code=get_random_string(10, allowed_chars='ABCDEFGHJKLMNPQRSTUVWXYZ23456789'),
                max_usages=rng.choice([1, 1, 5, 20]),
                valid_until=today + dt.timedelta(days=rng.choice([10, 30, 60])),
                price_mode='percent',
                value=Decimal(rng.choice([10, 20, 50, 100])),
                tag='demo',
                comment='Demo voucher',
            )

    return [
        (pass_product, early, early.default_price),
        (pass_product, regular, regular.default_price),
        (student, None, student.default_price),
        (community, None, community.default_price),
        (supporter, None, supporter.default_price),
    ]
