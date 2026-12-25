import logging
from datetime import timedelta
from pathlib import Path

import cssutils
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


def _collect_css_declarations(css_text: str) -> dict[tuple[str | None, str], dict[str, str]]:
    """Parse CSS rules keyed by ``(media_query_or_none, selector)`` to property declarations."""
    parser = cssutils.CSSParser(loglevel=logging.CRITICAL)
    stylesheet = parser.parseString(css_text, validate=False)
    declarations: dict[tuple[str | None, str], dict[str, str]] = {}

    def record_style_rule(rule, media_query: str | None) -> None:
        props = {prop.name: prop.value for prop in rule.style}
        for selector in rule.selectorList:
            key = (media_query, ' '.join(selector.selectorText.split()))
            declarations.setdefault(key, {}).update(props)

    for rule in stylesheet:
        if rule.type == rule.STYLE_RULE:
            record_style_rule(rule, None)
        elif rule.type == rule.MEDIA_RULE:
            media_query = ' '.join(rule.media.mediaText.split())
            for child in rule.cssRules:
                if child.type == child.STYLE_RULE:
                    record_style_rule(child, media_query)

    return declarations


def _has_declaration(
    rules: dict[tuple[str | None, str], dict[str, str]],
    selector_substring: str,
    property_name: str,
) -> bool:
    """Return whether any parsed CSS rule matching ``selector_substring`` defines ``property_name``."""
    return any(selector_substring in selector and property_name in props for (_, selector), props in rules.items())


def test_speaker_list_css_removes_desktop_horizontal_scroll_and_truncation():
    css = LAYOUT_CSS_PATH.read_text(encoding='utf-8')
    rules = _collect_css_declarations(css)

    assert 'min-width' not in rules[(None, '#page-content')]
    assert 'overflow-x' not in rules[(None, '.talk-list-table-scroll')]
    assert rules[(None, '.speaker-list-table thead th')]['white-space'] == 'normal'
    assert rules[(None, '.speaker-list-table thead th')]['overflow-wrap'] == 'break-word'
    assert rules[(None, '.speaker-header-controls')]['white-space'] == 'nowrap'
    assert rules[(None, '.speaker-list-table .speaker-sessions-cell')]['white-space'] == 'normal'
    assert rules[(None, '.speaker-list-table .speaker-sessions-cell')]['overflow-wrap'] == 'anywhere'
    assert 'word-break' not in rules[(None, '.speaker-list-table .speaker-sessions-cell')]
    assert rules[(None, '.speaker-session-list a')]['white-space'] == 'normal'
    assert rules[(None, '.speaker-session-list a')]['overflow-wrap'] == 'anywhere'
    assert 'word-break' not in rules[(None, '.speaker-session-list a')]
    assert rules[(None, '.submission-bulk-form .checkbox-column')]['min-width'] == '3rem'
    assert rules[(None, '.speaker-list-table .checkbox-column')]['min-width'] == '2.25rem'
    choices_inner = rules[(None, '#page-content .speaker-list-filters .search-form.filter-form > .form-group .choices__inner')]
    assert choices_inner['min-height'] == '2.5rem'
    assert choices_inner['height'] == 'auto'

    desktop_media = '(min-width: 769px)'
    desktop_table = rules[(desktop_media, '.speaker-list-table')]
    assert desktop_table['width'] == '100%'
    assert desktop_table['max-width'] == '100%'
    assert 'min-width' not in desktop_table
    assert 'min-width' not in rules.get((desktop_media, '.speaker-list-table--selectable'), {})
    assert not _has_declaration(rules, '.speaker-list-table--selectable', 'min-width')
    assert rules[(desktop_media, '.talk-list-table-scroll')]['overflow-x'] == 'auto'

    assert rules[(desktop_media, '#page-content .speaker-list-filters .search-form.filter-form')]['flex-wrap'] == 'wrap'
    desktop_count_th = rules[(desktop_media, '.speaker-list-table th.speaker-list-count-col')]
    assert desktop_count_th['width'] == '1%'
    assert desktop_count_th['text-align'] == 'center'
    assert 'min-width' not in desktop_count_th
    assert rules[(desktop_media, '.speaker-list-table td.numeric')]['width'] == '1%'
    assert rules[(desktop_media, '.speaker-list-table td.numeric')]['text-align'] == 'center'
    desktop_featured_th = rules[(desktop_media, '.speaker-list-table .speaker-list-featured-col')]
    assert desktop_featured_th['width'] == '1%'
    assert desktop_featured_th['text-align'] == 'center'
    assert 'min-width' not in desktop_featured_th
    assert rules[(desktop_media, '.speaker-list-table td.submission_featured')]['text-align'] == 'center'

    desktop_name_link = rules[(desktop_media, '.speaker-list-table td.speaker-list-name-cell a')]
    assert desktop_name_link['white-space'] == 'normal'
    assert desktop_name_link['overflow-wrap'] == 'anywhere'
    assert 'word-break' not in desktop_name_link
    assert 'text-overflow' not in desktop_name_link

    tablet_media = '(min-width: 769px) and (max-width: 1024px)'
    assert (tablet_media, '.talk-list-table-scroll') not in rules
    assert rules[(tablet_media, '.speaker-list-table th.speaker-list-count-col')]['font-size'] == '0.72rem'
    assert rules[(tablet_media, '.speaker-list-table .speaker-header-controls')]['white-space'] == 'normal'
    assert rules[(tablet_media, '.speaker-list-table button.btn-speaker-arrived')]['white-space'] == 'normal'
    assert rules[(tablet_media, '.speaker-list-table button.btn-speaker-not-arrived')]['white-space'] == 'normal'
    assert ('(min-width: 1100px)', '.speaker-list-table th.speaker-list-count-col') not in rules
    assert ('(min-width: 1100px)', '.speaker-list-table th.speaker-list-featured-col') not in rules
    assert rules[('(min-width: 769px) and (max-width: 1400px)', '.speaker-action-label--long')]['display'] == 'none'
    assert rules[('(min-width: 769px) and (max-width: 1400px)', '.speaker-action-label--short')]['display'] == 'inline'
    assert (
        rules[('(max-width: 768px)', '#page-content .speaker-list-filters .search-form.filter-form')]['flex-direction']
        == 'column'
    )
