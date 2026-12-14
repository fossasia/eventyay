import re
from datetime import timedelta
from html import unescape
from unittest.mock import patch

import pytest
from django.test import Client
from django.utils import timezone
from django_scopes import scope

from eventyay.base.models import (
    Event,
    QueuedMail,
    ReviewPhase,
    Submission,
    SubmissionStates,
    SubmissionType,
    Track,
    User,
)
from eventyay.base.models.mail import MailTemplateRoles
from eventyay.common.exceptions import SubmissionError
from eventyay.orga.submission_bulk import apply_one


@pytest.fixture
def orga_client(client: Client, user: User, team) -> Client:
    team.can_change_submissions = True
    team.is_reviewer = False
    team.save()
    client.force_login(user)
    return client


def _make(event, submission_type, title, *speakers, state=SubmissionStates.SUBMITTED, track=None) -> Submission:
    submission = Submission.objects.create(
        title=title,
        event=event,
        submission_type=submission_type,
        abstract='Abstract',
        content_locale='en',
        state=state,
        track=track,
    )
    if speakers:
        submission.speakers.add(*speakers)
    return submission


def _reload(event, submission) -> Submission:
    with scope(event=event):
        return Submission.all_objects.get(pk=submission.pk)


def _actions(event, submission) -> list[str]:
    with scope(event=event):
        current = Submission.all_objects.get(pk=submission.pk)
        return list(current.logged_actions().values_list('action_type', flat=True))


def _mail_count(event) -> int:
    with scope(event=event):
        return event.queued_mails.count()


def _text(response) -> str:
    # Templates escape quotes in titles and skip reasons. Compare the text a browser shows.
    return unescape(response.content.decode())


def _start(client, event, *, action='change', target='withdrawn', codes=(), select_all=False, query=''):
    url = str(event.orga_urls.submission_bulk)
    if query:
        url = f'{url}?{query}'
    data = {
        'action': action,
        'select_all': '1' if select_all else '',
    }
    if action == 'change':
        data['target'] = target
    if codes:
        data['codes'] = list(codes)
    return client.post(url, data)


def _snapshot_token(client, event) -> str:
    page = _text(client.get(event.orga_urls.submission_bulk_confirm))
    return re.search(r'name="snapshot" value="([^"]+)"', page).group(1)


def _apply(client, event, *, pending=False, token=None):
    data = {'snapshot': _snapshot_token(client, event) if token is None else token}
    if pending:
        data['pending'] = 'on'
    response = client.post(event.orga_urls.submission_bulk_confirm, data)
    assert response.status_code == 302
    page = client.get(response.url)
    return response, page


@pytest.mark.django_db
def test_changes_selected_sessions_only(orga_client, event) -> None:
    with scope(event=event):
        submission_type = SubmissionType.objects.create(event=event, name='Talk')
        chosen = [
            _make(event, submission_type, 'Running Postgres on Kubernetes'),
            _make(event, submission_type, 'Testing Is Everyone’s Job'),
            _make(event, submission_type, 'GitOps for Small Teams'),
        ]
        left_out = _make(event, submission_type, 'Observability on a Budget')

    start = _start(orga_client, event, target='withdrawn', codes=[item.code for item in chosen])
    assert start.status_code == 302
    assert start.url.rstrip('/') == str(event.orga_urls.submission_bulk_confirm).rstrip('/')

    redirect, page = _apply(orga_client, event)

    assert '?' not in redirect.url
    assert redirect.url.rstrip('/') == str(event.orga_urls.submissions).rstrip('/')
    assert 'Changed 3 sessions to "withdrawn"' in _text(page)
    for item in chosen:
        assert _reload(event, item).state == SubmissionStates.WITHDRAWN
    assert _reload(event, left_out).state == SubmissionStates.SUBMITTED


