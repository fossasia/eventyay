from datetime import datetime, timedelta, timezone as dt_timezone
from smtplib import SMTPResponseException
from unittest.mock import patch

import pytest
from django.core import mail as djmail
from django.core.cache import cache
from django.db import OperationalError, connection
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils.timezone import now
from django_scopes import scope, scopes_disabled
from kombu.exceptions import KombuError

from eventyay.base.entitlements import EntitlementDecision
from eventyay.base.models import SpeakerProfile, Submission, SubmissionStates, SubmissionType, User
from eventyay.base.models.draft_reminder import (
    DraftReminderBatch,
    DraftReminderBatchStatus,
    DraftReminderRecipient,
    DraftReminderRecipientStatus,
    get_reserved_draft_reminder_count,
)
from eventyay.base.models.mail import MailTemplate, QueuedMail
from eventyay.base.signals import entitlement_usage_recorded, periodic_task
from eventyay.common.exceptions import SendMailException
from eventyay.common.mail import RETRY_SMTP_CODES, send_mail_now
from eventyay.common.tasks import (
    DRAFT_REMINDER_RETRY_SMTP_CODES,
    cleanup_expired_draft_reminder_batches,
    finalize_draft_reminder_batch,
    reconcile_draft_reminder_batch_allowance,
    recover_draft_reminder_batches,
    send_draft_reminder_batch,
)
from eventyay.core.management.commands.cleanup import Command as CleanupCommand
from eventyay.orga.forms.mails import DraftRemindersForm


@pytest.fixture
def speaker_user(db):
    return User.objects.create_user(
        email='speaker@example.com',
        password='testpass123',
        fullname='Speaker User',
        locale='en',
    )


@pytest.fixture
def other_speaker(db):
    return User.objects.create_user(
        email='speaker2@example.com',
        password='testpass123',
        fullname='Second Speaker',
        locale='en',
    )


def make_draft_submission(event, speaker, title='Draft Talk'):
    with scope(event=event):
        sub_type = event.submission_types.first()
        if not sub_type:
            sub_type = SubmissionType.objects.create(event=event, name='Talk')
        sub = Submission.objects.create(
            event=event,
            title=title,
            submission_type=sub_type,
            state=SubmissionStates.DRAFT,
        )
        sub.speakers.add(speaker)
        return sub


@pytest.mark.django_db
def test_batch_creation_and_privacy_guarantee(event, speaker_user, user):
    """Batches and recipients must only store relational IDs, never plaintext emails or outbox rows."""
    sub = make_draft_submission(event, speaker_user)

    with scope(event=event):
        form = DraftRemindersForm(
            event=event,
            data={'subject_0': 'Reminder Subject', 'text_0': 'Please submit your talk {submission_title}.'},
        )
        assert form.is_valid()
        batch = form.save(created_by=user)

    assert batch is not None
    assert batch.status == DraftReminderBatchStatus.PENDING
    assert batch.total_count == 1
    assert str(batch.subject) == 'Reminder Subject'
    assert batch.created_by == user

    with scope(event=event):
        recipient = batch.recipients.first()
        assert recipient is not None
        assert recipient.submission == sub
        assert recipient.user == speaker_user
        assert recipient.status == DraftReminderRecipientStatus.PENDING
        assert DraftReminderRecipient.objects.filter(batch=batch).count() == 1
    # Ensure no plaintext email addresses are stored in recipient columns
    field_names = {f.name for f in DraftReminderRecipient._meta.get_fields()}
    assert field_names == {'id', 'batch', 'submission', 'user', 'status', 'sent_at', 'error'}
    for f in DraftReminderRecipient._meta.fields:
        assert 'email' not in f.name.lower()
        assert 'recipient' not in f.name.lower()

    # Ensure no rows were added to the visible QueuedMail outbox
    with scopes_disabled():
        assert QueuedMail.objects.count() == 0


@pytest.mark.django_db
def test_batch_send_success_and_no_outbox_leak(event, speaker_user, user):
    """A batch task sends reminders directly without creating outbox rows and records completion."""
    make_draft_submission(event, speaker_user)

    with scope(event=event):
        form = DraftRemindersForm(
            event=event,
            data={'subject_0': 'Finish draft', 'text_0': 'Reminder for {submission_title}.'},
        )
        assert form.is_valid()
        batch = form.save(created_by=user)

    djmail.outbox = []
    send_draft_reminder_batch(batch.pk)

    with scopes_disabled():
        batch.refresh_from_db()
        assert batch.status == DraftReminderBatchStatus.COMPLETED
        assert batch.completed_at is not None
        assert batch.sent_count == 1
        assert batch.failed_count == 0
        assert batch.skipped_count == 0
        assert batch.reconciled is True

        recipient = batch.recipients.first()
        assert recipient.status == DraftReminderRecipientStatus.SENT
        assert recipient.sent_at is not None

        # Verify email was sent via SMTP
        assert len(djmail.outbox) == 1
        assert djmail.outbox[0].to == [speaker_user.email]

        # Verify privacy: no QueuedMail outbox records created
        assert QueuedMail.objects.count() == 0


@pytest.mark.django_db
def test_batch_skips_non_draft_submissions(event, speaker_user, other_speaker, user):
    """Submissions that are no longer in DRAFT state must be marked SKIPPED without sending."""
    sub1 = make_draft_submission(event, speaker_user, title='Still Draft')
    sub2 = make_draft_submission(event, other_speaker, title='Already Submitted')

    with scope(event=event):
        form = DraftRemindersForm(
            event=event,
            data={'subject_0': 'Reminder', 'text_0': 'Submit {submission_title}.'},
        )
        assert form.is_valid()
        batch = form.save(created_by=user)

        # Transition sub2 to SUBMITTED before batch runs
        sub2.state = SubmissionStates.SUBMITTED
        sub2.save()

    djmail.outbox = []
    send_draft_reminder_batch(batch.pk)

    with scopes_disabled():
        batch.refresh_from_db()
        assert batch.status == DraftReminderBatchStatus.COMPLETED
        assert batch.sent_count == 1
        assert batch.skipped_count == 1
        assert batch.failed_count == 0

        r1 = batch.recipients.get(submission=sub1)
        assert r1.status == DraftReminderRecipientStatus.SENT
        assert r1.sent_at is not None

        r2 = batch.recipients.get(submission=sub2)
        assert r2.status == DraftReminderRecipientStatus.SKIPPED
        assert r2.sent_at is None

        # Only 1 email was sent
        assert len(djmail.outbox) == 1
        assert djmail.outbox[0].to == [speaker_user.email]


@pytest.mark.django_db
def test_batch_crash_recovery_and_deduplication(event, speaker_user, other_speaker, user):
    """Re-executing an interrupted batch only sends remaining PENDING recipients without duplicate sends."""
    sub1 = make_draft_submission(event, speaker_user, title='Talk 1')
    sub2 = make_draft_submission(event, other_speaker, title='Talk 2')

    with scope(event=event):
        form = DraftRemindersForm(
            event=event,
            data={'subject_0': 'Reminder', 'text_0': 'Submit {submission_title}.'},
        )
        assert form.is_valid()
        batch = form.save(created_by=user)

    # Simulate an interruption: recipient 1 was already marked SENT before a worker crash
    with scopes_disabled():
        r1 = batch.recipients.get(submission=sub1)
        r1.status = DraftReminderRecipientStatus.SENT
        r1.sent_at = now()
        r1.save()
        batch.sent_count = 1
        batch.status = DraftReminderBatchStatus.SENDING
        batch.save()

    djmail.outbox = []
    # Resume the batch
    send_draft_reminder_batch(batch.pk)

    with scopes_disabled():
        batch.refresh_from_db()
        assert batch.status == DraftReminderBatchStatus.COMPLETED
        assert batch.sent_count == 2

        # Only recipient 2 was sent during this run (no duplicate for recipient 1)
        assert len(djmail.outbox) == 1
        assert djmail.outbox[0].to == [other_speaker.email]

        r2 = batch.recipients.get(submission=sub2)
        assert r2.status == DraftReminderRecipientStatus.SENT
        assert r2.sent_at is not None


