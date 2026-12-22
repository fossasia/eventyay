from datetime import timedelta
from urllib.parse import parse_qs, urlparse

import pytest
from bs4 import BeautifulSoup
from django.http import HttpResponse
from django.test import Client
from django.urls import reverse
from django.utils import timezone
from django_scopes import scope

from eventyay.base.models import (
    QueuedMail,
    Review,
    ReviewScore,
    ReviewScoreCategory,
    Room,
    SpeakerProfile,
    SpeakerVoucherSettings,
    Submission,
    SubmissionStates,
    SubmissionType,
    Track,
    User,
)


@pytest.fixture
def orga_client(client: Client, user: User, team) -> Client:
    team.can_change_event_settings = True
    team.can_change_submissions = True
    team.is_reviewer = True
    team.save()
    client.force_login(user)
    return client


def _sort_links(response: HttpResponse) -> list:
    doc = BeautifulSoup(response.content, 'html.parser')
    thead = doc.select_one('table thead')
    assert thead is not None
    return thead.select('a.sort-link')


def _active_sort_links(response: HttpResponse) -> list:
    doc = BeautifulSoup(response.content, 'html.parser')
    thead = doc.select_one('table thead')
    assert thead is not None
    return thead.select('a.sort-link.sort-active')


def _link_for(links: list, sort_key: str):
    for link in links:
        query = parse_qs(urlparse(link['href']).query)
        if query.get('sort') == [sort_key]:
            return link
    return None


def _caret_direction(link) -> str:
    icon = link.select_one('i.fa')
    assert icon is not None
    classes = icon.get('class', [])
    if 'fa-caret-up' in classes:
        return 'up'
    if 'fa-caret-down' in classes:
        return 'down'
    raise AssertionError(f'Unexpected sort icon classes: {classes}')


def _setup_speaker_vouchers(event) -> None:
    event.feature_flags['use_speaker_vouchers'] = True
    event.save(update_fields=['feature_flags'])
    SpeakerVoucherSettings.objects.update_or_create(
        event=event,
        defaults={'enabled': True, 'voucher_tag': 'speaker-pass'},
    )


