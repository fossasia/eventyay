import datetime as dt

import pytest
from django.contrib.messages import get_messages
from django.contrib.messages.storage.fallback import FallbackStorage
from django.contrib.sessions.backends.db import SessionStore
from django.core import mail as djmail
from django.test import RequestFactory
from django.utils.timezone import now
from django_scopes import scope
from redis.exceptions import RedisError

from eventyay.base.models import (
    QueuedMail,
    Submission,
    SubmissionStates,
    SubmissionType,
    User,
)
from eventyay.cfp.views.user import SubmissionsWithdrawView
from eventyay.common.exceptions import SendMailException
from eventyay.common.text.phrases import phrases


@pytest.fixture
def confirmed_submission_factory(db, event, room, user):
    def _create(*, extra_speakers=None, scheduled=False, publish_schedule=False):
        with scope(event=event):
            event.talks_published = True
            event.feature_flags['show_schedule'] = True
            event.feature_flags['export_html_on_release'] = False
            event.save()

            submission_type = SubmissionType.objects.create(event=event, name='Talk', default_duration=30)
            submission = Submission.objects.create(
                title='Confirmed Session Title',
                event=event,
                submission_type=submission_type,
                abstract='Abstract text',
                content_locale='en',
            )
            submission.speakers.add(user)
            for speaker in extra_speakers or ():
                submission.speakers.add(speaker)
            submission.accept()
            submission.confirm(person=user)

            if scheduled or publish_schedule:
                slot = submission.slots.get(schedule=event.wip_schedule)
                start = event.date_from.replace(hour=10, minute=0, second=0, microsecond=0)
                slot.start = start
                slot.end = start + dt.timedelta(minutes=30)
                slot.room = room
                slot.save()

            if publish_schedule:
                event.wip_schedule.freeze(name='1.0', notify_speakers=False)

            return submission

    return _create


@pytest.mark.django_db
def test_confirmed_session_page_shows_withdraw_section(client, event, user, confirmed_submission_factory):
    submission = confirmed_submission_factory()
    # Even with a past submission deadline, speakers can withdraw confirmed sessions.
    with scope(event=event):
        event.cfp.deadline = now() - dt.timedelta(days=1)
        event.cfp.save(update_fields=['deadline'])

    client.force_login(user)
    response = client.get(submission.urls.user_base)
    assert response.status_code == 200
    content = response.content.decode()
    assert 'Withdraw from this session' in content
    assert 'If you can no longer give this session, you can withdraw here. The organizers will be informed.' in content
    assert submission.urls.withdraw in content


@pytest.mark.django_db
def test_withdraw_confirmation_page_single_speaker(
    client, user, confirmed_submission_factory
):
    submission = confirmed_submission_factory(scheduled=True, publish_schedule=True)

    client.force_login(user)
    response = client.get(submission.urls.withdraw)
    assert response.status_code == 200
    content = response.content.decode()
    assert submission.title in content
    assert 'Test Room' in content
    assert 'Do you really want to withdraw this session? It will be removed from the program.' in content
    assert "name='reason'" in content


@pytest.mark.django_db
def test_withdraw_confirmation_page_multi_speaker(
    client, user, confirmed_submission_factory
):
    second_speaker = User.objects.create_user(
        email='cospeaker@example.com',
        password='testpass123',
        fullname='Co Speaker',
        locale='en',
    )
    submission = confirmed_submission_factory(
        extra_speakers=[second_speaker],
        scheduled=True,
        publish_schedule=True,
    )

    client.force_login(user)
    response = client.get(submission.urls.withdraw)
    assert response.status_code == 200
    content = response.content.decode()
    assert submission.title in content
    assert 'Test Room' in content
    assert 'You will be removed from this session. It stays in the program with Co Speaker.' in content
    assert "name='reason'" in content


