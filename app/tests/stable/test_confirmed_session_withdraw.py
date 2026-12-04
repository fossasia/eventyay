import datetime as dt

import pytest
from django.core import mail as djmail
from django.utils.timezone import now
from django_scopes import scope

from eventyay.base.models import (
    QueuedMail,
    Submission,
    SubmissionStates,
    SubmissionType,
    User,
)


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
def test_withdraw_confirmation_page_single_and_multi_speaker(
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
        publish_schedule=True,
    )

    client.force_login(user)
    response = client.get(submission.urls.withdraw)
    assert response.status_code == 200
    content = response.content.decode()
    assert submission.title in content
    assert 'Test Room' in content
    assert 'You will be removed from this session. It stays in the program with Co Speaker.' in content
    assert 'name="reason"' in content


@pytest.mark.django_db
def test_single_speaker_withdraw_confirmed_session_published_schedule(
    client, event, user, confirmed_submission_factory
):
    submission = confirmed_submission_factory(scheduled=True, publish_schedule=True)
    djmail.outbox = []

    client.force_login(user)
    response = client.post(
        submission.urls.withdraw,
        data={'reason': 'Travel issue'},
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
    assert 'Travel issue' in orga_mail.body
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