@pytest.mark.django_db
def test_batch_skips_removed_speakers(event, speaker_user, user):
    """If a speaker is removed from a draft proposal before the batch runs, they must be marked SKIPPED."""
    sub = make_draft_submission(event, speaker_user, title='Draft with removed speaker')

    with scope(event=event):
        form = DraftRemindersForm(
            event=event,
            data={'subject_0': 'Reminder', 'text_0': 'Submit {submission_title}.'},
        )
        assert form.is_valid()
        batch = form.save(created_by=user)

        # Remove the speaker from the draft proposal
        sub.speakers.remove(speaker_user)

    djmail.outbox = []
    send_draft_reminder_batch(batch.pk)

    with scopes_disabled():
        batch.refresh_from_db()
        assert batch.status == DraftReminderBatchStatus.COMPLETED
        assert batch.sent_count == 0
        assert batch.skipped_count == 1
        assert len(djmail.outbox) == 0

        recipient = batch.recipients.first()
        assert recipient.status == DraftReminderRecipientStatus.SKIPPED


@pytest.mark.django_db
def test_allowance_reconciliation_releases_unsent_quota(event, speaker_user, other_speaker, user):
    """Confirmed reminder deliveries are recorded once while skipped reminders are not charged."""
    make_draft_submission(event, speaker_user, title='Draft 1')
    sub2 = make_draft_submission(event, other_speaker, title='Draft 2')

    with scope(event=event):
        form = DraftRemindersForm(
            event=event,
            data={'subject_0': 'Reminder', 'text_0': 'Submit {submission_title}.'},
        )
        assert form.is_valid()
        batch = form.save(created_by=user)

        # Transition sub2 so it is skipped
        sub2.state = SubmissionStates.SUBMITTED
        sub2.save()

    recorded_signals = []

    def signal_receiver(sender, **kwargs):
        recorded_signals.append((sender, kwargs))

    entitlement_usage_recorded.connect(signal_receiver)
    try:
        send_draft_reminder_batch(batch.pk)
    finally:
        entitlement_usage_recorded.disconnect(signal_receiver)

    with scopes_disabled():
        batch.refresh_from_db()
        assert batch.reconciled is True

    # Total was 2, sent was 1, skipped was 1 -> only the 1 confirmed delivery is billed
    assert len(recorded_signals) == 1
    sender, kwargs = recorded_signals[0]
    assert sender == event.organizer
    assert kwargs['capability'] == 'email.bulk.monthly'
    assert kwargs['quantity'] == 1
    assert kwargs['unit'] == 'emails'
    assert kwargs['source_type'] == 'bulk_email'
    period_key = now().astimezone(dt_timezone.utc).strftime('%Y-%m')
    assert kwargs['idempotency_key'] == f'bulk_mail_draft_reminders_{batch.uuid.hex}_{period_key}'
    assert kwargs['metadata']['batch_uuid'] == batch.uuid.hex

    # Re-running reconciliation on an already-reconciled batch is an idempotent no-op
    with patch('eventyay.common.tasks.record_usage') as mock_record2:
        reconcile_draft_reminder_batch_allowance(batch)
        mock_record2.assert_not_called()


@pytest.mark.django_db
def test_cleanup_draft_reminder_batches(event, user):
    """The cleanup command purges completed/failed batches older than retention, preserving pending batches."""
    with scopes_disabled():
        # Completed batch older than 7 days, reconciled -> should be deleted
        b_old_completed = DraftReminderBatch.objects.create(
            event=event,
            subject='Old Completed',
            text='text',
            status=DraftReminderBatchStatus.COMPLETED,
            reconciled=True,
            created_at=now() - timedelta(days=8),
        )
        # Failed batch older than 7 days, reconciled -> should be deleted
        b_old_failed = DraftReminderBatch.objects.create(
            event=event,
            subject='Old Failed',
            text='text',
            status=DraftReminderBatchStatus.FAILED,
            reconciled=True,
            created_at=now() - timedelta(days=8),
        )
        # Failed batch older than 7 days but UNRECONCILED -> must NOT be deleted yet!
        b_old_unreconciled = DraftReminderBatch.objects.create(
            event=event,
            subject='Old Unreconciled',
            text='text',
            status=DraftReminderBatchStatus.FAILED,
            reconciled=False,
            created_at=now() - timedelta(days=8),
        )
        # Pending/sending batch older than 7 days -> should NOT be deleted
        b_old_pending = DraftReminderBatch.objects.create(
            event=event,
            subject='Old Pending',
            text='text',
            status=DraftReminderBatchStatus.PENDING,
            reconciled=True,
            created_at=now() - timedelta(days=8),
        )
        # Completed batch younger than 7 days -> should NOT be deleted
        b_recent_completed = DraftReminderBatch.objects.create(
            event=event,
            subject='Recent Completed',
            text='text',
            status=DraftReminderBatchStatus.COMPLETED,
            reconciled=True,
            created_at=now() - timedelta(days=2),
        )
        # Abandoned unreconciled batch older than 24h that was PENDING
        # -> should be terminalized to FAILED and reconciled
        b_abandoned = DraftReminderBatch.objects.create(
            event=event,
            subject='Abandoned',
            text='text',
            status=DraftReminderBatchStatus.PENDING,
            total_count=5,
            sent_count=2,
            reconciled=False,
            created_at=now() - timedelta(hours=36),
        )

    def mock_reconcile(batch):
        if batch.pk == b_old_unreconciled.pk:
            raise OperationalError('Temporary reconciliation failure')
        batch.reconciled = True
        batch.save(update_fields=['reconciled'])

    # Retention cleanup purges only reconciled terminal batches older than 7 days
    CleanupCommand().handle()

    with scopes_disabled():
        assert not DraftReminderBatch.objects.filter(pk=b_old_completed.pk).exists()
        assert not DraftReminderBatch.objects.filter(pk=b_old_failed.pk).exists()
        assert DraftReminderBatch.objects.filter(pk=b_old_unreconciled.pk).exists()
        assert DraftReminderBatch.objects.filter(pk=b_old_pending.pk).exists()
        assert DraftReminderBatch.objects.filter(pk=b_recent_completed.pk).exists()
        b_abandoned.refresh_from_db()
        assert b_abandoned.status == DraftReminderBatchStatus.PENDING
        assert b_abandoned.reconciled is False

    # Periodic recovery owns abandoned-batch finalization and reconciliation retries
    cache.clear()
    with patch(
        'eventyay.common.tasks.reconcile_draft_reminder_batch_allowance',
        side_effect=mock_reconcile,
    ):
        recover_draft_reminder_batches(sender=None)

    with scopes_disabled():
        assert DraftReminderBatch.objects.filter(pk=b_old_unreconciled.pk).exists()
        b_abandoned.refresh_from_db()
        assert b_abandoned.status == DraftReminderBatchStatus.FAILED
        assert b_abandoned.reconciled is True


@pytest.mark.django_db
def test_smtp_failure_privacy_and_error_handling(event, speaker_user, user, caplog):
    """When SMTP rejects delivery, the error is sanitized, email is NEVER logged, and quota is refunded once."""
    make_draft_submission(event, speaker_user, title='Draft with delivery rejection')

    with scope(event=event):
        form = DraftRemindersForm(
            event=event,
            data={'subject_0': 'Reminder', 'text_0': 'Submit {submission_title}.'},
        )
        assert form.is_valid()
        batch = form.save(created_by=user)

    import logging
    from smtplib import SMTPRecipientsRefused

    def raise_smtp_refused(*args, **kwargs):
        raise SMTPRecipientsRefused({speaker_user.email: (550, b'User unknown')})

    recorded_signals = []

    def signal_receiver(sender, **kwargs):
        recorded_signals.append((sender, kwargs))

    entitlement_usage_recorded.connect(signal_receiver)
    try:
        with caplog.at_level(logging.DEBUG):
            with patch('django.core.mail.backends.locmem.EmailBackend.send_messages', side_effect=raise_smtp_refused):
                send_draft_reminder_batch(batch.pk)

        with scopes_disabled():
            batch.refresh_from_db()
            assert batch.status == DraftReminderBatchStatus.FAILED
            assert batch.sent_count == 0
            assert batch.failed_count == 1
            assert batch.reconciled is True

            recipient = batch.recipients.first()
            assert recipient.status == DraftReminderRecipientStatus.FAILED
            # Error detail must not expose the user's email address
            assert speaker_user.email not in recipient.error
            assert 'delivery failed' in recipient.error

        # Assert privacy: the log output must NEVER contain the recipient's plaintext email
        assert speaker_user.email not in caplog.text

        # Assert zero quota charged when all reminders failed permanently (sent_count == 0)
        assert len(recorded_signals) == 0

        # Re-running reconciliation is idempotent and emits no usage charge
        reconcile_draft_reminder_batch_allowance(batch)
        assert len(recorded_signals) == 0
    finally:
        entitlement_usage_recorded.disconnect(signal_receiver)