@pytest.mark.django_db
def test_single_speaker_withdraw_confirmed_session_published_schedule_and_past_deadline(
    client, event, user, confirmed_submission_factory
):
    submission = confirmed_submission_factory(scheduled=True, publish_schedule=True)
    with scope(event=event):
        event.cfp.deadline = now() - dt.timedelta(days=1)
        event.cfp.save(update_fields=['deadline'])
    djmail.outbox = []

    client.force_login(user)
    response = client.post(
        submission.urls.withdraw,
        data={'reason': 'Travel issue with [Fake link](https://evil.example) and <img src="https://evil.example/x.png">'},
    )
    assert response.status_code == 302
    assert response.url == event.urls.user_submissions

    with scope(event=event):
        submission.refresh_from_db()
        assert submission.state == SubmissionStates.WITHDRAWN
        assert event.wip_schedule.talks.filter(submission=submission).count() == 0

    assert len(djmail.outbox) == 2
    orga_mail = next(m for m in djmail.outbox if event.email in m.to)
    speaker_mail = next(m for m in djmail.outbox if user.email in m.to)

    assert submission.title in orga_mail.body
    assert user.get_display_name() in orga_mail.body
    assert 'Test Room' in orga_mail.body
    expected_reason = 'Travel issue with [Fake link](https://evil.example) and <img src="https://evil.example/x.png">'
    assert expected_reason in orga_mail.body
    assert '>Fake link</a>' not in orga_mail.alternatives[0][0]
    assert '<img ' not in orga_mail.alternatives[0][0]
    assert submission.orga_urls.base.full() in orga_mail.body
    assert (
        'This session is in the published schedule. '
        'Release a new schedule version to bring the public schedule up to date.'
        in orga_mail.body
    )

    assert submission.title in speaker_mail.subject or submission.title in speaker_mail.body
    assert 'withdrawn' in speaker_mail.body.lower()
    with scope(event=event):
        assert QueuedMail.objects.filter(event=event, to_users=user, sent__isnull=False).exists()


@pytest.mark.django_db
def test_multi_speaker_withdraw_confirmed_session_removes_only_current_speaker(
    client, event, user, confirmed_submission_factory
):
    second_speaker = User.objects.create_user(
        email='cospeaker@example.com',
        password='testpass123',
        fullname='Co Speaker',
        locale='en',
    )
    submission = confirmed_submission_factory(
        extra_speakers=[second_speaker],
        scheduled=True,
        publish_schedule=False,
    )
    djmail.outbox = []

    client.force_login(user)
    response = client.post(submission.urls.withdraw)
    assert response.status_code == 302
    assert response.url == event.urls.user_submissions

    with scope(event=event):
        submission.refresh_from_db()
        assert submission.state == SubmissionStates.CONFIRMED
        assert list(submission.speakers.all()) == [second_speaker]

    assert len(djmail.outbox) == 2
    orga_mail = next(m for m in djmail.outbox if event.email in m.to)
    speaker_mail = next(m for m in djmail.outbox if user.email in m.to)

    assert submission.title in orga_mail.body
    assert user.get_display_name() in orga_mail.body
    assert second_speaker.get_display_name() in orga_mail.body
    assert 'Test Room' in orga_mail.body
    assert submission.orga_urls.base.full() in orga_mail.body
    assert 'Reason:' not in orga_mail.body
    assert 'This session is in the published schedule.' not in orga_mail.body

    assert 'withdrawn' in speaker_mail.body.lower()
    assert second_speaker.get_display_name() in speaker_mail.body


@pytest.mark.django_db
def test_multi_speaker_withdraw_published_schedule_includes_schedule_notice(
    client, event, user, confirmed_submission_factory
):
    second_speaker = User.objects.create_user(
        email='cospeaker2@example.com',
        password='testpass123',
        fullname='Second Speaker',
        locale='en',
    )
    submission = confirmed_submission_factory(
        extra_speakers=[second_speaker],
        scheduled=True,
        publish_schedule=True,
    )
    djmail.outbox = []

    client.force_login(user)
    response = client.post(submission.urls.withdraw)
    assert response.status_code == 302

    with scope(event=event):
        submission.refresh_from_db()
        assert submission.state == SubmissionStates.CONFIRMED
        assert list(submission.speakers.all()) == [second_speaker]

    orga_mail = next(m for m in djmail.outbox if event.email in m.to)
    assert second_speaker.get_display_name() in orga_mail.body
    assert (
        'This session is in the published schedule. '
        'Release a new schedule version to bring the public schedule up to date.'
        in orga_mail.body
    )


