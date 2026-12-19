import pytest
from bs4 import BeautifulSoup
from django.test import Client
from django_scopes import scope

from eventyay.base.models import Event, Submission, SubmissionStates, User
from eventyay.orga.views.submission import SubmissionList


@pytest.fixture
def sessions(event: Event) -> list[Submission]:
    with scope(event=event):
        submission_type = event.submission_types.first()
        return [
            Submission.objects.create(title=title, event=event, submission_type=submission_type, content_locale='en')
            for title in ('First session', 'Second session')
        ]


def get_row(client: Client, event: Event, submission: Submission, query: str = ''):
    response = client.get(event.orga_urls.submissions + query)
    assert response.status_code == 200
    doc = BeautifulSoup(response.content, 'html.parser')
    return doc.select_one(f'tbody a[href="{submission.orga_urls.base}"]').find_parent('tr')


@pytest.mark.django_db
def test_organizer_gets_review_button_before_edit_and_delete(
    client: Client, user: User, team, event: Event, sessions: list[Submission]
) -> None:
    team.can_change_submissions = True
    team.is_reviewer = False
    team.save()
    client.force_login(user)

    for submission in sessions:
        review, edit, delete = get_row(client, event, submission).select('td.action-column a')
        assert review['href'] == submission.orga_urls.reviews
        assert review['title'] == 'Review'
        assert review.select_one('i.fa-eye')
        assert edit['href'] == submission.orga_urls.edit
        assert delete['href'].startswith(submission.orga_urls.delete)
        assert client.get(review['href']).status_code == 200


@pytest.mark.django_db
def test_deleted_session_keeps_only_the_review_button(
    client: Client, user: User, team, event: Event, sessions: list[Submission]
) -> None:
    team.can_change_submissions = True
    team.save()
    client.force_login(user)
    deleted = sessions[0]
    with scope(event=event):
        Submission.all_objects.filter(pk=deleted.pk).update(state=SubmissionStates.DELETED)

    (review,) = get_row(client, event, deleted, '?state=deleted').select('td.action-column a')
    assert review['href'] == deleted.orga_urls.reviews
    assert client.get(review['href']).status_code == 200


@pytest.mark.django_db
def test_reviewer_gets_review_button_only_for_accessible_sessions(
    client: Client, user: User, team, event: Event, sessions: list[Submission]
) -> None:
    team.can_change_event_settings = True
    team.can_change_submissions = False
    team.is_reviewer = True
    team.save()
    assigned, other = sessions
    with scope(event=event):
        phase = event.active_review_phase
        phase.proposal_visibility = 'assigned'
        phase.can_change_submission_state = True
        phase.save()
        assigned.assigned_reviewers.add(user)
    client.force_login(user)

    assert get_row(client, event, assigned).select_one(f'a[href="{assigned.orga_urls.reviews}"]')
    assert get_row(client, event, other).select_one(f'a[href="{other.orga_urls.reviews}"]') is None
    assert client.get(other.orga_urls.reviews).status_code == 404


@pytest.mark.django_db
def test_reviewer_access_is_not_checked_without_action_column(
    client: Client, user: User, team, event: Event, sessions: list[Submission], monkeypatch: pytest.MonkeyPatch
) -> None:
    team.can_change_event_settings = True
    team.can_change_submissions = False
    team.is_reviewer = True
    team.save()
    with scope(event=event):
        phase = event.active_review_phase
        phase.can_change_submission_state = False
        phase.save()
    client.force_login(user)
    checked = []
    monkeypatch.setattr(SubmissionList, 'get_reviewable_pks', lambda self, submissions: checked.append(1) or set())

    assert get_row(client, event, sessions[0]).select_one('td.action-column') is None
    assert not checked
