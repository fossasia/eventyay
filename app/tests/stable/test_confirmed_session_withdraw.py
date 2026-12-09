from datetime import timedelta

import pytest
from django.contrib.auth import get_user_model
from django.core import mail
from django.utils import timezone
from django_scopes import scope

from eventyay.base.models import QueuedMail, Submission, SubmissionStates, SubmissionType, TalkSlot


User = get_user_model()


def _setup_confirmed_session(event, speakers, *, room=None, publish=False, title='Confirmed Talk'):
    with scope(event=event):
        stype = SubmissionType.objects.create(event=event, name='Talk', default_duration=30)
        submission = Submission.objects.create(
            event=event,
            title=title,
            submission_type=stype,
            state=SubmissionStates.CONFIRMED,
            content_locale=event.locale,
        )
        for speaker in speakers:
            submission.speakers.add(speaker)
        if room is not None:
            now = timezone.now()
            TalkSlot.objects.update_or_create(
                submission=submission,
                schedule=event.wip_schedule,
                defaults={
                    'room': room,
                    'start': now,
                    'end': now + timedelta(minutes=30),
                    'is_visible': True,
                },
            )
            if publish:
                event.release_schedule('v1')
    return submission


@pytest.mark.django_db
def test_confirmed_session_page_shows_withdraw_section_and_no_deadline(event, user, client):
    event.cfp.deadline = timezone.now() - timedelta(days=10)
    event.cfp.save(update_fields=['deadline'])
    submission = _setup_confirmed_session(event, [user])

    client.force_login(user)
    response = client.get(submission.urls.user_base)
    assert response.status_code == 200
    content = response.content.decode()
    assert 'Withdraw from this session' in content
    assert 'If you can no longer give this session, you can withdraw here. The organizers will be informed.' in content
    assert submission.urls.withdraw in content


@pytest.mark.django_db
def test_single_speaker_withdraw_confirmed_published_session_emails_orga_and_speaker(event, team, user, room, client):
    orga_user = User.objects.create_user(email='orga@example.com', password='secret', fullname='Event Orga')
    with scope(event=event):
        team.members.add(orga_user)
        team.members.remove(user)
    event.talks_published = True
    event.save(update_fields=['talks_published'])
    submission = _setup_confirmed_session(event, [user], room=room, publish=True, title='Published Keynote')

    client.force_login(user)

    # Confirmation page shows title and slot details
    confirm_page = client.get(submission.urls.withdraw)
    assert confirm_page.status_code == 200
    confirm_html = confirm_page.content.decode()
    assert 'Published Keynote' in confirm_html
    assert str(room.name) in confirm_html
    assert 'Do you really want to withdraw from this session?' in confirm_html

    mail.outbox.clear()
    response = client.post(submission.urls.withdraw, {'reason': 'Travel conflict'})
    assert response.status_code == 302

    with scope(event=event):
        submission.refresh_from_db()
        assert submission.state == SubmissionStates.WITHDRAWN

    orga_mails = [m for m in mail.outbox if 'orga@example.com' in m.to]
    speaker_mails = [m for m in mail.outbox if user.email in m.to]
    assert len(orga_mails) == 1
    assert len(speaker_mails) == 1
    assert speaker_mails[0].to == [user.email]

    orga_body = orga_mails[0].body
    assert 'Published Keynote' in orga_body
    assert user.get_display_name() in orga_body
    assert str(room.name) in orga_body
    assert 'Travel conflict' in orga_body
    assert submission.orga_urls.edit.full() in orga_body
    assert (
        'This session is in the published schedule. '
        'Release a new schedule version to bring the public schedule up to date.'
    ) in orga_body

    assert 'Published Keynote' in speaker_mails[0].body


@pytest.mark.django_db
def test_multi_speaker_withdraw_removes_only_withdrawing_speaker(event, team, user, room, client):
    co_speaker = User.objects.create_user(email='cospeaker@example.com', password='secret', fullname='Co Speaker')
    orga_user = User.objects.create_user(email='orga2@example.com', password='secret', fullname='Event Orga')
    with scope(event=event):
        team.members.add(orga_user)
        team.members.remove(user)
    submission = _setup_confirmed_session(event, [user, co_speaker], room=room, publish=False, title='Panel Session')

    client.force_login(user)

    confirm_page = client.get(submission.urls.withdraw)
    assert confirm_page.status_code == 200
    assert 'You will be removed from this session. It stays in the program with Co Speaker.' in (
        confirm_page.content.decode()
    )

    mail.outbox.clear()
    response = client.post(submission.urls.withdraw, {'reason': 'Schedule clash'})
    assert response.status_code == 302

    with scope(event=event):
        submission.refresh_from_db()
        assert submission.state == SubmissionStates.CONFIRMED
        remaining = list(submission.speakers.all())
        assert remaining == [co_speaker]

    orga_mails = [m for m in mail.outbox if 'orga2@example.com' in m.to]
    speaker_mails = [m for m in mail.outbox if user.email in m.to]
    assert len(orga_mails) == 1
    assert len(speaker_mails) == 1
    assert speaker_mails[0].to == [user.email]

    orga_body = orga_mails[0].body
    assert 'Panel Session' in orga_body
    assert user.get_display_name() in orga_body
    assert 'Co Speaker' in orga_body
    assert str(room.name) in orga_body
    assert 'Schedule clash' in orga_body
    assert 'This session is in the published schedule.' not in orga_body
    assert 'Co Speaker' in speaker_mails[0].body