@pytest.mark.django_db
def test_termination_between_dispatch_and_accounting(event, speaker_user, other_speaker, user):
    """If process terminates during SENDING before commit, expired claim becomes UNCONFIRMED and is not resent."""
    sub1 = make_draft_submission(event, speaker_user, title='Talk 1')
    sub2 = make_draft_submission(event, other_speaker, title='Talk 2')

    with scope(event=event):
        form = DraftRemindersForm(
            event=event,
            data={'subject_0': 'Reminder', 'text_0': 'Submit {submission_title}.'},
        )
        assert form.is_valid()
        batch = form.save(created_by=user)

    # Simulate crash window: recipient 1 was claimed and transitioned to SENDING,
    # worker died before confirming delivery or rolling back.
    with scopes_disabled():
        r1 = batch.recipients.get(submission=sub1)
        r1.status = DraftReminderRecipientStatus.SENDING
        r1.sent_at = now() - timedelta(minutes=10)
        r1.save(update_fields=['status', 'sent_at'])
        batch.status = DraftReminderBatchStatus.SENDING
        batch.save(update_fields=['status'])

    djmail.outbox = []
    recorded_signals = []

    def signal_receiver(sender, **kwargs):
        recorded_signals.append((sender, kwargs))

    entitlement_usage_recorded.connect(signal_receiver)
    try:
        # Replay / recovery runs
        send_draft_reminder_batch(batch.pk)
    finally:
        entitlement_usage_recorded.disconnect(signal_receiver)

    with scopes_disabled():
        batch.refresh_from_db()
        assert batch.status == DraftReminderBatchStatus.COMPLETED
        # Only recipient 2 is confirmed SENT; expired r1 is preserved as UNCONFIRMED without inflating sent_count
        assert batch.sent_count == 1
        assert batch.reconciled is True

        # Verify duplicate safety: only recipient 2 was sent over SMTP during replay;
        # recipient 1 was NOT sent again and NOT counted as confirmed SENT!
        assert len(djmail.outbox) == 1
        assert djmail.outbox[0].to == [other_speaker.email]
        assert batch.recipients.get(submission=sub1).status == DraftReminderRecipientStatus.UNCONFIRMED
        assert batch.recipients.get(submission=sub2).status == DraftReminderRecipientStatus.SENT

    assert len(recorded_signals) == 1
    assert recorded_signals[0][1]['quantity'] == 1


@pytest.mark.django_db
def test_allowance_reconciliation_receiver_failure_and_retry(event, speaker_user, other_speaker, user):
    """If entitlement usage receiver fails, batch remains unreconciled and cleanup retries successfully."""
    make_draft_submission(event, speaker_user, title='Draft 1')
    sub2 = make_draft_submission(event, other_speaker, title='Draft 2')

    with scope(event=event):
        form = DraftRemindersForm(
            event=event,
            data={'subject_0': 'Reminder', 'text_0': 'Submit {submission_title}.'},
        )
        assert form.is_valid()
        batch = form.save(created_by=user)
        sub2.state = SubmissionStates.SUBMITTED
        sub2.save()

    # 1. Receiver failure during batch reconciliation
    failing_calls = [True]

    def failing_receiver(sender, **kwargs):
        if failing_calls[0]:
            raise OperationalError('Billing database unavailable')

    entitlement_usage_recorded.connect(failing_receiver)
    try:
        send_draft_reminder_batch(batch.pk)
    finally:
        entitlement_usage_recorded.disconnect(failing_receiver)

    with scopes_disabled():
        batch.refresh_from_db()
        # Batch completed delivery, but reconciliation failed
        assert batch.status == DraftReminderBatchStatus.COMPLETED
        assert batch.sent_count == 1
        assert batch.reconciled is False

    # 2. Periodic recovery retries the failed reconciliation once DB recovers
    failing_calls[0] = False  # Service recovered
    cache.clear()
    recover_draft_reminder_batches(sender=None)

    with scopes_disabled():
        batch.refresh_from_db()
        assert batch.reconciled is True


@pytest.mark.django_db
def test_batch_usage_across_accounting_period_boundary(event, speaker_user, other_speaker, user):
    """Deferred accounting records only confirmed deliveries and never emits cross-month negative refunds."""
    make_draft_submission(event, speaker_user, title='Draft 1')
    sub2 = make_draft_submission(event, other_speaker, title='Draft 2')

    with scope(event=event):
        form = DraftRemindersForm(
            event=event,
            data={'subject_0': 'Reminder', 'text_0': 'Submit {submission_title}.'},
        )
        assert form.is_valid()
        batch = form.save(created_by=user)
        # Skip sub2 so only 1 reminder actually sends
        sub2.state = SubmissionStates.SUBMITTED
        sub2.save()

    # Backdate batch creation into a previous accounting period (e.g. 40 days ago)
    past_date = now() - timedelta(days=40)
    with scopes_disabled():
        batch.created_at = past_date
        batch.save(update_fields=['created_at'])

    recorded_signals = []

    def signal_receiver(sender, **kwargs):
        recorded_signals.append((sender, kwargs))

    entitlement_usage_recorded.connect(signal_receiver)
    try:
        send_draft_reminder_batch(batch.pk)
    finally:
        entitlement_usage_recorded.disconnect(signal_receiver)

    with scopes_disabled():
        batch.refresh_from_db()
        assert batch.reconciled is True
        assert batch.sent_count == 1
        assert batch.skipped_count == 1

    # Confirmed deliveries are recorded positively once with zero negative cross-month refund
    assert len(recorded_signals) == 1
    sender, kwargs = recorded_signals[0]
    assert sender == event.organizer
    assert kwargs['capability'] == 'email.bulk.monthly'
    assert kwargs['quantity'] == 1
    period_key = now().astimezone(dt_timezone.utc).strftime('%Y-%m')
    assert kwargs['idempotency_key'] == f'bulk_mail_draft_reminders_{batch.uuid.hex}_{period_key}'
    assert kwargs['metadata']['sent_count'] == 1
    assert kwargs['metadata']['batch_created_at'] == past_date.isoformat()


@pytest.mark.django_db
def test_submission_deletion_preserves_delivery_record(event, speaker_user, user):
    """Deleting a submission after delivery does not destroy recipient delivery state or cause quota refund."""
    sub = make_draft_submission(event, speaker_user)

    with scope(event=event):
        form = DraftRemindersForm(
            event=event,
            data={'subject_0': 'Reminder', 'text_0': 'Submit {submission_title}.'},
        )
        assert form.is_valid()
        batch = form.save(created_by=user)

    send_draft_reminder_batch(batch.pk)

    with scopes_disabled():
        batch.refresh_from_db()
        assert batch.sent_count == 1
        assert batch.status == DraftReminderBatchStatus.COMPLETED

    # Delete the submission
    with scope(event=event):
        sub.delete()

    with scopes_disabled():
        recipient = batch.recipients.first()
        # Delivery record is preserved (submission set to NULL)
        assert recipient is not None
        assert recipient.submission is None
        assert recipient.status == DraftReminderRecipientStatus.SENT

        # Re-running reconciliation preserves the delivered count and bills positive quantity=1 idempotently
        recorded_signals = []

        def signal_receiver(sender, **kwargs):
            recorded_signals.append((sender, kwargs))

        entitlement_usage_recorded.connect(signal_receiver)
        try:
            batch.reconciled = False
            batch.save(update_fields=['reconciled'])
            reconcile_draft_reminder_batch_allowance(batch)
        finally:
            entitlement_usage_recorded.disconnect(signal_receiver)

        assert batch.sent_count == 1
        assert len(recorded_signals) == 1
        assert recorded_signals[0][1]['quantity'] == 1
        period_key = now().astimezone(dt_timezone.utc).strftime('%Y-%m')
        assert recorded_signals[0][1]['idempotency_key'] == f'bulk_mail_draft_reminders_{batch.uuid.hex}_{period_key}'


@pytest.mark.django_db
def test_in_flight_worker_with_live_lease_prevents_premature_batch_finalization(event, speaker_user, user):
    """When a recipient has an active delivery lease, another worker returns early without finalizing."""
    make_draft_submission(event, speaker_user)

    with scope(event=event):
        form = DraftRemindersForm(
            event=event,
            data={'subject_0': 'Reminder', 'text_0': 'Submit {submission_title}.'},
        )
        assert form.is_valid()
        batch = form.save(created_by=user)

    # Recipient has an active live lease (claimed 30 seconds ago)
    with scopes_disabled():
        r = batch.recipients.first()
        r.status = DraftReminderRecipientStatus.SENDING
        r.sent_at = now() - timedelta(seconds=30)
        r.save(update_fields=['status', 'sent_at'])
        batch.status = DraftReminderBatchStatus.SENDING
        batch.save(update_fields=['status'])

    djmail.outbox = []
    # Another worker runs: sees no pending recipients, lease is live, returns early
    send_draft_reminder_batch(batch.pk)

    with scopes_disabled():
        batch.refresh_from_db()
        # Batch remains in SENDING status; not prematurely completed or reconciled
        assert batch.status == DraftReminderBatchStatus.SENDING
        assert batch.reconciled is False
        assert len(djmail.outbox) == 0


