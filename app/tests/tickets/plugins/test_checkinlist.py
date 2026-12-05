import datetime
from decimal import Decimal

import pytest
from zoneinfo import ZoneInfo
from django.utils.timezone import now
from django_scopes import scope

from eventyay.base.models import (
    Checkin,
    Event,
    InvoiceAddress,
    Product,
    Order,
    OrderPosition,
    Organizer,
)
from eventyay.plugins.checkinlists.exporters import CSVCheckinList, CheckinLogList


@pytest.fixture
def event():
    """Returns an event instance"""
    o = Organizer.objects.create(name='Dummy', slug='dummy')
    with scope(organizer=o):
        event = Event.objects.create(
            organizer=o,
            name='Dummy',
            slug='dummy',
            date_from=now(),
            plugins='eventyay.plugins.checkinlists,tests.tickets.testdummy',
        )
        event.settings.set('attendee_names_asked', True)
        event.settings.set('name_scheme', 'title_given_middle_family')
        event.settings.set('locales', ['en', 'de'])
        event.checkin_lists.create(name='Default', all_products=True)

        order_paid = Order.objects.create(
            code='FOO',
            event=event,
            email='dummy@dummy.test',
            phone='+498912345678',
            status=Order.STATUS_PAID,
            datetime=datetime.datetime(2019, 2, 22, 14, 0, 0, tzinfo=datetime.timezone.utc),
            expires=now() + datetime.timedelta(days=10),
            total=33,
            locale='en',
        )
        item_ticket = Product.objects.create(event=event, name='Ticket', default_price=23, admission=True)
        OrderPosition.objects.create(
            order=order_paid,
            product=item_ticket,
            variation=None,
            price=Decimal('23'),
            attendee_name_parts={
                'title': 'Mr',
                'given_name': 'Peter',
                'middle_name': 'A',
                'family_name': 'Jones',
            },
            secret='hutjztuxhkbtwnesv2suqv26k6ttytxx',
        )
        OrderPosition.objects.create(
            order=order_paid,
            product=item_ticket,
            variation=None,
            price=Decimal('13'),
            attendee_name_parts={
                'title': 'Mrs',
                'given_name': 'Andrea',
                'middle_name': 'J',
                'family_name': 'Zulu',
            },
            secret='ggsngqtnmhx74jswjngw3fk8pfwz2a7k',
        )
        yield event


def clean(d):
    return d.replace('\r', '').replace('\n', '')


@pytest.mark.django_db
def test_csv_simple(event):
    c = CSVCheckinList(event)
    _, _, content = c.render(
        {
            'list': event.checkin_lists.first().pk,
            'secrets': True,
            'sort': 'name',
            '_format': 'default',
            'questions': [],
        }
    )
    assert clean(content.decode()) == clean(""""Order code","Attendee name","Attendee name: Title","Attendee name:
 First name","Attendee name: Middle name","Attendee name: Family name","Product","Price","Checked in","Checked out","Automatically
 checked in","Secret","E-mail","Phone number","Company","Job title","Voucher code","Order date","Order time","Requires special attention","Comment","Seat ID","Seat name",
"Seat zone","Seat row","Seat number","Address","ZIP code","City","Country","State"
"FOO","Mr Peter A Jones","Mr","Peter","A","Jones","Ticket","23.00","","","No","hutjztuxhkbtwnesv2suqv26k6ttytxx",
"dummy@dummy.test","'+498912345678","","","","2019-02-22","14:00:00","No","","","","","","","","","","",""
"FOO","Mrs Andrea J Zulu","Mrs","Andrea","J","Zulu","Ticket","13.00","","","No","ggsngqtnmhx74jswjngw3fk8pfwz2a7k",
"dummy@dummy.test","'+498912345678","","","","2019-02-22","14:00:00","No","","","","","","","","","","",""
""")