@pytest.mark.django_db
def test_non_speaker_post_cannot_withdraw_confirmed_session(
    client, event, confirmed_submission_factory
):
    submission = confirmed_submission_factory()
    outsider = User.objects.create_user(
        email='outsider@example.com',
        password='testpass123',
        fullname='Outsider User',
        locale='en',
    )
    djmail.outbox = []

    client.force_login(outsider)
    response = client.post(submission.urls.withdraw)
    assert response.status_code == 403

    with scope(event=event):
        submission.refresh_from_db()
        assert submission.state == SubmissionStates.CONFIRMED
    assert djmail.outbox == []


@pytest.mark.django_db
def test_withdraw_post_rechecks_speaker_membership_under_row_lock(
    event, user, confirmed_submission_factory, monkeypatch
):
    submission = confirmed_submission_factory()
    djmail.outbox = []

    original_select_for_update = Submission.all_objects.select_for_update

    def remove_speaker_before_lock(*args, **kwargs):
        submission.speakers.remove(user)
        return original_select_for_update(*args, **kwargs)

    monkeypatch.setattr(Submission.all_objects, 'select_for_update', remove_speaker_before_lock)

    request = RequestFactory().post(submission.urls.withdraw)
    request.user = user
    request.event = event
    request.session = SessionStore()
    request._messages = FallbackStorage(request)

    view = SubmissionsWithdrawView()
    view.setup(request, organizer=event.organizer.slug, event=event.slug, code=submission.code)
    with scope(event=event):
        response = view.post(request)

    assert response.status_code == 302
    assert response.url == event.urls.user_submissions
    assert str(phrases.cfp.submission_not_withdrawn) in [str(m) for m in get_messages(request)]
    with scope(event=event):
        submission.refresh_from_db()
        assert submission.state == SubmissionStates.CONFIRMED
    assert djmail.outbox == []


@pytest.mark.django_db
def test_withdraw_persists_queued_mails_when_delivery_fails(
    client, event, user, confirmed_submission_factory, monkeypatch
):
    submission = confirmed_submission_factory()
    djmail.outbox = []

    def fail_send(*args, **kwargs):
        raise SendMailException('mail backend unavailable')

    monkeypatch.setattr(QueuedMail, 'send', fail_send)

    client.force_login(user)
    response = client.post(submission.urls.withdraw, data={'reason': 'Sick'})
    assert response.status_code == 302
    assert response.url == event.urls.user_submissions

    with scope(event=event):
        submission.refresh_from_db()
        assert submission.state == SubmissionStates.WITHDRAWN
        unsent = QueuedMail.objects.filter(
            event=event,
            submissions=submission,
            sent__isnull=True,
            is_draft=False,
            scheduled_at__isnull=False,
        )
        assert unsent.filter(to=event.email).exists()
        assert unsent.filter(to_users=user).exists()


@pytest.mark.django_db
def test_withdraw_emails_preserve_literal_text_and_escape_html_without_markdown(
    client, event, user, confirmed_submission_factory
):
    submission = confirmed_submission_factory()
    with scope(event=event):
        submission.title = 'A & B [live] *star* <img src="https://evil.example/a.png">'
        submission.save(update_fields=['title'])
        user.fullname = 'Speaker & Guest <img src="https://evil.example/b.png">'
        user.save(update_fields=['fullname'])
    djmail.outbox = []

    client.force_login(user)
    response = client.post(
        submission.urls.withdraw,
        data={'reason': 'Need *caution* & [click](https://evil.example)'},
    )
    assert response.status_code == 302

    orga_mail = next(m for m in djmail.outbox if event.email in m.to)
    speaker_mail = next(m for m in djmail.outbox if user.email in m.to)
    # Plain-text part must have literal unescaped values without escape sequences.
    assert submission.title in orga_mail.body
    assert user.fullname in orga_mail.body
    assert 'Need *caution* & [click](https://evil.example)' in orga_mail.body
    assert '&amp;' not in orga_mail.body
    assert r'\[' not in orga_mail.body
    assert submission.title in speaker_mail.body
    assert user.fullname in speaker_mail.body
    assert '&amp;' not in speaker_mail.body
    # HTML part must escape HTML and must not render Markdown formatting or links.
    orga_html = orga_mail.alternatives[0][0]
    speaker_html = speaker_mail.alternatives[0][0]
    assert '<img ' not in orga_html
    assert '>click</a>' not in orga_html
    assert '<em>' not in orga_html
    assert '<img ' not in speaker_html
    assert '<em>' not in speaker_html


