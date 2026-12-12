from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from allauth.account.models import EmailAddress
from django.contrib.auth.models import AnonymousUser
from django.contrib.sessions.middleware import SessionMiddleware
from django.urls import reverse
from django.utils.timezone import now
from django_scopes import scope
from redis.exceptions import ConnectionError

from eventyay.base.models import (
    Event,
    Order,
    OrderPosition,
    Product,
    Question,
    QuestionAnswer,
    QueuedMail,
    Submission,
    SubmissionStates,
    SubmissionType,
)
from eventyay.cfp.views.user import MailListView
from eventyay.common.templatetags.nav_tags import event_hub_items
from eventyay.presale.event_orders import event_orders_url
from eventyay.presale.utils import can_access_ticket_shop


pytestmark = pytest.mark.django_db


def test_ticket_shop_session_load_handles_backend_errors_only(monkeypatch):
    request = SimpleNamespace(
        event=SimpleNamespace(live=False, pk=1),
        user=AnonymousUser(),
        session={'eventyay_event_access_1': 'parent'},
    )
    store = Mock()
    monkeypatch.setattr('eventyay.presale.utils.SessionStore', Mock(return_value=store))
    store.load.side_effect = ConnectionError('Session cache unavailable')
    assert not can_access_ticket_shop(request)
    store.load.side_effect = TypeError('Unexpected programming error')
    with pytest.raises(TypeError, match='Unexpected programming error'):
        can_access_ticket_shop(request)


@pytest.fixture
def verified_buyer(user):
    return EmailAddress.objects.create(user=user, email=user.email, primary=True, verified=True)


def detail_url(event, order):
    return reverse('presale:event.order', kwargs={
        'organizer': event.organizer.slug, 'event': event.slug, 'order': order.code, 'secret': order.secret,
    })


@pytest.fixture
def other_event(event):
    return Event.objects.create(
        organizer=event.organizer, slug='other', name='Other event', date_from=event.date_from,
        date_to=event.date_to, currency=event.currency, locale=event.locale,
    )


def hub_items(rf, event, user, *, export=False):
    request = rf.get('/')
    SessionMiddleware(lambda request: None).process_request(request)
    request.user = user
    request.event = event
    request.organizer = event.organizer
    return event_hub_items({'request': request, 'is_html_export': export}, event)


def make_order(event, email, code, status=Order.STATUS_PAID):
    with scope(event=event, organizer=event.organizer):
        return Order.objects.create(
            event=event, email=email, code=code, status=status, total=Decimal('10.00'),
            datetime=now(), expires=now() + timedelta(days=1), locale='en',
        )


@pytest.mark.parametrize('state,eligible', [
    (SubmissionStates.SUBMITTED, True),
    (SubmissionStates.ACCEPTED, True),
    (SubmissionStates.CONFIRMED, True),
    (SubmissionStates.REJECTED, True),
    (SubmissionStates.CANCELED, True),
    (SubmissionStates.WITHDRAWN, True),
    (SubmissionStates.DRAFT, False),
    (SubmissionStates.DELETED, False),
])
def test_proposal_eligibility(rf, event, user, state, eligible):
    event.talks_published = False
    with scope(event=event):
        submission_type = SubmissionType.objects.create(event=event, name='Talk')
        submission = Submission.all_objects.create(
            title='Proposal', event=event, submission_type=submission_type, state=state,
        )
        submission.speakers.add(user)

    expected = [event.urls.user_submissions, event.urls.user, event.urls.user_mails] if eligible else []
    assert [item['url'] for item in hub_items(rf, event, user)] == expected
    assert not hub_items(rf, event, AnonymousUser())
    assert not hub_items(rf, event, user, export=True)


def test_buyer_links_follow_ticket_visibility(rf, event, user, verified_buyer):
    event.live = event.tickets_published = True
    assert not hub_items(rf, event, user)
    order = make_order(event, user.email.upper(), 'HUB01', Order.STATUS_CANCELED)
    assert [item['url'] for item in hub_items(rf, event, user)] == [detail_url(event, order)]
    make_order(event, user.email, 'HUB02', Order.STATUS_PENDING)
    assert [item['url'] for item in hub_items(rf, event, user)] == [event_orders_url(event)]
    event.tickets_published = False
    assert [item['url'] for item in hub_items(rf, event, user)] == [event_orders_url(event)]
    event.private_testmode = True
    assert not hub_items(rf, event, user)


def test_buyer_and_speaker_see_all_hub_links(rf, event, user, verified_buyer):
    event.tickets_published = True
    order = make_order(event, user.email, 'HUB01')
    with scope(event=event):
        submission_type = SubmissionType.objects.create(event=event, name='Talk')
        submission = Submission.objects.create(title='Proposal', event=event, submission_type=submission_type)
        submission.speakers.add(user)

    assert [item['url'] for item in hub_items(rf, event, user)] == [
        detail_url(event, order), event.urls.user_submissions, event.urls.user, event.urls.user_mails,
    ]


