from datetime import timedelta
from decimal import Decimal
from io import StringIO
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from asgiref.sync import async_to_sync, sync_to_async
from django.core.cache import cache
from django.core.management import call_command
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils.timezone import now
from django_scopes import scopes_disabled

from eventyay.base.models import Event, EventView, Order, OrderPosition, Product, User
from eventyay.base.services.user import (
    _account_hash_cache_key,
    _email_hash_cache_key,
    latest_paid_ticket_rows_by_email,
    list_users,
    list_users_table,
    list_users_table_activity,
    start_view,
    update_user,
)
from eventyay.core.permissions import Permission
from eventyay.eventyay_common.utils import encode_email
from eventyay.features.live.exceptions import ConsumerException
from eventyay.features.live.modules.auth import AuthModule


fetch_table = getattr(list_users_table, 'func', list_users_table)
fetch_activity = getattr(list_users_table_activity, 'func', list_users_table_activity)
search_users = getattr(list_users, 'func', list_users)


@pytest.fixture(autouse=True)
def no_scopes():
    cache.clear()
    with scopes_disabled():
        yield


@pytest.fixture
def working_cache(settings):
    """The test settings use a cache that stores nothing."""
    settings.CACHES = {
        **settings.CACHES,
        'default': {
            'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
            'LOCATION': 'video-users-table',
        },
    }
    cache.clear()
    yield
    cache.clear()


def make_video_user(event, name=None, *, company=None, email=None, **kwargs):
    profile = {'fields': {}}
    if name is not None:
        profile['display_name'] = name
    if company is not None:
        profile['fields']['company'] = company
    if email is not None:
        profile['contact_email'] = email
    return User.objects.create(event=event, profile=profile, **kwargs)


def make_paid_ticket(event, email, code):
    product = Product.objects.create(event=event, name='Ticket', default_price=Decimal('0.00'))
    order = Order.objects.create(
        code=code,
        event=event,
        email=email,
        status=Order.STATUS_PAID,
        datetime=now(),
        expires=now() + timedelta(days=5),
        total=Decimal('0.00'),
    )
    return OrderPosition.objects.create(order=order, product=product, price=Decimal('0.00'))


def table(event, **kwargs):
    return fetch_table(event.id, **{'include_banned': True, 'include_private': True, **kwargs})


def ids(result):
    return [int(row['id']) for row in result['results']]


@pytest.fixture
def three_users(event):
    """Users whose order differs per column, the last one without any sortable value."""
    alice = make_video_user(
        event,
        'alice',
        company='Zeta',
        email='m@example.invalid',
        last_login=now() - timedelta(days=2),
        moderation_state='silenced',
    )
    bob = make_video_user(
        event, 'Bob', company='acme', email='B@example.invalid', last_login=now(), moderation_state='banned'
    )
    blank = make_video_user(event, '', company='', email='')
    return SimpleNamespace(alice=alice.pk, bob=bob.pk, blank=blank.pk)


@pytest.mark.django_db
@pytest.mark.parametrize(
    ('order_by', 'ascending'),
    [
        ('name', ['alice', 'bob']),
        ('organization', ['bob', 'alice']),
        ('email', ['bob', 'alice']),
        ('last_active', ['alice', 'bob']),
    ],
)
def test_sort_ignores_case_and_keeps_blank_values_last(event, three_users, order_by, ascending):
    expected = [getattr(three_users, name) for name in ascending]
    assert ids(table(event, order_by=order_by, order='asc')) == [*expected, three_users.blank]
    assert ids(table(event, order_by=order_by, order='desc')) == [*reversed(expected), three_users.blank]


@pytest.mark.django_db
def test_sort_by_id_and_moderation_state(event, three_users):
    u = three_users
    assert ids(table(event, order_by='id', order='asc')) == [u.alice, u.bob, u.blank]
    assert ids(table(event, order_by='id', order='desc')) == [u.blank, u.bob, u.alice]
    assert ids(table(event, order_by='moderation_state', order='asc')) == [u.blank, u.bob, u.alice]
    assert ids(table(event, order_by='moderation_state', order='desc')) == [u.alice, u.bob, u.blank]


@pytest.mark.django_db
def test_sort_by_currently_active(event):
    connected = make_video_user(event, 'connected')
    left = make_video_user(event, 'left')
    never = make_video_user(event, 'never joined')
    EventView.objects.create(event=event, user=connected)
    EventView.objects.create(event=event, user=left, end=now())

    result = table(event, order_by='currently_active', order='desc')
    assert ids(result) == [connected.pk, never.pk, left.pk]
    assert [row['is_online'] for row in result['results']] == [True, False, False]
    assert ids(table(event, order_by='currently_active', order='asc')) == [left.pk, never.pk, connected.pk]


@pytest.mark.django_db
def test_activity_is_unknown_when_event_views_are_not_tracked(event):
    user = make_video_user(event, 'connected')
    EventView.objects.create(event=event, user=user)

    (row,) = table(event, track_event_views=False)['results']
    assert row['is_online'] is None


def set_ticket_code(position, code):
    OrderPosition.objects.filter(pk=position.pk).update(secret=code)