@pytest.mark.django_db
def test_csv_order_by_name_parts(event):  # noqa
    from django.conf import settings

    if not settings.JSON_FIELD_AVAILABLE:
        raise pytest.skip('Not supported on this database')
    c = CSVCheckinList(event)
    _, _, content = c.render(
        {
            'list': event.checkin_lists.first().pk,
            'secrets': True,
            'sort': 'name:given_name',
            '_format': 'default',
            'questions': [],
        }
    )
    assert clean(content.decode()) == clean(""""Order code","Attendee name","Attendee name: Title",
"Attendee name: First name","Attendee name: Middle name","Attendee name: Family name","Product","Price",
"Checked in","Checked out","Automatically checked in","Secret","E-mail","Phone number","Company","Job title","Voucher code","Order date","Order time","Requires special
 attention","Comment","Seat ID","Seat name","Seat zone","Seat row","Seat number","Address","ZIP code","City","Country","State"
"FOO","Mrs Andrea J Zulu","Mrs","Andrea","J","Zulu","Ticket","13.00","","","No","ggsngqtnmhx74jswjngw3fk8pfwz2a7k",
"dummy@dummy.test","'+498912345678","","","","2019-02-22","14:00:00","No","","","","","","","","","","",""
"FOO","Mr Peter A Jones","Mr","Peter","A","Jones","Ticket","23.00","","","No","hutjztuxhkbtwnesv2suqv26k6ttytxx",
"dummy@dummy.test","'+498912345678","","","","2019-02-22","14:00:00","No","","","","","","","","","","",""
""")
    c = CSVCheckinList(event)
    _, _, content = c.render(
        {
            'list': event.checkin_lists.first().pk,
            'secrets': True,
            'sort': 'name:family_name',
            '_format': 'default',
            'questions': [],
        }
    )
    assert clean(content.decode()) == clean(""""Order code","Attendee name","Attendee name: Title",
"Attendee name: First name","Attendee name: Middle name","Attendee name: Family name","Product","Price",
"Checked in","Checked out","Automatically checked in","Secret","E-mail","Phone number","Company","Job title","Voucher code","Order date","Order time","Requires special
 attention","Comment","Seat ID","Seat name","Seat zone","Seat row","Seat number","Address","ZIP code","City","Country","State"
"FOO","Mr Peter A Jones","Mr","Peter","A","Jones","Ticket","23.00","","","No","hutjztuxhkbtwnesv2suqv26k6ttytxx",
"dummy@dummy.test","'+498912345678","","","","2019-02-22","14:00:00","No","","","","","","","","","","",""
"FOO","Mrs Andrea J Zulu","Mrs","Andrea","J","Zulu","Ticket","13.00","","","No","ggsngqtnmhx74jswjngw3fk8pfwz2a7k",
"dummy@dummy.test","'+498912345678","","","","2019-02-22","14:00:00","No","","","","","","","","","","",""
""")


@pytest.mark.django_db
def test_csv_order_by_inherited_name_parts(event):  # noqa
    from django.conf import settings

    if not settings.JSON_FIELD_AVAILABLE:
        raise pytest.skip('Not supported on this database')

    with scope(organizer=event.organizer):
        OrderPosition.objects.filter(attendee_name_cached__icontains='Andrea').delete()
        op = OrderPosition.objects.get()
        op.attendee_name_parts = {}
        op.save()
        order2 = Order.objects.create(
            code='BAR',
            event=event,
            email='dummy@dummy.test',
            phone='+498912345678',
            status=Order.STATUS_PAID,
            datetime=datetime.datetime(2019, 2, 22, 14, 0, 0, tzinfo=datetime.timezone.utc),
            expires=now() + datetime.timedelta(days=10),
            total=33,
            locale='en',
        )
        OrderPosition.objects.create(
            order=order2,
            product=event.products.first(),
            variation=None,
            company='BARCORP',
            price=Decimal('23'),
            secret='hutjztuxhkbtwnesv2suqv26k6ttytyy',
        )
        InvoiceAddress.objects.create(
            order=event.orders.get(code='BAR'),
            company='FOOCORP',
            name_parts={
                'title': 'Mr',
                'given_name': 'Albert',
                'middle_name': 'J',
                'family_name': 'Zulu',
                '_scheme': 'title_given_middle_family',
            },
        )
        InvoiceAddress.objects.create(
            order=event.orders.get(code='FOO'),
            company='FOOCORP',
            name_parts={
                'title': 'Mr',
                'given_name': 'Paul',
                'middle_name': 'A',
                'family_name': 'Jones',
                '_scheme': 'title_given_middle_family',
            },
        )

    c = CSVCheckinList(event)
    _, _, content = c.render(
        {
            'list': event.checkin_lists.first().pk,
            'secrets': True,
            'sort': 'name',
            '_format': 'default',
            'questions': [],
        }
    )
    assert clean(content.decode()) == clean(""""Order code","Attendee name","Attendee name: Title",
"Attendee name: First name","Attendee name: Middle name","Attendee name: Family name","Product","Price",
"Checked in","Checked out","Automatically checked in","Secret","E-mail","Phone number","Company","Job title","Voucher code","Order date","Order time","Requires special
 attention","Comment","Seat ID","Seat name","Seat zone","Seat row","Seat number","Address","ZIP code","City","Country","State"
"BAR","Mr Albert J Zulu","Mr","Albert","J","Zulu","Ticket","23.00","","","No","hutjztuxhkbtwnesv2suqv26k6ttytyy",
"dummy@dummy.test","'+498912345678","BARCORP","","","2019-02-22","14:00:00","No","","","","","","","","","","",""
"FOO","Mr Paul A Jones","Mr","Paul","A","Jones","Ticket","23.00","","","No","hutjztuxhkbtwnesv2suqv26k6ttytxx",
"dummy@dummy.test","'+498912345678","FOOCORP","","","2019-02-22","14:00:00","No","","","","","","","","","","",""
""")
    c = CSVCheckinList(event)
    _, _, content = c.render(
        {
            'list': event.checkin_lists.first().pk,
            'secrets': True,
            'sort': 'name:given_name',
            '_format': 'default',
            'questions': [],
        }
    )
    assert clean(content.decode()) == clean(""""Order code","Attendee name","Attendee name: Title",
"Attendee name: First name","Attendee name: Middle name","Attendee name: Family name","Product","Price",
"Checked in","Checked out","Automatically checked in","Secret","E-mail","Phone number","Company","Job title","Voucher code","Order date","Order time","Requires special
 attention","Comment","Seat ID","Seat name","Seat zone","Seat row","Seat number","Address","ZIP code","City","Country","State"
"BAR","Mr Albert J Zulu","Mr","Albert","J","Zulu","Ticket","23.00","","","No","hutjztuxhkbtwnesv2suqv26k6ttytyy",
"dummy@dummy.test","'+498912345678","BARCORP","","","2019-02-22","14:00:00","No","","","","","","","","","","",""
"FOO","Mr Paul A Jones","Mr","Paul","A","Jones","Ticket","23.00","","","No","hutjztuxhkbtwnesv2suqv26k6ttytxx",
"dummy@dummy.test","'+498912345678","FOOCORP","","","2019-02-22","14:00:00","No","","","","","","","","","","",""
""")
    c = CSVCheckinList(event)
    _, _, content = c.render(
        {
            'list': event.checkin_lists.first().pk,
            'secrets': True,
            'sort': 'name:family_name',
            '_format': 'default',
            'questions': [],
        }
    )
    assert clean(content.decode()) == clean(""""Order code","Attendee name","Attendee name: Title",
"Attendee name: First name","Attendee name: Middle name","Attendee name: Family name","Product","Price",
"Checked in","Checked out","Automatically checked in","Secret","E-mail","Phone number","Company","Job title","Voucher code","Order date","Order time","Requires special
 attention","Comment","Seat ID","Seat name","Seat zone","Seat row","Seat number","Address","ZIP code","City","Country","State"
"FOO","Mr Paul A Jones","Mr","Paul","A","Jones","Ticket","23.00","","","No","hutjztuxhkbtwnesv2suqv26k6ttytxx",
"dummy@dummy.test","'+498912345678","FOOCORP","","","2019-02-22","14:00:00","No","","","","","","","","","","",""
"BAR","Mr Albert J Zulu","Mr","Albert","J","Zulu","Ticket","23.00","","","No","hutjztuxhkbtwnesv2suqv26k6ttytyy",
"dummy@dummy.test","'+498912345678","BARCORP","","","2019-02-22","14:00:00","No","","","","","","","","","","",""
""")


