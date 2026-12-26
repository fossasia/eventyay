from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from eventyay.base.payment import GiftCardPayment


@patch('eventyay.base.payment.GiftCard.objects.get')
def test_api_payment_details_hides_unaccepted_gift_card(mock_get):
    organizer = SimpleNamespace(pk=1, slug='org-a')
    event = MagicMock(organizer=organizer)
    gc = MagicMock(pk=42, secret='SECRET123', issuer=SimpleNamespace(slug='org-b'))
    gc.accepted_by.return_value = False
    mock_get.return_value = gc

    prov = GiftCardPayment(event)
    payment = SimpleNamespace(info_data={'gift_card': 42})

    assert prov.api_payment_details(payment) == {}
    gc.accepted_by.assert_called_once_with(organizer)


@patch('eventyay.base.payment.GiftCard.objects.get')
def test_api_payment_details_returns_accepted_gift_card(mock_get):
    organizer = SimpleNamespace(pk=1, slug='org-a')
    event = MagicMock(organizer=organizer)
    gc = MagicMock(pk=42, secret='SECRET123', issuer=SimpleNamespace(slug='org-a'))
    gc.accepted_by.return_value = True
    mock_get.return_value = gc

    prov = GiftCardPayment(event)
    payment = SimpleNamespace(info_data={'gift_card': 42})

    assert prov.api_payment_details(payment) == {
        'gift_card': {'id': 42, 'secret': 'SECRET123', 'organizer': 'org-a'}
    }