@pytest.mark.django_db
def test_sort_by_the_ticket_code_the_row_shows(event):
    by_pseudonym = make_paid_ticket(event, 'ann@example.invalid', 'ANN1')
    set_ticket_code(by_pseudonym, 'bbb')
    by_email = make_paid_ticket(event, 'Bob@example.invalid', 'BOB1')
    set_ticket_code(by_email, 'aaa')
    ann = make_video_user(event, 'Ann', token_id=by_pseudonym.pseudonymization_id.lower())
    bob = make_video_user(event, 'Bob', email='bob@example.invalid', token_id=encode_email('bob@example.invalid'))
    without = make_video_user(event, 'No ticket')

    result = table(event, order_by='ticket', order='asc')
    assert ids(result) == [bob.pk, ann.pk, without.pk]
    assert [row['ticket_code'] for row in result['results']] == ['aaa', 'bbb', None]
    assert ids(table(event, order_by='ticket', order='desc')) == [ann.pk, bob.pk, without.pk]


@pytest.mark.django_db
@pytest.mark.parametrize('contact_has_ticket', [True, False])
def test_ticket_sort_uses_the_ticket_of_the_token_not_of_the_stored_email(event, contact_has_ticket):
    """A user keeps an explicit contact email, but the row shows the ticket of the buyer in the token."""
    for i in range(25):
        position = make_paid_ticket(event, f'user{i}@example.invalid', f'USER{i}')
        set_ticket_code(position, f'm{i:02}')
        make_video_user(event, f'user {i}', token_id=position.pseudonymization_id)
    set_ticket_code(make_paid_ticket(event, 'grace@example.invalid', 'GRACE1'), 'zzz')
    if contact_has_ticket:
        set_ticket_code(make_paid_ticket(event, 'ann@example.invalid', 'ANN1'), 'aaa')
    grace = make_video_user(event, 'Grace', email='ann@example.invalid', token_id=encode_email('grace@example.invalid'))

    expected = [*(f'm{i:02}' for i in range(25)), 'zzz']
    for order, codes in (('asc', expected), ('desc', expected[::-1])):
        pages = [table(event, page=n, order_by='ticket', order=order)['results'] for n in (1, 2)]
        assert [len(page) for page in pages] == [25, 1]
        rows = [row for page in pages for row in page]
        assert [row['ticket_code'] for row in rows] == codes
        assert int(rows[-1 if order == 'asc' else 0]['id']) == grace.pk


@pytest.mark.django_db
def test_ticket_sort_finds_tickets_of_older_users_without_a_stored_email(event):
    """The row finds the ticket through the order or account email in the token, and so does the sort."""
    set_ticket_code(make_paid_ticket(event, 'Zed@example.invalid', 'ZED1'), 'zzz')
    set_ticket_code(make_paid_ticket(event, 'ann@example.invalid', 'ANN1'), 'aaa')
    User.objects.create_user(email='ann@example.invalid', password='x')
    # The account spells the email differently, so its token matches no order.
    User.objects.filter(email='ann@example.invalid').update(email='Ann@example.invalid')
    without = make_video_user(event, 'No ticket', token_id=encode_email('nobody@example.invalid'))
    by_order = make_video_user(event, 'Zed', token_id=encode_email('Zed@example.invalid').lower())
    by_account = make_video_user(event, 'Ann', token_id=encode_email('Ann@example.invalid'))

    result = table(event, order_by='ticket', order='asc')
    assert ids(result) == [by_account.pk, by_order.pk, without.pk]
    assert [row['ticket_code'] for row in result['results']] == ['aaa', 'zzz', None]
    assert ids(table(event, order_by='ticket', order='desc')) == [by_order.pk, by_account.pk, without.pk]


@pytest.mark.django_db
def test_ticket_sort_finds_the_ticket_for_both_spellings_of_the_buyer_email(event, working_cache):
    set_ticket_code(make_paid_ticket(event, 'Ann@example.invalid', 'ANN1'), 'aaa')
    for spelling in ('Ann@example.invalid', 'ann@example.invalid'):
        make_video_user(event, spelling, token_id=encode_email(spelling))

    # The second load reads the cached lookups.
    for _ in range(2):
        rows = table(event, order_by='ticket', order='asc')['results']
        assert [row['ticket_code'] for row in rows] == ['aaa', 'aaa']


@pytest.mark.django_db
@pytest.mark.parametrize('source', ['order', 'account'])
@pytest.mark.parametrize('stale', ['Ann@example.invalid', 'ann@example.invalid'])
def test_ticket_sort_is_right_when_one_spelling_has_an_old_cached_miss(event, working_cache, source, stale):
    """The row is looked up after the sort, so both have to see the ticket in the same request."""
    spellings = ('Ann@example.invalid', 'ann@example.invalid')
    bob = make_paid_ticket(event, 'bob@example.invalid', 'BOB1')
    set_ticket_code(bob, 'bbb')
    make_video_user(event, 'Bob', token_id=bob.pseudonymization_id)
    for spelling in spellings:
        make_video_user(event, spelling, token_id=encode_email(spelling))
    if source == 'order':
        set_ticket_code(make_paid_ticket(event, 'Ann@example.invalid', 'ANN1'), 'aaa')
        cache.set(_email_hash_cache_key(event.id, encode_email(stale)), '-')
    else:
        # Only the account links these tokens to the ticket, while the order lookup still has old misses.
        set_ticket_code(make_paid_ticket(event, 'ann@example.invalid', 'ANN1'), 'aaa')
        account = User.objects.create_user(email='ann@example.invalid', password='x')
        User.objects.filter(pk=account.pk).update(email='Ann@example.invalid')
        cache.clear()
        for spelling in spellings:
            cache.set(_email_hash_cache_key(event.id, encode_email(spelling)), '-')
        cache.set(_account_hash_cache_key(encode_email(stale)), '-')

    rows = table(event, order_by='ticket', order='asc')['results']
    assert [row['ticket_code'] for row in rows] == ['aaa', 'aaa', 'bbb']


