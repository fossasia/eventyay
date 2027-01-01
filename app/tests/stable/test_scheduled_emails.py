import pytest
from django.utils.timezone import now
from django_scopes import scope

from eventyay.common.signals import process_scheduled_emails
from eventyay.plugins.sendmail.models import EmailQueue


@pytest.mark.django_db
def test_scheduled_emails_skip_due_draft_before_queued_mail(event, mocker):
    due = now()
    with scope(event=event):
        draft = EmailQueue.objects.create(event=event, scheduled_at=due, is_draft=True)
        queued = EmailQueue.objects.create(event=event, scheduled_at=due, subject='Update', message='Hello')
        queued.recipients.create(email='attendee@example.org')

    send = mocker.spy(EmailQueue, 'send')
    transport = mocker.patch('eventyay.plugins.sendmail.models.mail')
    process_scheduled_emails(sender=None)

    send.assert_called_once_with(queued)
    transport.assert_called_once()
    with scope(event=event):
        draft.refresh_from_db()
        queued.refresh_from_db()
    assert draft.is_draft
    assert draft.scheduled_at == due
    assert draft.sent_at is None
    assert queued.sent_at is not None
    assert queued.scheduled_at is None