@pytest.mark.django_db
def test_cleanup_skips_batches_with_active_live_leases(event, user):
    """Cleanup command skips batches where workers have active live delivery leases."""
    with scopes_disabled():
        batch_live = DraftReminderBatch.objects.create(
            event=event,
            subject='Live in-flight',
            text='text',
            status=DraftReminderBatchStatus.SENDING,
            total_count=2,
            sent_count=0,
            reconciled=False,
            created_at=now() - timedelta(hours=30),
        )
        r_live = DraftReminderRecipient.objects.create(
            batch=batch_live,
            user=user,
            status=DraftReminderRecipientStatus.SENDING,
            sent_at=now() - timedelta(seconds=45),
        )

        batch_expired = DraftReminderBatch.objects.create(
            event=event,
            subject='Abandoned expired',
            text='text',
            status=DraftReminderBatchStatus.SENDING,
            total_count=2,
            sent_count=0,
            reconciled=False,
            created_at=now() - timedelta(hours=30),
        )
        r_expired = DraftReminderRecipient.objects.create(
            batch=batch_expired,
            user=user,
            status=DraftReminderRecipientStatus.SENDING,
            sent_at=now() - timedelta(minutes=15),
        )

    cache.clear()
    with patch('eventyay.common.tasks.reconcile_draft_reminder_batch_allowance') as mock_rec:
        recover_draft_reminder_batches(sender=None)
        # Only the batch with expired lease is reconciled and terminalized
        mock_rec.assert_called_once()
        assert mock_rec.call_args[0][0].pk == batch_expired.pk

    with scopes_disabled():
        batch_live.refresh_from_db()
        assert batch_live.status == DraftReminderBatchStatus.SENDING
        assert batch_live.reconciled is False
        r_live.refresh_from_db()
        assert r_live.status == DraftReminderRecipientStatus.SENDING

        batch_expired.refresh_from_db()
        assert batch_expired.status == DraftReminderBatchStatus.FAILED
        assert batch_expired.sent_count == 0
        r_expired.refresh_from_db()
        assert r_expired.status == DraftReminderRecipientStatus.UNCONFIRMED


def test_send_draft_reminder_batch_celery_worker_loss_settings():
    """Task enables both acks_late and reject_on_worker_lost so worker death redelivers."""
    assert send_draft_reminder_batch.acks_late is True
    assert send_draft_reminder_batch.reject_on_worker_lost is True


@pytest.mark.django_db
def test_batch_skips_blank_email_recipients_without_charging_quota(event, user):
    """Recipients whose user lacks a valid email address are skipped without SMTP send or billing."""
    blank_speaker = User.objects.create_user(
        email='   ',
        password='testpass123',
        fullname='Blank Email Speaker',
        locale='en',
    )
    make_draft_submission(event, blank_speaker, title='Blank Email Talk')

    with scope(event=event):
        form = DraftRemindersForm(
            event=event,
            data={'subject_0': 'Reminder', 'text_0': 'Submit {submission_title}.'},
        )
        assert form.is_valid()
        batch = form.save(created_by=user)

    djmail.outbox = []
    with patch('eventyay.common.tasks.record_usage') as mock_record:
        send_draft_reminder_batch(batch.pk)
        mock_record.assert_not_called()

    with scopes_disabled():
        batch.refresh_from_db()
        assert batch.status == DraftReminderBatchStatus.COMPLETED
        assert batch.sent_count == 0
        assert batch.skipped_count == 1
        assert batch.reconciled is True
        assert batch.recipients.first().status == DraftReminderRecipientStatus.SKIPPED
        assert djmail.outbox == []


@pytest.mark.django_db
def test_send_mail_now_treats_zero_backend_return_as_failure(event, speaker_user, user):
    """Zero backend return fails sensitive sends while preserving default talk mail behavior."""
    make_draft_submission(event, speaker_user, title='Zero Send Talk')
    with scope(event=event):
        form = DraftRemindersForm(
            event=event,
            data={'subject_0': 'Reminder', 'text_0': 'Submit {submission_title}.'},
        )
        assert form.is_valid()
        batch = form.save(created_by=user)

    # Non-sensitive shared talk mail preserves legacy behavior when backend returns 0
    with patch('django.core.mail.backends.locmem.EmailBackend.send_messages', return_value=0):
        assert send_mail_now(
            to=[speaker_user.email],
            subject='Test',
            body='Body',
            html=None,
            event=event.pk,
            sensitive=False,
        ) is True

    # Sensitive sends treat zero backend return as a failure
    with (
        patch('django.core.mail.backends.locmem.EmailBackend.send_messages', return_value=0),
        pytest.raises(SendMailException, match='did not send any message'),
    ):
        send_mail_now(
            to=[speaker_user.email],
            subject='Test',
            body='Body',
            html=None,
            event=event.pk,
            sensitive=True,
        )

    with (
        patch('django.core.mail.backends.locmem.EmailBackend.send_messages', return_value=0),
        patch('eventyay.common.tasks.record_usage') as mock_record,
    ):
        send_draft_reminder_batch(batch.pk)
        mock_record.assert_not_called()

    with scopes_disabled():
        batch.refresh_from_db()
        assert batch.status == DraftReminderBatchStatus.FAILED
        assert batch.sent_count == 0
        assert batch.failed_count == 1
        assert batch.recipients.first().status == DraftReminderRecipientStatus.FAILED


@pytest.mark.django_db
def test_batch_finalization_guard_skips_already_terminal_batch(event, speaker_user, user):
    """Finalization returns None if another worker or cleanup already terminalized the batch."""
    make_draft_submission(event, speaker_user)
    with scope(event=event):
        batch = DraftReminderBatch.objects.create(
            event=event,
            subject='Terminalized',
            text='Body',
            status=DraftReminderBatchStatus.FAILED,
            total_count=1,
            failed_count=1,
            completed_at=now(),
            reconciled=True,
        )
        DraftReminderRecipient.objects.create(
            batch=batch,
            user=speaker_user,
            status=DraftReminderRecipientStatus.FAILED,
        )

    with scope(event=event):
        result = finalize_draft_reminder_batch(batch.pk)
        assert result is None
        batch.refresh_from_db()
        assert batch.status == DraftReminderBatchStatus.FAILED


@pytest.mark.django_db
def test_retry_exhaustion_preserves_live_lease_and_completed_batch(event, speaker_user, other_speaker, user):
    """Exhaustion must not clobber live SENDING claims, promotes expired claims to UNCONFIRMED, and guards terminal batches."""
    with scope(event=event):
        sub_live = make_draft_submission(event, speaker_user, title='Live')
        sub_expired = make_draft_submission(event, other_speaker, title='Expired')
        form = DraftRemindersForm(
            event=event,
            data={'subject_0': 'Reminder', 'text_0': 'Submit {submission_title}.'},
        )
        assert form.is_valid()
        batch_live = form.save(created_by=user)
        r_live = batch_live.recipients.get(submission=sub_live)
        r_live.status = DraftReminderRecipientStatus.SENDING
        r_live.sent_at = now() - timedelta(seconds=20)
        r_live.save(update_fields=['status', 'sent_at'])
        r_pending = batch_live.recipients.get(submission=sub_expired)
        r_pending.status = DraftReminderRecipientStatus.PENDING
        r_pending.save(update_fields=['status'])
        batch_live.status = DraftReminderBatchStatus.SENDING
        batch_live.save(update_fields=['status'])

    with scope(event=event):
        # 1. Exhaustion respects live SENDING lease and leaves batch open
        assert (
            finalize_draft_reminder_batch(
                batch_live.pk,
                terminal_status_on_incomplete=DraftReminderBatchStatus.FAILED,
                mark_pending_failed=True,
            )
            is None
        )
        batch_live.refresh_from_db()
        assert batch_live.status == DraftReminderBatchStatus.SENDING
        r_live.refresh_from_db()
        assert r_live.status == DraftReminderRecipientStatus.SENDING

        # 2. Once lease expires, exhaustion marks expired claim UNCONFIRMED (not SENT/FAILED) and PENDING FAILED
        r_live.sent_at = now() - timedelta(minutes=10)
        r_live.save(update_fields=['sent_at'])
        finalized = finalize_draft_reminder_batch(
            batch_live.pk,
            terminal_status_on_incomplete=DraftReminderBatchStatus.FAILED,
            mark_pending_failed=True,
        )
        assert finalized is not None
        assert finalized.status == DraftReminderBatchStatus.FAILED
        assert finalized.sent_count == 0
        assert finalized.failed_count == 1
        r_live.refresh_from_db()
        r_pending.refresh_from_db()
        assert r_live.status == DraftReminderRecipientStatus.UNCONFIRMED
        assert r_pending.status == DraftReminderRecipientStatus.FAILED

        # 3. Exhaustion guard does not overwrite an already-COMPLETED batch
        completed = DraftReminderBatch.objects.create(
            event=event,
            subject='Done',
            text='Body',
            status=DraftReminderBatchStatus.COMPLETED,
            total_count=1,
            sent_count=1,
            reconciled=True,
        )
        assert (
            finalize_draft_reminder_batch(
                completed.pk,
                terminal_status_on_incomplete=DraftReminderBatchStatus.FAILED,
                mark_pending_failed=True,
            )
            is None
        )
        completed.refresh_from_db()
        assert completed.status == DraftReminderBatchStatus.COMPLETED


