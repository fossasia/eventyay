"""Organizer notification recipients match new-proposal mail resolution (#8000)."""

from datetime import timedelta
from unittest.mock import MagicMock, patch

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils.timezone import now
from django_scopes import scope
from kombu.exceptions import OperationalError as KombuOperationalError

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
def test_create_orga_notice_mails_uses_team_recipients_not_event_email(event, team, user):
    event.email = None
    event.save(update_fields=['email'])

    mails = event.create_orga_notice_mails(MailTemplateRoles.EVENT_CREATED)
    assert len(mails) == 1
    assert mails[0].to == user.email
    assert mails[0].is_system_notice is True
    assert mails[0].template.role == MailTemplateRoles.EVENT_CREATED
    assert 'News from your content system' not in mails[0].subject


@pytest.mark.django_db
def test_send_orga_notice_delivers_to_all_team_recipients(event, team, user):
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

    mail1 = MagicMock(pk=1, to=user.email)
    mail2 = MagicMock(pk=2, to=other.email)
    mail1.send.side_effect = send_side_effect
    mail2.send = MagicMock()

    event.deliver_orga_mails([mail1, mail2])
    mail1.send.assert_called_once()
    mail2.send.assert_called_once()


@pytest.mark.django_db
def test_send_orga_notice_persists_when_broker_rejects(event, team, user):
    event.email = None
    event.save(update_fields=['email'])

    with (
        scope(event=event),
        patch(
            'eventyay.common.mail.mail_send_task.apply_async',
            side_effect=OSError('broker down'),
        ) as apply_async,
    ):
        event.send_orga_notice_from_template(MailTemplateRoles.EVENT_CREATED)
        apply_async.assert_called_once()

    with scope(event=event):
        mail = QueuedMail.objects.get(event=event, to=user.email)
        assert mail.sent is None
        assert mail.scheduled_at is not None
        assert mail.template.role == MailTemplateRoles.EVENT_CREATED
        assert mail.is_system_notice is True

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
@pytest.mark.parametrize(
    ('age', 'should_send'),
    [
        (timedelta(seconds=-1), False),
        (timedelta(0), True),
        (timedelta(days=1), True),
        (timedelta(days=1, seconds=1), False),
    ],
)
def test_event_created_notice_uses_earliest_log(event, team, age, should_send):
    with scope(event=event):
        recent = event.log_entries.create(content_object=event, action_type='updated')
        earlier = event.log_entries.create(content_object=event, action_type='created')
        created_at = recent.timestamp - timedelta(hours=1)
        event.log_entries.filter(pk=earlier.pk).update(timestamp=created_at)

        with patch('eventyay.event.services.now', return_value=created_at + age):
            task_periodic_event_services(event.slug)

        notices = QueuedMail.objects.filter(event=event, template__role=MailTemplateRoles.EVENT_CREATED)
        assert notices.exists() == should_send


@pytest.mark.django_db
def test_sent_event_created_notice_skips_log_and_allows_other_notices(event, team):
    with scope(event=event):
        event.settings.sent_mail_event_created = True
        event.log_entries.create(content_object=event, action_type='created')
        event.cfp.deadline = now() - timedelta(hours=1)
        event.cfp.save(update_fields=['deadline'])
        event.date_from = now() - timedelta(days=3)
        event.date_to = now() - timedelta(days=2)
        event.save(update_fields=['date_from', 'date_to'])
        schedule = event.schedules.create(version='v1', published=event.date_from)
        schedule.talks.create(is_visible=True)

        with CaptureQueriesContext(connection) as queries:
            task_periodic_event_services(event.slug)

        assert not any(f'FROM "{ActivityLog._meta.db_table}"' in query['sql'] for query in queries)
        roles = QueuedMail.objects.filter(event=event).values_list('template__role', flat=True)
        assert sorted(roles) == [MailTemplateRoles.CFP_CLOSED, MailTemplateRoles.EVENT_OVER]


@pytest.mark.django_db
def test_stage_has_sent_mails_excludes_orga_system_notices(event, team, user):
    event.send_orga_notice_from_template(MailTemplateRoles.EVENT_CREATED)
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
def test_send_orga_notice_skips_when_no_recipients(event, organizer):
    event.email = 'legacy@example.com'
    event.save(update_fields=['email'])
    Team.objects.filter(organizer=organizer).delete()
    event.settings.mail_reply_to = ''
    event.settings.mail_from = ''
    organizer.settings.set('contact_mail', '')

    with patch('eventyay.base.models.QueuedMail') as queued_mail_cls:
        mails = event.send_orga_notice_from_template(MailTemplateRoles.EVENT_CREATED)
        assert mails == []
        queued_mail_cls.assert_not_called()


@pytest.mark.django_db
def test_accepted_withdraw_persists_and_delivers_orga_notice(event, team, user, client):
    with scope(event=event):
        user.fullname = 'Ana Account'
        user.save(update_fields=['fullname'])
        profile, _created = user.profiles.get_or_create(event=event)
        profile.display_name = 'Ana at B'
        profile.save(update_fields=['display_name'])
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
        notice = QueuedMail.objects.filter(
            event=event,
            to=user.email,
            template__role=MailTemplateRoles.SUBMISSION_WITHDRAWN,
            sent__isnull=True,
        ).get()
        assert 'Ana at B' in notice.text
        assert 'Ana Account' not in notice.text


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
        patch('eventyay.base.models.event.Event.create_orga_notice_mails') as create_mock,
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
        patch('eventyay.base.models.event.Event.create_orga_notice_mails') as create_mock,
        patch('eventyay.base.models.event.Event.deliver_orga_mails') as deliver_mock,
    ):
        # Permission may fail for withdrawn; either way no accepted→withdraw notice.
        client.post(url)
        create_mock.assert_not_called()
        deliver_mock.assert_not_called()


@pytest.mark.django_db
def test_event_created_orga_notice_renders_count_placeholders(event, team, user):
    template = event.get_mail_template(MailTemplateRoles.EVENT_CREATED)
    with scope(event=event):
        template.text.data[event.locale] = (
            'Counts: {submission_count}/{talk_count}/{review_count}/{schedule_count}/{mail_count}'
        )
        template.save(update_fields=['text'])
        # A recent creation log makes the periodic task enqueue the organizer notice.
        event.log_entries.create(content_object=event, action_type='created')
        stype = SubmissionType.objects.create(event=event, name='Talk', default_duration=30)
        Submission.objects.create(
            event=event, title='A sample proposal', submission_type=stype, state=SubmissionStates.SUBMITTED
        )
        expected = event._orga_notice_stats_context()
        assert expected['submission_count'] > 0

    task_periodic_event_services(event.slug)
    event = event.__class__.objects.get(pk=event.pk)
    assert event.settings.sent_mail_event_created
    with scope(event=event):
        queued = QueuedMail.objects.get(event=event, template__role=MailTemplateRoles.EVENT_CREATED)
    assert queued.to == user.email
    assert queued.text == 'Counts: {}/{}/{}/{}/{}'.format(
        expected['submission_count'],
        expected['talk_count'],
        expected['review_count'],
        expected['schedule_count'],
        expected['mail_count'],
    )
