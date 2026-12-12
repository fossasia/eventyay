"""Organizer notification recipients match new-proposal mail resolution (#8000)."""

import importlib
from datetime import timedelta
from unittest.mock import MagicMock, patch

import pytest
from django.apps import apps
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils.timezone import localtime, now
from django.utils.translation import override
from django_scopes import scope
from freezegun import freeze_time
from i18nfield.strings import LazyI18nString
from kombu.exceptions import OperationalError as KombuOperationalError

from eventyay.base.models import (
    ActivityLog,
    LogEntry,
    QueuedMail,
    Submission,
    SubmissionStates,
    SubmissionType,
    Team,
    User,
)
from eventyay.base.models.mail import MailTemplateRoles
from eventyay.common.exceptions import SendMailException
from eventyay.common.signals import process_scheduled_emails
from eventyay.event.services import task_periodic_event_services
from eventyay.event.stages import _build_stage_check_cache
from eventyay.orga.forms.mails import MailDetailForm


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
def test_stage_has_sent_mails_excludes_orga_system_notices(event, team, user):
    event.send_orga_notice_from_template(MailTemplateRoles.EVENT_CREATED)
    with scope(event=event):
        notice = QueuedMail.objects.get(event=event)
        assert notice.is_system_notice is True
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
def test_stage_has_sent_mails_excludes_orga_system_notices_across_locale_changes(event, team, user):
    en_subject = 'News from your content system'
    de_subject = 'Neuigkeiten aus Ihrem Content-System'
    template = event.get_mail_template(MailTemplateRoles.EVENT_CREATED)
    template.subject = LazyI18nString({'en': en_subject, 'de': de_subject})
    template.save(update_fields=['subject'])

    event.locale = 'en'
    event.save(update_fields=['locale'])

    event.send_orga_notice_from_template(MailTemplateRoles.EVENT_CREATED)
    with scope(event=event):
        en_mail = QueuedMail.objects.get(event=event, locale='en')
        assert en_mail.subject == en_subject
        assert en_mail.is_system_notice is True
    assert _build_stage_check_cache(event)['has_sent_mails'] is False

    event.locale = 'de'
    event.save(update_fields=['locale'])
    assert _build_stage_check_cache(event)['has_sent_mails'] is False

    with override('de'):
        event.send_orga_notice_from_template(MailTemplateRoles.EVENT_CREATED)
    with scope(event=event):
        de_mail = QueuedMail.objects.get(event=event, locale='de')
        assert de_mail.subject == de_subject
        assert de_mail.subject != en_mail.subject
        assert de_mail.is_system_notice is True
    event.locale = 'en'
    event.save(update_fields=['locale'])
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
def test_stage_has_sent_mails_excludes_historical_german_notice_after_backfill(event, user):
    migration = importlib.import_module('eventyay.base.migrations.0110_backfill_queuedmail_system_notices')
    with scope(event=event):
        historical_notice = QueuedMail.objects.create(
            event=event,
            subject='Nachricht von deinem Vortrags-System',
            text='Historical system notice',
            to='orga@example.com',
            locale='de',
            scheduled_at=now(),
            sent=now(),
        )
        manual_mail = QueuedMail.objects.create(
            event=event,
            subject='Nachricht von deinem Vortrags-System',
            text='Manual speaker mail',
            sent=now(),
        )
        manual_mail.to_users.add(user)

    migration.backfill_system_notices(apps, None)

    with scope(event=event):
        historical_notice.refresh_from_db()
        manual_mail.refresh_from_db()
        assert historical_notice.is_system_notice is True
        assert manual_mail.is_system_notice is False

        manual_mail.delete()

    assert _build_stage_check_cache(event)['has_sent_mails'] is False


@pytest.mark.django_db
def test_backfill_system_notices_preserves_manual_raw_address_email(event, user):
    migration = importlib.import_module('eventyay.base.migrations.0110_backfill_queuedmail_system_notices')
    with scope(event=event):
        historical_notice = QueuedMail.objects.create(
            event=event,
            subject='News from your content system',
            text='Historical system notice',
            to='orga@example.com',
            locale='en',
            scheduled_at=now(),
            sent=now(),
        )
        raw_manual_mail = QueuedMail.objects.create(
            event=event,
            subject='News from your content system',
            text='Manual email to external speaker',
            to='speaker@example.com',
            locale=None,
            scheduled_at=None,
            sent=now(),
        )
        logged_manual_mail = QueuedMail.objects.create(
            event=event,
            subject='News from your content system',
            text='Scheduled manual email to external speaker',
            to='speaker2@example.com',
            locale='en',
            scheduled_at=now(),
            sent=now(),
        )
        logged_manual_mail.log_action('eventyay.mail.create', person=user, orga=True)

    migration.backfill_system_notices(apps, None)

    with scope(event=event):
        historical_notice.refresh_from_db()
        raw_manual_mail.refresh_from_db()
        logged_manual_mail.refresh_from_db()
        assert historical_notice.is_system_notice is True
        assert raw_manual_mail.is_system_notice is False
        assert logged_manual_mail.is_system_notice is False

    assert _build_stage_check_cache(event)['has_sent_mails'] is True

    with scope(event=event):
        raw_manual_mail.delete()
        logged_manual_mail.delete()

    assert _build_stage_check_cache(event)['has_sent_mails'] is False


