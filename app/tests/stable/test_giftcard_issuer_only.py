from datetime import timedelta
from decimal import Decimal
from unittest.mock import MagicMock, patch

import pytest
from django.contrib.messages import get_messages
from django.core.cache import cache
from django.test import override_settings
from django.utils.timezone import now
from django_scopes import scope, scopes_disabled
from rest_framework.test import APIClient

from eventyay.base.models import Event, Order, Organizer, Team
from eventyay.base.payment import GiftCardPayment, PaymentException
from eventyay.base.services.cart import get_fees
from eventyay.base.services.orders import _try_auto_refund
from eventyay.control.forms.organizer_forms import GiftCardCreateForm


@pytest.fixture
def other_organizer(db):
    return Organizer.objects.create(name='Other Organizer', slug='otherorg')


@pytest.fixture
def own_card(organizer):
    gc = organizer.issued_gift_cards.create(secret='OWNCARD1', currency='USD')
    gc.transactions.create(value=Decimal('20.00'))
    return gc


@pytest.fixture
def foreign_card(organizer, other_organizer):
    gc = other_organizer.issued_gift_cards.create(secret='FOREIGN1', currency='USD')
    gc.transactions.create(value=Decimal('20.00'))
    # A legacy acceptance link must no longer have any effect.
    organizer.gift_card_issuer_acceptance.create(issuer=other_organizer)
    return gc


@pytest.fixture
@scopes_disabled()
def token_client(organizer, allow_all_entitlements):
    team = Team.objects.create(organizer=organizer, name='API team', can_manage_gift_cards=True)
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION='Token ' + team.tokens.create(name='Foo').token)
    return client


@pytest.mark.django_db
def test_card_only_accepted_by_issuer(organizer, own_card, foreign_card):
    assert own_card.accepted_by(organizer)
    assert not foreign_card.accepted_by(organizer)
    assert list(organizer.accepted_gift_cards) == [own_card]


@pytest.mark.django_db
def test_acceptance_link_does_not_enable_gift_cards(organizer, other_organizer):
    cache.clear()
    organizer.gift_card_issuer_acceptance.create(issuer=other_organizer)
    assert not organizer.has_gift_cards


@pytest.mark.django_db
def test_checkout_rejects_foreign_card(event, own_card, foreign_card):
    request = MagicMock()
    request.POST = {'giftcard': foreign_card.secret}
    cs = {}
    with (
        patch('eventyay.base.payment.get_cart', return_value=[]),
        patch('eventyay.base.payment.cart_session', return_value=cs),
        patch('eventyay.base.payment.messages') as messages,
        scopes_disabled(),
    ):
        GiftCardPayment(event).checkout_prepare(request, {'positions': [], 'invoice_address': None, 'raw': []})

    assert 'gift_cards' not in cs
    messages.error.assert_called_once()
    assert 'not known' in str(messages.error.call_args.args[1])


@pytest.mark.django_db
def test_get_fees_drops_foreign_card_from_session(event, own_card, foreign_card):
    cs = {'gift_cards': [foreign_card.pk, own_card.pk]}
    with patch('eventyay.presale.views.cart.cart_session', return_value=cs), scopes_disabled():
        fees = get_fees(event, MagicMock(), Decimal('50.00'), None, None, [])

    assert cs['gift_cards'] == [own_card.pk]
    assert [f.value for f in fees] == [Decimal('-20.00')]


@pytest.mark.django_db
def test_api_does_not_expose_foreign_cards(token_client, organizer, own_card, foreign_card):
    resp = token_client.get(f'/api/v1/organizers/{organizer.slug}/giftcards/?include_accepted=true')
    assert resp.status_code == 200
    assert [r['secret'] for r in resp.data['results']] == [own_card.secret]

    resp = token_client.get(
        f'/api/v1/organizers/{organizer.slug}/giftcards/{foreign_card.pk}/transactions/?include_accepted=true'
    )
    assert resp.status_code == 404


@pytest.mark.django_db
def test_api_cannot_transact_on_foreign_card(token_client, organizer, foreign_card):
    resp = token_client.post(
        f'/api/v1/organizers/{organizer.slug}/giftcards/{foreign_card.pk}/transact/?include_accepted=true',
        {'value': '500.00'},
        format='json',
    )
    assert resp.status_code == 404
    assert foreign_card.value == Decimal('20.00')


