"""Organizer notification recipients match new-proposal mail resolution (#8000)."""

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from queue import Queue
from threading import Event as ThreadEvent
from time import monotonic, sleep
from unittest.mock import MagicMock, patch

import pytest
from django.apps import apps
from django.db import close_old_connections, connection, connections
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils.timezone import now
from django_scopes import scope
from kombu.exceptions import OperationalError as KombuOperationalError

from eventyay.base.models import (
    ActivityLog,
    Event,
    Organizer,
    QueuedMail,
    Submission,
    SubmissionStates,
    SubmissionType,
    Team,
    User,
)
from eventyay.base.models.auth import StaffSession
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

    task_periodic_event_services(event.pk)
    event = event.__class__.objects.get(pk=event.pk)
    assert not event.settings.sent_mail_event_created

    organizer.settings.set('contact_mail', 'orga@example.com')
    task_periodic_event_services(event.pk)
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
            task_periodic_event_services(event.pk)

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
            task_periodic_event_services(event.pk)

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

    task_periodic_event_services(event.pk)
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


@pytest.mark.django_db
def test_periodic_lifecycle_notices_keep_same_slug_events_isolated(event, team, user):
    other_organizer = Organizer.objects.create(name='Other organizer', slug='other')
    other_event = Event.objects.create(
        organizer=other_organizer,
        name='Other event',
        slug=event.slug,
        date_from=event.date_from,
        date_to=event.date_to,
        currency=event.currency,
        locale=event.locale,
    )
    other_organizer.settings.set('contact_mail', 'other-orga@example.invalid')
    for target, count in [(event, 1), (other_event, 2)]:
        with scope(event=target):
            template = target.get_mail_template(MailTemplateRoles.EVENT_CREATED)
            template.text.data[target.locale] = '{event_name}: {submission_count}'
            template.save(update_fields=['text'])
            target.log_entries.create(content_object=target, action_type='created')
            stype = SubmissionType.objects.create(event=target, name='Talk', default_duration=30)
            for i in range(count):
                Submission.objects.create(event=target, title=f'Proposal {i}', submission_type=stype)

    # A queued task from a previous deployment may still pass only a slug.
    # Never pick one of two organizers arbitrarily.
    task_periodic_event_services(event.slug)
    for target in (event, other_event):
        with scope(event=target):
            assert not QueuedMail.objects.filter(template__role=MailTemplateRoles.EVENT_CREATED).exists()

    task_periodic_event_services(other_event.pk)
    task_periodic_event_services(event.pk)
    for target, recipient, count in [(event, user.email, 1), (other_event, 'other-orga@example.invalid', 2)]:
        with scope(event=target):
            queued = QueuedMail.objects.get(template__role=MailTemplateRoles.EVENT_CREATED)
            assert queued.to == recipient
            assert queued.text == f'{target.name}: {count}'
            assert Event.objects.get(pk=target.pk).settings.sent_mail_event_created


@pytest.mark.django_db(transaction=True, available_apps=[app.name for app in apps.get_app_configs()])
@pytest.mark.skipif(connection.vendor != 'postgresql', reason='Requires PostgreSQL row locks.')
def test_periodic_lifecycle_notice_claim_is_atomic(event, organizer):
    organizer.settings.set('contact_mail', 'orga@example.invalid')
    with scope(event=event):
        event.log_entries.create(content_object=event, action_type='created')

    first_creating = ThreadEvent()
    second_creating = ThreadEvent()
    second_pids = Queue()
    release_first = ThreadEvent()
    original_create = Event.create_orga_notice_mails

    def block_first(instance, role, **kwargs):
        if role == MailTemplateRoles.EVENT_CREATED:
            if first_creating.is_set():
                second_creating.set()
            else:
                first_creating.set()
                assert release_first.wait(15)
        return original_create(instance, role, **kwargs)

    def run_task(report_pid=False):
        close_old_connections()
        try:
            if report_pid:
                with connection.cursor() as cursor:
                    cursor.execute('SELECT pg_backend_pid()')
                    second_pids.put(cursor.fetchone()[0])
            task_periodic_event_services(event.pk)
        finally:
            connections.close_all()

    with patch.object(Event, 'create_orga_notice_mails', autospec=True, side_effect=block_first):
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(run_task)
            try:
                assert first_creating.wait(15)
                second = pool.submit(run_task, True)
                pid = second_pids.get(timeout=10)
                deadline = monotonic() + 10
                while monotonic() < deadline:
                    with connection.cursor() as cursor:
                        cursor.execute('SELECT cardinality(pg_blocking_pids(%s))', [pid])
                        if cursor.fetchone()[0]:
                            break
                    if second_creating.is_set():
                        pytest.fail('Both workers started creating a notice before the first committed.')
                    sleep(0.02)
                else:
                    pytest.fail('Second worker did not wait for the event row lock.')
                assert not second_creating.is_set()
            finally:
                release_first.set()
            first.result(timeout=20)
            second.result(timeout=20)

    with scope(event=event):
        assert QueuedMail.objects.filter(template__role=MailTemplateRoles.EVENT_CREATED).count() == 1
        assert Event.objects.get(pk=event.pk).settings.sent_mail_event_created


@pytest.mark.django_db
def test_global_admin_preview_resolves_full_submission_content(client, staff_user):
    client.force_login(staff_user)
    session = client.session
    session.save()
    StaffSession.objects.create(user=staff_user, session_key=session.session_key)
    url = reverse('eventyay_admin:admin.messages.preview') + f'?template={MailTemplateRoles.NEW_SUBMISSION}'
    response = client.post(
        url,
        data=json.dumps({'html': '<p>{full_submission_content}</p>'}),
        content_type='application/json',
    )
    assert response.status_code == 200
    html = response.json()['html']
    assert '{full_submission_content}' not in html
    assert 'Title: Building Open Source Communities' in html
    assert 'Abstract: A practical proposal about collaboration.' in html
