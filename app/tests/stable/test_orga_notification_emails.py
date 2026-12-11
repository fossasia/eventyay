"""Organizer notification recipients match new-proposal mail resolution (#8000)."""

from unittest.mock import MagicMock, patch

import pytest
from kombu.exceptions import OperationalError as KombuOperationalError
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils.timezone import now
from django_scopes import scope

from eventyay.base.models import ActivityLog, QueuedMail, Submission, SubmissionStates, SubmissionType, Team, User
from eventyay.base.models.mail import MailTemplateRoles
from eventyay.common.exceptions import SendMailException
from eventyay.common.signals import process_scheduled_emails
from eventyay.event.services import task_periodic_event_services
from eventyay.event.stages import _build_stage_check_cache


@pytest.mark.django_db
def test_orga_notification_emails_use_team_members(event, team, user):
    event.email = None
    event.save(update_fields=['email'])

    assert event.get_orga_notification_emails() == [user.email]


@pytest.mark.django_db
def test_orga_notification_emails_fallback_when_no_team_members(event, organizer):
    event.email = None
    event.save(update_fields=['email'])
    Team.objects.filter(organizer=organizer).delete()

    event.settings.mail_reply_to = ''
    event.settings.mail_from = 'from@example.com'
    organizer.settings.set('contact_mail', 'contact@example.com')

    assert event.get_orga_notification_emails() == ['contact@example.com']

    organizer.settings.set('contact_mail', '')
    event.settings.mail_reply_to = 'reply@example.com'
    assert event.get_orga_notification_emails() == ['reply@example.com']

    event.settings.mail_reply_to = ''
    assert event.get_orga_notification_emails() == ['from@example.com']


@pytest.mark.django_db
def test_orga_notification_emails_ignore_legacy_event_email(event, organizer):
    event.email = 'legacy@example.com'
    event.save(update_fields=['email'])
    Team.objects.filter(organizer=organizer).delete()
    event.settings.mail_reply_to = ''
    event.settings.mail_from = ''
    organizer.settings.set('contact_mail', '')

    # Same as new-proposal organizer mail: event.email alone is not used.
    assert event.get_orga_notification_emails() == []


@pytest.mark.django_db
def test_send_orga_mail_uses_team_recipients_not_event_email(event, team, user):
    event.email = None
    event.save(update_fields=['email'])

    with patch('eventyay.base.models.QueuedMail') as queued_mail_cls:
        instance = MagicMock()
        queued_mail_cls.return_value = instance
        event.send_orga_mail('Hi {title}', title='Withdrawn talk')

        assert queued_mail_cls.call_count == 1
        kwargs = queued_mail_cls.call_args.kwargs
        assert kwargs['to'] == user.email
        assert kwargs['subject'] == 'Hi Withdrawn talk'
        assert 'Withdrawn talk' in kwargs['text']
        assert kwargs['subject'] != 'News from your content system'
        instance.save.assert_called_once()
        instance.send.assert_called_once()


@pytest.mark.django_db
def test_send_orga_mail_continues_after_recipient_failure(event, team, user):
    other = User.objects.create_user(
        email='other-orga@example.com',
        password='testpass123',
        fullname='Other Orga',
        locale='en',
    )
    team.members.add(other)
    event.email = None
    event.save(update_fields=['email'])

    sends = []

    def send_side_effect():
        sends.append(True)
        if len(sends) == 1:
            raise SendMailException('boom')

    with patch('eventyay.base.models.QueuedMail') as queued_mail_cls:
        instance = MagicMock()
        instance.send.side_effect = send_side_effect
        queued_mail_cls.return_value = instance
        event.send_orga_mail('Hi')
        assert queued_mail_cls.call_count == 2
        assert instance.save.call_count == 2
        assert instance.send.call_count == 2


@pytest.mark.django_db
def test_send_orga_mail_persists_when_broker_rejects(event, team, user):
    event.email = None
    event.save(update_fields=['email'])

    with (
        scope(event=event),
        patch(
            'eventyay.common.mail.mail_send_task.apply_async',
            side_effect=OSError('broker down'),
        ) as apply_async,
    ):
        event.send_orga_mail('Hi durable')
        apply_async.assert_called_once()

    with scope(event=event):
        mail = QueuedMail.objects.get(event=event, to=user.email)
        assert mail.sent is None
        assert mail.scheduled_at is not None
        assert 'Hi durable' in mail.text

    with patch('eventyay.common.mail.mail_send_task.apply_async') as apply_async:
        process_scheduled_emails(sender=None)
        apply_async.assert_called_once()

    with scope(event=event):
        mail.refresh_from_db()
        assert mail.sent is not None


@pytest.mark.django_db
def test_deliver_orga_mails_catches_transport_errors_and_propagates_unexpected(event, team, user):
    mail = MagicMock(pk=1, to=user.email)
    mail.send.side_effect = KombuOperationalError('broker down')
    event.deliver_orga_mails([mail])

    unexpected = MagicMock(pk=2, to=user.email)
    unexpected.send.side_effect = RuntimeError('bug')
    with pytest.raises(RuntimeError, match='bug'):
        event.deliver_orga_mails([unexpected])


