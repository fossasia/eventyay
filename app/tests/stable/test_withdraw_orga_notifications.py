"""Organizer withdraw notices and system-mail visibility (#8208)."""

import re

import pytest
from django.contrib.auth import get_user_model
from django.core import mail
from django.utils.timezone import now
from django_scopes import scope

from eventyay.base.models import QueuedMail, Submission, SubmissionStates, SubmissionType
from eventyay.base.models.mail import MailTemplateRoles
from eventyay.event.stages import _build_stage_check_cache


User = get_user_model()


def _submission(event, user, *, state, title='Talk title'):
    with scope(event=event):
        stype = SubmissionType.objects.create(event=event, name='Talk', default_duration=30)
        submission = Submission.objects.create(
            event=event,
            title=title,
            submission_type=stype,
            state=state,
            content_locale=event.locale,
        )
        submission.speakers.add(user)
        return submission


def _assert_session_link_is_overview(message, submission):
    """The organizer withdrawal notice links to the submission overview, not a sub-page."""
    overview_full = submission.orga_urls.base.full()
    overview_url = re.escape(overview_full)
    # Plain-text part: the overview URL must appear as a complete URL, so sub-pages
    # such as .../edit or .../speakers/ cannot satisfy the check.
    assert re.search(overview_url + r'(?![\w/-])', message.body), message.body
    assert submission.orga_urls.edit.full() not in message.body
    # HTML part: when the email renderer auto-links the URL into an anchor, verify the
    # anchor href points to the exact overview URL rather than a sub-page. Hosts without
    # a known TLD (such as localhost in CI) leave the URL as plain text.
    html = next(content for content, mimetype in message.alternatives if mimetype == 'text/html')
    anchors = re.findall(
        r'<a\b[^>]*\bhref=["\']([^"\']+)["\'][^>]*>(.*?)</a>',
        html,
        flags=re.IGNORECASE | re.DOTALL,
    )
    submission_anchors = [(href, body) for href, body in anchors if overview_full in href or overview_full in body]
    if submission_anchors:
        assert all(href == overview_full for href, _ in submission_anchors), submission_anchors
    else:
        assert re.search(overview_url + r'(?![\w/-])', html), html
    assert submission.orga_urls.edit.full() not in html


@pytest.mark.django_db
@pytest.mark.parametrize(
    'state',
    [SubmissionStates.SUBMITTED, SubmissionStates.ACCEPTED, SubmissionStates.CONFIRMED],
)
def test_withdraw_creates_orga_notice_for_each_state(event, team, user, client, state):
    orga_user = User.objects.create_user(email='orga-withdraw@example.com', password='secret', fullname='Orga')
    with scope(event=event):
        team.members.add(orga_user)
        team.members.remove(user)
    submission = _submission(event, user, state=state, title=f'Withdraw {state}')

    client.force_login(user)
    mail.outbox.clear()
    response = client.post(submission.urls.withdraw)
    assert response.status_code == 302

    orga_messages = [m for m in mail.outbox if 'orga-withdraw@example.com' in m.to]
    assert len(orga_messages) == 1
    assert f'Withdraw {state}' in orga_messages[0].subject
    _assert_session_link_is_overview(orga_messages[0], submission)

    with scope(event=event):
        queued = QueuedMail.objects.get(event=event, to='orga-withdraw@example.com')
        assert queued.is_system_notice is True
        assert queued.template.role == MailTemplateRoles.SUBMISSION_WITHDRAWN


@pytest.mark.django_db
def test_accepted_withdraw_includes_session_link_without_schedule_paragraph(event, team, user, client):
    orga_user = User.objects.create_user(email='orga-links@example.com', password='secret', fullname='Orga')
    with scope(event=event):
        team.members.add(orga_user)
        team.members.remove(user)
    submission = _submission(event, user, state=SubmissionStates.ACCEPTED, title='Link check talk')

    client.force_login(user)
    mail.outbox.clear()
    client.post(submission.urls.withdraw)

    message = [m for m in mail.outbox if 'orga-links@example.com' in m.to][0]
    body = message.body
    _assert_session_link_is_overview(message, submission)
    assert 'If this session was in the public schedule' not in body