def _seed_all_tables(event, user: User) -> dict[str, object]:
    with scope(event=event):
        type_talk = event.submission_types.first()
        type_talk.name = 'Workshop'
        type_talk.default_duration = 90
        type_talk.position = 1
        type_talk.save()
        type_keynote = SubmissionType.objects.create(event=event, name='Keynote', default_duration=45, position=0)
        type_lightning = SubmissionType.objects.create(event=event, name='Lightning', default_duration=15, position=2)

        track_beta = Track.objects.create(event=event, name='Beta', color='#222222', position=0)
        track_alpha = Track.objects.create(event=event, name='Alpha', color='#111111', position=1)
        track_gamma = Track.objects.create(event=event, name='Gamma', color='#333333', position=2)

        room_beta = Room.objects.create(event=event, name='Beta Hall', capacity=200, position=0)
        room_alpha = Room.objects.create(event=event, name='Alpha Hall', capacity=50, position=1)
        room_gamma = Room.objects.create(event=event, name='Gamma Hall', capacity=100, position=2)

        charlie = User.objects.create_user(email='charlie@example.org', password='x', fullname='Charlie')
        alice = User.objects.create_user(email='alice@example.org', password='x', fullname='Alice')
        bob = User.objects.create_user(email='bob@example.org', password='x', fullname='Bob')
        reviewer_two = User.objects.create_user(email='rev2@example.org', password='x', fullname='Reviewer Two')

        profile_charlie = SpeakerProfile.objects.create(
            event=event, user=charlie, position=0, is_featured=True, has_arrived=True
        )
        profile_alice = SpeakerProfile.objects.create(
            event=event, user=alice, position=1, is_featured=False, has_arrived=False
        )
        profile_bob = SpeakerProfile.objects.create(
            event=event, user=bob, position=2, is_featured=False, has_arrived=True
        )
        _setup_speaker_vouchers(event)

        sub_zebra = Submission.objects.create(
            event=event,
            code='ZZZ1',
            title='Zebra Talk',
            submission_type=type_talk,
            track=track_beta,
            state=SubmissionStates.SUBMITTED,
            is_featured=True,
        )
        sub_zebra.speakers.add(charlie)

        sub_alpha = Submission.objects.create(
            event=event,
            code='AAA1',
            title='Alpha Talk',
            submission_type=type_keynote,
            track=track_alpha,
            state=SubmissionStates.ACCEPTED,
            is_featured=False,
        )
        sub_alpha.speakers.add(alice)

        sub_middle = Submission.objects.create(
            event=event,
            code='MMM1',
            title='Middle Talk',
            submission_type=type_lightning,
            track=track_gamma,
            state=SubmissionStates.CONFIRMED,
            is_featured=False,
        )
        sub_middle.speakers.add(bob, alice)

        category = ReviewScoreCategory.objects.create(event=event, name='Overall', is_independent=False)
        score_one = ReviewScore.objects.create(category=category, value=1, label='Low')
        score_two = ReviewScore.objects.create(category=category, value=2, label='Mid')
        score_three = ReviewScore.objects.create(category=category, value=3, label='High')

        r_z1 = Review.objects.create(submission=sub_zebra, user=user, score=1)
        r_z1.scores.add(score_one)
        r_z2 = Review.objects.create(submission=sub_zebra, user=reviewer_two, score=1)
        r_z2.scores.add(score_one)

        r_a1 = Review.objects.create(submission=sub_alpha, user=user, score=3)
        r_a1.scores.add(score_three)

        Review.objects.create(submission=sub_middle, user=reviewer_two, score=None)

        now = timezone.now()
        outbox_1 = QueuedMail.objects.create(
            event=event, subject='Zebra Mail', to='bob@example.org', text='Body 1', sent=None
        )
        outbox_2 = QueuedMail.objects.create(
            event=event, subject='Alpha Mail', to='charlie@example.org', text='Body 2', sent=None
        )
        outbox_3 = QueuedMail.objects.create(
            event=event, subject='Middle Mail', to='alice@example.org', text='Body 3', sent=None
        )

        sent_1 = QueuedMail.objects.create(
            event=event,
            subject='Beta Sent',
            to='charlie@example.org',
            text='Sent 1',
            sent=now - timedelta(days=3),
        )
        sent_2 = QueuedMail.objects.create(
            event=event,
            subject='Zebra Sent',
            to='alice@example.org',
            text='Sent 2',
            sent=now - timedelta(days=2),
        )
        sent_3 = QueuedMail.objects.create(
            event=event,
            subject='Alpha Sent',
            to='bob@example.org',
            text='Sent 3',
            sent=now - timedelta(days=1),
        )

        draft_1 = QueuedMail.objects.create(
            event=event, subject='Zebra Draft', to='bob@example.org', text='Draft 1', is_draft=True
        )
        draft_2 = QueuedMail.objects.create(
            event=event, subject='Alpha Draft', to='charlie@example.org', text='Draft 2', is_draft=True
        )
        draft_3 = QueuedMail.objects.create(
            event=event, subject='Middle Draft', to='alice@example.org', text='Draft 3', is_draft=True
        )

        return {
            'types': (type_keynote, type_talk, type_lightning),
            'tracks': (track_beta, track_alpha, track_gamma),
            'rooms': (room_beta, room_alpha, room_gamma),
            'profiles': (profile_charlie, profile_alice, profile_bob),
            'submissions': (sub_zebra, sub_alpha, sub_middle),
            'outbox': (outbox_1, outbox_2, outbox_3),
            'sent': (sent_1, sent_2, sent_3),
            'drafts': (draft_1, draft_2, draft_3),
            'score_two': score_two,
        }


def _table_url(event, url_name: str) -> str:
    return reverse(url_name, kwargs={'organizer': event.organizer.slug, 'event': event.slug})