@pytest.mark.django_db
def test_skips_confirmed_withdraw_and_returns_to_unfiltered_list(orga_client, event) -> None:
    with scope(event=event):
        submission_type = SubmissionType.objects.create(event=event, name='Talk')
        moving = [
            _make(event, submission_type, 'Running Postgres on Kubernetes'),
            _make(event, submission_type, 'Testing Is Everyone’s Job'),
            _make(event, submission_type, 'GitOps for Small Teams'),
        ]
        confirmed = _make(
            event,
            submission_type,
            'Vector Search in Postgres',
            state=SubmissionStates.CONFIRMED,
        )

    codes = [item.code for item in moving] + [confirmed.code]
    assert _start(orga_client, event, target='withdrawn', codes=codes, query='q=Arjun+Mehta').status_code == 302
    preview = orga_client.get(event.orga_urls.submission_bulk_confirm)
    preview_text = _text(preview)
    assert preview.status_code == 200
    assert 'Change status of 4 sessions' in preview_text
    assert (
        'Will be skipped. This session is "confirmed", so it cannot be changed to "withdrawn". '
        'Use "canceled" instead.'
    ) in preview_text
    assert 'Do it' in preview_text
    assert 'these 4 sessions' in preview_text
    assert 'fa-arrow-right' in preview_text
    assert 'q=Arjun+Mehta' in preview_text
    for item in moving:
        assert _reload(event, item).state == SubmissionStates.SUBMITTED
    assert _reload(event, confirmed).state == SubmissionStates.CONFIRMED

    redirect, page = _apply(orga_client, event)
    text = _text(page)

    assert '?' not in redirect.url
    assert redirect.url.rstrip('/') == str(event.orga_urls.submissions).rstrip('/')
    assert 'Changed 3 sessions to "withdrawn"' in text
    assert (
        'Skipped "Vector Search in Postgres". '
        'It is "confirmed" and cannot be changed to "withdrawn". Use "canceled" instead.'
    ) in text
    for item in moving:
        assert _reload(event, item).state == SubmissionStates.WITHDRAWN
    assert _reload(event, confirmed).state == SubmissionStates.CONFIRMED


@pytest.mark.django_db
def test_back_returns_to_the_filtered_list_without_changes(orga_client, event) -> None:
    with scope(event=event):
        submission_type = SubmissionType.objects.create(event=event, name='Talk')
        submission = _make(event, submission_type, 'Keep this submitted')

    assert _start(orga_client, event, target='withdrawn', codes=[submission.code], query='q=Keep').status_code == 302
    preview = _text(orga_client.get(event.orga_urls.submission_bulk_confirm))
    href = re.search(r'class="btn btn-lg btn-outline-info" href="([^"]+)"', preview).group(1)

    assert 'q=Keep' in href
    assert _reload(event, submission).state == SubmissionStates.SUBMITTED
    back = orga_client.get(href)
    assert back.status_code == 200
    assert _reload(event, submission).state == SubmissionStates.SUBMITTED


@pytest.mark.django_db
def test_delete_marks_deleted_and_keeps_the_row(orga_client, event) -> None:
    with scope(event=event):
        submission_type = SubmissionType.objects.create(event=event, name='Talk')
        submission = _make(event, submission_type, 'Retire this session')

    assert _start(orga_client, event, action='delete', codes=[submission.code]).status_code == 302
    preview = _text(orga_client.get(event.orga_urls.submission_bulk_confirm))
    assert 'Delete 1 session' in preview
    assert 'delete this session' in preview
    assert 'these 1' not in preview
    assert 'Do it' in preview

    redirect, page = _apply(orga_client, event)

    assert 'Deleted 1 session' in _text(page)
    deleted = _reload(event, submission)
    assert deleted.state == SubmissionStates.DELETED
    with scope(event=event):
        assert Submission.all_objects.filter(pk=submission.pk).exists()
        assert not Submission.objects.filter(pk=submission.pk).exists()
    assert 'eventyay.submission.deleted' in _actions(event, submission)
    assert '?' not in redirect.url


@pytest.mark.django_db
def test_pending_sets_pending_state_without_mail_or_history(orga_client, user, event) -> None:
    with scope(event=event):
        submission_type = SubmissionType.objects.create(event=event, name='Talk')
        speaker = User.objects.create_user(email='speaker@example.com', password='x', fullname='Ada Speaker')
        submission = _make(event, submission_type, 'Pending accept', speaker)

    before_mail = _mail_count(event)
    before_actions = _actions(event, submission)
    assert _start(orga_client, event, target='accepted', codes=[submission.code]).status_code == 302
    redirect, page = _apply(orga_client, event, pending=True)

    current = _reload(event, submission)
    assert current.state == SubmissionStates.SUBMITTED
    assert current.pending_state == SubmissionStates.ACCEPTED
    assert _mail_count(event) == before_mail
    assert _actions(event, submission) == before_actions
    assert 'eventyay.submission.accept' not in _actions(event, submission)
    assert 'Marked 1 session as pending "accepted"' in _text(page)
    assert '?' not in redirect.url


