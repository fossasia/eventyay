import pytest
from bs4 import BeautifulSoup
from django.test import override_settings
from django.urls import reverse

from eventyay.base.meetup import EVENT_TYPE_SETTING, MEETUP_EVENT_TYPE


@pytest.mark.django_db
@pytest.mark.usefixtures('team')
@override_settings(DEBUG=True)
@pytest.mark.parametrize(
    ('connect_user_id', 'expected_status'),
    [
        ('acct_test', 'Connected'),
        (None, 'Not connected'),
    ],
)
def test_stripe_provider_card_shows_connect_status(event, authenticated_client, connect_user_id, expected_status):
    event.settings.set(EVENT_TYPE_SETTING, MEETUP_EVENT_TYPE)
    event.settings.set('payment_stripe_connect_client_id', 'ca_test')
    event.settings.set('payment_stripe_connect_secret_key', 'sk_test_platform')
    if connect_user_id:
        event.settings.set('payment_stripe_connect_user_id', connect_user_id)
    url = reverse(
        'control:event.settings.payment',
        kwargs={'organizer': event.organizer.slug, 'event': event.slug},
    )

    response = authenticated_client.get(url)

    assert response.status_code == 200
    page = BeautifulSoup(response.content, 'html.parser')
    stripe = next(
        card
        for card in page.select('.payment-provider-card')
        if 'Stripe' in card.select_one('.provider-name').get_text()
    )
    statuses = [badge.get_text(strip=True) for badge in stripe.select('.provider-badge')]
    assert [status for status in statuses if status in ('Connected', 'Not connected')] == [expected_status]