@pytest.mark.django_db
@pytest.mark.parametrize('token', ['abc123def4567890', 'ABC123DEF4567890'])
def test_ticket_sort_finds_lower_case_pseudonyms(event, token):
    """Meetup tickets store their pseudonym in lower case."""
    meetup = make_paid_ticket(event, 'ann@example.invalid', 'ANN1')
    OrderPosition.objects.filter(pk=meetup.pk).update(pseudonymization_id='abc123def4567890', secret='aaa')
    set_ticket_code(make_paid_ticket(event, 'zed@example.invalid', 'ZED1'), 'bbb')
    without = make_video_user(event, 'No ticket')
    zed = make_video_user(event, 'Zed', email='zed@example.invalid', token_id=encode_email('zed@example.invalid'))
    ann = make_video_user(event, 'Ann', token_id=token)

    result = table(event, order_by='ticket', order='asc')
    assert ids(result) == [ann.pk, zed.pk, without.pk]
    assert [row['ticket_code'] for row in result['results']] == ['aaa', 'bbb', None]


@pytest.mark.django_db
def test_ticket_sort_does_not_use_the_email_of_a_user_whose_ticket_was_canceled(event):
    """The row shows no ticket, as only email-hash tokens fall back to the latest ticket of their email."""
    canceled = make_paid_ticket(event, 'ann@example.invalid', 'ANN1')
    OrderPosition.objects.filter(pk=canceled.pk).update(canceled=True)
    set_ticket_code(make_paid_ticket(event, 'ann@example.invalid', 'ANN2'), 'aaa')
    set_ticket_code(make_paid_ticket(event, 'zed@example.invalid', 'ZED1'), 'zzz')
    ann = make_video_user(event, 'Ann', email='ann@example.invalid', token_id=canceled.pseudonymization_id)
    zed = make_video_user(event, 'Zed', email='zed@example.invalid', token_id=encode_email('zed@example.invalid'))

    result = table(event, order_by='ticket', order='asc')
    assert ids(result) == [zed.pk, ann.pk]
    assert result['results'][1]['ticket_code'] is None


@pytest.mark.django_db
def test_email_sort_places_older_users_after_their_email_is_stored(event):
    """Older users show an email from their ticket or account, which the backfill command stores."""
    for i in range(24):
        make_video_user(event, f'user {i}', email=f'm{i:02}@example.invalid')
    make_paid_ticket(event, 'A1@example.invalid', 'LEGACY')
    by_ticket = make_video_user(event, 'by ticket', token_id=encode_email('A1@example.invalid'))
    User.objects.create_user(email='a2@example.invalid', password='x')
    by_account = make_video_user(event, 'by account', token_id=encode_email('a2@example.invalid'))

    call_command('backfill_video_contact_emails', stdout=StringIO())

    pages = [table(event, page=n, order_by='email', order='asc')['results'] for n in (1, 2)]
    assert [int(row['id']) for row in pages[0][:2]] == [by_ticket.pk, by_account.pk]
    emails = [row['email'].lower() for page in pages for row in page]
    assert len(emails) == 26
    assert emails == sorted(emails)


@pytest.mark.django_db
def test_backfill_command_stores_the_email_the_row_shows_once(event):
    make_paid_ticket(event, 'Grace@example.invalid', 'GRACE1')
    legacy = make_video_user(event, 'Grace', token_id=encode_email('Grace@example.invalid'))
    stored = make_video_user(event, 'Ann', email='ann@example.invalid', token_id=encode_email('Grace@example.invalid'))
    make_video_user(event, 'No email', token_id='no-ticket')

    out = StringIO()
    call_command('backfill_video_contact_emails', '--dry-run', stdout=out)
    assert 'would store the email of 1 user(s)' in out.getvalue()
    legacy.refresh_from_db()
    assert 'contact_email' not in legacy.profile

    call_command('backfill_video_contact_emails', stdout=StringIO())
    legacy.refresh_from_db()
    stored.refresh_from_db()
    assert legacy.profile == {'display_name': 'Grace', 'fields': {}, 'contact_email': 'grace@example.invalid'}
    assert stored.profile['contact_email'] == 'ann@example.invalid'

    out = StringIO()
    call_command('backfill_video_contact_emails', stdout=out)
    assert 'Stored the email of 0 user(s)' in out.getvalue()


