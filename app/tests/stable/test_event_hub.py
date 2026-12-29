import shutil
import subprocess
from datetime import timedelta
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from bs4 import BeautifulSoup
from django.utils.timezone import now
from django_scopes import scope

from eventyay.base.models import Event, Order, QueuedMail, Submission, SubmissionStates
from eventyay.multidomain.urlreverse import eventreverse


def create_order(event, email):
    with scope(event=event, organizer=event.organizer):
        return event.orders.create(
            email=email,
            status=Order.STATUS_PAID,
            datetime=now(),
            expires=now() + timedelta(days=1),
            total=0,
        )


def create_proposal(event, user, state=SubmissionStates.SUBMITTED):
    with scope(event=event):
        submission = Submission.all_objects.create(
            event=event,
            title='A proposal',
            submission_type=event.cfp.default_type,
            state=state,
        )
        submission.speakers.add(user)


def order_url(order):
    return eventreverse(order.event, 'presale:event.order', kwargs={'order': order.code, 'secret': order.secret})


@pytest.fixture
def public_client_settings(settings):
    settings.COMPRESS_ENABLED = False
    settings.COMPRESS_OFFLINE = False
    settings.SITE_NETLOC = 'testserver'
    settings.SITE_URL = 'http://testserver'


pytestmark = pytest.mark.usefixtures('public_client_settings')


@pytest.fixture(autouse=True)
def publish_tickets(event):
    event.tickets_published = True
    event.save(update_fields=['tickets_published'])


@pytest.fixture
def other_event(event):
    return Event.objects.create(
        organizer=event.organizer,
        name='Another event',
        slug='another-event',
        date_from=event.date_from,
        date_to=event.date_to,
        currency=event.currency,
        locale=event.locale,
        tickets_published=True,
        live=True,
    )


@pytest.mark.parametrize(('ordered', 'submitted'), [(False, False), (True, False), (False, True), (True, True)])
def test_hub_links_follow_event_activity(authenticated_client, user, event, ordered, submitted):
    expected = {}
    if ordered:
        order = create_order(event, user.email.upper())
        expected['Event orders'] = order_url(order)
    if submitted:
        create_proposal(event, user)
        expected.update(
            {
                'My proposals': event.urls.user_submissions,
                'Speaker profile': event.urls.user,
                'Speaker emails': event.urls.user_mails,
            }
        )
    else:
        create_proposal(event, user, state=SubmissionStates.DRAFT)
        create_proposal(event, user, state=SubmissionStates.DELETED)

    response = authenticated_client.get(event.urls.base)
    assert response.status_code == 200
    page = BeautifulSoup(response.content, 'html.parser')
    hub = page.select_one('#header-tabs #event-hub')
    if expected:
        assert {a.get_text(strip=True): a['href'] for a in hub.select('a')} == expected
    else:
        assert hub is None
    assert 'My orders' in page.select_one('#user-dropdown').get_text()
    assert 'My proposals' not in page.select_one('#user-dropdown').get_text()


def test_hub_is_hidden_for_guests_and_activity_in_other_events(client, user, event, other_event):
    create_order(event, user.email)
    create_proposal(event, user)

    response = client.get(event.urls.base)
    assert response.status_code == 200
    assert 'id="event-hub"' not in response.content.decode()

    client.force_login(user)
    response = client.get(other_event.urls.base)
    assert response.status_code == 200
    assert 'id="event-hub"' not in response.content.decode()


def test_order_overview_and_detail_keep_event_navigation(authenticated_client, user, event, other_event):
    own_orders = [create_order(event, user.email), create_order(event, user.email)]
    other_orders = [create_order(event, 'other@example.com'), create_order(other_event, user.email)]
    overview_url = eventreverse(event, 'presale:event.order.list')

    response = authenticated_client.get(event.urls.base)
    page = BeautifulSoup(response.content, 'html.parser')
    assert page.select_one('#event-hub a')['href'] == overview_url

    response = authenticated_client.get(overview_url)
    assert response.status_code == 200
    page = BeautifulSoup(response.content, 'html.parser')
    assert page.select_one('#event-hub [aria-current]')['href'] == overview_url
    assert page.select_one('#nav-tab-info')['href'] == event.urls.base
    assert {urlsplit(a['href']).path for a in page.select('main table a')} == {order_url(order) for order in own_orders}
    assert all(order.secret.encode() not in response.content for order in other_orders)

    response = authenticated_client.get(order_url(own_orders[0]))
    assert response.status_code == 200
    page = BeautifulSoup(response.content, 'html.parser')
    assert page.select_one('#event-hub [aria-current]')['href'] == overview_url


def test_order_overview_requires_login_and_shows_empty_state_for_nonbuyer(client, user, event):
    other_order = create_order(event, 'other@example.com')
    url = eventreverse(event, 'presale:event.order.list')
    assert client.get(url).status_code == 302

    client.force_login(user)
    response = client.get(url)
    assert response.status_code == 200
    page = BeautifulSoup(response.content, 'html.parser')
    assert 'You have no orders for this event yet.' in page.select_one('main').get_text()
    assert page.select_one('#event-hub') is None
    assert other_order.secret.encode() not in response.content