@pytest.mark.django_db
def test_create_form_allows_code_used_by_other_organizer(organizer, foreign_card, own_card):
    data = {'secret': foreign_card.secret, 'currency': 'USD', 'value': '5.00'}
    assert GiftCardCreateForm(data=data, organizer=organizer).is_valid()

    data['secret'] = own_card.secret.lower()
    form = GiftCardCreateForm(data=data, organizer=organizer)
    assert not form.is_valid()
    assert 'secret' in form.errors


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_control_cannot_add_cross_organizer_acceptance(organizer_client, organizer, other_organizer, user):
    other_team = Team.objects.create(organizer=other_organizer, name='Other', can_manage_gift_cards=True)
    other_team.members.add(user)

    resp = organizer_client.post(f'/control/organizer/{organizer.slug}/giftcards', {'add': other_organizer.slug})
    assert resp.status_code == 405
    assert not organizer.gift_card_issuer_acceptance.exists()


@pytest.fixture
def paid_order(event):
    with scope(event=event, organizer=event.organizer):
        order = Order.objects.create(event=event, status=Order.STATUS_PAID, total=10)
        order.payments.create(provider='manual', amount=10, state='confirmed')
        yield order


@pytest.mark.django_db
@pytest.mark.parametrize('original_payment', [False, True])
def test_foreign_refund_destination_rejected(paid_order, foreign_card, original_payment):
    refund = paid_order.refunds.create(provider='giftcard', state='created', amount=5)
    if original_payment:
        payment = paid_order.payments.create(provider='giftcard', amount=5)
        payment.info_data = {'gift_card': foreign_card.pk}
        payment.save()
        refund.payment = payment
    else:
        refund.info_data = {'gift_card': foreign_card.pk}
    refund.save()
    with pytest.raises(PaymentException, match='No eligible gift card'):
        GiftCardPayment(paid_order.event).execute_refund(refund)
    assert foreign_card.value == 20
    assert not refund.gift_card_transactions.exists()


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
@pytest.mark.parametrize('allocated,expected', [('5.00', 5), ('6.00', 0), ('-1.00', 0)])
def test_manual_gift_card_refund_allocation(organizer_client, paid_order, allocated, expected):
    event = paid_order.event
    url = f'/control/event/{event.organizer.slug}/{event.slug}/orders/{paid_order.code}/refund'
    preview = organizer_client.post(
        url, {'start-mode': 'partial', 'start-partial_amount': '5.00', 'start-action': 'do_nothing'}
    )
    response = organizer_client.post(
        url,
        {'start-mode': 'partial', 'start-partial_amount': '5.00', 'start-action': 'do_nothing',
         'perform': 'on', 'refund_revision': preview.context['refund_revision'], 'refund-new-giftcard': allocated},
    )
    assert response.status_code in (200, 302)
    if expected:
        refund = paid_order.refunds.get()
        card = event.organizer.issued_gift_cards.get()
        assert refund.state == refund.REFUND_STATE_DONE
        assert card.value == expected
        GiftCardPayment(event).execute_refund(refund)
        assert card.value == expected
        assert refund.gift_card_transactions.count() == 1
    else:
        assert not event.organizer.issued_gift_cards.exists()
        assert not paid_order.refunds.exists()


@pytest.mark.django_db
def test_cancellation_credit_uses_refundable_balance(paid_order):
    event = paid_order.event
    event.settings.cancel_allow_user_paid_keep_percentage = Decimal('20')
    event.settings.cancel_allow_user_paid_keep = Decimal('1.00')
    fee = paid_order.user_cancel_fee
    assert fee == Decimal('3.00')
    paid_order.total = fee
    paid_order.save(update_fields=['total'])
    _try_auto_refund(paid_order, refund_as_giftcard=True)
    card = event.organizer.issued_gift_cards.get()
    assert card.currency == event.currency
    assert card.testmode == paid_order.testmode
    assert card.value == Decimal('7.00')
    assert paid_order.pending_sum == 0