TABLE_SORT_SPECS = [
    (
        'orga:submissions.list',
        (
            ('title', '-title'),
            ('speakers', '-speakers'),
            ('submission_type__name', '-submission_type__name'),
            ('track__name', '-track__name'),
            ('state', '-state'),
            ('is_featured', '-is_featured'),
        ),
    ),
    (
        'orga:speakers.list',
        (
            ('speaker_name', '-speaker_name'),
            ('accepted_submission_count', '-accepted_submission_count'),
            ('submission_count', '-submission_count'),
            ('is_featured', '-is_featured'),
            ('-voucher_sort', 'voucher_sort'),
            ('has_arrived', '-has_arrived'),
        ),
    ),
    (
        'orga:schedule.rooms.list',
        (
            ('name', '-name'),
            ('capacity', '-capacity'),
        ),
    ),
    (
        'orga:cfp.tracks.list',
        (
            ('name', '-name'),
            ('color', '-color'),
            ('proposals', '-proposals'),
        ),
    ),
    (
        'orga:cfp.types.list',
        (
            ('name', '-name'),
            ('proposals', '-proposals'),
            ('default_duration', '-default_duration'),
        ),
    ),
    (
        'orga:reviews.dashboard',
        (
            ('-score', 'score'),
            ('-count', 'count'),
        ),
    ),
    (
        'orga:mails.outbox.list',
        (
            ('subject', '-subject'),
            ('to', '-to'),
        ),
    ),
    (
        'orga:mails.drafts',
        (
            ('subject', '-subject'),
            ('to', '-to'),
        ),
    ),
    (
        'orga:mails.sent',
        (
            ('subject', '-subject'),
            ('to', '-to'),
            ('sent', '-sent'),
        ),
    ),
]


@pytest.mark.django_db
@pytest.mark.parametrize(('url_name', 'column_pairs'), TABLE_SORT_SPECS)
def test_all_orga_tables_use_consistent_sort_arrows_and_shared_control(
    orga_client: Client,
    event,
    user: User,
    url_name: str,
    column_pairs: tuple[tuple[str, str], ...],
) -> None:
    _seed_all_tables(event, user)
    url = _table_url(event, url_name)

    response = orga_client.get(url, {'page_size': '2', 'page': '2'})
    assert response.status_code == 200

    links = _sort_links(response)
    assert len(links) == len(column_pairs) * 2
    assert _active_sort_links(response) == []

    for link in links:
        assert link.get('title')
        assert link.get('aria-label') == link.get('title')
        assert 'page=' not in link['href']
        icon = link.select_one('i.fa')
        assert icon is not None
        assert icon.get('aria-hidden') == 'true'

    for up_key, down_key in column_pairs:
        up_link = _link_for(links, up_key)
        down_link = _link_for(links, down_key)
        assert up_link is not None, f'{url_name} missing up sort link for {up_key}'
        assert down_link is not None, f'{url_name} missing down sort link for {down_key}'
        assert _caret_direction(up_link) == 'up', f'{url_name} {up_key} must use up caret'
        assert _caret_direction(down_link) == 'down', f'{url_name} {down_key} must use down caret'


@pytest.mark.django_db
def test_sessions_list_sort_directions(orga_client: Client, event, user: User) -> None:
    _seed_all_tables(event, user)
    url = _table_url(event, 'orga:submissions.list')

    def titles(sort_key: str) -> list[str]:
        res = orga_client.get(url, {'sort': sort_key})
        assert res.status_code == 200
        return [s.title for s in res.context['submissions']]

    assert titles('title') == ['Alpha Talk', 'Middle Talk', 'Zebra Talk']
    assert titles('-title') == ['Zebra Talk', 'Middle Talk', 'Alpha Talk']

    assert titles('submission_type__name') == ['Alpha Talk', 'Middle Talk', 'Zebra Talk']
    assert titles('-submission_type__name') == ['Zebra Talk', 'Middle Talk', 'Alpha Talk']

    assert titles('track__name') == ['Alpha Talk', 'Zebra Talk', 'Middle Talk']
    assert titles('-track__name') == ['Middle Talk', 'Zebra Talk', 'Alpha Talk']

    assert titles('state') == ['Alpha Talk', 'Middle Talk', 'Zebra Talk']
    assert titles('-state') == ['Zebra Talk', 'Middle Talk', 'Alpha Talk']

    assert titles('is_featured')[-1] == 'Zebra Talk'
    assert titles('-is_featured')[0] == 'Zebra Talk'


@pytest.mark.django_db
def test_speakers_list_sort_directions(orga_client: Client, event, user: User) -> None:
    _seed_all_tables(event, user)
    url = _table_url(event, 'orga:speakers.list')

    def names(sort_key: str) -> list[str]:
        res = orga_client.get(url, {'sort': sort_key})
        assert res.status_code == 200
        return [p.user.fullname for p in res.context['speakers']]

    assert names('speaker_name') == ['Alice', 'Bob', 'Charlie']
    assert names('-speaker_name') == ['Charlie', 'Bob', 'Alice']

    assert names('accepted_submission_count') == ['Charlie', 'Bob', 'Alice']
    assert names('-accepted_submission_count') == ['Alice', 'Bob', 'Charlie']

    assert names('submission_count') == ['Bob', 'Charlie', 'Alice']
    assert names('-submission_count') == ['Alice', 'Bob', 'Charlie']

    assert names('is_featured')[-1] == 'Charlie'
    assert names('-is_featured')[0] == 'Charlie'

    assert names('has_arrived')[0] == 'Alice'
    assert names('-has_arrived')[-1] == 'Alice'