def test_ticket_visibility_applies_to_event_orders(authenticated_client, user, event):
    order = create_order(event, user.email)
    event.tickets_published = False
    event.save(update_fields=['tickets_published'])

    response = authenticated_client.get(event.urls.base)
    assert response.status_code == 200
    assert 'id="event-hub"' not in response.content.decode()
    assert order.secret.encode() not in response.content
    assert authenticated_client.get(eventreverse(event, 'presale:event.order.list')).status_code == 403


def test_speaker_pages_keep_event_navigation_and_filter_emails(
    authenticated_client, user, staff_user, event, other_event
):
    create_proposal(event, user)
    for mail_event, recipient, subject, sent in (
        (event, user, 'Your event email', now()),
        (event, user, 'Unsent event email', None),
        (event, staff_user, 'Other speaker email', now()),
        (other_event, user, 'Other event email', now()),
    ):
        with scope(event=mail_event):
            mail = QueuedMail.objects.create(event=mail_event, subject=subject, text=subject, sent=sent)
            mail.to_users.add(recipient)

    for url, hub_url in (
        (event.urls.user_submissions, event.urls.user_submissions),
        (event.urls.user, event.urls.user),
        (f'{event.urls.user}?edit=1', event.urls.user),
        (event.urls.user_mails, event.urls.user_mails),
    ):
        response = authenticated_client.get(url)
        assert response.status_code == 200
        page = BeautifulSoup(response.content, 'html.parser')
        assert page.select_one('#nav-tab-info')['href'] == event.urls.base
        assert page.select_one('#event-hub [aria-current]')['href'] == hub_url
        if url == event.urls.user_mails:
            assert any(
                'common/js/collapse.js' in (s.get('src') or '') for s in page.select('script[type="module"][src]')
            )
            toggle = page.select_one('.mail-card button[data-toggle="collapse"]')
            assert toggle is not None
            assert toggle.get('aria-expanded') == 'false'
            target_id = toggle['data-target'].lstrip('#')
            assert toggle.get('aria-controls') == target_id
            panel = page.select_one(f'#{target_id}')
            assert panel is not None
            assert panel.get('aria-hidden') == 'true'
            assert panel.get('aria-labelledby') == page.select_one('.mail-card .card-header')['id']

    assert 'Your event email' in page.get_text()
    assert 'Unsent event email' not in page.get_text()
    assert 'Other speaker email' not in page.get_text()
    assert 'Other event email' not in page.get_text()


def test_mail_log_collapse_js_toggles_and_updates_aria():
    node = shutil.which('node')
    if not node:
        pytest.skip('Node.js is not installed')

    static_js_dir = Path(__file__).resolve().parents[2] / 'eventyay' / 'static' / 'common' / 'js'
    node_script = r"""
const assert = require('assert');
const fs = require('fs');
const vm = require('vm');

const makeEl = (attrs = {}) => {
    const classes = new Set();
    const listeners = {};
    const store = { ...attrs };
    return {
        id: attrs.id || '',
        classList: {
            add: (c) => classes.add(c),
            remove: (c) => classes.delete(c),
            contains: (c) => classes.has(c),
        },
        getAttribute: (k) => (k in store ? store[k] : null),
        setAttribute: (k, v) => { store[k] = String(v); },
        addEventListener: (type, fn) => { (listeners[type] ||= []).push(fn); },
        click: () => (listeners.click || []).forEach((fn) => fn()),
    };
};

const btn1 = makeEl({ 'data-toggle': 'collapse', 'data-target': '#mail-1', 'aria-expanded': 'false' });
const btn2 = makeEl({ 'data-toggle': 'collapse', 'data-target': '#mail-2', 'aria-expanded': 'false' });
const panel1 = makeEl({ id: 'mail-1', 'data-parent': '#accordion' });
const panel2 = makeEl({ id: 'mail-2', 'data-parent': '#accordion' });

const bySelector = {
    '[data-toggle="collapse"]': [btn1, btn2],
    '[data-parent="#accordion"]': [panel1, panel2],
    '#mail-1': panel1,
    '#mail-2': panel2,
    '[data-target="#mail-1"]': btn1,
    '[data-target="#mail-2"]': btn2,
};

global.document = {
    readyState: 'complete',
    querySelector: (sel) => bySelector[sel] || null,
    querySelectorAll: (sel) => bySelector[sel] || [],
};

for (const file of process.argv.slice(1)) {
    vm.runInThisContext(fs.readFileSync(file, 'utf8'), { filename: file });
}

btn1.click();
assert.strictEqual(panel1.classList.contains('show'), true);
assert.strictEqual(btn1.getAttribute('aria-expanded'), 'true');
assert.strictEqual(panel1.getAttribute('aria-hidden'), 'false');

btn2.click();
assert.strictEqual(panel2.classList.contains('show'), true);
assert.strictEqual(btn2.getAttribute('aria-expanded'), 'true');
assert.strictEqual(panel1.classList.contains('show'), false);
assert.strictEqual(btn1.getAttribute('aria-expanded'), 'false');
assert.strictEqual(panel1.getAttribute('aria-hidden'), 'true');

btn2.click();
assert.strictEqual(panel2.classList.contains('show'), false);
assert.strictEqual(btn2.getAttribute('aria-expanded'), 'false');
assert.strictEqual(panel2.getAttribute('aria-hidden'), 'true');
"""
    subprocess.run(
        [node, '-e', node_script, str(static_js_dir / 'base.js'), str(static_js_dir / 'collapse.js')],
        check=True,
    )
