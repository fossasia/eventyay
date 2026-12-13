import smtplib
from datetime import timedelta
from types import SimpleNamespace

import pytest
from celery.exceptions import Retry
from django.utils.timezone import now
from django_scopes import scope

from eventyay.base.models import (
    LogEntry,
    MailDeliveryReceipt,
    OrganizerFollower,
    User,
)
from eventyay.base.services.mail import mail_send_task
from eventyay.base.services.notifications import notify_organizer_followers
from eventyay.plugins.sendmail.models import EmailQueue, EmailQueueToUser
from eventyay.plugins.sendmail.tasks import send_queued_mail


def _dummy_backend(sent_messages, fail_with=None):
    calls = {'count': 0}

    class DummyBackend:
        def send_messages(self, messages):
            calls['count'] += 1
            if fail_with is not None:
                exc = fail_with(calls['count'], messages)
                if exc is not None:
                    raise exc
            sent_messages.extend(messages)
            return len(messages)

    return DummyBackend(), calls


@pytest.mark.django_db
def test_mail_send_task_idempotent_on_redelivery_after_send(monkeypatch):
    sent_messages = []
    backend, calls = _dummy_backend(sent_messages)
    monkeypatch.setattr('eventyay.base.services.mail.get_mail_backend', lambda: backend)

    kwargs = {
        'to': ['attendee@example.org'],
        'subject': 'Ticket Confirmation',
        'body': 'Hello attendee',
        'html': None,
        'sender': 'noreply@example.org',
    }
    task_id = 'broker-loss-mail-task-1'

    first = mail_send_task.apply(kwargs=kwargs, task_id=task_id, throw=True).get()
    assert first is True
    assert calls['count'] == 1
    assert len(sent_messages) == 1
    receipt = MailDeliveryReceipt.objects.get(idempotency_key=f'task:{task_id}')
    assert receipt.status == MailDeliveryReceipt.Status.SENT

    # Simulate Celery redelivery of the unacknowledged acks_late task after broker connection loss.
    second = mail_send_task.apply(kwargs=kwargs, task_id=task_id, throw=True).get()
    assert second is True
    assert calls['count'] == 1
    assert len(sent_messages) == 1


@pytest.mark.django_db
def test_mail_send_task_transient_failure_releases_claim_and_allows_retry(monkeypatch):
    sent_messages = []

    def fail_first_attempt(attempt, _messages):
        if attempt == 1:
            return smtplib.SMTPResponseException(421, b'Service unavailable')
        return None

    backend, calls = _dummy_backend(sent_messages, fail_with=fail_first_attempt)
    monkeypatch.setattr('eventyay.base.services.mail.get_mail_backend', lambda: backend)

    kwargs = {
        'to': ['retry@example.org'],
        'subject': 'Retry Test',
        'body': 'Body',
        'html': None,
        'sender': 'noreply@example.org',
    }
    task_id = 'transient-smtp-retry-1'

    # Default throw=False lets Celery execute self.retry() eagerly and finish attempt 2.
    result = mail_send_task.apply(kwargs=kwargs, task_id=task_id).get()
    assert result is True
    assert calls['count'] == 2
    assert len(sent_messages) == 1
    assert MailDeliveryReceipt.objects.get(idempotency_key=f'task:{task_id}').status == MailDeliveryReceipt.Status.SENT

    # Redelivery after successful retry must still skip duplicate send.
    redelivered = mail_send_task.apply(kwargs=kwargs, task_id=task_id).get()
    assert redelivered is True
    assert calls['count'] == 2


@pytest.mark.django_db
def test_mail_send_task_in_flight_lease_defers_concurrent_worker(monkeypatch):
    sent_messages = []
    backend, calls = _dummy_backend(sent_messages)
    monkeypatch.setattr('eventyay.base.services.mail.get_mail_backend', lambda: backend)

    task_id = 'concurrent-inflight-1'
    MailDeliveryReceipt.objects.create(
        idempotency_key=f'task:{task_id}',
        task_id='other-worker',
        status=MailDeliveryReceipt.Status.SENDING,
        locked_until=now() + timedelta(seconds=60),
    )

    def fake_retry(self, *args, **kwargs):
        raise Retry('deferred due to active lease')

    monkeypatch.setattr(mail_send_task, 'retry', fake_retry.__get__(mail_send_task, type(mail_send_task)))

    with pytest.raises(Retry, match='deferred due to active lease'):
        mail_send_task.apply(
            kwargs={
                'to': ['worker@example.org'],
                'subject': 'In-flight guard',
                'body': 'Body',
                'html': None,
                'sender': 'noreply@example.org',
            },
            task_id=task_id,
            throw=True,
        )
    assert calls['count'] == 0
    assert sent_messages == []


