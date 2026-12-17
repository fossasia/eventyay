import pytest
from bs4 import BeautifulSoup
from django.test import Client
from django_scopes import scope

from eventyay.base.models import Submission, SubmissionStates, SubmissionType, Team, User


def _make_submission(event, submission_type, title: str, **kwargs) -> Submission:
    return Submission.objects.create(
        event=event,
        submission_type=submission_type,
        title=title,
        abstract='Abstract',
        content_locale='en',
        **kwargs,
    )


def _row_for_title(doc: BeautifulSoup, title: str):
    link = doc.find('a', string=lambda text: text and text.strip() == title)
    assert link is not None, f'Could not find row for {title!r}'
    return link, link.find_parent('tr')


@pytest.mark.django_db
def test_organizer_sees_review_button_to_left_of_edit_and_delete(client: Client, user: User, team, event) -> None:
    team.can_change_submissions = True
    team.is_reviewer = False
    team.save()
    client.force_login(user)

    with scope(event=event):
        sub_type = SubmissionType.objects.create(event=event, name='Talk')
        first = _make_submission(event, sub_type, 'Session Alpha')
        second = _make_submission(event, sub_type, 'Session Beta')

    response = client.get(event.orga_urls.submissions)
    assert response.status_code == 200

    doc = BeautifulSoup(response.content, 'html.parser')
    for submission in (first, second):
        title_link, row = _row_for_title(doc, submission.title)
        assert title_link['href'] == str(submission.orga_urls.base)

        action_cell = row.select_one('td.action-column')
        assert action_cell is not None

        buttons = action_cell.find_all('a')
        assert [btn['href'] for btn in buttons] == [
            str(submission.orga_urls.reviews),
            str(submission.orga_urls.edit),
            f'{submission.orga_urls.delete}?from=list',
        ]

        review_button = buttons[0]
        assert review_button.get('title') == 'Review'
        assert review_button.get('aria-label') == 'Review'
        assert review_button.get('data-toggle') == 'tooltip'
        assert review_button.get('data-placement') == 'top'
        assert not review_button.get('target')
        assert 'btn-info' in review_button.get('class', [])
        assert review_button.select_one('i.fa.fa-eye') is not None

        assert client.get(review_button['href']).status_code == 200


@pytest.mark.django_db
def test_deleted_submission_row_shows_review_button_without_edit_or_delete(
    client: Client, user: User, team, event
) -> None:
    team.can_change_submissions = True
    team.is_reviewer = False
    team.save()
    client.force_login(user)

    with scope(event=event):
        sub_type = SubmissionType.objects.create(event=event, name='Talk')
        deleted = _make_submission(event, sub_type, 'Deleted Session', state=SubmissionStates.DELETED)

    response = client.get(f'{event.orga_urls.submissions}?state=deleted')
    assert response.status_code == 200

    doc = BeautifulSoup(response.content, 'html.parser')
    _, row = _row_for_title(doc, deleted.title)
    buttons = row.select('td.action-column a')
    assert [btn['href'] for btn in buttons] == [str(deleted.orga_urls.reviews)]
    assert client.get(buttons[0]['href']).status_code == 200


@pytest.mark.django_db
def test_pure_reviewer_sees_review_button_without_edit_or_delete(client: Client, organizer, event) -> None:
    reviewer = User.objects.create_user(
        email='pure-reviewer@example.com', password='x', fullname='Pure Reviewer', locale='en'
    )
    reviewer_team = Team.objects.create(organizer=organizer, name='Reviewers', all_events=True, is_reviewer=True)
    reviewer_team.members.add(reviewer)

    with scope(event=event):
        phase = event.active_review_phase
        phase.is_active = True
        phase.can_review = True
        phase.save()
        sub_type = SubmissionType.objects.create(event=event, name='Talk')
        submission = _make_submission(event, sub_type, 'Reviewable Talk')

    client.force_login(reviewer)
    response = client.get(event.orga_urls.submissions)
    assert response.status_code == 200

    doc = BeautifulSoup(response.content, 'html.parser')
    _, row = _row_for_title(doc, submission.title)
    buttons = row.select('td.action-column a')
    assert [btn['href'] for btn in buttons] == [str(submission.orga_urls.reviews)]
    assert client.get(buttons[0]['href']).status_code == 200


@pytest.mark.django_db
def test_reviewer_without_access_to_some_sessions_hides_review_button(client: Client, organizer, event) -> None:
    member = User.objects.create_user(
        email='mixed-reviewer@example.com', password='x', fullname='Mixed Reviewer', locale='en'
    )
    settings_team = Team.objects.create(
        organizer=organizer, name='Settings Team', all_events=True, can_change_event_settings=True
    )
    settings_team.members.add(member)
    reviewer_team = Team.objects.create(organizer=organizer, name='Reviewers', all_events=True, is_reviewer=True)
    reviewer_team.members.add(member)

    with scope(event=event):
        phase = event.active_review_phase
        phase.is_active = True
        phase.can_review = True
        phase.proposal_visibility = 'assigned'
        phase.save()
        sub_type = SubmissionType.objects.create(event=event, name='Talk')
        allowed_sub = _make_submission(event, sub_type, 'Assigned Talk')
        allowed_sub.assigned_reviewers.add(member)
        blocked_sub = _make_submission(event, sub_type, 'Unassigned Talk')

    client.force_login(member)
    response = client.get(event.orga_urls.submissions)
    assert response.status_code == 200

    doc = BeautifulSoup(response.content, 'html.parser')
    _, allowed_row = _row_for_title(doc, allowed_sub.title)
    _, blocked_row = _row_for_title(doc, blocked_sub.title)

    assert [btn['href'] for btn in allowed_row.select('td.action-column a')] == [str(allowed_sub.orga_urls.reviews)]
    assert blocked_row.select_one('td.action-column') is not None
    assert blocked_row.select('td.action-column a') == []
    assert client.get(allowed_sub.orga_urls.reviews).status_code == 200
    assert client.get(blocked_sub.orga_urls.reviews).status_code == 404


@pytest.mark.django_db
def test_colspan_matches_header_columns_when_action_column_omitted(client: Client, organizer, event) -> None:
    member = User.objects.create_user(
        email='assigned-only@example.com', password='x', fullname='Assigned Reviewer', locale='en'
    )
    settings_team = Team.objects.create(
        organizer=organizer, name='Settings Team', all_events=True, can_change_event_settings=True
    )
    settings_team.members.add(member)
    reviewer_team = Team.objects.create(organizer=organizer, name='Reviewers', all_events=True, is_reviewer=True)
    reviewer_team.members.add(member)

    with scope(event=event):
        phase = event.active_review_phase
        phase.is_active = True
        phase.can_review = True
        phase.proposal_visibility = 'assigned'
        phase.save()
        sub_type = SubmissionType.objects.create(event=event, name='Talk')
        _make_submission(event, sub_type, 'Unassigned Talk')

    client.force_login(member)
    response = client.get(f'{event.orga_urls.submissions}?q=no-match-xyz')
    assert response.status_code == 200

    doc = BeautifulSoup(response.content, 'html.parser')
    header_count = len(doc.select('thead tr th'))
    empty_cell = doc.select_one('tbody tr td[colspan]')
    assert empty_cell is not None
    assert int(empty_cell['colspan']) == header_count