@pytest.mark.django_db
def test_backfill_command_stores_the_email_of_a_user_whose_profile_is_not_an_object(event):
    """The table reads such a profile as empty and still shows the ticket email."""
    make_paid_ticket(event, 'grace@example.invalid', 'GRACE1')
    user = User.objects.create(event=event, profile='not an object', token_id=encode_email('grace@example.invalid'))

    call_command('backfill_video_contact_emails', stdout=StringIO())
    user.refresh_from_db()
    assert user.profile == {'contact_email': 'grace@example.invalid'}


@pytest.mark.django_db
def test_activity_refresh_returns_only_the_visible_requested_users(event, organizer):
    connected = make_video_user(event, 'connected', show_publicly=True, last_login=now())
    EventView.objects.create(event=event, user=connected)
    offline = make_video_user(event, 'offline', show_publicly=True)
    private = make_video_user(event, 'private')
    other_event = Event.objects.create(organizer=organizer, name='Other', slug='other', date_from=now())
    elsewhere = make_video_user(other_event, 'elsewhere', show_publicly=True)
    make_video_user(event, 'not requested', show_publicly=True)

    largest = make_video_user(event, 'largest id', id=2**63 - 1, show_publicly=True)

    requested = [
        str(connected.pk),
        offline.pk,
        str(private.pk),
        str(elsewhere.pk),
        str(largest.pk),
        str(2**63),
        'x',
        '9' * 30,
        '9' * 5000,
        None,
    ]
    result = fetch_activity(event.id, requested, include_banned=True, include_private=False)
    assert sorted(result['results'], key=lambda row: int(row['id'])) == [
        {'id': str(connected.pk), 'last_login': connected.last_login.isoformat(), 'is_online': True},
        {'id': str(offline.pk), 'last_login': None, 'is_online': False},
        {'id': str(largest.pk), 'last_login': None, 'is_online': False},
    ]
    assert fetch_activity(event.id, 'not a list') == {'results': []}


@pytest.fixture
def filter_users(event):
    """Users that differ in every value the table can be filtered by."""
    ticket = make_paid_ticket(event, 'ann@example.invalid', 'ANN1')
    ann = make_video_user(
        event,
        'Ann',
        company='Acme GmbH',
        last_login=now() - timedelta(days=1),
        token_id=ticket.pseudonymization_id,
    )
    ben = make_video_user(
        event, 'Ben', company='ACME Labs', last_login=now() - timedelta(days=5), moderation_state='silenced'
    )
    cat = make_video_user(event, 'Cat', company='Zeta', moderation_state='banned')
    start_view(ann)
    return SimpleNamespace(ann=ann.pk, ben=ben.pk, cat=cat.pk)


def filtered(event, filters, **kwargs):
    result = table(event, filters=filters, order_by='id', order='asc', **kwargs)
    assert result['total'] == len(result['results'])
    return ids(result)


@pytest.mark.django_db
@pytest.mark.parametrize(
    ('filters', 'expected'),
    [
        ({'activity': 'active'}, ['ann']),
        ({'activity': 'inactive'}, ['ben', 'cat']),
        ({'moderation_state': 'normal'}, ['ann']),
        ({'moderation_state': 'silenced'}, ['ben']),
        ({'moderation_state': 'banned'}, ['cat']),
        ({'ticket': 'with'}, ['ann']),
        ({'ticket': 'without'}, ['ben', 'cat']),
        ({'organization': ' acme '}, ['ann', 'ben']),
        ({'organization': 'acme', 'ticket': 'without'}, ['ben']),
        ({'activity': 'inactive', 'moderation_state': 'banned', 'organization': 'zeta'}, ['cat']),
        ({'activity': 'active', 'moderation_state': 'banned'}, []),
        ({}, ['ann', 'ben', 'cat']),
    ],
)
def test_filters_alone_and_combined(event, filter_users, filters, expected):
    assert filtered(event, filters) == [getattr(filter_users, name) for name in expected]


@pytest.mark.django_db
def test_last_active_filter_includes_the_start_and_excludes_the_end(event, filter_users):
    seen = User.objects.get(pk=filter_users.ben).last_login
    before, after = (seen - timedelta(days=1)).isoformat(), (seen + timedelta(days=1)).isoformat()

    assert filtered(event, {'last_active_from': seen.isoformat()}) == [filter_users.ann, filter_users.ben]
    assert filtered(event, {'last_active_before': seen.isoformat()}) == []
    assert filtered(event, {'last_active_before': after}) == [filter_users.ben]
    assert filtered(event, {'last_active_from': before, 'last_active_before': after}) == [filter_users.ben]


@pytest.mark.django_db
def test_filters_combine_with_search_sorting_and_paging(event):
    matching = [
        make_video_user(event, f'ann {i:02}', company='Acme', moderation_state='silenced').pk for i in range(26)
    ]
    make_video_user(event, 'bob', company='Acme', moderation_state='silenced')
    make_video_user(event, 'ann', company='Zeta', moderation_state='silenced')
    make_video_user(event, 'ann', company='Acme')
    query = {
        'search': 'ann',
        'filters': {'organization': 'acme', 'moderation_state': 'silenced'},
        'order_by': 'name',
        'order': 'desc',
    }

    first, second = (table(event, page=page, **query) for page in (1, 2))
    assert ids(first) + ids(second) == matching[::-1]
    assert (first['total'], first['total_pages']) == (26, 2)