@pytest.mark.django_db
def test_send_queued_mail_persists_per_recipient_progress_across_partial_failure_and_redelivery(
    event,
    monkeypatch,
):
    sent_to = []
    should_fail = {'active': True}

    def fake_mail(*, email, **kwargs):
        sent_to.append(email)

    monkeypatch.setattr('eventyay.plugins.sendmail.models.mail', fake_mail)
    original_send_to_recipient = EmailQueue._send_to_recipient

    def interrupt_on_second(self, recipient, subject, message, async_send=True):
        if recipient.email == 'second@example.org' and should_fail['active']:
            raise RuntimeError('broker connection lost mid-batch')
        return original_send_to_recipient(self, recipient, subject, message, async_send=async_send)

    monkeypatch.setattr(EmailQueue, '_send_to_recipient', interrupt_on_second)

    with scope(event=event, organizer=event.organizer):
        qm = EmailQueue.objects.create(
            event=event,
            subject={'en': 'Update'},
            message={'en': 'Details'},
        )
        r1 = EmailQueueToUser.objects.create(mail=qm, email='first@example.org')
        r2 = EmailQueueToUser.objects.create(mail=qm, email='second@example.org')

        retry_calls = []
        original_retry = send_queued_mail.retry

        def stop_on_retry(self, *args, **kwargs):
            retry_calls.append(kwargs)
            raise Retry('scheduled retry', exc=kwargs.get('exc'))

        monkeypatch.setattr(send_queued_mail, 'retry', stop_on_retry.__get__(send_queued_mail, type(send_queued_mail)))

        with pytest.raises(Retry, match='scheduled retry'):
            send_queued_mail.apply(args=(event.pk, qm.pk), task_id='qm-task-1', throw=True)

        assert len(retry_calls) == 1
        r1.refresh_from_db()
        r2.refresh_from_db()
        qm.refresh_from_db()
        # Recipient 1 must already be saved as sent (no outer transaction.atomic rolling it back).
        assert r1.sent is True
        assert r2.sent is False
        assert qm.sent_at is None
        assert sent_to == ['first@example.org']

        monkeypatch.setattr(send_queued_mail, 'retry', original_retry)
        should_fail['active'] = False
        send_queued_mail.apply(args=(event.pk, qm.pk), task_id='qm-task-1', throw=True).get()

        r1.refresh_from_db()
        r2.refresh_from_db()
        qm.refresh_from_db()
        assert r1.sent is True
        assert r2.sent is True
        assert qm.sent_at is not None
        assert sent_to == ['first@example.org', 'second@example.org']

        # Broker redelivery after completion must send nothing further.
        send_queued_mail.apply(args=(event.pk, qm.pk), task_id='qm-task-1', throw=True).get()
        assert sent_to == ['first@example.org', 'second@example.org']


@pytest.mark.django_db
def test_send_queued_mail_recovers_after_crash_between_smtp_and_recipient_save(event, monkeypatch):
    sent_messages = []
    backend, calls = _dummy_backend(sent_messages)
    monkeypatch.setattr(type(event), 'get_mail_backend', lambda self: backend)

    with scope(event=event, organizer=event.organizer):
        qm = EmailQueue.objects.create(
            event=event,
            subject={'en': 'Crash recovery'},
            message={'en': 'Hello'},
        )
        r1 = EmailQueueToUser.objects.create(mail=qm, email='recovered@example.org', sent=False)

        # Simulate SMTP having succeeded before EmailQueueToUser.sent=True was saved.
        MailDeliveryReceipt.objects.create(
            idempotency_key=f'emailqueue:{qm.pk}:recipient:{r1.pk}',
            task_id='previous-crashed-task',
            status=MailDeliveryReceipt.Status.SENT,
            sent_at=now(),
        )

        send_queued_mail.apply(args=(event.pk, qm.pk), task_id='qm-recovery-1', throw=True).get()

        r1.refresh_from_db()
        qm.refresh_from_db()
        assert r1.sent is True
        assert qm.sent_at is not None
        assert calls['count'] == 0
        assert sent_messages == []


