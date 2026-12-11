import datetime
from zoneinfo import ZoneInfo

import pytest
from django.test import override_settings
from django.urls import reverse

from eventyay.base.models import Event


def post_clone(client, event, *, source_tz, chosen_tz, start, end):
    event.settings.timezone = source_tz
    url = reverse('eventyay_common:event.clone', kwargs={'organizer': event.organizer.slug, 'event': event.slug})
    return client.post(
        url,
        {
            'name_0': 'Cloned Event',
            'slug': 'cloned-event',
            'date_from_0': start[0],
            'date_from_1': start[1],
            'date_to_0': end[0],
            'date_to_1': end[1],
            'timezone': chosen_tz,
            'locale': 'en',
            'locales': ['en'],
            'clone_common_data': 'on',
            'clone_settings': 'on',
        },
    )


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
@pytest.mark.parametrize(
    ('source_tz', 'chosen_tz'),
    [
        ('UTC', 'Europe/Berlin'),
        ('America/New_York', 'Asia/Kolkata'),
        ('Europe/Berlin', 'Europe/Berlin'),
    ],
)
def test_clone_reads_dates_in_chosen_timezone(organizer_client, event, source_tz, chosen_tz):
    response = post_clone(
        organizer_client,
        event,
        source_tz=source_tz,
        chosen_tz=chosen_tz,
        start=('2028-12-27', '10:00:00'),
        end=('2028-12-28', '18:00:00'),
    )
    assert response.status_code == 302, response.content

    cloned_event = Event.objects.get(slug='cloned-event')
    tz = ZoneInfo(chosen_tz)
    assert cloned_event.date_from == datetime.datetime(2028, 12, 27, 10, 0, tzinfo=tz)
    assert cloned_event.date_to == datetime.datetime(2028, 12, 28, 18, 0, tzinfo=tz)
    assert cloned_event.settings.timezone == chosen_tz


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_clone_rejects_time_that_does_not_exist_in_chosen_timezone(organizer_client, event):
    # Clocks in Berlin jump from 02:00 to 03:00 on 26 March 2028.
    response = post_clone(
        organizer_client,
        event,
        source_tz='UTC',
        chosen_tz='Europe/Berlin',
        start=('2028-03-26', '02:45:00'),
        end=('2028-03-26', '03:15:00'),
    )
    assert response.status_code == 200
    assert 'date_from' in response.context['form'].errors
    assert not Event.objects.filter(slug='cloned-event').exists()


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_clone_accepts_time_that_only_is_missing_in_source_timezone(organizer_client, event):
    response = post_clone(
        organizer_client,
        event,
        source_tz='Europe/Berlin',
        chosen_tz='UTC',
        start=('2028-03-26', '02:30:00'),
        end=('2028-03-26', '04:00:00'),
    )
    assert response.status_code == 302, response.content

    cloned_event = Event.objects.get(slug='cloned-event')
    assert cloned_event.date_from == datetime.datetime(2028, 3, 26, 2, 30, tzinfo=datetime.UTC)