@pytest.mark.django_db
def test_ticket_filter_agrees_with_the_ticket_the_row_shows(event):
    """The buyer in the token decides, not the stored contact email or a canceled ticket."""
    make_paid_ticket(event, 'grace@example.invalid', 'GRACE1')
    make_paid_ticket(event, 'ann@example.invalid', 'ANN1')
    canceled = make_paid_ticket(event, 'eve@example.invalid', 'EVE1')
    OrderPosition.objects.filter(pk=canceled.pk).update(canceled=True)
    grace = make_video_user(event, 'Grace', email='x@example.invalid', token_id=encode_email('grace@example.invalid'))
    other = make_video_user(event, 'Other', email='ann@example.invalid', token_id=encode_email('no@example.invalid'))
    eve = make_video_user(event, 'Eve', token_id=canceled.pseudonymization_id)

    for value, expected in (('with', {grace.pk}), ('without', {other.pk, eve.pk})):
        result = table(event, filters={'ticket': value}, order_by='ticket')
        assert set(ids(result)) == expected
        assert {bool(row['ticket_code']) for row in result['results']} == {value == 'with'}


@pytest.mark.django_db
@pytest.mark.parametrize(
    'filters',
    [
        None,
        ['activity'],
        {'activity': ['active'], 'ticket': {'with': 1}, 'moderation_state': 5, 'organization': ['x']},
        {'activity': 'all', 'ticket': '', 'moderation_state': 'unknown', 'other': 'x'},
        {'last_active_from': 'yesterday', 'last_active_before': '2026-02-31T00:00:00Z'},
        {'last_active_from': '2999-01-01T00:00:00', 'last_active_before': 5},
    ],
)
def test_unknown_and_malformed_filters_do_not_filter(event, filter_users, filters):
    assert filtered(event, filters) == [filter_users.ann, filter_users.ben, filter_users.cat]


@pytest.mark.django_db
def test_activity_filter_is_ignored_when_event_views_are_not_tracked(event, filter_users):
    everyone = [filter_users.ann, filter_users.ben, filter_users.cat]
    for value in ('active', 'inactive'):
        assert filtered(event, {'activity': value}, track_event_views=False) == everyone


@pytest.mark.django_db
def test_filters_do_not_show_users_the_viewer_may_not_see(event, filter_users):
    User.objects.filter(pk__in=[filter_users.ben, filter_users.cat]).update(show_publicly=True)

    assert filtered(event, {'moderation_state': 'banned'}, include_banned=False) == []
    assert filtered(event, {'activity': 'inactive'}, include_banned=False) == [filter_users.ben]
    assert filtered(event, {'activity': 'active'}, include_private=False) == []


@pytest.mark.django_db
def test_defaults_to_most_recently_active_first(event, three_users):
    expected = [three_users.bob, three_users.alice, three_users.blank]
    assert ids(table(event)) == expected
    for invalid in ('password', 'token_id', None, ['name'], {'name': 'asc'}):
        assert ids(table(event, order_by=invalid)) == expected


@pytest.mark.django_db
def test_pages_do_not_overlap_when_sort_values_are_equal(event):
    users = [make_video_user(event, 'same name').pk for _ in range(60)]
    pages = [table(event, page=n, order_by='name', order='asc') for n in (1, 2, 3)]

    assert [len(p['results']) for p in pages] == [25, 25, 10]
    assert [pk for p in pages for pk in ids(p)] == users
    assert {(p['total'], p['total_pages'], p['page_size']) for p in pages} == {(60, 3, 25)}


@pytest.mark.django_db
def test_page_and_page_size_are_limited(event):
    for _ in range(30):
        make_video_user(event, 'user')

    beyond = table(event, page=99)
    assert (beyond['page'], len(beyond['results'])) == (2, 5)
    assert table(event, page='nonsense')['page'] == 1
    assert len(table(event, page_size=50)['results']) == 30
    assert table(event, page_size=5000)['page_size'] == 25
    assert table(event, page_size=None)['page_size'] == 25


@pytest.mark.django_db
def test_empty_event_has_one_empty_page(event):
    assert table(event) == {'results': [], 'total': 0, 'page': 1, 'total_pages': 1, 'page_size': 25}


@pytest.mark.django_db
def test_search_matches_every_supported_field(event):
    target = make_video_user(
        event,
        'Grace Hopper',
        company='Navy Labs',
        email='grace@example.invalid',
        token_id=encode_email('grace@example.invalid'),
    )
    make_video_user(event, 'Someone Else', company='Other', email='else@example.invalid')
    position = make_paid_ticket(event, 'Grace@example.invalid', 'GRACE1')

    for term in ('hopper', 'navy', 'GRACE@example', str(target.pk), 'grace1', position.secret):
        result = table(event, search=term)
        assert ids(result) == [target.pk], term
        assert result['total'] == 1
    assert table(event, search='no such user')['total'] == 0


@pytest.mark.django_db
def test_search_finds_ticket_of_user_without_stored_email(event):
    """Older video users only have the hash of their order email as token."""
    target = make_video_user(event, 'Grace', token_id=encode_email('grace@example.invalid'))
    position = make_paid_ticket(event, 'grace@example.invalid', 'GRACE1')

    for term in ('GRACE1', position.secret):
        (row,) = table(event, search=term)['results']
        assert (int(row['id']), row['order_code']) == (target.pk, 'GRACE1')