@pytest.mark.django_db
def test_periodic_recovery_resumes_stalled_batches_and_retries_reconciliation(event, speaker_user, other_speaker, user):
    """Periodic recovery re-enqueues stalled PENDING batches, finalizes expired SENDING, and retries reconciliation."""
    cache.clear()
    with scope(event=event):
        sub1 = make_draft_submission(event, speaker_user, title='Stalled Pending')
        sub2 = make_draft_submission(event, other_speaker, title='Stalled Expired')

        stalled_pending = DraftReminderBatch.objects.create(
            event=event,
            subject='Stalled Pending',
            text='text',
            status=DraftReminderBatchStatus.PENDING,
            total_count=1,
            created_at=now() - timedelta(minutes=10),
        )
        DraftReminderRecipient.objects.create(
            batch=stalled_pending,
            submission=sub1,
            user=speaker_user,
            status=DraftReminderRecipientStatus.PENDING,
        )

        stalled_expired = DraftReminderBatch.objects.create(
            event=event,
            subject='Stalled Expired',
            text='text',
            status=DraftReminderBatchStatus.SENDING,
            total_count=1,
            created_at=now() - timedelta(minutes=10),
        )
        r_exp = DraftReminderRecipient.objects.create(
            batch=stalled_expired,
            submission=sub2,
            user=other_speaker,
            status=DraftReminderRecipientStatus.SENDING,
            sent_at=now() - timedelta(minutes=10),
        )

        unreconciled_completed = DraftReminderBatch.objects.create(
            event=event,
            subject='Unreconciled',
            text='text',
            status=DraftReminderBatchStatus.COMPLETED,
            total_count=1,
            sent_count=1,
            reconciled=False,
            created_at=now() - timedelta(minutes=2),
        )
        DraftReminderRecipient.objects.create(
            batch=unreconciled_completed,
            submission=sub1,
            user=speaker_user,
            status=DraftReminderRecipientStatus.SENT,
            sent_at=now() - timedelta(minutes=2),
        )

    with (
        patch('eventyay.common.tasks.send_draft_reminder_batch.apply_async') as mock_apply,
        patch('eventyay.common.tasks.record_usage') as mock_record,
    ):
        recover_draft_reminder_batches(sender=None)

    mock_apply.assert_called_once_with(args=[stalled_pending.pk])
    mock_record.assert_called_once()
    assert mock_record.call_args.kwargs['quantity'] == 1
    assert mock_record.call_args.kwargs['source_id'] == unreconciled_completed.uuid.hex

    with scopes_disabled():
        stalled_expired.refresh_from_db()
        r_exp.refresh_from_db()
        unreconciled_completed.refresh_from_db()
        assert stalled_expired.status == DraftReminderBatchStatus.FAILED
        assert stalled_expired.sent_count == 0
        assert stalled_expired.reconciled is True
        assert r_exp.status == DraftReminderRecipientStatus.UNCONFIRMED
        assert unreconciled_completed.reconciled is True


@pytest.mark.django_db
def test_compose_draft_reminders_counts_in_flight_batches_against_allowance(
    organizer_client, event, team, speaker_user, other_speaker
):
    """In-flight un-reconciled batches count toward remaining organizer allowance in ComposeDraftReminders."""
    with scope(organizer=event.organizer, event=event):
        team.can_change_submissions = True
        team.save(update_fields=['can_change_submissions'])
        make_draft_submission(event, speaker_user, title='Draft 1')
        in_flight_batch = DraftReminderBatch.objects.create(
            event=event,
            subject='Existing',
            text='Body',
            status=DraftReminderBatchStatus.SENDING,
            total_count=1,
            reconciled=False,
        )
        DraftReminderRecipient.objects.create(
            batch=in_flight_batch,
            user=other_speaker,
            status=DraftReminderRecipientStatus.PENDING,
        )

    url = reverse(
        'orga:mails.compose.draft_reminders',
        kwargs={'organizer': event.organizer.slug, 'event': event.slug},
    )

    def check_limit(organizer, capability, *, event, quantity):
        return EntitlementDecision(allowed=quantity <= 1, message='Quota exceeded')

    with (
        patch('eventyay.orga.views.mails.check_entitlement', side_effect=check_limit) as mock_check,
        patch('eventyay.orga.views.mails.send_draft_reminder_batch.apply_async') as mock_apply,
    ):
        response = organizer_client.post(
            url,
            data={'subject_0': 'Second batch', 'text_0': 'Submit {submission_title}.'},
        )

    assert response.status_code == 200
    assert mock_check.call_args.kwargs['quantity'] == 2
    mock_apply.assert_not_called()


@pytest.mark.django_db
def test_standard_bulk_composer_and_draft_to_outbox_respect_reserved_draft_reminders(
    organizer_client, event, team, speaker_user, other_speaker
):
    """Standard bulk mail composer and DraftToOutbox include unreconciled draft reminder reservations."""
    with scope(organizer=event.organizer, event=event):
        team.can_change_submissions = True
        team.save(update_fields=['can_change_submissions'])
        sub_type = SubmissionType.objects.filter(event=event).first() or SubmissionType.objects.create(
            event=event, name='Talk'
        )
        submitted = Submission.objects.create(
            event=event,
            title='Submitted Talk',
            state=SubmissionStates.SUBMITTED,
            submission_type=sub_type,
        )
        submitted.speakers.add(speaker_user)
        draft_mail = QueuedMail.objects.create(
            event=event,
            to=speaker_user.email,
            subject='Saved draft',
            text='Body',
            is_draft=True,
        )
        in_flight_batch = DraftReminderBatch.objects.create(
            event=event,
            subject='Pending Reminder',
            text='Finish your draft.',
            status=DraftReminderBatchStatus.SENDING,
            total_count=1,
            reconciled=False,
        )
        DraftReminderRecipient.objects.create(
            batch=in_flight_batch,
            user=other_speaker,
            status=DraftReminderRecipientStatus.PENDING,
        )

    compose_url = reverse(
        'orga:mails.compose.sessions',
        kwargs={'organizer': event.organizer.slug, 'event': event.slug},
    )
    move_url = reverse(
        'orga:mails.draft.to_outbox',
        kwargs={'organizer': event.organizer.slug, 'event': event.slug, 'pk': draft_mail.pk},
    )

    def check_limit(organizer, capability, *, event, quantity):
        return EntitlementDecision(allowed=quantity <= 1, message='Quota exceeded')

    with patch('eventyay.orga.views.mails.check_entitlement', side_effect=check_limit) as mock_check:
        compose_response = organizer_client.post(
            compose_url,
            data={
                'state': 'submitted',
                'bcc': '',
                'cc': '',
                'reply_to': '',
                'subject_0': 'Bulk update',
                'text_0': 'Hello speakers',
            },
        )
        assert compose_response.status_code == 200
        assert 'Quota exceeded' in compose_response.context['form'].non_field_errors()
        assert mock_check.call_args.kwargs['quantity'] == 2

        move_response = organizer_client.post(move_url)
        assert move_response.status_code == 302
        assert mock_check.call_args.kwargs['quantity'] == 2

    with scopes_disabled():
        draft_mail.refresh_from_db()
        assert draft_mail.is_draft is True
        assert QueuedMail.objects.filter(event=event, subject='Bulk update').count() == 0


