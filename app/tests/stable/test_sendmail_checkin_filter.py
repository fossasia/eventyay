import pytest
from django.utils.timezone import now
from django_scopes import scope, scopes_disabled

from eventyay.base.models import Checkin, Event, Order, OrderPosition, Organizer, Product
from eventyay.plugins.sendmail.forms import MailForm
from eventyay.plugins.sendmail.mixins import calculate_attendee_recipient_count
from eventyay.plugins.sendmail.models import EmailQueue, EmailQueueFilter


ASHA = 'asha@example.org'
RAVI = 'ravi@example.org'


@pytest.fixture
def setup(db):
    with scopes_disabled():
        organizer = Organizer.objects.create(name='Org', slug='org')
        event = Event.objects.create(organizer=organizer, name='Event', slug='event', date_from=now())
        product = Product.objects.create(event=event, name='Ticket', default_price=0)
        list_a = event.checkin_lists.create(name='A', all_products=True)
        list_b = event.checkin_lists.create(name='B', all_products=True)
        order = Order.objects.create(
            event=event,
            code='CHECK',
            status=Order.STATUS_PAID,
            total=0,
            email='buyer@example.org',
            datetime=now(),
            expires=now(),
            locale='en',
        )
        asha = OrderPosition.objects.create(order=order, product=product, price=0, attendee_email=ASHA)
        ravi = OrderPosition.objects.create(order=order, product=product, price=0, attendee_email=RAVI)
        Checkin.objects.create(position=asha, list=list_a)
        Checkin.objects.create(position=ravi, list=list_b)
    return event, order, list_a


@pytest.mark.django_db
def test_checkin_filter_applies_per_position(setup):
    event, order, list_a = setup

    # A real request has the organizer scope active.
    with scope(organizer=event.organizer):
        form = MailForm.__new__(MailForm)
        form.event = event
        form.cleaned_data = {
            'recipients': 'attendees',
            'order_status': ['p'],
            'has_filter_checkins': True,
            'not_checked_in': False,
            'checkin_lists': [list_a],
        }
        assert {r['email'] for r in form.get_recipient_preview()} == {ASHA}

        with scopes_disabled():
            mail = EmailQueue.objects.create(event=event)
            filters = EmailQueueFilter.objects.create(
                mail=mail,
                recipients='attendees',
                order_status=['p'],
                orders=[order.pk],
                has_filter_checkins=True,
                not_checked_in=False,
                checkin_lists=[list_a.pk],
            )

        assert calculate_attendee_recipient_count(event, filters) == 1

        mail.populate_to_users()
        assert list(mail.recipients.values_list('email', flat=True)) == [ASHA]