@pytest.mark.django_db
def test_search_finds_legacy_user_by_the_email_the_row_shows(event):
    target = make_video_user(event, 'Grace', token_id=encode_email('grace@example.invalid'))
    make_paid_ticket(event, 'grace@example.invalid', 'GRACE1')
    make_video_user(event, 'Other')

    result = table(event, search='GRACE@example')
    assert ids(result) == [target.pk]
    assert result['results'][0]['email'] == 'grace@example.invalid'


@pytest.mark.django_db
def test_email_lookup_is_case_insensitive_and_keeps_every_buyer(event):
    make_paid_ticket(event, 'Ann@Example.invalid', 'ANN1')
    make_paid_ticket(event, 'bob@example.invalid', 'BOB1')

    rows = latest_paid_ticket_rows_by_email(event.id, ['ann@example.invalid', 'BOB@example.invalid', ' '])
    assert {key: row['order_code'] for key, row in rows.items()} == {
        'ann@example.invalid': 'ANN1',
        'bob@example.invalid': 'BOB1',
    }


@pytest.mark.django_db
def test_row_with_malformed_profile_fields_does_not_break_the_table(event):
    broken = User.objects.create(event=event, profile={'display_name': 'Broken', 'fields': 1})
    fine = make_video_user(event, 'Fine', company='Acme')

    result = table(event)
    assert sorted(ids(result)) == sorted([broken.pk, fine.pk])


@pytest.mark.django_db
@pytest.mark.parametrize('profile', [['x'], 'x', 1])
def test_row_with_a_profile_that_is_not_an_object_does_not_break_the_table(event, profile):
    broken = User.objects.create(event=event, profile=profile)
    fine = make_video_user(event, 'Fine')

    result = table(event, order_by='id', order='asc')
    assert ids(result) == [broken.pk, fine.pk]
    assert result['results'][0]['profile'] == {}


@pytest.mark.django_db
def test_row_with_a_contact_email_that_is_not_text_uses_the_next_email(event):
    without_email = User.objects.create(event=event, profile={'contact_email': 5})
    with_email = User.objects.create(event=event, profile={'contact_email': ['x']}, email='grace@example.invalid')

    rows = {int(row['id']): row['email'] for row in table(event)['results']}
    assert rows == {without_email.pk: '', with_email.pk: 'grace@example.invalid'}


@pytest.mark.django_db
def test_invalid_stored_profile_fields_do_not_block_other_changes(event):
    user = User.objects.create(event=event, profile={'display_name': 'Old', 'fields': None})

    update_user(event.id, user.pk, data={'profile': {'display_name': 'New', 'fields': None}}, serialize=False)
    user.refresh_from_db()
    assert user.profile == {'display_name': 'New', 'fields': None}

    with pytest.raises(ConsumerException):
        update_user(event.id, user.pk, data={'profile': {'display_name': 'New', 'fields': 1}}, serialize=False)


@pytest.mark.django_db
def test_ticket_search_finds_user_created_from_another_spelling_of_the_email(event):
    older = make_paid_ticket(event, 'Buyer@example.invalid', 'OLDER')
    Order.objects.filter(pk=older.order_id).update(datetime=now() - timedelta(days=2))
    newer = make_paid_ticket(event, 'buyer@example.invalid', 'NEWER')
    holder = make_video_user(event, 'Legacy', token_id=encode_email('Buyer@example.invalid'))

    for term in ('NEWER', newer.secret):
        (row,) = table(event, search=term)['results']
        assert (int(row['id']), row['order_code']) == (holder.pk, 'NEWER')
    assert table(event, search=older.secret)['total'] == 0


@pytest.mark.django_db
def test_ticket_search_ignores_the_case_of_the_stored_token(event):
    # The hash of this address contains letters, so lowercasing changes the token.
    token = encode_email('grace@example.invalid').lower()
    assert token != token.upper()
    target = make_video_user(event, 'Grace', token_id=token)
    position = make_paid_ticket(event, 'grace@example.invalid', 'GRACE1')

    (row,) = table(event, search=position.secret)['results']
    assert (int(row['id']), row['ticket_code']) == (target.pk, position.secret)


@pytest.mark.django_db
def test_search_finds_legacy_user_by_the_account_email_the_row_shows(event):
    User.objects.create_user(email='grace@example.invalid', password='x')
    User.objects.create_user(email='other@example.invalid', password='x')
    target = make_video_user(event, 'G', token_id=encode_email('grace@example.invalid'))
    # This row shows its stored email, so the account email must not match it.
    make_video_user(event, 'H', email='new@example.invalid', token_id=encode_email('other@example.invalid'))

    result = table(event, search='GRACE@example')
    assert ids(result) == [target.pk]
    assert result['results'][0]['email'] == 'grace@example.invalid'
    assert table(event, search='other@example')['total'] == 0