@pytest.mark.django_db
def test_confirmed_withdraw_long_title_truncates_speaker_mail_subject(event, team, user, client):
    orga_user = User.objects.create_user(email='orga3@example.com', password='secret', fullname='Event Orga')
    with scope(event=event):
        team.members.add(orga_user)
        team.members.remove(user)

    long_title = 'X' * 195
    submission = _setup_confirmed_session(event, [user], room=None, publish=False, title=long_title)
    client.force_login(user)
    mail.outbox.clear()

    response = client.post(submission.urls.withdraw, {'reason': ''})
    assert response.status_code == 302

    speaker_mails = [m for m in mail.outbox if user.email in m.to]
    orga_mails = [m for m in mail.outbox if 'orga3@example.com' in m.to]
    assert len(speaker_mails) == 1
    assert len(orga_mails) == 1
    assert speaker_mails[0].to == [user.email]
    assert len(speaker_mails[0].subject) <= 200
    assert long_title in speaker_mails[0].body
    assert long_title in orga_mails[0].body
    with scope(event=event):
        queued = QueuedMail.objects.get(event=event, to_users=user)
        assert queued.scheduled_at is not None


@pytest.mark.django_db
def test_confirmed_withdraw_stale_speaker_under_lock_does_not_duplicate(event, team, user, client, monkeypatch):
    co_speaker = User.objects.create_user(email='cospeaker2@example.com', password='secret', fullname='Co Speaker')
    orga_user = User.objects.create_user(email='orga4@example.com', password='secret', fullname='Event Orga')
    with scope(event=event):
        team.members.add(orga_user)
        team.members.remove(user)
    submission = _setup_confirmed_session(event, [user, co_speaker], room=None, publish=False, title='Race Test Talk')

    original_has_perm = User.has_perm

    def has_perm_with_concurrent_removal(self, perm, obj=None):
        allowed = original_has_perm(self, perm, obj=obj)
        if allowed and perm == 'base.withdraw_submission' and getattr(obj, 'pk', None) == submission.pk:
            with scope(event=event):
                submission.speakers.remove(user)
        return allowed

    monkeypatch.setattr(User, 'has_perm', has_perm_with_concurrent_removal)
    client.force_login(user)
    mail.outbox.clear()

    response = client.post(submission.urls.withdraw, {'reason': 'Duplicate submit'})
    assert response.status_code == 302
    assert mail.outbox == []

    with scope(event=event):
        submission.refresh_from_db()
        assert submission.state == SubmissionStates.CONFIRMED
        assert list(submission.speakers.all()) == [co_speaker]


@pytest.mark.django_db
def test_withdraw_stale_speaker_when_concurrently_moved_to_accepted_blocks_withdraw(
    event, team, user, client, monkeypatch
):
    co_speaker = User.objects.create_user(email='cospeaker3@example.com', password='secret', fullname='Co Speaker')
    orga_user = User.objects.create_user(email='orga5@example.com', password='secret', fullname='Event Orga')
    with scope(event=event):
        team.members.add(orga_user)
        team.members.remove(user)
    submission = _setup_confirmed_session(event, [user, co_speaker], room=None, publish=False, title='State Race Talk')

    original_has_perm = User.has_perm

    def has_perm_with_state_and_speaker_change(self, perm, obj=None):
        allowed = original_has_perm(self, perm, obj=obj)
        if allowed and perm == 'base.withdraw_submission' and getattr(obj, 'pk', None) == submission.pk:
            with scope(event=event):
                submission.speakers.remove(user)
                submission.state = SubmissionStates.ACCEPTED
                submission.save(update_fields=['state'])
        return allowed

    monkeypatch.setattr(User, 'has_perm', has_perm_with_state_and_speaker_change)
    client.force_login(user)
    mail.outbox.clear()

    response = client.post(submission.urls.withdraw, {'reason': 'Stale withdraw'})
    assert response.status_code == 302
    assert mail.outbox == []

    with scope(event=event):
        submission.refresh_from_db()
        assert submission.state == SubmissionStates.ACCEPTED
        assert list(submission.speakers.all()) == [co_speaker]
