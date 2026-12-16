from decimal import Decimal

from django_scopes import scope

from eventyay.base.models import Order, OrderPayment, OrderPosition, Product


def create_paid_order(event, *, code, amount, provider='manual', email='', payment_info=None):
    with scope(event=event, organizer=event.organizer):
        product, _created = Product.objects.get_or_create(
            event=event,
            default_price=Decimal('10.00'),
            defaults={'name': 'Standard Ticket'},
        )
        order = Order.objects.create(
            event=event,
            code=code,
            status=Order.STATUS_PAID,
            total=Decimal(str(amount)),
            email=email,
        )
        OrderPosition.objects.create(order=order, product=product, price=Decimal(str(amount)))
        payment = order.payments.create(
            provider=provider,
            amount=Decimal(str(amount)),
            state=OrderPayment.PAYMENT_STATE_CONFIRMED,
        )
        if payment_info is not None:
            payment.info_data = payment_info
            payment.save(update_fields=['info'])
        return order


def create_unpaid_order(event, *, code, amount=Decimal('25.00')):
    with scope(event=event, organizer=event.organizer):
        return Order.objects.create(
            event=event,
            code=code,
            status=Order.STATUS_PENDING,
            total=amount,
            email='unpaid@example.com',
        )


def create_split_paid_order(event, *, code, card_secret):
    """Paid 30.00: 20.00 by gift card (auto-refundable) and 10.00 manually (needs manual fallback)."""
    card = event.organizer.issued_gift_cards.create(secret=card_secret, currency='USD')
    order = create_paid_order(
        event, code=code, amount='20.00', provider='giftcard', payment_info={'gift_card': card.pk}
    )
    with scope(event=event, organizer=event.organizer):
        order.total = Decimal('30.00')
        order.save(update_fields=['total'])
        order.payments.create(provider='manual', amount=Decimal('10.00'), state=OrderPayment.PAYMENT_STATE_CONFIRMED)
    return order


def enable_refund_methods(event, *methods, original=False):
    event.settings.refund_original_method = original
    event.settings.refund_specific_methods = bool(methods)
    event.settings.refund_methods = list(methods)