@pytest.mark.django_db
def test_review_dashboard_sort_directions(orga_client: Client, event, user: User) -> None:
    _seed_all_tables(event, user)
    url = _table_url(event, 'orga:reviews.dashboard')

    def codes(sort_key: str) -> list[str]:
        res = orga_client.get(url, {'sort': sort_key})
        assert res.status_code == 200
        return [s.code for s in res.context['submissions']]

    assert codes('-score') == ['ZZZ1', 'AAA1', 'MMM1']
    assert codes('score') == ['AAA1', 'ZZZ1', 'MMM1']

    assert codes('-count') == ['MMM1', 'AAA1', 'ZZZ1']
    assert codes('count') == ['ZZZ1', 'AAA1', 'MMM1']


@pytest.mark.django_db
def test_email_outbox_and_sent_sort_directions(orga_client: Client, event, user: User) -> None:
    _seed_all_tables(event, user)

    outbox_url = _table_url(event, 'orga:mails.outbox.list')
    outbox_az = orga_client.get(outbox_url, {'sort': 'subject'})
    outbox_za = orga_client.get(outbox_url, {'sort': '-subject'})
    assert [m.subject for m in outbox_az.context['mails']] == ['Alpha Mail', 'Middle Mail', 'Zebra Mail']
    assert [m.subject for m in outbox_za.context['mails']] == ['Zebra Mail', 'Middle Mail', 'Alpha Mail']

    outbox_to_az = orga_client.get(outbox_url, {'sort': 'to'})
    outbox_to_za = orga_client.get(outbox_url, {'sort': '-to'})
    expected_to = ['alice@example.org', 'bob@example.org', 'charlie@example.org']
    assert [m.to for m in outbox_to_az.context['mails']] == expected_to
    assert [m.to for m in outbox_to_za.context['mails']] == list(reversed(expected_to))

    sent_url = _table_url(event, 'orga:mails.sent')
    sent_az = orga_client.get(sent_url, {'sort': 'subject'})
    sent_za = orga_client.get(sent_url, {'sort': '-subject'})
    assert [m.subject for m in sent_az.context['mails']] == ['Alpha Sent', 'Beta Sent', 'Zebra Sent']
    assert [m.subject for m in sent_za.context['mails']] == ['Zebra Sent', 'Beta Sent', 'Alpha Sent']

    sent_to_az = orga_client.get(sent_url, {'sort': 'to'})
    sent_to_za = orga_client.get(sent_url, {'sort': '-to'})
    assert [m.to for m in sent_to_az.context['mails']] == expected_to
    assert [m.to for m in sent_to_za.context['mails']] == list(reversed(expected_to))

    sent_oldest = orga_client.get(sent_url, {'sort': 'sent'})
    sent_newest = orga_client.get(sent_url, {'sort': '-sent'})
    assert [m.subject for m in sent_oldest.context['mails']] == ['Beta Sent', 'Zebra Sent', 'Alpha Sent']
    assert [m.subject for m in sent_newest.context['mails']] == ['Alpha Sent', 'Zebra Sent', 'Beta Sent']

    drafts_url = _table_url(event, 'orga:mails.drafts')
    drafts_az = orga_client.get(drafts_url, {'sort': 'subject'})
    drafts_za = orga_client.get(drafts_url, {'sort': '-subject'})
    assert [m.subject for m in drafts_az.context['mails']] == ['Alpha Draft', 'Middle Draft', 'Zebra Draft']
    assert [m.subject for m in drafts_za.context['mails']] == ['Zebra Draft', 'Middle Draft', 'Alpha Draft']

    drafts_to_az = orga_client.get(drafts_url, {'sort': 'to'})
    drafts_to_za = orga_client.get(drafts_url, {'sort': '-to'})
    assert [m.to for m in drafts_to_az.context['mails']] == expected_to
    assert [m.to for m in drafts_to_za.context['mails']] == list(reversed(expected_to))