@pytest.mark.django_db
def test_reviewer_sees_no_checkboxes_and_bulk_urls_are_forbidden(client, user, team, event) -> None:
    team.can_change_submissions = False
    team.is_reviewer = True
    team.save()
    with scope(event=event):
        ReviewPhase.objects.create(
            event=event,
            name='Review',
            is_active=True,
            can_change_submission_state=True,
            can_see_speaker_names=True,
        )
        submission_type = SubmissionType.objects.create(event=event, name='Talk')
        submission = _make(event, submission_type, 'Reviewer can open the list')
    client.force_login(user)

    page = client.get(event.orga_urls.submissions)
    assert page.status_code == 200
    html = _text(page)
    assert 'submission-bulk-checkbox' not in html
    assert 'data-submission-bulk' not in html
    assert 'submission_bulk_select.js' not in html

    assert client.get(event.orga_urls.submission_bulk).status_code == 403
    assert (
        client.post(
            event.orga_urls.submission_bulk,
            {'action': 'change', 'target': 'withdrawn', 'codes': [submission.code]},
        ).status_code
        == 403
    )
    assert client.get(event.orga_urls.submission_bulk_confirm).status_code == 403
    assert client.post(event.orga_urls.submission_bulk_confirm, {}).status_code == 403
    assert _reload(event, submission).state == SubmissionStates.SUBMITTED


@pytest.mark.django_db
def test_organizer_sees_bulk_checkboxes_and_featured_checkbox(orga_client, event) -> None:
    with scope(event=event):
        submission_type = SubmissionType.objects.create(event=event, name='Talk')
        _make(event, submission_type, 'Shown in the list')

    html = _text(orga_client.get(event.orga_urls.submissions))

    bulk_inputs = re.findall(r'<input[^>]*class="submission-bulk-checkbox"[^>]*>', html)
    assert bulk_inputs
    assert all('submission_featured' not in tag for tag in bulk_inputs)
    assert 'class="submission_featured"' in html
    assert 'btn-danger' in html
    assert 'data-bulk-bar hidden' in html
    assert 'data-bulk-match hidden' in html
    assert 'Change status to: …' in html
    assert 'Change status to: withdrawn' in html
    assert 'Change status to: canceled' in html
    assert 'name="select_all"' in html
    assert 'submission_bulk_select.js' in html
    assert 'Clear selection' in html
    assert 'fa-trash' in html
    assert 'btn btn-info' in html


@pytest.mark.django_db
def test_select_all_with_speaker_search_changes_only_that_speaker(orga_client, event) -> None:
    with scope(event=event):
        submission_type = SubmissionType.objects.create(event=event, name='Talk')
        arjun = User.objects.create_user(email='arjun@example.com', password='x', fullname='Arjun Mehta')
        tom = User.objects.create_user(email='tom@example.com', password='x', fullname='Tom Becker')
        listed = _make(event, submission_type, 'Vector Search in Postgres', arjun)
        unlisted = _make(event, submission_type, 'Running Postgres on Kubernetes', arjun)
        other = _make(event, submission_type, 'Observability on a Budget', tom)

    response = _start(
        orga_client,
        event,
        target='withdrawn',
        codes=[other.code],
        select_all=True,
        query='q=Arjun+Mehta',
    )
    assert response.status_code == 302
    _apply(orga_client, event)

    assert _reload(event, listed).state == SubmissionStates.WITHDRAWN
    assert _reload(event, unlisted).state == SubmissionStates.WITHDRAWN
    assert _reload(event, other).state == SubmissionStates.SUBMITTED