@pytest.mark.django_db
def test_periodic_event_services_does_not_mark_sent_without_recipients(event, organizer):
    event.email = None
    event.save(update_fields=['email'])
    Team.objects.filter(organizer=organizer).delete()
    event.settings.mail_reply_to = ''
    event.settings.mail_from = ''
    organizer.settings.set('contact_mail', '')

    with scope(event=event):
        ActivityLog.objects.create(event=event, content_object=event, action_type='test')

    task_periodic_event_services(event.slug)
    event = event.__class__.objects.get(pk=event.pk)
    assert not event.settings.sent_mail_event_created

    organizer.settings.set('contact_mail', 'orga@example.com')
    task_periodic_event_services(event.slug)
    event = event.__class__.objects.get(pk=event.pk)
    assert event.settings.sent_mail_event_created
    with scope(event=event):
        queued = QueuedMail.objects.get(event=event, to='orga@example.com', sent__isnull=False)
        assert queued.is_system_notice is True
        assert queued.template.role == MailTemplateRoles.EVENT_CREATED
        assert 'News from your content system' not in queued.subject


@pytest.mark.django_db
def test_create_orga_mails_derives_subject_from_first_line(event, team, user):
    event.email = None
    event.save(update_fields=['email'])

    mails = event.create_orga_mails('Notice about {title}', title='Queued proposal')
    assert len(mails) == 1
    assert mails[0].subject == 'Notice about Queued proposal'
    assert mails[0].is_system_notice is True
    assert 'News from your content system' not in mails[0].subject


@pytest.mark.django_db
def test_stage_has_sent_mails_excludes_orga_system_notices(event, team, user):
    event.send_orga_mail('System notice')
    assert _build_stage_check_cache(event)['has_sent_mails'] is False

    with scope(event=event):
        speaker_mail = QueuedMail.objects.create(
            event=event,
            subject='Speaker update',
            text='Hello speaker',
            sent=now(),
        )
        speaker_mail.to_users.add(user)

    assert _build_stage_check_cache(event)['has_sent_mails'] is True


@pytest.mark.django_db
def test_send_orga_mail_skips_when_no_recipients(event, organizer):
    event.email = 'legacy@example.com'
    event.save(update_fields=['email'])
    Team.objects.filter(organizer=organizer).delete()
    event.settings.mail_reply_to = ''
    event.settings.mail_from = ''
    organizer.settings.set('contact_mail', '')

    with patch('eventyay.base.models.QueuedMail') as queued_mail_cls:
        event.send_orga_mail('Should not send')
        queued_mail_cls.assert_not_called()


@pytest.mark.django_db
def test_accepted_withdraw_persists_and_delivers_orga_notice(event, team, user, client):
    with scope(event=event):
        stype = SubmissionType.objects.create(event=event, name='Talk', default_duration=30)
        submission = Submission.objects.create(
            event=event,
            title='Accepted then withdrawn',
            submission_type=stype,
            state=SubmissionStates.ACCEPTED,
            content_locale=event.locale,
        )
        submission.speakers.add(user)

    client.force_login(user)
    url = f'/{event.organizer.slug}/{event.slug}/me/submissions/{submission.code}/withdraw'

    # Persist for real inside the withdraw transaction; stub only delivery.
    with (
        CaptureQueriesContext(connection) as queries,
        patch('eventyay.base.models.event.Event.deliver_orga_mails') as deliver_mock,
    ):
        response = client.post(url)
        assert response.status_code == 302
        assert deliver_mock.called

    select_for_update_sql = [
        query['sql'] for query in queries if 'FOR UPDATE' in query['sql'] and 'base_submission' in query['sql']
    ]
    assert any('FOR UPDATE OF' in sql for sql in select_for_update_sql)

    with scope(event=event):
        submission.refresh_from_db()
        assert submission.state == SubmissionStates.WITHDRAWN
        assert QueuedMail.objects.filter(event=event, to=user.email, sent__isnull=True).exists()


@pytest.mark.django_db
def test_rejected_withdraw_attempt_does_not_notify(event, team, user, client):
    with scope(event=event):
        stype = SubmissionType.objects.create(event=event, name='Talk', default_duration=30)
        submission = Submission.objects.create(
            event=event,
            title='Rejected talk',
            submission_type=stype,
            state=SubmissionStates.REJECTED,
            content_locale=event.locale,
        )
        submission.speakers.add(user)

    client.force_login(user)
    url = f'/{event.organizer.slug}/{event.slug}/me/submissions/{submission.code}/withdraw'

    with (
        patch('eventyay.base.models.event.Event.create_orga_mails') as create_mock,
        patch('eventyay.base.models.event.Event.deliver_orga_mails') as deliver_mock,
    ):
        response = client.post(url)
        assert response.status_code == 302
        create_mock.assert_not_called()
        deliver_mock.assert_not_called()

    with scope(event=event):
        submission.refresh_from_db()
        assert submission.state == SubmissionStates.REJECTED


@pytest.mark.django_db
def test_withdraw_of_already_withdrawn_does_not_renotify(event, team, user, client):
    with scope(event=event):
        stype = SubmissionType.objects.create(event=event, name='Talk', default_duration=30)
        submission = Submission.objects.create(
            event=event,
            title='Already withdrawn',
            submission_type=stype,
            state=SubmissionStates.WITHDRAWN,
            content_locale=event.locale,
        )
        submission.speakers.add(user)

    client.force_login(user)
    url = f'/{event.organizer.slug}/{event.slug}/me/submissions/{submission.code}/withdraw'

    with (
        patch('eventyay.base.models.event.Event.create_orga_mails') as create_mock,
        patch('eventyay.base.models.event.Event.deliver_orga_mails') as deliver_mock,
    ):
        # Permission may fail for withdrawn; either way no accepted→withdraw notice.
        client.post(url)
        create_mock.assert_not_called()
        deliver_mock.assert_not_called()