def _row_pks(response: HttpResponse, context_key: str) -> list[int]:
    return [obj.pk for obj in response.context[context_key]]


@pytest.mark.django_db
@pytest.mark.parametrize(
    ('url_name', 'context_key', 'sort_key', 'has_dragsort'),
    [
        ('orga:submissions.list', 'submissions', '-title', False),
        ('orga:speakers.list', 'speakers', 'speaker_name', True),
        ('orga:schedule.rooms.list', 'room_list', 'name', True),
        ('orga:cfp.tracks.list', 'track_list', 'name', True),
        ('orga:cfp.types.list', 'submissiontype_list', 'name', True),
        ('orga:reviews.dashboard', 'submissions', 'score', False),
        ('orga:mails.outbox.list', 'mails', 'subject', False),
        ('orga:mails.drafts', 'mails', 'subject', False),
        ('orga:mails.sent', 'mails', 'subject', False),
    ],
)
def test_click_active_sort_arrow_removes_sort_and_restores_default_order(
    orga_client: Client,
    event,
    user: User,
    url_name: str,
    context_key: str,
    sort_key: str,
    has_dragsort: bool,
) -> None:
    _seed_all_tables(event, user)
    url = _table_url(event, url_name)

    default_res = orga_client.get(url)
    assert default_res.status_code == 200
    default_order = _row_pks(default_res, context_key)
    assert _active_sort_links(default_res) == []
    if has_dragsort:
        assert 'dragsort-url' in default_res.text
        assert 'dragsort-button' in default_res.text

    sorted_res = orga_client.get(url, {'sort': sort_key})
    assert sorted_res.status_code == 200
    assert _row_pks(sorted_res, context_key) != default_order
    active_links = _active_sort_links(sorted_res)
    assert len(active_links) == 1
    active_link = active_links[0]
    assert active_link.get('aria-current') == 'true'
    assert 'sort=' not in active_link['href']
    opposite_key = sort_key[1:] if sort_key.startswith('-') else f'-{sort_key}'
    header_cell = active_link.find_parent('th')
    assert header_cell is not None
    assert _link_for(header_cell.select('a.sort-link'), opposite_key) is not None
    if has_dragsort:
        assert 'dragsort-url' not in sorted_res.text
        assert 'dragsort-button' not in sorted_res.text

    reset_res = orga_client.get(f'{url}{active_link["href"]}')
    assert reset_res.status_code == 200
    assert _row_pks(reset_res, context_key) == default_order
    assert _active_sort_links(reset_res) == []
    if has_dragsort:
        assert 'dragsort-url' in reset_res.text
        assert 'dragsort-button' in reset_res.text
        reordered = list(reversed(default_order))
        reorder_res = orga_client.post(f'{url}{active_link["href"]}', {'order': ','.join(map(str, reordered))})
        assert reorder_res.status_code in (200, 204)


@pytest.mark.django_db
@pytest.mark.parametrize(
    ('url_name', 'sort_key', 'extra_query'),
    [
        ('orga:submissions.list', 'title', {'q': 'Talk'}),
        ('orga:speakers.list', 'speaker_name', {'q': 'example.org'}),
        ('orga:schedule.rooms.list', 'name', {}),
        ('orga:cfp.tracks.list', 'name', {}),
        ('orga:cfp.types.list', 'name', {}),
        ('orga:reviews.dashboard', 'score', {'q': 'Talk'}),
        ('orga:mails.outbox.list', 'subject', {'q': 'Mail'}),
        ('orga:mails.drafts', 'subject', {'q': 'Draft'}),
        ('orga:mails.sent', 'subject', {'q': 'Sent'}),
    ],
)
def test_sort_apply_and_remove_keep_filters_and_reset_to_page_one(
    orga_client: Client,
    event,
    user: User,
    url_name: str,
    sort_key: str,
    extra_query: dict[str, str],
) -> None:
    _seed_all_tables(event, user)
    url = _table_url(event, url_name)

    page_two = orga_client.get(url, {**extra_query, 'page_size': '2', 'page': '2'})
    assert page_two.status_code == 200
    assert page_two.context['page_obj'].number == 2

    target_link = _link_for(_sort_links(page_two), sort_key)
    assert target_link is not None
    apply_query = parse_qs(urlparse(target_link['href']).query)
    assert apply_query.get('sort') == [sort_key]
    assert 'page' not in apply_query
    for key, val in extra_query.items():
        assert apply_query.get(key) == [val]

    applied = orga_client.get(f'{url}{target_link["href"]}')
    assert applied.status_code == 200
    assert applied.context['page_obj'].number == 1

    sorted_page_two = orga_client.get(url, {**extra_query, 'sort': sort_key, 'page_size': '2', 'page': '2'})
    assert sorted_page_two.status_code == 200
    assert sorted_page_two.context['page_obj'].number == 2

    active_links = _active_sort_links(sorted_page_two)
    assert len(active_links) == 1
    remove_query = parse_qs(urlparse(active_links[0]['href']).query)
    assert 'sort' not in remove_query
    assert 'page' not in remove_query
    for key, val in extra_query.items():
        assert remove_query.get(key) == [val]

    removed = orga_client.get(f'{url}{active_links[0]["href"]}')
    assert removed.status_code == 200
    assert removed.context['page_obj'].number == 1
    assert _active_sort_links(removed) == []


