import datetime as dt
from decimal import Decimal

from django.utils.timezone import now
from django_scopes import scope

from eventyay.base.models import Checkin, Order, OrderPayment, OrderPosition, OrderRefund

from .presets import event_domain


# Share of orders in each status.
STATUS_CHOICES = [Order.STATUS_PAID, Order.STATUS_PENDING, Order.STATUS_CANCELED, Order.STATUS_EXPIRED]
STATUS_WEIGHTS = [70, 15, 8, 7]
STATUS_NAMES = {
    Order.STATUS_PAID: 'paid',
    Order.STATUS_PENDING: 'pending',
    Order.STATUS_CANCELED: 'canceled',
    Order.STATUS_EXPIRED: 'expired',
}

# Most buyers order one ticket; some order for a group.
POSITIONS_PER_ORDER = [1, 2, 3, 4]
POSITIONS_WEIGHTS = [60, 25, 10, 5]

CHECKED_IN_SHARE = 0.4


def create_orders(event, size, ticket_choices, fake_names, rng):
    """Create orders in all states with attendees, payments, some refunds and check-ins.

    Buyers only exist as e-mail addresses below the demo domain, which cannot receive mail.
    Returns a dict with counters for the summary.
    """
    domain = event_domain(event.slug)
    counts = {name: 0 for name in STATUS_NAMES.values()}
    counts['checked_in'] = 0
    counts['positions'] = 0
    current = now()

    with scope(organizer=event.organizer, event=event):
        checkin_list = event.checkin_lists.first()
        for number in range(1, size.orders + 1):
            # The first orders get one of each status, so that every status is always present.
            if number <= len(STATUS_CHOICES):
                status = STATUS_CHOICES[number - 1]
            else:
                status = rng.choices(STATUS_CHOICES, weights=STATUS_WEIGHTS)[0]
            # Orders expire 14 days after they are placed. Pending orders are recent, so they have not expired yet;
            # expired orders are older than that.
            if status == Order.STATUS_PENDING:
                age_days = rng.randint(0, 12)
            elif status == Order.STATUS_EXPIRED:
                age_days = rng.randint(15, 60)
            else:
                age_days = rng.randint(0, 60)
            created = current - dt.timedelta(days=age_days, minutes=rng.randint(0, 24 * 60 - 1))
            email = f'buyer-{number}@{domain}'
            chosen = [
                rng.choice(ticket_choices)
                for _ in range(rng.choices(POSITIONS_PER_ORDER, weights=POSITIONS_WEIGHTS)[0])
            ]
            total = sum((price for _product, _variation, price in chosen), Decimal('0.00'))

            order = Order.objects.create(
                event=event,
                email=email,
                status=status,
                datetime=created,
                expires=created + dt.timedelta(days=14),
                total=total,
                locale='en',
                cancellation_date=created + dt.timedelta(days=3) if status == Order.STATUS_CANCELED else None,
            )
            positions = []
            for product, variation, price in chosen:
                name = fake_names.name()
                positions.append(
                    OrderPosition.objects.create(
                        order=order,
                        positionid=len(positions) + 1,
                        product=product,
                        variation=variation,
                        price=price,
                        tax_rate=Decimal('0.00'),
                        tax_value=Decimal('0.00'),
                        attendee_name_parts={'_legacy': name},
                        # Not every attendee gets an own e-mail address.
                        attendee_email=f'attendee-{number}-{len(positions) + 1}@{domain}'
                        if rng.random() < 0.5
                        else None,
                    )
                )

            counts[STATUS_NAMES[status]] += 1
            counts['positions'] += len(positions)

            # Half of the canceled orders were refunded. The others keep their confirmed payment.
            refunded = total > 0 and status == Order.STATUS_CANCELED and rng.random() < 0.5
            payment = None
            if total > 0 and status in (Order.STATUS_PAID, Order.STATUS_CANCELED):
                payment = OrderPayment.objects.create(
                    order=order,
                    local_id=1,
                    state=OrderPayment.PAYMENT_STATE_REFUNDED if refunded else OrderPayment.PAYMENT_STATE_CONFIRMED,
                    amount=total,
                    provider='manual',
                    payment_date=created + dt.timedelta(hours=2),
                )
            if refunded:
                OrderRefund.objects.create(
                    order=order,
                    payment=payment,
                    local_id=1,
                    state=OrderRefund.REFUND_STATE_DONE,
                    source=OrderRefund.REFUND_SOURCE_ADMIN,
                    amount=total,
                    provider='manual',
                    execution_date=created + dt.timedelta(days=4),
                )

            if status == Order.STATUS_PAID and checkin_list is not None:
                for position in positions:
                    if rng.random() < CHECKED_IN_SHARE:
                        Checkin.objects.create(position=position, list=checkin_list, datetime=current)
                        counts['checked_in'] += 1
    return counts
