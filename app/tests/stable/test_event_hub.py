from datetime import timedelta
from decimal import Decimal

import pytest
from allauth.account.models import EmailAddress
from django.contrib.auth.models import AnonymousUser
from django.urls import reverse
from django.utils.timezone import now
from django_scopes import scope

from eventyay.base.models import Event, Order, QueuedMail, Submission, SubmissionStates, SubmissionType
from eventyay.cfp.views.user import MailListView
from eventyay.common.templatetags.nav_tags import event_hub_items
from eventyay.presale.event_orders import event_orders_url


pytestmark = pytest.mark.django_db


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