@pytest.mark.django_db
def test_csv_includes_all_checkins(event):
    cl = event.checkin_lists.first()
    with scope(organizer=event.organizer):
        op = OrderPosition.objects.get(secret='hutjztuxhkbtwnesv2suqv26k6ttytxx')
        Checkin.objects.create(
            position=op,
            list=cl,
            type=Checkin.TYPE_ENTRY,
            datetime=datetime.datetime(2019, 2, 22, 15, 0, 0, tzinfo=datetime.timezone.utc),
        )
        Checkin.objects.create(
            position=op,
            list=cl,
            type=Checkin.TYPE_ENTRY,
            datetime=datetime.datetime(2019, 2, 22, 16, 0, 0, tzinfo=datetime.timezone.utc),
        )

    c = CSVCheckinList(event)
    _, _, content = c.render(
        {
            'list': cl.pk,
            'secrets': False,
            'sort': 'name',
            '_format': 'default',
            'questions': [],
        }
    )
    rows = [line for line in content.decode().splitlines() if 'Peter A Jones' in line]
    assert len(rows) == 2
    assert '2019-02-22' in rows[0]
    assert '2019-02-22' in rows[1]
    assert rows[0] != rows[1]


@pytest.mark.django_db
def test_checkinlog_includes_all_checkins(event):
    event.settings.set('timezone', 'Asia/Kolkata')
    cl = event.checkin_lists.first()
    with scope(organizer=event.organizer):
        op = OrderPosition.objects.get(secret='hutjztuxhkbtwnesv2suqv26k6ttytxx')
        Checkin.objects.create(
            position=op,
            list=cl,
            type=Checkin.TYPE_ENTRY,
            datetime=datetime.datetime(2019, 2, 22, 15, 0, 0, tzinfo=datetime.timezone.utc),
        )
        # 23:30 UTC crosses midnight to 05:00 next day in Asia/Kolkata (UTC+5:30)
        Checkin.objects.create(
            position=op,
            list=cl,
            type=Checkin.TYPE_ENTRY,
            datetime=datetime.datetime(2019, 2, 22, 23, 30, 0, tzinfo=datetime.timezone.utc),
        )

    exporter = CheckinLogList(event)
    _, _, content = exporter.render(
        {
            'list': cl.pk,
            'products': [event.products.first().pk],
            '_format': 'default',
        }
    )
    rows = [line for line in content.decode().splitlines() if 'Peter A Jones' in line]
    assert len(rows) == 2
    # In Asia/Kolkata: 15:00 UTC -> 20:30 on 2019-02-22
    assert '2019-02-22' in rows[0]
    assert '20:30' in rows[0]
    # 23:30 UTC -> 05:00 on next day 2019-02-23
    assert '2019-02-23' in rows[1]
    assert '05:00' in rows[1]