@pytest.mark.django_db
def test_other_event_other_track_and_draft_codes_are_ignored(orga_client, team, event, organizer) -> None:
    with scope(event=event):
        submission_type = SubmissionType.objects.create(event=event, name='Talk')
        own_track = Track.objects.create(event=event, name='Databases', color='#112233')
        other_track = Track.objects.create(event=event, name='Cloud', color='#332211')
        team.limit_tracks.add(own_track)
        allowed = _make(event, submission_type, 'In the allowed track', track=own_track)
        blocked = _make(event, submission_type, 'Outside the track', track=other_track)
        draft = _make(event, submission_type, 'Still a draft', state=SubmissionStates.DRAFT, track=own_track)

    other_event = Event.objects.create(
        organizer=organizer,
        name='Other Event',
        slug='otherevent',
        date_from=timezone.now() + timedelta(days=30),
        date_to=timezone.now() + timedelta(days=32),
        currency='USD',
        locale='en',
        is_public=True,
        live=True,
        email='other@example.com',
    )
    with scope(event=other_event):
        other_type = SubmissionType.objects.create(event=other_event, name='Talk')
        foreign = _make(other_event, other_type, 'Belongs to another event')

    assert (
        _start(
            orga_client,
            event,
            target='withdrawn',
            codes=[allowed.code, blocked.code, draft.code, foreign.code],
        ).status_code
        == 302
    )
    _apply(orga_client, event)

    assert _reload(event, allowed).state == SubmissionStates.WITHDRAWN
    assert _reload(event, blocked).state == SubmissionStates.SUBMITTED
    assert _reload(event, draft).state == SubmissionStates.DRAFT
    assert _reload(other_event, foreign).state == SubmissionStates.SUBMITTED


@pytest.mark.django_db
def test_stale_confirmation_does_not_apply_a_later_snapshot(orga_client, event) -> None:
    with scope(event=event):
        submission_type = SubmissionType.objects.create(event=event, name='Talk')
        first = _make(event, submission_type, 'Withdraw this one')
        second = _make(event, submission_type, 'Do not delete this one')

    assert _start(orga_client, event, target='withdrawn', codes=[first.code]).status_code == 302
    stale_token = _snapshot_token(orga_client, event)
    assert _start(orga_client, event, action='delete', codes=[second.code]).status_code == 302

    response = orga_client.post(event.orga_urls.submission_bulk_confirm, {'snapshot': stale_token})
    assert response.status_code == 302
    page = _text(orga_client.get(response.url))

    assert 'This confirmation is out of date. Nothing was changed.' in page
    assert _reload(event, first).state == SubmissionStates.SUBMITTED
    assert _reload(event, second).state == SubmissionStates.SUBMITTED
    waiting = _text(orga_client.get(event.orga_urls.submission_bulk_confirm))
    assert 'Delete 1 session' in waiting
    assert 'Do not delete this one' in waiting


@pytest.mark.django_db
def test_session_lost_after_preview_is_reported_without_its_title(orga_client, team, event) -> None:
    with scope(event=event):
        submission_type = SubmissionType.objects.create(event=event, name='Talk')
        allowed = Track.objects.create(event=event, name='Databases', color='#112233')
        hidden = Track.objects.create(event=event, name='Cloud', color='#332211')
        submission = _make(event, submission_type, 'Moved out of reach', track=hidden)

    assert _start(orga_client, event, target='withdrawn', codes=[submission.code]).status_code == 302
    token = _snapshot_token(orga_client, event)
    team.limit_tracks.add(allowed)

    redirect, page = _apply(orga_client, event, token=token)
    text = _text(page)

    assert 'Left 1 session unchanged. It is no longer available.' in text
    assert 'Moved out of reach' not in text
    assert _reload(event, submission).state == SubmissionStates.SUBMITTED
    assert '?' not in redirect.url


@pytest.mark.django_db
def test_submission_error_skips_one_session_and_continues(orga_client, event) -> None:
    with scope(event=event):
        submission_type = SubmissionType.objects.create(event=event, name='Talk')
        blocked = _make(event, submission_type, 'Stop on this one')
        moving = _make(event, submission_type, 'Still withdraw this one')

    assert _start(orga_client, event, target='withdrawn', codes=[blocked.code, moving.code]).status_code == 302
    real_withdraw = Submission.withdraw

    def withdraw(self, *args, **kwargs):
        if self.pk == blocked.pk:
            raise SubmissionError('cannot withdraw now')
        return real_withdraw(self, *args, **kwargs)

    with patch.object(Submission, 'withdraw', withdraw):
        redirect, page = _apply(orga_client, event)
    text = _text(page)

    assert 'Changed 1 session to "withdrawn"' in text
    assert 'Skipped "Stop on this one": cannot withdraw now.' in text
    assert _reload(event, blocked).state == SubmissionStates.SUBMITTED
    assert _reload(event, moving).state == SubmissionStates.WITHDRAWN
    assert '?' not in redirect.url


