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


@pytest.mark.django_db
@pytest.mark.usefixtures('team')
@override_settings(DEBUG=True)
@pytest.mark.parametrize(
    ('connect_user_id', 'expected_badge', 'unexpected_badge'),
    [
        ('acct_test', 'badge-connected', 'badge-not-connected'),
        (None, 'badge-not-connected', 'badge-connected'),
    ],
)
def test_stripe_provider_card_shows_connect_status(
    event, authenticated_client, connect_user_id, expected_badge, unexpected_badge
):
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
    page = response.content.decode()
    assert f'provider-badge {expected_badge}' in page
    assert f'provider-badge {unexpected_badge}' not in page