@pytest.mark.django_db
@pytest.mark.parametrize('stored', ['   ', 5, ['x']])
def test_search_finds_account_email_when_the_stored_contact_email_is_blank_or_not_text(event, stored):
    User.objects.create_user(email='grace@example.invalid', password='x')
    target = make_video_user(event, 'G', email=stored, token_id=encode_email('grace@example.invalid'))

    result = table(event, search='grace@example')
    assert ids(result) == [target.pk]
    assert result['results'][0]['email'] == 'grace@example.invalid'


@pytest.mark.django_db
def test_ticket_search_separates_holders_with_the_same_buyer_email(event):
    buyer = 'buyer@example.invalid'
    first, second = (make_paid_ticket(event, buyer, code) for code in ('FIRST', 'SECOND'))
    holder = make_video_user(event, 'First', email=buyer, token_id=first.pseudonymization_id)
    make_video_user(event, 'Second', email=buyer, token_id=second.pseudonymization_id)

    assert ids(table(event, search=first.secret)) == [holder.pk]


@pytest.mark.django_db
def test_email_hash_user_is_found_only_by_the_ticket_the_row_shows(event):
    buyer = 'buyer@example.invalid'
    older = make_paid_ticket(event, buyer, 'OLDER')
    newer = make_paid_ticket(event, buyer, 'NEWER')
    Order.objects.filter(pk=older.order_id).update(datetime=now() - timedelta(days=2))
    holder = make_video_user(event, 'Legacy', token_id=encode_email(buyer))

    assert ids(table(event, search=newer.secret)) == [holder.pk]
    assert table(event, search='NEWER')['results'][0]['order_code'] == 'NEWER'
    assert table(event, search=older.secret)['total'] == 0
    assert table(event, search='OLDER')['total'] == 0


@pytest.mark.django_db
@pytest.mark.parametrize('ineligible', ['order canceled', 'order pending', 'position canceled', 'add-on'])
def test_search_ignores_tickets_the_table_does_not_show(event, ineligible):
    position = make_paid_ticket(event, 'grace@example.invalid', 'GONE1')
    make_video_user(event, 'By email', email='grace@example.invalid', token_id=encode_email('grace@example.invalid'))
    make_video_user(event, 'By ticket', token_id=position.pseudonymization_id)
    assert table(event, search=position.secret)['total'] == 2

    if ineligible == 'order canceled':
        Order.objects.filter(pk=position.order_id).update(status=Order.STATUS_CANCELED)
    elif ineligible == 'order pending':
        Order.objects.filter(pk=position.order_id).update(status=Order.STATUS_PENDING)
    elif ineligible == 'position canceled':
        OrderPosition.objects.filter(pk=position.pk).update(canceled=True)
    else:
        parent = make_paid_ticket(event, 'parent@example.invalid', 'PARENT')
        OrderPosition.objects.filter(pk=position.pk).update(addon_to=parent)

    assert table(event, search=position.secret)['total'] == 0


@pytest.mark.django_db
def test_row_contains_admin_fields_but_no_private_profile_keys(event):
    last_login = now() - timedelta(hours=3)
    make_video_user(
        event,
        'Grace',
        company='Navy Labs',
        email='grace@example.invalid',
        token_id=encode_email('grace@example.invalid'),
        last_login=last_login,
        traits=['vip'],
    )
    position = make_paid_ticket(event, 'grace@example.invalid', 'GRACE1')

    (row,) = table(event, trait_badges_map={'vip': 'VIP'})['results']
    assert row['email'] == 'grace@example.invalid'
    assert row['organization'] == 'Navy Labs'
    assert (row['order_code'], row['ticket_code']) == ('GRACE1', position.secret)
    assert row['badges'] == ['VIP']
    assert row['last_login'] == last_login.isoformat()
    assert 'contact_email' not in row['profile']


@pytest.mark.django_db
def test_row_contains_the_name_of_the_linked_account(event):
    User.objects.create_user(email='grace@example.invalid', password='x', fullname='Grace Hopper')
    make_video_user(event, 'Amazing Grace', token_id=encode_email('grace@example.invalid'))

    (row,) = table(event)['results']
    assert (row['profile']['display_name'], row['account_name']) == ('Amazing Grace', 'Grace Hopper')


@pytest.mark.django_db
def test_only_visible_users_of_this_event_are_listed(event, organizer):
    other_event = Event.objects.create(organizer=organizer, name='Other', slug='other', date_from=now())
    make_video_user(other_event, 'other event', show_publicly=True)
    make_video_user(event, 'deleted', deleted=True, show_publicly=True)
    make_video_user(event, 'kiosk', type=User.UserType.KIOSK, show_publicly=True)
    public = make_video_user(event, 'public', show_publicly=True).pk
    private = make_video_user(event, 'private').pk
    banned = make_video_user(event, 'banned', show_publicly=True, moderation_state='banned').pk

    assert set(ids(table(event))) == {public, private, banned}
    assert set(ids(table(event, include_private=False))) == {public, banned}
    assert set(ids(table(event, include_banned=False))) == {public, private}


@pytest.mark.django_db
def test_nameless_users_stay_hidden_in_the_shared_user_search(event):
    """Attendee pickers use list_users, which must keep skipping users without a name."""
    named = make_video_user(event, 'named', show_publicly=True).pk
    nameless = make_video_user(event, show_publicly=True).pk

    assert set(ids(table(event))) == {named, nameless}
    assert ids(search_users(event_id=event.id, page=1, page_size=20, search_term='')) == [named]