def test_order_overview(authenticated_client, event, other_event, user, verified_buyer):
    event.live = event.tickets_published = True
    event.save(update_fields=['live', 'tickets_published'])
    url = event_orders_url(event)
    foreign = make_order(event, 'someone@example.net', 'HUB03')
    other_order = make_order(other_event, user.email, 'HUB04')
    assert authenticated_client.get(url).status_code == 404
    order = make_order(event, user.email, 'HUB01')
    response = authenticated_client.get(url)
    assert response.status_code == 302
    assert response.url == detail_url(event, order)
    second = make_order(event, user.email, 'HUB02')
    response = authenticated_client.get(url)
    assert response.status_code == 200
    assert list(response.context['orders']) == [second, order]
    assert event_orders_url(event, foreign) not in response.content.decode()
    assert other_order.code not in response.content.decode()
    assert 'aria-current="true"' in response.content.decode()
    assert 'no-store' in response['Cache-Control']


def test_unverified_buyer_cannot_discover_orders(authenticated_client, rf, event, user):
    event.tickets_published = True
    event.save(update_fields=['tickets_published'])
    EmailAddress.objects.create(user=user, email=user.email, primary=True, verified=False)
    make_order(event, user.email, 'HUB01')
    assert not hub_items(rf, event, user)
    assert authenticated_client.get(event_orders_url(event)).status_code == 404


@pytest.mark.parametrize('live,tickets_published,blocked_status', [(True, False, 403), (False, True, 404)])
def test_closed_shop_allows_only_verified_buyer_history(
    authenticated_client, event, user, verified_buyer, live, tickets_published, blocked_status,
):
    event.live = live
    event.tickets_published = tickets_published
    event.save(update_fields=['live', 'tickets_published'])
    order = make_order(event, user.email, 'HUB01')
    other_order = make_order(event, 'other@example.net', 'HUB02')
    url = detail_url(event, order)
    detail = authenticated_client.get(url)
    assert detail.status_code == 200
    assert 'You can still view your order details here.' in detail.content.decode()
    assert detail['Cache-Control'].find('no-store') != -1
    assert authenticated_client.get(url.replace(order.secret, 'invalidsecret')).status_code == 404
    assert authenticated_client.get(detail_url(event, other_order)).status_code == blocked_status
    assert authenticated_client.get(f'{url}cancel').status_code == blocked_status
    assert authenticated_client.post(url).status_code == blocked_status
    assert authenticated_client.get(event_orders_url(event)).url == url

    make_order(event, user.email, 'HUB03')
    assert authenticated_client.get(event_orders_url(event)).status_code == 200

    authenticated_client.logout()
    assert authenticated_client.get(url).status_code == blocked_status


def test_uploaded_answer_link_is_only_available_when_sales_are_open(authenticated_client, event, user, verified_buyer):
    order = make_order(event, user.email, 'HUB01')
    with scope(event=event, organizer=event.organizer):
        product = Product.objects.create(event=event, name='Ticket', default_price=order.total)
        question = Question.objects.create(event=event, question='Proof of eligibility', type=Question.TYPE_FILE)
        question.products.add(product)
        position = OrderPosition.objects.create(order=order, product=product, price=order.total)
        answer = QuestionAnswer.objects.create(
            question=question, orderposition=position, file='uploads/key.badge-proof.pdf',
        )
        download_link = answer.frontend_file_url

    url = detail_url(event, order)
    event.tickets_published = False
    event.save(update_fields=['tickets_published'])
    history = authenticated_client.get(url)
    assert history.status_code == 200
    assert b'badge-proof.pdf' in history.content
    assert download_link.encode() not in history.content

    event.tickets_published = True
    event.save(update_fields=['tickets_published'])
    detail = authenticated_client.get(url)
    assert detail.status_code == 200
    assert b'badge-proof.pdf' in detail.content
    assert (download_link + '?token=').encode() in detail.content


def test_order_pages_keep_their_boundary_when_an_order_is_added(authenticated_client, event, user, verified_buyer):
    event.tickets_published = True
    event.save(update_fields=['tickets_published'])
    orders = [make_order(event, user.email, f'HUB{i:02}') for i in range(27)]
    url = event_orders_url(event)
    first = authenticated_client.get(url)
    assert list(first.context['orders']) == list(reversed(orders[2:]))
    next_page = f"?page=2&through={first.context['order_snapshot']}"
    assert next_page.replace('&', '&amp;') in first.content.decode()
    make_order(event, user.email, 'HUB27')
    second = authenticated_client.get(url + next_page)
    assert list(second.context['orders']) == [orders[1], orders[0]]


def test_speaker_mail_is_filtered_by_event_and_recipient(rf, event, other_event, user):
    with scope(event=other_event):
        other = QueuedMail.objects.create(event=other_event, subject='Other', sent=now())
        other.to_users.add(user)

    with scope(event=event):
        expected = QueuedMail.objects.create(event=event, subject='Sent', sent=now())
        unsent = QueuedMail.objects.create(event=event, subject='Unsent')
        QueuedMail.objects.create(event=event, subject='Not addressed to user', sent=now())
        for message in (expected, unsent):
            message.to_users.add(user)

    request = rf.get('/')
    request.user = user
    request.event = event
    view = MailListView()
    view.setup(request)
    assert view.mails() == [expected]