@pytest.mark.django_db
def test_unexpected_error_reports_saved_sessions_then_stays_visible(orga_client, event) -> None:
    with scope(event=event):
        submission_type = SubmissionType.objects.create(event=event, name='Talk')
        saved = _make(event, submission_type, 'Saved before the failure')
        left = _make(event, submission_type, 'Left unchanged')

    assert _start(orga_client, event, target='withdrawn', codes=[saved.code, left.code]).status_code == 302
    token = _snapshot_token(orga_client, event)

    def flaky(request, code, target, *, pending):
        if code == left.code:
            raise RuntimeError('bulk stopped')
        return apply_one(request, code, target, pending=pending)

    with patch('eventyay.orga.views.submission_bulk.apply_one', side_effect=flaky):
        with pytest.raises(RuntimeError, match='bulk stopped'):
            orga_client.post(event.orga_urls.submission_bulk_confirm, {'snapshot': token})
    orga_client.exc_info = None

    assert _reload(event, saved).state == SubmissionStates.WITHDRAWN
    assert _reload(event, left).state == SubmissionStates.SUBMITTED
    text = _text(orga_client.get(event.orga_urls.submissions))
    assert 'Changed 1 session to "withdrawn"' in text
    assert '"Saved before the failure"' in text
    assert 'Left 1 session unchanged because the update stopped' in text
    assert '"Left unchanged"' in text


@pytest.mark.django_db
def test_confirm_does_not_apply_a_session_the_preview_hid(orga_client, team, event) -> None:
    with scope(event=event):
        submission_type = SubmissionType.objects.create(event=event, name='Talk')
        allowed = Track.objects.create(event=event, name='Databases', color='#112233')
        hidden_track = Track.objects.create(event=event, name='Cloud', color='#332211')
        shown = _make(event, submission_type, 'Shown on the confirmation', track=allowed)
        hidden = _make(event, submission_type, 'Hidden from the confirmation', track=hidden_track)

    assert _start(orga_client, event, target='withdrawn', codes=[shown.code, hidden.code]).status_code == 302
    team.limit_tracks.add(allowed)
    preview = _text(orga_client.get(event.orga_urls.submission_bulk_confirm))
    assert 'Shown on the confirmation' in preview
    assert 'Hidden from the confirmation' not in preview
    assert 'Change status of 1 session' in preview
    token = _snapshot_token(orga_client, event)
    team.limit_tracks.clear()

    redirect, page = _apply(orga_client, event, token=token)
    text = _text(page)
    assert 'Changed 1 session to "withdrawn"' in text
    assert '"Shown on the confirmation"' in text
    assert '"Hidden from the confirmation"' not in text
    assert _reload(event, shown).state == SubmissionStates.WITHDRAWN
    assert _reload(event, hidden).state == SubmissionStates.SUBMITTED
    assert '?' not in redirect.url


@pytest.mark.django_db
def test_accept_mail_matches_single_accept_and_second_submit_sends_none(orga_client, user, event) -> None:
    with scope(event=event):
        submission_type = SubmissionType.objects.create(event=event, name='Talk')
        speaker = User.objects.create_user(email='mail@example.com', password='x', fullname='Mai Nguyen')
        single = _make(event, submission_type, 'Accepted alone', speaker)
        bulk = _make(event, submission_type, 'Accepted in bulk', speaker)
        skipped = _make(event, submission_type, 'Stays confirmed', speaker, state=SubmissionStates.CONFIRMED)
        pending = _make(event, submission_type, 'Pending only', speaker)

    before = _mail_count(event)
    with scope(event=event):
        single.accept(person=user, orga=True, force=False)
    single_delta = _mail_count(event) - before
    assert single_delta == 1

    before = _mail_count(event)
    assert _start(orga_client, event, target='accepted', codes=[bulk.code]).status_code == 302
    _apply(orga_client, event)
    assert _mail_count(event) - before == single_delta
    assert _reload(event, bulk).state == SubmissionStates.ACCEPTED

    after_accept = _mail_count(event)
    second = orga_client.post(event.orga_urls.submission_bulk_confirm, {})
    assert second.status_code == 302
    assert _mail_count(event) == after_accept
    assert _actions(event, bulk).count('eventyay.submission.accept') == 1

    before = _mail_count(event)
    assert _start(orga_client, event, target='withdrawn', codes=[skipped.code]).status_code == 302
    _apply(orga_client, event)
    assert _mail_count(event) == before
    assert _reload(event, skipped).state == SubmissionStates.CONFIRMED

    before = _mail_count(event)
    assert _start(orga_client, event, target='accepted', codes=[pending.code]).status_code == 302
    _apply(orga_client, event, pending=True)
    assert _mail_count(event) == before
    current = _reload(event, pending)
    assert current.state == SubmissionStates.SUBMITTED
    assert current.pending_state == SubmissionStates.ACCEPTED