@pytest.mark.django_db
def test_partial_refund_to_original_gift_card(paid_order, own_card):
    payment = paid_order.payments.create(provider='giftcard', amount=8, state='confirmed')
    payment.info_data = {'gift_card': own_card.pk}
    payment.save()
    own_card.transactions.create(value=-8, order=paid_order, payment=payment)
    refund = paid_order.refunds.create(provider='giftcard', state='created', payment=payment, amount=3)
    GiftCardPayment(paid_order.event).execute_refund(refund)
    assert own_card.value == 15
    assert refund.info_data['gift_card'] == own_card.pk


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_zero_decimal_refund_preview(organizer_client, paid_order):
    event = paid_order.event
    event.currency = 'JPY'
    event.save(update_fields=['currency'])
    url = f'/control/event/{event.organizer.slug}/{event.slug}/orders/{paid_order.code}/refund'
    preview = organizer_client.post(url, {'start-mode': 'full', 'start-action': 'do_nothing'})
    assert preview.status_code == 200
    assert 'pretixcontrol/order/refund_choose.html' in [t.name for t in preview.templates]
    assert b'value="10"' in preview.content
    assert b'value="10.00"' not in preview.content


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_zero_decimal_refund_accepts_trailing_zeros_and_rejects_fractions(organizer_client, paid_order):
    event = paid_order.event
    event.currency = 'JPY'
    event.save(update_fields=['currency'])
    url = f'/control/event/{event.organizer.slug}/{event.slug}/orders/{paid_order.code}/refund'

    revision = organizer_client.post(
        url, {'start-mode': 'full', 'start-action': 'do_nothing'}
    ).context['refund_revision']

    bad = organizer_client.post(
        url,
        {
            'start-mode': 'full',
            'start-action': 'do_nothing',
            'perform': 'on',
            'refund_revision': revision,
            'refund-manual': '10.5',
        },
    )
    assert bad.status_code == 200
    assert not paid_order.refunds.exists()

    ok = organizer_client.post(
        url,
        {
            'start-mode': 'full',
            'start-action': 'do_nothing',
            'perform': 'on',
            'refund_revision': revision,
            'refund-manual': '10.00',
        },
    )
    assert ok.status_code == 302
    refund = paid_order.refunds.get()
    assert refund.amount == Decimal('10')