@pytest.mark.django_db
def test_withdraw_orga_mail_uses_edited_template(event, team, user, client):
    orga_user = User.objects.create_user(email='orga-edit@example.com', password='secret', fullname='Orga')
    with scope(event=event):
        team.members.add(orga_user)
        team.members.remove(user)
    submission = _submission(event, user, state=SubmissionStates.ACCEPTED, title='Edited template talk')
    template = event.get_mail_template(MailTemplateRoles.SUBMISSION_WITHDRAWN)
    with scope(event=event):
        template.text.data[event.locale] = 'CUSTOM BODY {session_link}'
        template.save(update_fields=['text'])

    client.force_login(user)
    mail.outbox.clear()
    client.post(submission.urls.withdraw)

    orga_messages = [m for m in mail.outbox if 'orga-edit@example.com' in m.to]
    assert len(orga_messages) == 1
    assert 'CUSTOM BODY' in orga_messages[0].body
    _assert_session_link_is_overview(orga_messages[0], submission)


@pytest.mark.django_db
def test_withdraw_schedule_paragraph_only_when_published(event, team, user, room, client):
    from datetime import timedelta

    from django.utils import timezone

    from eventyay.base.models import TalkSlot

    orga_user = User.objects.create_user(email='orga-sched@example.com', password='secret', fullname='Orga')
    with scope(event=event):
        team.members.add(orga_user)
        team.members.remove(user)
    submission = _submission(event, user, state=SubmissionStates.CONFIRMED, title='Scheduled talk')
    start = timezone.now()
    with scope(event=event):
        TalkSlot.objects.update_or_create(
            submission=submission,
            schedule=event.wip_schedule,
            defaults={'room': room, 'start': start, 'end': start + timedelta(minutes=30), 'is_visible': True},
        )
        event.release_schedule('v1')

    client.force_login(user)
    mail.outbox.clear()
    client.post(submission.urls.withdraw)

    body = [m for m in mail.outbox if 'orga-sched@example.com' in m.to][0].body
    assert event.orga_urls.schedule.full() in body
    assert 'If this session was in the public schedule' in body


@pytest.mark.django_db
def test_lifecycle_orga_notice_uses_template_subject(event, team, user):
    mails = event.send_orga_notice_from_template(MailTemplateRoles.EVENT_CREATED)
    assert mails
    assert mails[0].is_system_notice is True
    assert 'News from your content system' not in mails[0].subject
    assert mails[0].template.role == MailTemplateRoles.EVENT_CREATED


@pytest.mark.django_db
def test_system_notices_hidden_from_sent_and_outbox_lists(event, team, user, organizer_client):
    team.can_change_submissions = True
    team.save(update_fields=['can_change_submissions'])
    event.send_orga_notice_from_template(MailTemplateRoles.EVENT_CREATED)
    with scope(event=event):
        unsent_notice = QueuedMail.objects.create(
            event=event,
            subject='Unsent System Notice',
            text='Stored when mail server down',
            to=user.email,
            is_system_notice=True,
        )
        speaker_mail = QueuedMail.objects.create(
            event=event,
            subject='Speaker update',
            text='Hello speaker',
            sent=now(),
            is_system_notice=False,
        )
        speaker_mail.to_users.add(user)
        unsent_speaker = QueuedMail.objects.create(
            event=event,
            subject='Speaker outbox mail',
            text='Pending speaker mail',
            is_system_notice=False,
        )
        unsent_speaker.to_users.add(user)

        assert event.queued_mails.filter(is_system_notice=True).exists()
        assert event.pending_mails == 1

    outbox_resp = organizer_client.get(event.orga_urls.outbox)
    assert outbox_resp.status_code == 200
    assert unsent_notice.subject not in outbox_resp.text
    assert unsent_speaker.subject in outbox_resp.text

    sent_resp = organizer_client.get(event.orga_urls.sent_mails)
    assert sent_resp.status_code == 200
    assert 'Your event dashboard is ready' not in sent_resp.text
    assert speaker_mail.subject in sent_resp.text

    assert _build_stage_check_cache(event)['has_sent_mails'] is True


@pytest.mark.django_db
def test_orga_mail_templates_list_shows_and_saves_withdraw_template(event, team, organizer_client):
    team.can_change_submissions = True
    team.save(update_fields=['can_change_submissions'])
    response = organizer_client.get(event.orga_urls.mail_templates)
    assert response.status_code == 200
    assert 'Talk withdrawn: {title}' in response.text

    template = event.get_mail_template(MailTemplateRoles.SUBMISSION_WITHDRAWN)
    edit_resp = organizer_client.post(
        template.urls.edit,
        follow=True,
        data={
            'subject_0': 'Edited withdraw: {title}',
            'text_0': '<p>{speaker} withdrew from {title}: {session_link}</p>',
        },
    )
    assert edit_resp.status_code == 200
    with scope(event=event):
        template.refresh_from_db()
        assert 'Edited withdraw: {title}' in str(template.subject)
