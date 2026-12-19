from datetime import timedelta
from pathlib import Path

import pytest
from bs4 import BeautifulSoup
from django.test import Client
from django.utils import timezone
from django_scopes import scope

from eventyay.base.models import (
    SpeakerProfile,
    SpeakerVoucherSettings,
    Submission,
    SubmissionStates,
    SubmissionType,
    User,
)
from eventyay.orga.views.speaker import SpeakerList


LAYOUT_CSS_PATH = Path(__file__).resolve().parents[2] / 'eventyay' / 'static' / 'orga' / 'css' / '_layout.css'


@pytest.fixture
def orga_client(client: Client, user: User, team) -> Client:
    """Authenticate an organizer client with speaker update permissions."""
    team.can_change_submissions = True
    team.is_reviewer = False
    team.save()
    client.force_login(user)
    return client


def create_speaker_with_session(
    event,
    *,
    email: str,
    fullname: str,
    title: str,
    position: int,
) -> tuple[SpeakerProfile, Submission]:
    """Create a speaker profile and an accepted session linked to that speaker."""
    user = User.objects.create_user(email=email, password='x', fullname=fullname)
    profile = SpeakerProfile.objects.create(event=event, user=user, position=position)
    submission_type, _ = SubmissionType.objects.get_or_create(
        event=event,
        name='Talk',
        defaults={'default_duration': 30},
    )
    submission = Submission.objects.create(
        title=title,
        event=event,
        submission_type=submission_type,
        abstract='Abstract',
        content_locale='en',
        state=SubmissionStates.ACCEPTED,
    )
    submission.speakers.add(user)
    return profile, submission


@pytest.mark.django_db
def test_speaker_list_renders_responsive_table_columns_and_preserves_controls(orga_client, event):
    now = timezone.now()
    event.date_from = now
    event.date_to = now + timedelta(days=1)
    event.save(update_fields=['date_from', 'date_to'])

    long_name = 'Alexandrina SupercalifragilisticexpialidociousSpeakerNameWithoutBreaks'
    long_title = (
        'Building Resilient Distributed Architectures Without Horizontal Scrollbars '
        'SuperLongContinuousSessionTokenWithoutAnyWhitespace'
    )
    with scope(event=event):
        SpeakerVoucherSettings.objects.create(event=event, enabled=True, voucher_tag='speakers')
        profile, submission = create_speaker_with_session(
            event,
            email='long@example.org',
            fullname=long_name,
            title=long_title,
            position=0,
        )

    response = orga_client.get(event.orga_urls.speakers)
    assert response.status_code == 200

    soup = BeautifulSoup(response.content, 'html.parser')
    wrapper = soup.select_one('.table-responsive-sm.talk-list-table-scroll')
    assert wrapper is not None
    assert soup.select_one('.speaker-list-filters .search-form.filter-form') is not None

    table = wrapper.select_one('table.speaker-list-table.table-flip.table-sticky')
    assert table is not None

    assert table.select_one('thead th.speaker-list-name-cell') is not None
    assert len(table.select('thead th.speaker-list-count-col')) == 2
    assert table.select_one('thead th.speaker-list-featured-col') is not None
    assert table.select_one('thead th.speaker-sessions-cell') is not None
    assert table.select_one('thead th.speaker-voucher-cell') is not None
    assert table.select_one('thead th.speaker-actions-cell') is not None
    assert len(table.select('thead th .speaker-header-controls')) == 6

    row = table.select_one('tbody tr[dragsort-id]')
    assert row is not None
    assert row.select_one('button.dragsort-handle[draggable="true"]') is not None
    assert row.select_one('input.speaker-checkbox') is not None
    assert row.select_one(f'td.speaker-list-name-cell a[href="{profile.orga_urls.base}"]') is not None
    assert row.select_one(f'td.speaker-sessions-cell a[href="{submission.orga_urls.base}"]') is not None
    assert row.select_one('.speaker-actions-cell .speaker-action-label--long') is not None
    assert row.select_one('.speaker-actions-cell .speaker-action-label--short') is not None


@pytest.mark.django_db
def test_speaker_list_sorting_and_pagination_preserved(orga_client, event, monkeypatch):
    with scope(event=event):
        create_speaker_with_session(
            event,
            email='speaker-c@example.org',
            fullname='Speaker C',
            title='Talk 0',
            position=0,
        )
        create_speaker_with_session(
            event,
            email='speaker-b@example.org',
            fullname='Speaker B',
            title='Talk 1',
            position=1,
        )
        create_speaker_with_session(
            event,
            email='speaker-a@example.org',
            fullname='Speaker A',
            title='Talk 2',
            position=2,
        )

    monkeypatch.setattr(SpeakerList, 'paginate_by', 2)

    sorted_page_1 = orga_client.get(event.orga_urls.speakers, {'sort': 'speaker_name'})
    assert sorted_page_1.status_code == 200
    assert [p.user.fullname for p in sorted_page_1.context['speakers']] == ['Speaker A', 'Speaker B']
    assert 'page=2' in sorted_page_1.content.decode()

    sorted_page_2 = orga_client.get(event.orga_urls.speakers, {'sort': 'speaker_name', 'page': 2})
    assert sorted_page_2.status_code == 200
    assert [p.user.fullname for p in sorted_page_2.context['speakers']] == ['Speaker C']


def test_speaker_list_css_removes_desktop_horizontal_scroll_and_truncation():
    css = LAYOUT_CSS_PATH.read_text(encoding='utf-8')

    assert 'min-width: 56rem;' not in css
    assert 'min-width: 58rem;' not in css
    assert 'overflow-x: visible;' in css
    assert 'overflow-x: auto;' in css
    assert '.speaker-list-filters' in css
    assert '.speaker-list-table thead th' in css
    assert '.speaker-list-table th.speaker-list-count-col' in css
    assert 'text-align: center;' in css
    assert 'overflow-wrap: anywhere;' in css
    assert '@media (min-width: 769px) and (max-width: 1400px)' in css