@pytest.mark.django_db
def test_refund_to_gift_card_with_non_giftcard_payment_preserves_metadata(paid_order, own_card):
    payment = paid_order.payments.get()
    refund = paid_order.refunds.create(
        provider='giftcard',
        state='created',
        payment=payment,
        amount=4,
        info='{"gift_card": ' + str(own_card.pk) + ', "staff_note": "keep"}',
    )
    GiftCardPayment(paid_order.event).execute_refund(refund)
    refund.refresh_from_db()
    assert own_card.value == Decimal('24.00')
    assert refund.info_data['gift_card'] == own_card.pk
    assert refund.info_data['staff_note'] == 'keep'
    assert refund.info_data['gift_card_code'] == own_card.secret
    assert 'transaction_id' in refund.info_data


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_failed_gift_card_refund_leaves_no_orphaned_card(organizer_client, paid_order):
    event = paid_order.event
    url = f'/control/event/{event.organizer.slug}/{event.slug}/orders/{paid_order.code}/refund'
    data = {'start-mode': 'partial', 'start-partial_amount': '5.00', 'start-action': 'do_nothing'}
    revision = organizer_client.post(url, data).context['refund_revision']
    with patch.object(GiftCardPayment, 'execute_refund', side_effect=PaymentException('Boom')):
        response = organizer_client.post(
            url, {**data, 'perform': 'on', 'refund_revision': revision, 'refund-new-giftcard': '5.00'}
        )
    assert response.status_code in (200, 302)
    assert not event.organizer.issued_gift_cards.exists()
    refund = paid_order.refunds.get()
    assert refund.state == refund.REFUND_STATE_FAILED
    assert refund.info_data == {}
    failure = paid_order.all_logentries().get(action_type='eventyay.event.order.refund.failed')
    assert 'Boom' not in failure.data


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_organizer_refund_policy_and_repeated_submission(organizer_client, paid_order):
    event = paid_order.event
    event.settings.refund_original_method = False
    event.settings.refund_methods = ['manual']
    url = f'/control/event/{event.organizer.slug}/{event.slug}/orders/{paid_order.code}/refund'
    data = {'start-mode': 'partial', 'start-partial_amount': '3.00', 'start-action': 'do_nothing'}
    preview = organizer_client.post(url, data)
    assert preview.status_code == 200
    assert b'name="refund-manual"' in preview.content
    assert b'name="refund-new-giftcard"' not in preview.content
    assert preview.context['refund_amount'] == 3
    perform = {**data, 'perform': 'on', 'refund_revision': preview.context['refund_revision']}
    organizer_client.post(url, {**perform, 'refund-new-giftcard': '3'})
    assert not paid_order.refunds.exists()
    manual = {**perform, 'refund-manual': '3', 'internal_note': 'Finance will transfer on Friday'}
    organizer_client.post(url, manual)
    organizer_client.post(url, manual)
    refund = paid_order.refunds.get()
    assert refund.provider == 'manual'
    assert refund.amount == 3
    assert refund.state == 'created'
    assert paid_order.payment_refund_sum == 7
    assert paid_order.all_logentries().filter(action_type='eventyay.event.order.refund.note').exists()


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_refund_settings_page(organizer_client, event):
    base = f'/control/event/{event.organizer.slug}/{event.slug}/settings'
    response = organizer_client.get(f'{base}/cancel')
    assert response.status_code == 200
    assert b'name="refund_methods"' in response.content
    assert list(response.context['form']['refund_methods'].value()) == ['stripe', 'giftcard', 'manual']
    response = organizer_client.get(f'{base}/payment')
    assert response.status_code == 200
    assert b'name="refund_methods"' not in response.content


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_manual_refund_notification_and_private_note(organizer_client, paid_order, django_capture_on_commit_callbacks):
    paid_order.email = 'buyer@example.org'
    paid_order.save(update_fields=['email'])
    event = paid_order.event
    url = f'/control/event/{event.organizer.slug}/{event.slug}/orders/{paid_order.code}/refund'
    preview = organizer_client.post(url, {'start-mode': 'full', 'start-action': 'do_nothing'})
    with patch.object(Order, 'send_mail') as send_mail, django_capture_on_commit_callbacks(execute=True):
        response = organizer_client.post(url, {
            'start-mode': 'full', 'start-action': 'do_nothing', 'perform': 'on',
            'refund_revision': preview.context['refund_revision'],
            'refund-manual': '10', 'manual_state': 'done', 'notify_attendee': 'on', 'internal_note': 'Private note',
        })
    assert response.status_code == 302
    assert paid_order.refunds.get().execution_date
    assert paid_order.payment_refund_sum == 0
    send_mail.assert_called_once()
    body = str(send_mail.call_args.args[1])
    assert 'done' in body
    assert 'Private note' not in body