@pytest.mark.django_db
def test_history_is_written_only_for_applied_changes(orga_client, event) -> None:
    with scope(event=event):
        submission_type = SubmissionType.objects.create(event=event, name='Talk')
        changed = _make(event, submission_type, 'Will be withdrawn')
        skipped = _make(event, submission_type, 'Stays confirmed', state=SubmissionStates.CONFIRMED)
        pending = _make(event, submission_type, 'Pending reject')

    assert (
        _start(
            orga_client,
            event,
            target='withdrawn',
            codes=[changed.code, skipped.code],
        ).status_code
        == 302
    )
    _apply(orga_client, event)
    assert 'eventyay.submission.withdraw' in _actions(event, changed)
    assert 'eventyay.submission.withdraw' not in _actions(event, skipped)

    assert _start(orga_client, event, target='rejected', codes=[pending.code]).status_code == 302
    _apply(orga_client, event, pending=True)
    assert 'eventyay.submission.reject' not in _actions(event, pending)
    assert _reload(event, pending).pending_state == SubmissionStates.REJECTED
    assert _reload(event, pending).state == SubmissionStates.SUBMITTED


@pytest.mark.django_db
def test_accepted_to_rejected_warns_once_about_unsent_mail(orga_client, event) -> None:
    with scope(event=event):
        submission_type = SubmissionType.objects.create(event=event, name='Talk')
        speaker = User.objects.create_user(email='old-mail@example.com', password='x', fullname='Mai Nguyen')
        submission = _make(event, submission_type, 'Flip this decision', speaker, state=SubmissionStates.ACCEPTED)
        template = event.get_mail_template(MailTemplateRoles.SUBMISSION_ACCEPT)
        queued = QueuedMail.objects.create(
            event=event,
            template=template,
            subject='Accepted',
            text='You are in.',
        )
        queued.to_users.add(speaker)

    before = _mail_count(event)
    assert _start(orga_client, event, target='rejected', codes=[submission.code]).status_code == 302
    redirect, page = _apply(orga_client, event)
    text = _text(page)

    assert _reload(event, submission).state == SubmissionStates.REJECTED
    assert (
        text.count(
            'Some speakers may still have an unsent email for the previous status. '
            'Check the outbox before those emails go out.'
        )
        == 1
    )
    assert _mail_count(event) == before + 1
    assert '?' not in redirect.url


@pytest.mark.django_db
def test_many_skips_with_one_reason_name_the_rest(orga_client, event) -> None:
    with scope(event=event):
        submission_type = SubmissionType.objects.create(event=event, name='Talk')
        sessions = [
            _make(event, submission_type, f'Skip {index:02d}', state=SubmissionStates.CONFIRMED)
            for index in range(1, 22)
        ]

    assert (
        _start(
            orga_client,
            event,
            target='withdrawn',
            codes=[item.code for item in sessions],
        ).status_code
        == 302
    )
    redirect, page = _apply(orga_client, event)
    text = _text(page)

    assert 'Skipped 21 sessions:' in text
    assert '"Skip 01"' in text
    assert '"Skip 20"' in text
    assert 'and 1 more' in text
    assert '"Skip 21"' not in text
    assert (
        'They are "confirmed" and cannot be changed to "withdrawn". Use "canceled" instead.'
    ) in text
    assert all(_reload(event, item).state == SubmissionStates.CONFIRMED for item in sessions)
    assert '?' not in redirect.url