@pytest.mark.django_db
def test_recipient_specific_smtp_451_does_not_block_other_recipients(event, speaker_user, other_speaker):
    """A recipient-specific SMTP 451 must not block later healthy recipients or mark them FAILED on retry exhaustion."""
    with scope(organizer=event.organizer, event=event):
        sub1 = make_draft_submission(event, speaker_user, title='Draft 1')
        sub2 = make_draft_submission(event, other_speaker, title='Draft 2')
        batch = DraftReminderBatch.objects.create(
            event=event,
            subject='Reminder',
            text='Please submit {submission_title}.',
            status=DraftReminderBatchStatus.PENDING,
            total_count=2,
        )
        r1 = DraftReminderRecipient.objects.create(
            batch=batch,
            submission=sub1,
            user=speaker_user,
            status=DraftReminderRecipientStatus.PENDING,
        )
        r2 = DraftReminderRecipient.objects.create(
            batch=batch,
            submission=sub2,
            user=other_speaker,
            status=DraftReminderRecipientStatus.PENDING,
        )

    attempted_recipients = []

    def fake_send(mail_self, *, synchronous=False, sensitive=False):
        recipient_email = (mail_self.to or '').strip().lower()
        attempted_recipients.append(recipient_email)
        if recipient_email == speaker_user.email.lower():
            raise SMTPResponseException(451, b'Temporary recipient rejection')

    with (
        patch.object(QueuedMail, 'send', autospec=True, side_effect=fake_send),
        patch('eventyay.common.tasks.record_usage') as mock_record,
    ):
        send_draft_reminder_batch.apply(args=[batch.pk])

    with scopes_disabled():
        batch.refresh_from_db()
        r1.refresh_from_db()
        r2.refresh_from_db()
        assert r2.status == DraftReminderRecipientStatus.SENT
        assert r1.status == DraftReminderRecipientStatus.FAILED
        assert batch.sent_count == 1
        assert batch.failed_count == 1
        assert batch.reconciled is True

    assert attempted_recipients.count(other_speaker.email) == 1
    assert attempted_recipients.count(speaker_user.email) >= 2
    mock_record.assert_called_once()
    assert mock_record.call_args.kwargs['quantity'] == 1


@pytest.mark.django_db
@override_settings(
    DEBUG=False,
    EMAIL_BACKEND='django.core.mail.backends.dummy.EmailBackend',
)
def test_production_debug_domain_filtered_recipient_is_skipped_not_billed(event, user):
    """In production mode, DEBUG_DOMAINS filtering skips delivery without marking SENT or charging quota."""
    filtered_speaker = User.objects.create_user(
        email='filtered-speaker@example.org',
        password='testpass123',
        fullname='Filtered Speaker',
        locale='en',
    )
    make_draft_submission(event, filtered_speaker, title='Filtered Draft')

    with scope(event=event):
        form = DraftRemindersForm(
            event=event,
            data={'subject_0': 'Reminder', 'text_0': 'Submit {submission_title}.'},
        )
        assert form.is_valid()
        batch = form.save(created_by=user)

    with (
        patch('django.core.mail.backends.dummy.EmailBackend.send_messages') as mock_backend_send,
        patch('eventyay.common.tasks.record_usage') as mock_record,
    ):
        send_draft_reminder_batch(batch.pk)
        mock_backend_send.assert_not_called()
        mock_record.assert_not_called()

    with scopes_disabled():
        batch.refresh_from_db()
        recipient = batch.recipients.get()
        assert recipient.status == DraftReminderRecipientStatus.SKIPPED
        assert recipient.sent_at is None
        assert batch.status == DraftReminderBatchStatus.COMPLETED
        assert batch.sent_count == 0
        assert batch.skipped_count == 1
        assert batch.reconciled is True


@pytest.mark.django_db
def test_ambiguous_apply_async_failure_preserves_batch_and_worker_progress(
    organizer_client, event, team, speaker_user
):
    """If apply_async raises after the broker accepted and a worker progressed, live/terminal state is preserved."""
    with scope(organizer=event.organizer, event=event):
        team.can_change_submissions = True
        team.save(update_fields=['can_change_submissions'])
        make_draft_submission(event, speaker_user, title='Ambiguous Publish Draft')

    url = reverse(
        'orga:mails.compose.draft_reminders',
        kwargs={'organizer': event.organizer.slug, 'event': event.slug},
    )

    def accept_and_progress_then_raise(*, args):
        # Simulate broker accepting publication and worker executing before producer loses ACK.
        batch_pk = args[0]
        with patch('eventyay.common.tasks.record_usage', side_effect=OperationalError('Billing DB down')):
            send_draft_reminder_batch(batch_pk)
        raise ConnectionError('Lost broker ACK after publish')

    with (
        patch(
            'eventyay.orga.views.mails.check_entitlement',
            return_value=EntitlementDecision(allowed=True),
        ),
        patch(
            'eventyay.orga.views.mails.send_draft_reminder_batch.apply_async',
            side_effect=accept_and_progress_then_raise,
        ),
    ):
        response = organizer_client.post(
            url,
            data={'subject_0': 'Reminder', 'text_0': 'Submit {submission_title}.'},
            follow=True,
        )

    assert response.status_code == 200
    assert b'please do not resend to avoid duplicates' in response.content

    with scopes_disabled():
        batch = DraftReminderBatch.objects.get()
        recipient = batch.recipients.get()
        # Producer exception must NOT overwrite worker progress or mark reconciled without billing.
        assert batch.status == DraftReminderBatchStatus.COMPLETED
        assert batch.sent_count == 1
        assert batch.failed_count == 0
        assert batch.reconciled is False
        assert recipient.status == DraftReminderRecipientStatus.SENT

    # Periodic recovery reconciles the delivered batch once billing recovers without resending.
    cache.clear()
    with patch('eventyay.common.tasks.record_usage') as mock_record:
        recover_draft_reminder_batches(sender=None)
        mock_record.assert_called_once()
        assert mock_record.call_args.kwargs['quantity'] == 1

    with scopes_disabled():
        batch.refresh_from_db()
        assert batch.reconciled is True


@pytest.mark.django_db
def test_reconciliation_groups_sent_deliveries_by_effective_delivery_period(
    event, speaker_user, other_speaker, user
):
    """Reconciliation emits per-month usage events with occurred_at and stable period idempotency keys."""
    sub1 = make_draft_submission(event, speaker_user, title='Dec Draft')
    sub2 = make_draft_submission(event, other_speaker, title='Jan Draft')

    dec_sent_at = datetime(2026, 12, 31, 23, 55, 0, tzinfo=dt_timezone.utc)
    jan_sent_at = datetime(2027, 1, 1, 0, 5, 0, tzinfo=dt_timezone.utc)

    with scope(event=event):
        batch = DraftReminderBatch.objects.create(
            event=event,
            created_by=user,
            subject='Cross-Month Batch',
            text='Body',
            status=DraftReminderBatchStatus.COMPLETED,
            total_count=2,
            sent_count=2,
            reconciled=False,
            created_at=dec_sent_at,
            completed_at=jan_sent_at,
        )
        DraftReminderRecipient.objects.create(
            batch=batch,
            submission=sub1,
            user=speaker_user,
            status=DraftReminderRecipientStatus.SENT,
            sent_at=dec_sent_at,
        )
        DraftReminderRecipient.objects.create(
            batch=batch,
            submission=sub2,
            user=other_speaker,
            status=DraftReminderRecipientStatus.SENT,
            sent_at=jan_sent_at,
        )

    recorded_signals = []

    def signal_receiver(sender, **kwargs):
        recorded_signals.append((sender, kwargs))

    entitlement_usage_recorded.connect(signal_receiver)
    try:
        with scope(event=event):
            reconcile_draft_reminder_batch_allowance(batch)
    finally:
        entitlement_usage_recorded.disconnect(signal_receiver)

    assert len(recorded_signals) == 2
    dec_kwargs = recorded_signals[0][1]
    jan_kwargs = recorded_signals[1][1]

    assert dec_kwargs['quantity'] == 1
    assert dec_kwargs['idempotency_key'] == f'bulk_mail_draft_reminders_{batch.uuid.hex}_2026-12'
    assert dec_kwargs['occurred_at'] == dec_sent_at
    assert dec_kwargs['metadata']['accounting_period'] == '2026-12'

    assert jan_kwargs['quantity'] == 1
    assert jan_kwargs['idempotency_key'] == f'bulk_mail_draft_reminders_{batch.uuid.hex}_2027-01'
    assert jan_kwargs['occurred_at'] == jan_sent_at
    assert jan_kwargs['metadata']['accounting_period'] == '2027-01'


