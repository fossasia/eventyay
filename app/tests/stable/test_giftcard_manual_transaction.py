from decimal import Decimal

import pytest
from django.test import override_settings
from django.urls import reverse


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
@pytest.mark.parametrize(
    ('value', 'expected_message'),
    [
        ('', 'Please enter a value.'),
        (' ', 'Your input was invalid, please try again.'),
        ('foo', 'Your input was invalid, please try again.'),
        ('NaN', 'Your input was invalid, please try again.'),
        ('Infinity', 'Your input was invalid, please try again.'),
        ('-Infinity', 'Your input was invalid, please try again.'),
    ],
)
def test_giftcard_manual_transaction_value_validation(
    organizer_client, organizer, value, expected_message
):
    card = organizer.issued_gift_cards.create(secret='EMPTYVALUE1', currency='USD')
    card.transactions.create(value=Decimal('20.00'), text='Initial balance')
    url = reverse(
        'control:organizer.giftcard',
        kwargs={'organizer': organizer.slug, 'giftcard': card.pk},
    )

    response = organizer_client.post(url, {'text': '', 'value': value})

    assert response.status_code == 200
    assert expected_message in response.content.decode()
    assert list(card.transactions.values_list('value', 'text')) == [
        (Decimal('20.00'), 'Initial balance')
    ]