@pytest.mark.django_db
@pytest.mark.parametrize(
    ('url_name', 'mail_kwargs'),
    [
        ('orga:mails.outbox.list', {'sent': None, 'is_draft': False}),
        ('orga:mails.drafts', {'sent': None, 'is_draft': True}),
        ('orga:mails.sent', {'sent': timezone.now(), 'is_draft': False}),
    ],
)
def test_email_to_column_sorts_by_displayed_recipients(
    orga_client: Client,
    event,
    url_name: str,
    mail_kwargs: dict[str, object],
) -> None:
    with scope(event=event):
        zoe = User.objects.create_user(email='a-zoe@example.org', password='x', fullname='Zoe Zimmer')
        alice = User.objects.create_user(email='z-alice@example.org', password='x', fullname='Alice Adler')
        cara = User.objects.create_user(email='cara@example.org', password='x', fullname='Cara Cole')
        anna = User.objects.create_user(email='z-anna@example.org', password='x', fullname='Anna Bell')

        mail_zoe = QueuedMail.objects.create(event=event, subject='Mail Zoe', to=None, text='Body', **mail_kwargs)
        mail_zoe.to_users.add(zoe)

        mail_alice = QueuedMail.objects.create(event=event, subject='Mail Alice', to=None, text='Body', **mail_kwargs)
        mail_alice.to_users.add(alice)

        mail_raw = QueuedMail.objects.create(
            event=event, subject='Mail Raw', to='maya@example.org', text='Body', **mail_kwargs
        )

        mail_mixed = QueuedMail.objects.create(
            event=event, subject='Mail Mixed', to='zz-extra@example.org', text='Body', **mail_kwargs
        )
        mail_mixed.to_users.add(cara)

        mail_multi = QueuedMail.objects.create(event=event, subject='Mail Multi', to=None, text='Body', **mail_kwargs)
        mail_multi.to_users.add(zoe, anna)

        mail_empty = QueuedMail.objects.create(event=event, subject='Mail Empty', to=None, text='Body', **mail_kwargs)

    url = _table_url(event, url_name)

    asc_res = orga_client.get(url, {'sort': 'to'})
    assert asc_res.status_code == 200
    assert [m.pk for m in asc_res.context['mails']] == [
        mail_alice.pk,
        mail_multi.pk,
        mail_mixed.pk,
        mail_raw.pk,
        mail_zoe.pk,
        mail_empty.pk,
    ]
    multi_mail = next(m for m in asc_res.context['mails'] if m.pk == mail_multi.pk)
    assert [u.fullname for u in multi_mail.to_users.all()] == ['Anna Bell', 'Zoe Zimmer']

    desc_res = orga_client.get(url, {'sort': '-to'})
    assert desc_res.status_code == 200
    assert [m.pk for m in desc_res.context['mails']] == [
        mail_zoe.pk,
        mail_raw.pk,
        mail_mixed.pk,
        mail_multi.pk,
        mail_alice.pk,
        mail_empty.pk,
    ]

    default_res = orga_client.get(url)
    assert default_res.status_code == 200
    malformed_res = orga_client.get(url, {'sort': '--to'})
    assert malformed_res.status_code == 200
    assert _row_pks(malformed_res, 'mails') == _row_pks(default_res, 'mails')
    assert _row_pks(malformed_res, 'mails') != _row_pks(desc_res, 'mails')
    assert malformed_res.context['current_sort'] == ''
    assert _active_sort_links(malformed_res) == []