@pytest.mark.django_db
def test_multi_speaker_remove_updates_slot_timestamp_and_survives_cache_error(
    client, event, user, confirmed_submission_factory, monkeypatch
):
    second_speaker = User.objects.create_user(
        email='cospeaker3@example.com',
        password='testpass123',
        fullname='Third Speaker',
        locale='en',
    )
    submission = confirmed_submission_factory(
        extra_speakers=[second_speaker],
        scheduled=True,
        publish_schedule=True,
    )
    with scope(event=event):
        slot = submission.slots.get(schedule=event.current_schedule)
        previous_updated = slot.updated - dt.timedelta(minutes=10)
        type(slot).objects.filter(pk=slot.pk).update(updated=previous_updated)

    def fail_cache(*args, **kwargs):
        raise RedisError('redis down')

    monkeypatch.setattr('eventyay.agenda.views.utils.clear_schedule_caches', fail_cache)

    client.force_login(user)
    response = client.post(submission.urls.withdraw)
    assert response.status_code == 302

    with scope(event=event):
        submission.refresh_from_db()
        assert submission.state == SubmissionStates.CONFIRMED
        assert list(submission.speakers.all()) == [second_speaker]
        slot.refresh_from_db()
        assert slot.updated > previous_updated


@pytest.mark.django_db
def test_add_speaker_rejects_concurrent_withdrawal_and_deleted_mail_does_not_send(
    event, user, confirmed_submission_factory, monkeypatch
):
    from eventyay.common.exceptions import SubmissionError

    second_speaker = User.objects.create_user(
        email='cospeaker4@example.com',
        password='testpass123',
        fullname='Fourth Speaker',
        locale='en',
    )
    submission = confirmed_submission_factory(extra_speakers=[second_speaker])

    # Loaded QueuedMail instance for an invitation deleted by remove_speaker must not dispatch.
    with scope(event=event):
        _, invitation = submission.add_speaker(
            email='lateinvite@example.com',
            name='Late Speaker',
            send_immediately=False,
        )
        stale_mail = QueuedMail.objects.get(pk=invitation.mail_id)
        late_user = invitation.user
        submission.remove_speaker(late_user)
        assert not QueuedMail.objects.filter(pk=stale_mail.pk).exists()
        djmail.outbox = []
        with pytest.raises(SendMailException):
            stale_mail.send()
        assert djmail.outbox == []
        assert not QueuedMail.objects.filter(pk=stale_mail.pk).exists()

    # Concurrent withdrawal detected after locking in add_speaker raises SubmissionError.
    with scope(event=event):
        submission.refresh_from_db()
        Submission.all_objects.filter(pk=submission.pk).update(state=SubmissionStates.WITHDRAWN)
        with pytest.raises(SubmissionError):
            submission.add_speaker(email='afterwithdraw@example.com', name='After Withdraw')
        submission.refresh_from_db()
        assert not submission.speakers.filter(email='afterwithdraw@example.com').exists()


@pytest.mark.django_db
def test_remove_speaker_still_clears_schedule_caches_if_featured_invalidation_fails(
    event, user, confirmed_submission_factory, monkeypatch
):
    second_speaker = User.objects.create_user(
        email='cospeaker5@example.com',
        password='testpass123',
        fullname='Fifth Speaker',
        locale='en',
    )
    submission = confirmed_submission_factory(extra_speakers=[second_speaker])
    schedule_calls = []

    def fail_featured(*args, **kwargs):
        raise RedisError('featured cache down')

    def record_schedule_clear(evt, *, submission=None, speaker=None):
        schedule_calls.append((evt.pk, getattr(submission, 'code', None), getattr(speaker, 'code', None)))

    monkeypatch.setattr(
        'eventyay.agenda.views.utils.clear_featured_speakers_without_active_submissions',
        fail_featured,
    )
    monkeypatch.setattr('eventyay.agenda.views.utils.clear_schedule_caches', record_schedule_clear)

    with scope(event=event):
        submission.remove_speaker(user)

    assert len(schedule_calls) == 2
    assert (event.pk, None, user.code) in schedule_calls
    assert (event.pk, submission.code, None) in schedule_calls