@pytest.mark.django_db
def test_backfill_system_notices_keeps_retried_historical_notice_as_system_notice(event, user):
    migration = importlib.import_module('eventyay.base.migrations.0110_backfill_queuedmail_system_notices')
    with scope(event=event):
        retried_notice = QueuedMail.objects.create(
            event=event,
            subject='News from your content system',
            text='Historical system notice',
            to='orga@example.com',
            locale='en',
            scheduled_at=now(),
            is_system_notice=False,
        )
        with patch('eventyay.common.mail.mail_send_task.apply_async') as apply_async:
            retried_notice.send(requestor=user)
            apply_async.assert_called_once()

        assert LogEntry.objects.filter(
            object_id=retried_notice.pk,
            action_type='eventyay.mail.sent',
            user=user,
        ).exists()

    migration.backfill_system_notices(apps, None)

    with scope(event=event):
        retried_notice.refresh_from_db()
        assert retried_notice.is_system_notice is True

    assert _build_stage_check_cache(event)['has_sent_mails'] is False


@pytest.mark.django_db
def test_copy_to_draft_clears_is_system_notice(event, team, user):
    event.send_orga_notice_from_template(MailTemplateRoles.EVENT_CREATED)

    with scope(event=event):
        notice = QueuedMail.objects.get(event=event)
        assert notice.is_system_notice is True

        draft = notice.copy_to_draft()
        notice.refresh_from_db()
        draft.refresh_from_db()

        assert notice.is_system_notice is True
        assert draft.is_system_notice is False
        assert draft.pk != notice.pk
        assert draft.sent is None


@pytest.mark.django_db
def test_mail_detail_unchanged_automatic_notice_stays_excluded_after_send(event, team, user, client):
    team.can_change_submissions = True
    team.save(update_fields=['can_change_submissions'])
    client.force_login(user)

    [notice] = event.create_orga_notice_mails(MailTemplateRoles.EVENT_CREATED)
    scheduled_local = localtime(notice.scheduled_at)
    initial_text = MailDetailForm(instance=notice).initial['text']

    with patch('eventyay.common.mail.mail_send_task.apply_async') as apply_async:
        response = client.post(
            notice.urls.edit,
            {
                'to': notice.to,
                'subject': notice.subject,
                'text': initial_text,
                'scheduled_at_0': scheduled_local.strftime('%Y-%m-%d'),
                'scheduled_at_1': scheduled_local.strftime('%H:%M:%S'),
                'form': 'send',
            },
        )
        assert response.status_code == 302
        apply_async.assert_called_once()

    with scope(event=event):
        notice.refresh_from_db()
        assert notice.sent is not None
        assert notice.is_system_notice is True

    assert _build_stage_check_cache(event)['has_sent_mails'] is False


@pytest.mark.django_db
def test_mail_detail_edited_automatic_notice_counts_after_send(event, team, user, client):
    team.can_change_submissions = True
    team.save(update_fields=['can_change_submissions'])
    client.force_login(user)

    [notice] = event.create_orga_notice_mails(MailTemplateRoles.EVENT_CREATED)
    scheduled_local = localtime(notice.scheduled_at)

    response = client.post(
        notice.urls.edit,
        {
            'to': notice.to,
            'subject': notice.subject,
            'text': 'Edited organizer notice draft',
            'scheduled_at_0': scheduled_local.strftime('%Y-%m-%d'),
            'scheduled_at_1': scheduled_local.strftime('%H:%M:%S'),
            'form': 'save',
        },
    )
    assert response.status_code == 302

    with scope(event=event):
        notice.refresh_from_db()
        assert notice.sent is None
        assert notice.is_system_notice is False

    assert _build_stage_check_cache(event)['has_sent_mails'] is False

    with patch('eventyay.common.mail.mail_send_task.apply_async') as apply_async:
        response = client.post(
            notice.urls.edit,
            {
                'to': notice.to,
                'subject': notice.subject,
                'text': 'Edited organizer notice final',
                'scheduled_at_0': scheduled_local.strftime('%Y-%m-%d'),
                'scheduled_at_1': scheduled_local.strftime('%H:%M:%S'),
                'form': 'send',
            },
        )
        assert response.status_code == 302
        apply_async.assert_called_once()

    with scope(event=event):
        notice.refresh_from_db()
        assert notice.sent is not None
        assert notice.is_system_notice is False

    assert _build_stage_check_cache(event)['has_sent_mails'] is True


@pytest.mark.django_db
def test_mail_detail_schedule_only_edit_preserves_is_system_notice(event, team, user, client):
    team.can_change_submissions = True
    team.save(update_fields=['can_change_submissions'])
    client.force_login(user)

    [notice] = event.create_orga_notice_mails(MailTemplateRoles.EVENT_CREATED)
    new_scheduled_at = localtime(notice.scheduled_at + timedelta(hours=1))
    initial_text = MailDetailForm(instance=notice).initial['text']

    response = client.post(
        notice.urls.edit,
        {
            'to': notice.to,
            'subject': notice.subject,
            'text': initial_text,
            'scheduled_at_0': new_scheduled_at.strftime('%Y-%m-%d'),
            'scheduled_at_1': new_scheduled_at.strftime('%H:%M:%S'),
            'form': 'save',
        },
    )
    assert response.status_code == 302

    with scope(event=event):
        notice.refresh_from_db()
        assert notice.is_system_notice is True

    with freeze_time(new_scheduled_at + timedelta(minutes=1)), patch(
        'eventyay.common.mail.mail_send_task.apply_async'
    ) as apply_async:
        with scope(event=event):
            notice.send(requestor=user)
        apply_async.assert_called_once()

    with scope(event=event):
        notice.refresh_from_db()
        assert notice.sent is not None
        assert notice.is_system_notice is True

    assert _build_stage_check_cache(event)['has_sent_mails'] is False


@pytest.mark.django_db
def test_stage_has_sent_mails_counts_manual_email_with_notice_subject(event):
    with scope(event=event):
        QueuedMail.objects.create(
            event=event,
            subject='News from your content system',
            text='Manual email to external speaker',
            to='speaker@example.com',
            sent=now(),
        )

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