@pytest.mark.django_db
def test_query_count_does_not_grow_with_page_size(event):
    """Accounts without a ticket used to cost one extra order query each."""
    expected_emails = {}
    for i in range(100):
        email = f'user{i}@example.invalid'
        User.objects.create_user(email=email, password='x')
        user = make_video_user(event, f'user {i}', token_id=encode_email(email))
        expected_emails[str(user.pk)] = email

    counts = []
    for page_size in (25, 100):
        cache.clear()
        with CaptureQueriesContext(connection) as queries:
            result = table(event, page_size=page_size)
        assert len(result['results']) == page_size
        assert all(row['email'] == expected_emails[row['id']] for row in result['results'])
        counts.append(len(queries))
    assert counts[0] == counts[1]


def make_module(*permissions, organizer_role=True):
    async def has_permission(*, user, permission):
        return permission in permissions

    consumer = SimpleNamespace(
        user=SimpleNamespace(id=1),
        event=SimpleNamespace(
            id=1,
            config={},
            has_permission_async=has_permission,
            has_organizer_role_async=AsyncMock(return_value=organizer_role),
        ),
        send_success=AsyncMock(),
    )
    return AuthModule(consumer)


@pytest.mark.asyncio
async def test_command_requires_user_list_permission():
    module = make_module(Permission.EVENT_VIEW)
    with patch('eventyay.features.live.modules.auth.list_users_table', new=AsyncMock()) as fetch:
        with pytest.raises(ConsumerException):
            await module.user_table({})
    fetch.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize('can_manage', [True, False])
async def test_command_shows_banned_users_only_to_moderators(can_manage):
    permissions = [Permission.EVENT_USERS_LIST]
    if can_manage:
        permissions.append(Permission.EVENT_USERS_MANAGE)
    module = make_module(*permissions, organizer_role=False)

    with patch('eventyay.features.live.modules.auth.list_users_table', new=AsyncMock(return_value={})) as fetch:
        await module.user_table(
            {'search': ' ann ', 'page_size': 50, 'include_banned': True, 'filters': {'ticket': 'with'}}
        )

    kwargs = fetch.await_args.kwargs
    assert kwargs['include_banned'] is can_manage
    assert kwargs['include_private'] is False
    assert (kwargs['search'], kwargs['page_size']) == ('ann', 50)
    assert kwargs['filters'] == {'ticket': 'with'}
    module.consumer.send_success.assert_awaited_once_with({})


@pytest.mark.asyncio
async def test_command_refreshes_activity_with_the_same_visibility():
    module = make_module(Permission.EVENT_USERS_LIST, organizer_role=False)
    module.consumer.event.config = {'track_event_views': False}

    with (
        patch('eventyay.features.live.modules.auth.list_users_table', new=AsyncMock()) as fetch_page,
        patch(
            'eventyay.features.live.modules.auth.list_users_table_activity',
            new=AsyncMock(return_value={'results': []}),
        ) as fetch_activity,
    ):
        await module.user_table({'ids': ['1', '2']})

    fetch_page.assert_not_called()
    assert fetch_activity.await_args.args == (1, ['1', '2'])
    assert fetch_activity.await_args.kwargs == {
        'include_banned': False,
        'include_private': False,
        'track_event_views': False,
    }
    module.consumer.send_success.assert_awaited_once_with({'results': []})


class UserGroupLayer:
    """Sends group messages to the connected sessions of one user, like the channel layer."""

    def __init__(self):
        self.sessions = {}

    async def group_discard(self, group, channel_name):
        self.sessions.pop(channel_name, None)

    async def group_send(self, group, message):
        for module in list(self.sessions.values()):
            await module.dispatch_event(message)


def open_session(layer, user, channel_name):
    module = AuthModule(SimpleNamespace(user=user, event=user.event, channel_name=channel_name, channel_layer=layer))
    module._current_view = start_view(user)
    layer.sessions[channel_name] = module
    return module


@pytest.mark.django_db
@pytest.mark.parametrize('first_to_leave', ['older', 'newer'])
def test_user_stays_active_until_the_last_session_leaves(event, first_to_leave):
    user = make_video_user(event, 'Ann')
    layer = UserGroupLayer()
    sessions = {'older': open_session(layer, user, 'a'), 'newer': open_session(layer, user, 'b')}
    last_to_leave = 'newer' if first_to_leave == 'older' else 'older'

    def is_active():
        cache.clear()
        return table(event)['results'][0]['is_online']

    with (
        patch('eventyay.features.live.modules.auth.unregister_user_connection', new=AsyncMock()),
        # Same thread and connection as the test, without the connection cleanup that breaks its transaction.
        patch('eventyay.features.live.modules.auth.database_sync_to_async', new=sync_to_async),
    ):
        assert is_active() is True
        async_to_sync(sessions[first_to_leave].dispatch_disconnect)(1000)
        assert is_active() is True
        async_to_sync(sessions[last_to_leave].dispatch_disconnect)(1000)
        assert is_active() is False

    assert not EventView.objects.filter(user=user, end__isnull=True).exists()