@pytest.mark.django_db
def test_sensitive_draft_reminder_ignores_event_default_bcc(event, speaker_user, user):
    """Sensitive draft reminders must remain single-recipient even when event mail_bcc is set."""
    event.settings.mail_bcc = 'archive@example.org, oversight@example.org'
    sub = make_draft_submission(event, speaker_user, title='Private Draft')

    with scope(event=event):
        batch = DraftReminderBatch.objects.create(
            event=event,
            created_by=user,
            subject='Finish your draft',
            text='Please submit {submission_title}.',
            total_count=1,
        )
        DraftReminderRecipient.objects.create(
            batch=batch,
            submission=sub,
            user=speaker_user,
        )

    djmail.outbox.clear()
    send_draft_reminder_batch(batch.pk)

    assert len(djmail.outbox) == 1
    sent_msg = djmail.outbox[0]
    assert sent_msg.to == [speaker_user.email]
    assert sent_msg.cc == []
    assert sent_msg.bcc == []
    assert sent_msg.recipients() == [speaker_user.email]


@pytest.mark.django_db
def test_reserved_draft_reminder_count_scopes_sent_rows_to_delivery_month(
    event, speaker_user, other_speaker, user
):
    """Unreconciled SENT rows only reserve quota for their effective UTC delivery month."""
    third_speaker = User.objects.create_user(
        email='speaker3@example.com',
        password='testpass123',
        fullname='Third Speaker',
        locale='en',
    )
    sub_dec = make_draft_submission(event, speaker_user, title='Dec Draft')
    sub_jan = make_draft_submission(event, other_speaker, title='Jan Draft')
    sub_pending = make_draft_submission(event, third_speaker, title='Pending Draft')

    dec_sent_at = datetime(2026, 12, 31, 23, 55, 0, tzinfo=dt_timezone.utc)
    jan_sent_at = datetime(2027, 1, 1, 0, 5, 0, tzinfo=dt_timezone.utc)

    with scope(event=event):
        batch = DraftReminderBatch.objects.create(
            event=event,
            created_by=user,
            subject='Cross-Month Unreconciled Batch',
            text='Body',
            status=DraftReminderBatchStatus.SENDING,
            total_count=3,
            sent_count=2,
            reconciled=False,
            created_at=dec_sent_at,
        )
        DraftReminderRecipient.objects.create(
            batch=batch,
            submission=sub_dec,
            user=speaker_user,
            status=DraftReminderRecipientStatus.SENT,
            sent_at=dec_sent_at,
        )
        DraftReminderRecipient.objects.create(
            batch=batch,
            submission=sub_jan,
            user=other_speaker,
            status=DraftReminderRecipientStatus.SENT,
            sent_at=jan_sent_at,
        )
        DraftReminderRecipient.objects.create(
            batch=batch,
            submission=sub_pending,
            user=third_speaker,
            status=DraftReminderRecipientStatus.PENDING,
        )

    # In January before recovery: counts Jan SENT + PENDING (2), excluding Dec SENT.
    assert (
        get_reserved_draft_reminder_count(
            event.organizer_id,
            at=datetime(2027, 1, 1, 0, 10, 0, tzinfo=dt_timezone.utc),
        )
        == 2
    )
    # In December: counts Dec SENT + PENDING (2), excluding Jan SENT.
    assert (
        get_reserved_draft_reminder_count(
            event.organizer_id,
            at=datetime(2026, 12, 31, 23, 59, 0, tzinfo=dt_timezone.utc),
        )
        == 2
    )
    # In February: neither Dec nor Jan SENT counts, only in-flight PENDING (1).
    assert (
        get_reserved_draft_reminder_count(
            event.organizer_id,
            at=datetime(2027, 2, 1, 0, 0, 0, tzinfo=dt_timezone.utc),
        )
        == 1
    )


@pytest.mark.django_db
def test_render_error_fails_only_affected_recipient_and_continues_batch(
    event, speaker_user, other_speaker, user, caplog
):
    """A template rendering SendMailException for one recipient must not block later recipients."""
    sub1 = make_draft_submission(event, speaker_user, title='Broken Draft')
    sub2 = make_draft_submission(event, other_speaker, title='Healthy Draft')

    with scope(event=event):
        batch = DraftReminderBatch.objects.create(
            event=event,
            created_by=user,
            subject='Finish your draft',
            text='Please submit {submission_title}.',
            total_count=2,
        )
        r1 = DraftReminderRecipient.objects.create(batch=batch, submission=sub1, user=speaker_user)
        r2 = DraftReminderRecipient.objects.create(batch=batch, submission=sub2, user=other_speaker)

    djmail.outbox.clear()
    original_to_mail = MailTemplate.to_mail

    def flaky_to_mail(self, *args, **kwargs):
        if kwargs.get('user') == speaker_user:
            raise SendMailException('Experienced error when rendering email text.', already_logged=True)
        return original_to_mail(self, *args, **kwargs)

    with (
        patch.object(MailTemplate, 'to_mail', autospec=True, side_effect=flaky_to_mail),
        patch('eventyay.common.tasks.record_usage') as mock_record,
        caplog.at_level('WARNING'),
    ):
        send_draft_reminder_batch.apply(args=[batch.pk], throw=True)

    assert len(djmail.outbox) == 1
    assert djmail.outbox[0].to == [other_speaker.email]
    assert speaker_user.email not in caplog.text

    with scopes_disabled():
        batch.refresh_from_db()
        r1.refresh_from_db()
        r2.refresh_from_db()
        assert batch.status == DraftReminderBatchStatus.COMPLETED
        assert batch.sent_count == 1
        assert batch.failed_count == 1
        assert batch.reconciled is True
        assert r1.status == DraftReminderRecipientStatus.FAILED
        assert r1.error == 'SendMailException: render failed'
        assert speaker_user.email not in r1.error
        assert r2.status == DraftReminderRecipientStatus.SENT

    mock_record.assert_called_once()
    assert mock_record.call_args.kwargs['quantity'] == 1


@pytest.mark.django_db
def test_periodic_recovery_purges_expired_reconciled_batches_and_preserves_unreconciled(
    event, speaker_user, other_speaker, user
):
    """Scheduled periodic recovery removes expired reconciled batches and keeps unreconciled ones."""
    sub1 = make_draft_submission(event, speaker_user, title='Expired Reconciled')
    sub2 = make_draft_submission(event, other_speaker, title='Expired Unreconciled')

    with scope(event=event):
        expired_reconciled = DraftReminderBatch.objects.create(
            event=event,
            created_by=user,
            subject='Old Reconciled',
            text='Body',
            status=DraftReminderBatchStatus.COMPLETED,
            total_count=1,
            sent_count=1,
            reconciled=True,
            created_at=now() - timedelta(days=10),
        )
        expired_reconciled_recipient = DraftReminderRecipient.objects.create(
            batch=expired_reconciled,
            submission=sub1,
            user=speaker_user,
            status=DraftReminderRecipientStatus.SENT,
            sent_at=now() - timedelta(days=10),
        )

        expired_unreconciled = DraftReminderBatch.objects.create(
            event=event,
            created_by=user,
            subject='Old Unreconciled',
            text='Body',
            status=DraftReminderBatchStatus.COMPLETED,
            total_count=1,
            sent_count=1,
            reconciled=False,
            created_at=now() - timedelta(days=10),
        )
        expired_unreconciled_recipient = DraftReminderRecipient.objects.create(
            batch=expired_unreconciled,
            submission=sub2,
            user=other_speaker,
            status=DraftReminderRecipientStatus.SENT,
            sent_at=now() - timedelta(days=10),
        )

        recent_reconciled = DraftReminderBatch.objects.create(
            event=event,
            created_by=user,
            subject='Recent Reconciled',
            text='Body',
            status=DraftReminderBatchStatus.COMPLETED,
            total_count=1,
            sent_count=1,
            reconciled=True,
            created_at=now() - timedelta(days=2),
        )
        recent_reconciled_recipient = DraftReminderRecipient.objects.create(
            batch=recent_reconciled,
            submission=sub1,
            user=speaker_user,
            status=DraftReminderRecipientStatus.SENT,
            sent_at=now() - timedelta(days=2),
        )

    assert any(
        (entry[1]() if callable(entry[1]) else entry[1]) is cleanup_expired_draft_reminder_batches
        for entry in periodic_task.receivers
    )

    # Recovery owns retry/reconciliation and does not purge expired reconciled records
    cache.clear()
    with patch('eventyay.common.tasks.record_usage', side_effect=OperationalError('Billing DB down')):
        recover_draft_reminder_batches(sender=None)

    with scopes_disabled():
        assert DraftReminderBatch.all_objects.filter(pk=expired_reconciled.pk).exists()

    # Scheduled retention receiver removes expired reconciled records and preserves unreconciled ones
    cache.clear()
    cleanup_expired_draft_reminder_batches(sender=None)

    with scopes_disabled():
        assert not DraftReminderBatch.all_objects.filter(pk=expired_reconciled.pk).exists()
        assert not DraftReminderRecipient.all_objects.filter(pk=expired_reconciled_recipient.pk).exists()
        assert DraftReminderBatch.all_objects.filter(pk=expired_unreconciled.pk).exists()
        assert DraftReminderRecipient.all_objects.filter(pk=expired_unreconciled_recipient.pk).exists()
        assert DraftReminderBatch.all_objects.filter(pk=recent_reconciled.pk).exists()
        assert DraftReminderRecipient.all_objects.filter(pk=recent_reconciled_recipient.pk).exists()