@pytest.mark.django_db
def test_api_records_external_or_completed_refund_for_any_provider(paid_order):
    from eventyay.api.serializers.order import OrderRefundCreateSerializer

    serializer = OrderRefundCreateSerializer(
        data={
            'state': 'done',
            'source': 'external',
            'amount': '5.00',
            'provider': 'paypal',
        },
        context={'order': paid_order},
    )
    assert serializer.is_valid(), serializer.errors
    refund = serializer.save()
    assert refund.provider == 'paypal'
    assert refund.state == 'done'

    blocked = OrderRefundCreateSerializer(
        data={
            'state': 'created',
            'source': 'admin',
            'amount': '5.00',
            'provider': 'paypal',
        },
        context={'order': paid_order},
    )
    assert blocked.is_valid(), blocked.errors
    with pytest.raises(Exception) as exc_info:
        blocked.save()
    assert 'Refund method unavailable.' in str(exc_info.value)


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_manual_refund_persists_when_cancellation_fails(organizer_client, paid_order):
    from eventyay.base.models import Order
    from eventyay.base.services.orders import OrderError

    event = paid_order.event
    url = f'/control/event/{event.organizer.slug}/{event.slug}/orders/{paid_order.code}/refund'
    preview = organizer_client.post(url, {'start-mode': 'full', 'start-action': 'mark_refunded'})
    with patch('eventyay.control.views.orders.mark_order_refunded', side_effect=OrderError('Cannot cancel order')):
        response = organizer_client.post(url, {
            'start-mode': 'full', 'start-action': 'mark_refunded', 'perform': 'on',
            'refund_revision': preview.context['refund_revision'],
            'refund-manual': '10', 'manual_state': 'done',
        })
    assert response.status_code == 302
    paid_order.refresh_from_db()
    assert paid_order.status == Order.STATUS_PAID
    assert paid_order.refunds.filter(provider='manual', state='done', amount=10).exists()


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_split_refund_does_not_cancel_order_when_one_part_fails(organizer_client, paid_order, own_card):
    from eventyay.base.models import Order
    from eventyay.base.payment import GiftCardPayment, PaymentException

    event = paid_order.event
    payment = paid_order.payments.create(provider='giftcard', amount=5, state='confirmed')
    payment.info_data = {'gift_card': own_card.pk}
    payment.save()
    paid_order.total = 15
    paid_order.save(update_fields=['total'])
    url = f'/control/event/{event.organizer.slug}/{event.slug}/orders/{paid_order.code}/refund'
    preview = organizer_client.post(url, {'start-mode': 'full', 'start-action': 'mark_refunded'})
    with patch.object(GiftCardPayment, 'execute_refund', side_effect=PaymentException('Card refund failed')):
        response = organizer_client.post(url, {
            'start-mode': 'full', 'start-action': 'mark_refunded', 'perform': 'on',
            'refund_revision': preview.context['refund_revision'],
            f'refund-{payment.pk}': '5', 'refund-manual': '10', 'manual_state': 'done',
        })
    assert response.status_code == 302
    paid_order.refresh_from_db()
    assert paid_order.status == Order.STATUS_PAID
    assert paid_order.refunds.filter(provider='manual', state='done', amount=10).exists()
    assert paid_order.refunds.filter(provider='giftcard', state='failed', amount=5).exists()


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_refund_revision_detects_state_transition(organizer_client, paid_order):
    event = paid_order.event
    existing = paid_order.refunds.create(provider='manual', state='transit', amount=3)
    url = f'/control/event/{event.organizer.slug}/{event.slug}/orders/{paid_order.code}/refund'
    data = {'start-mode': 'partial', 'start-partial_amount': '3.00', 'start-action': 'do_nothing'}
    preview = organizer_client.post(url, data)
    existing.state = existing.REFUND_STATE_FAILED
    existing.save(update_fields=['state'])
    response = organizer_client.post(
        url,
        {**data, 'perform': 'on', 'refund_revision': preview.context['refund_revision'], 'refund-manual': '3'},
    )
    assert response.status_code == 302
    assert paid_order.refunds.count() == 1


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_stale_refund_revision_takes_priority_over_invalid_start_form(organizer_client, paid_order):
    event = paid_order.event
    existing = paid_order.refunds.create(provider='manual', state='transit', amount=3)
    url = f'/control/event/{event.organizer.slug}/{event.slug}/orders/{paid_order.code}/refund'
    data = {'start-mode': 'partial', 'start-partial_amount': '3.00', 'start-action': 'do_nothing'}

    preview = organizer_client.post(url, data)
    existing.state = existing.REFUND_STATE_FAILED
    existing.save(update_fields=['state'])

    response = organizer_client.post(
        url,
        {
            **data,
            'perform': 'on',
            'refund_revision': preview.context['refund_revision'],
            'start-partial_amount': 'not-a-number',
            'refund-manual': '3',
        },
    )

    assert response.status_code == 302
    assert paid_order.refunds.count() == 1
    assert any(
        'The refund history changed. Review the current balance before continuing.' in str(message)
        for message in get_messages(response.wsgi_request)
    )


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_declined_provider_persists_failed_state_and_skips_attendee_mail(
    organizer_client, paid_order, own_card, django_capture_on_commit_callbacks
):
    paid_order.email = 'buyer@example.org'
    paid_order.save(update_fields=['email'])
    event = paid_order.event
    payment = paid_order.payments.create(provider='giftcard', amount=5, state='confirmed')
    payment.info_data = {'gift_card': own_card.pk}
    payment.save()
    paid_order.total = 15
    paid_order.save(update_fields=['total'])

    def decline_without_save(refund):
        refund.state = refund.REFUND_STATE_FAILED

    url = f'/control/event/{event.organizer.slug}/{event.slug}/orders/{paid_order.code}/refund'
    preview = organizer_client.post(
        url, {'start-mode': 'partial', 'start-partial_amount': '5.00', 'start-action': 'do_nothing'}
    )
    with (
        patch.object(GiftCardPayment, 'execute_refund', side_effect=decline_without_save),
        patch.object(Order, 'send_mail') as send_mail,
        django_capture_on_commit_callbacks(execute=True),
    ):
        response = organizer_client.post(
            url,
            {
                'start-mode': 'partial',
                'start-partial_amount': '5.00',
                'start-action': 'do_nothing',
                'perform': 'on',
                'refund_revision': preview.context['refund_revision'],
                f'refund-{payment.pk}': '5',
                'notify_attendee': 'on',
            },
        )
    assert response.status_code == 302
    refund = paid_order.refunds.get()
    assert refund.state == refund.REFUND_STATE_FAILED
    assert paid_order.all_logentries().filter(action_type='eventyay.event.order.refund.failed').exists()
    send_mail.assert_not_called()


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_split_failure_keeps_giftcard_email_redirect(organizer_client, paid_order, own_card):
    paid_order.email = 'buyer@example.org'
    paid_order.save(update_fields=['email'])
    event = paid_order.event
    payment = paid_order.payments.create(provider='giftcard', amount=5, state='confirmed')
    payment.info_data = {'gift_card': own_card.pk}
    payment.save()
    paid_order.total = 15
    paid_order.save(update_fields=['total'])
    url = f'/control/event/{event.organizer.slug}/{event.slug}/orders/{paid_order.code}/refund'
    preview = organizer_client.post(url, {'start-mode': 'full', 'start-action': 'mark_refunded'})

    orig_execute = GiftCardPayment.execute_refund

    def fail_original_only(self, refund):
        if refund.payment_id is not None:
            raise PaymentException('Original card failed')
        return orig_execute(self, refund)

    with patch.object(GiftCardPayment, 'execute_refund', autospec=True, side_effect=fail_original_only):
        response = organizer_client.post(
            url,
            {
                'start-mode': 'full',
                'start-action': 'mark_refunded',
                'perform': 'on',
                'refund_revision': preview.context['refund_revision'],
                f'refund-{payment.pk}': '5',
                'refund-new-giftcard': '10',
            },
        )
    assert response.status_code == 302
    assert '/sendmail?' in response['Location']
    paid_order.refresh_from_db()
    assert paid_order.status == Order.STATUS_PAID