@pytest.mark.django_db
@pytest.mark.parametrize(('malformed_sort', 'desc_sort'), [('--speakers', '-speakers'), ('--title', '-title')])
def test_submission_list_rejects_malformed_sort_keys(
    orga_client: Client,
    event,
    user: User,
    malformed_sort: str,
    desc_sort: str,
) -> None:
    _seed_all_tables(event, user)
    url = _table_url(event, 'orga:submissions.list')

    default_res = orga_client.get(url)
    assert default_res.status_code == 200
    default_order = _row_pks(default_res, 'submissions')

    desc_res = orga_client.get(url, {'sort': desc_sort})
    assert desc_res.status_code == 200
    assert _row_pks(desc_res, 'submissions') != default_order

    malformed_res = orga_client.get(url, {'sort': malformed_sort})
    assert malformed_res.status_code == 200
    assert _row_pks(malformed_res, 'submissions') == default_order
    assert malformed_res.context['current_sort'] == ''
    assert _active_sort_links(malformed_res) == []


@pytest.mark.django_db
@pytest.mark.parametrize(
    ('sort', 'expected_names'),
    [
        ('user__fullname', ['Alice Tester', 'Zoe Tester']),
        ('-user__fullname', ['Zoe Tester', 'Alice Tester']),
        ('-accepted_submission_count', ['Alice Tester', 'Zoe Tester']),
        ('accepted_submission_count', ['Zoe Tester', 'Alice Tester']),
        ('-submission_count', ['Alice Tester', 'Zoe Tester']),
        ('submission_count', ['Zoe Tester', 'Alice Tester']),
        ('-has_arrived', ['Zoe Tester', 'Alice Tester']),
        ('has_arrived', ['Alice Tester', 'Zoe Tester']),
    ],
)
def test_speaker_list_sorts_by_column(
    orga_client: Client,
    event,
    sort: str,
    expected_names: list[str],
) -> None:
    with scope(event=event):
        submission_type = event.submission_types.first()
        alice = User.objects.create_user(email='alice-col@example.org', password='x', fullname='Alice Tester')
        zoe = User.objects.create_user(email='zoe-col@example.org', password='x', fullname='Zoe Tester')
        SpeakerProfile.objects.create(event=event, user=alice, has_arrived=False)
        SpeakerProfile.objects.create(event=event, user=zoe, has_arrived=True)

        accepted = Submission.objects.create(
            event=event,
            code='AL1',
            title='Alice Accepted',
            submission_type=submission_type,
            state=SubmissionStates.ACCEPTED,
        )
        accepted.speakers.add(alice)

        submitted = Submission.objects.create(
            event=event,
            code='AL2',
            title='Alice Submitted',
            submission_type=submission_type,
            state=SubmissionStates.SUBMITTED,
        )
        submitted.speakers.add(alice)

        zoe_sub = Submission.objects.create(
            event=event,
            code='ZO1',
            title='Zoe Submitted',
            submission_type=submission_type,
            state=SubmissionStates.SUBMITTED,
        )
        zoe_sub.speakers.add(zoe)

    response = orga_client.get(event.orga_urls.speakers, {'sort': sort}, follow=True)
    assert response.status_code == 200

    doc = BeautifulSoup(response.content, 'html.parser')
    tbody = doc.select_one('table tbody')
    assert tbody is not None
    rendered_names = [
        link.get_text(strip=True) for link in tbody.select('td.speaker-list-name-cell a[href*="/speakers/"]')
    ]
    assert rendered_names == expected_names

    active_links = _active_sort_links(response)
    assert len(active_links) == 1
    active = active_links[0]
    assert active.get('aria-current') == 'true'
    assert 'sort=' not in active['href']
    assert active['href'] == '?'

    canonical_sort = sort.replace('user__fullname', 'speaker_name')
    expected_direction = 'down' if canonical_sort.startswith('-') else 'up'
    assert _caret_direction(active) == expected_direction

    opposite_key = canonical_sort[1:] if canonical_sort.startswith('-') else f'-{canonical_sort}'
    header_cell = active.find_parent('th')
    assert header_cell is not None
    assert _link_for(header_cell.select('a.sort-link'), opposite_key) is not None