@pytest.mark.django_db
def test_batch_preloads_speaker_names_once_for_multiple_recipients(event, user):
    """Worker preloads event speaker names once per batch instead of querying per recipient."""
    speakers = []
    submissions = []
    for idx in range(4):
        sp = User.objects.create_user(
            email=f'preload-speaker-{idx}@example.com',
            password='testpass123',
            fullname=f'Account Name {idx}',
            locale='en',
        )
        with scope(event=event):
            SpeakerProfile.objects.update_or_create(
                event=event,
                user=sp,
                defaults={'display_name': f'Event Speaker {idx}'},
            )
        sub = make_draft_submission(event, sp, title=f'Draft {idx}')
        speakers.append(sp)
        submissions.append(sub)

    with scope(event=event):
        batch = DraftReminderBatch.objects.create(
            event=event,
            created_by=user,
            subject='Finish your draft',
            text='Hello {name}, speakers: {speakers}.',
            total_count=len(speakers),
        )
        DraftReminderRecipient.objects.bulk_create([
            DraftReminderRecipient(batch=batch, submission=sub, user=sp)
            for sub, sp in zip(submissions, speakers)
        ])

    djmail.outbox.clear()
    profile_table = SpeakerProfile._meta.db_table
    with (
        patch('eventyay.common.tasks.record_usage'),
        CaptureQueriesContext(connection) as queries,
    ):
        send_draft_reminder_batch(batch.pk)

    speaker_profile_queries = [q['sql'] for q in queries if profile_table in q['sql']]
    assert len(speaker_profile_queries) == 1
    assert len(djmail.outbox) == 4
    bodies = {msg.to[0]: msg.body for msg in djmail.outbox}
    for idx, sp in enumerate(speakers):
        assert f'Event Speaker {idx}' in bodies[sp.email]


@pytest.mark.django_db
def test_unexpected_programming_error_surfaces_without_retrying_or_failing_pending(
    event, speaker_user, other_speaker, user
):
    """Unexpected programming errors must surface instead of retrying and failing pending recipients."""
    sub1 = make_draft_submission(event, speaker_user, title='Draft 1')
    sub2 = make_draft_submission(event, other_speaker, title='Draft 2')

    with scope(event=event):
        batch = DraftReminderBatch.objects.create(
            event=event,
            created_by=user,
            subject='Finish your draft',
            text='Please submit {submission_title}.',
            total_count=2,
        )
        r1 = DraftReminderRecipient.objects.create(batch=batch, submission=sub1, user=speaker_user)
        r2 = DraftReminderRecipient.objects.create(batch=batch, submission=sub2, user=other_speaker)

    with (
        patch.object(MailTemplate, 'to_mail', side_effect=TypeError('unexpected bug')),
        pytest.raises(TypeError, match='unexpected bug'),
    ):
        send_draft_reminder_batch.apply(args=[batch.pk], throw=True)

    with scopes_disabled():
        batch.refresh_from_db()
        r1.refresh_from_db()
        r2.refresh_from_db()
        assert batch.status == DraftReminderBatchStatus.SENDING
        assert batch.failed_count == 0
        assert r1.status == DraftReminderRecipientStatus.PENDING
        assert r2.status == DraftReminderRecipientStatus.PENDING


@pytest.mark.django_db
def test_compose_draft_reminders_singular_plural_confirmation_and_broker_error_logging(
    organizer_client, event, team, speaker_user, other_speaker, caplog
):
    """Singular/plural confirmation messages work and broker failures log only batch ID and error type."""
    with scope(organizer=event.organizer, event=event):
        team.can_change_submissions = True
        team.save(update_fields=['can_change_submissions'])
        make_draft_submission(event, speaker_user, title='Single Draft')

    url = reverse(
        'orga:mails.compose.draft_reminders',
        kwargs={'organizer': event.organizer.slug, 'event': event.slug},
    )

    with (
        patch('eventyay.orga.views.mails.check_entitlement', return_value=EntitlementDecision(allowed=True)),
        patch('eventyay.orga.views.mails.send_draft_reminder_batch.apply_async'),
    ):
        single_resp = organizer_client.post(
            url,
            data={'subject_0': 'Reminder', 'text_0': 'Submit {submission_title}.'},
            follow=True,
        )
    assert single_resp.status_code == 200
    assert b'1 reminder email has been queued for sending.' in single_resp.content
    assert b'1 reminder emails' not in single_resp.content

    with scope(event=event):
        make_draft_submission(event, other_speaker, title='Second Draft')

    with (
        patch('eventyay.orga.views.mails.check_entitlement', return_value=EntitlementDecision(allowed=True)),
        patch('eventyay.orga.views.mails.send_draft_reminder_batch.apply_async'),
    ):
        plural_resp = organizer_client.post(
            url,
            data={'subject_0': 'Reminder', 'text_0': 'Submit {submission_title}.'},
            follow=True,
        )
    assert plural_resp.status_code == 200
    assert b'2 reminder emails have been queued for sending.' in plural_resp.content

    caplog.clear()
    with (
        patch('eventyay.orga.views.mails.check_entitlement', return_value=EntitlementDecision(allowed=True)),
        patch(
            'eventyay.orga.views.mails.send_draft_reminder_batch.apply_async',
            side_effect=KombuError('amqp://secret-user:secret-pass@broker/vhost'),
        ),
        caplog.at_level('ERROR'),
    ):
        broker_resp = organizer_client.post(
            url,
            data={'subject_0': 'Reminder', 'text_0': 'Submit {submission_title}.'},
            follow=True,
        )
    assert broker_resp.status_code == 200
    assert b'please do not resend to avoid duplicates' in broker_resp.content
    assert 'KombuError' in caplog.text
    assert 'secret-user' not in caplog.text
    assert 'secret-pass' not in caplog.text

    with (
        patch('eventyay.orga.views.mails.check_entitlement', return_value=EntitlementDecision(allowed=True)),
        patch(
            'eventyay.orga.views.mails.send_draft_reminder_batch.apply_async',
            side_effect=RuntimeError('unexpected view error'),
        ),
        pytest.raises(RuntimeError, match='unexpected view error'),
    ):
        organizer_client.post(
            url,
            data={'subject_0': 'Reminder', 'text_0': 'Submit {submission_title}.'},
        )


def test_shared_retry_smtp_codes_unchanged_while_draft_reminder_retries_451():
    """Shared talk-mail RETRY_SMTP_CODES stays unchanged; 451 retry stays reminder-specific."""
    assert 451 not in RETRY_SMTP_CODES
    assert 451 in DRAFT_REMINDER_RETRY_SMTP_CODES


@pytest.mark.django_db
def test_reconciliation_programming_error_surfaces_instead_of_being_swallowed(
    event, speaker_user, user
):
    """Unexpected programming errors in reconciliation must surface rather than being swallowed."""
    sub = make_draft_submission(event, speaker_user, title='Buggy Reconcile')
    with scope(event=event):
        batch = DraftReminderBatch.objects.create(
            event=event,
            created_by=user,
            subject='Finish your draft',
            text='Body',
            status=DraftReminderBatchStatus.SENDING,
            total_count=1,
            sent_count=1,
            reconciled=False,
        )
        DraftReminderRecipient.objects.create(
            batch=batch,
            submission=sub,
            user=speaker_user,
            status=DraftReminderRecipientStatus.SENT,
            sent_at=now(),
        )

    with (
        scope(event=event),
        patch('eventyay.common.tasks.record_usage', side_effect=TypeError('reconcile bug')),
        pytest.raises(TypeError, match='reconcile bug'),
    ):
        finalize_draft_reminder_batch(batch.pk)

    cache.clear()
    with (
        patch('eventyay.common.tasks.record_usage', side_effect=TypeError('periodic bug')),
        pytest.raises(TypeError, match='periodic bug'),
    ):
        recover_draft_reminder_batches(sender=None)

