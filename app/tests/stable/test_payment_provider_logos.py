import pytest
from django.contrib.staticfiles import finders
from django.test import override_settings
from django.urls import reverse

from eventyay.base.meetup import EVENT_TYPE_SETTING, MEETUP_EVENT_TYPE


@pytest.mark.django_db
@pytest.mark.usefixtures('team')
@override_settings(DEBUG=True)
def test_stripe_provider_card_shows_stripe_wordmark(event, authenticated_client):
    event.settings.set(EVENT_TYPE_SETTING, MEETUP_EVENT_TYPE)
    url = reverse(
        'control:event.settings.payment',
        kwargs={'organizer': event.organizer.slug, 'event': event.slug},
    )

    response = authenticated_client.get(url)

    assert response.status_code == 200
    page = response.content.decode()
    assert 'pretixcontrol/img/stripe-logo.svg' in page
    assert 'fa-cc-stripe' not in page
    assert finders.find('pretixcontrol/img/stripe-logo.svg')