@pytest.mark.django_db
def test_notify_organizer_followers_partial_fanout_retry_and_duplicate_protection(
    event,
    organizer,
    monkeypatch,
):
    follower1 = User.objects.create_user(
        email='follower1@example.org',
        password='pass',
        fullname='Follower One',
        locale='en',
        notifications_send=True,
    )
    follower2 = User.objects.create_user(
        email='follower2@example.org',
        password='pass',
        fullname='Follower Two',
        locale='en',
        notifications_send=True,
    )
    follower3 = User.objects.create_user(
        email='follower3@example.org',
        password='pass',
        fullname='Follower Three',
        locale='en',
        notifications_send=True,
    )
    opted_out = User.objects.create_user(
        email='optedout@example.org',
        password='pass',
        fullname='Opted Out',
        locale='en',
        notifications_send=False,
    )
    for follower in (follower1, follower2, follower3, opted_out):
        OrganizerFollower.objects.create(organizer=organizer, user=follower)

    queued_calls = []
    fail_second_follower = {'active': True}

    def fake_apply_async(*, kwargs=None, **extra):
        recipient = kwargs['to'][0]
        if recipient == 'follower2@example.org' and fail_second_follower['active']:
            raise ConnectionError('broker connection lost during fanout')
        queued_calls.append((recipient, kwargs['idempotency_key']))
        return SimpleNamespace(id=f'msg-{len(queued_calls)}')

    monkeypatch.setattr('eventyay.base.services.notifications.mail_send_task.apply_async', fake_apply_async)

    original_retry = notify_organizer_followers.retry

    def capture_retry(self, *args, **kwargs):
        raise Retry('fanout retry requested', exc=kwargs.get('exc'))

    monkeypatch.setattr(
        notify_organizer_followers,
        'retry',
        capture_retry.__get__(notify_organizer_followers, type(notify_organizer_followers)),
    )

    with pytest.raises(Retry, match='fanout retry requested'):
        notify_organizer_followers.apply(args=(event.pk,), task_id='follower-fanout-1', throw=True)

    # First follower was queued and checkpointed hidden from visible audit logs; completion is NOT logged yet.
    assert queued_calls == [
        ('follower1@example.org', f'organizer_follower:{event.pk}:{follower1.pk}'),
    ]
    assert not LogEntry.objects.filter(
        event=event,
        action_type='eventyay.organizer.follower_notification.sent',
    ).exists()
    assert not LogEntry.objects.filter(
        event=event,
        action_type='eventyay.organizer.follower_notification.queued',
    ).exists()
    assert LogEntry.all.filter(
        event=event,
        action_type='eventyay.organizer.follower_notification.queued',
        user=follower1,
    ).exists()

    # Resume on retry once the broker recovers: skips follower 1, queues 2 and 3, then marks sent.
    monkeypatch.setattr(notify_organizer_followers, 'retry', original_retry)
    fail_second_follower['active'] = False
    notify_organizer_followers.apply(args=(event.pk,), task_id='follower-fanout-1', throw=True).get()

    assert queued_calls == [
        ('follower1@example.org', f'organizer_follower:{event.pk}:{follower1.pk}'),
        ('follower2@example.org', f'organizer_follower:{event.pk}:{follower2.pk}'),
        ('follower3@example.org', f'organizer_follower:{event.pk}:{follower3.pk}'),
    ]
    assert (
        LogEntry.objects.filter(
            event=event,
            action_type='eventyay.organizer.follower_notification.sent',
        ).count()
        == 1
    )

    # Duplicate delivery after completion must send nothing more.
    notify_organizer_followers.apply(args=(event.pk,), task_id='follower-fanout-1', throw=True).get()
    assert len(queued_calls) == 3