@pytest.mark.django_db
def test_event_copy_payment_settings_copies_refund_settings(event, organizer):
    event.settings.refund_original_method = False
    event.settings.refund_specific_methods = True
    event.settings.refund_methods = ['giftcard']
    clone = Event.objects.create(organizer=organizer, name='Clone', slug='clone', date_from=now() + timedelta(days=7))
    clone.copy_data_from(
        event,
        clone_options={'clone_common_data': False, 'clone_settings': False, 'clone_payment_settings': True},
    )
    assert clone.settings.refund_original_method is False
    assert clone.settings.refund_methods == ['giftcard']


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_refund_without_revision_is_rejected(organizer_client, paid_order):
    event = paid_order.event
    url = f'/control/event/{event.organizer.slug}/{event.slug}/orders/{paid_order.code}/refund'
    response = organizer_client.post(
        url, {'start-mode': 'full', 'start-action': 'do_nothing', 'perform': 'on', 'refund-manual': '10'}
    )
    assert response.status_code == 302
    assert not paid_order.refunds.exists()


@pytest.mark.django_db
@pytest.mark.parametrize(('original_allowed', 'expected'), [(True, 'option'), (False, 'force')])
def test_gift_card_forced_when_original_method_is_not_allowed(paid_order, original_allowed, expected):
    event = paid_order.event
    event.settings.cancel_allow_user_paid_refund_as_giftcard = 'option'
    event.settings.refund_original_method = original_allowed
    event.settings.refund_methods = ['giftcard']
    assert paid_order.cancellation_gift_card_mode == expected


@pytest.mark.django_db
@pytest.mark.parametrize('original_allowed,expected', [(True, False), (False, True)])
@scopes_disabled()
def test_partial_original_refund_is_detected(paid_order, original_allowed, expected):
    event = paid_order.event
    paid_order.payments.create(provider='giftcard', amount=Decimal('1.00'), state='confirmed')
    event.settings.cancel_allow_user_paid_refund_as_giftcard = 'option'
    event.settings.refund_original_method = original_allowed
    event.settings.refund_methods = ['giftcard']
    assert paid_order.cancellation_gift_card_mode == 'option'
    assert paid_order.original_refund_is_partial is expected
