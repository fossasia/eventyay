import logging

from django.core.files.storage import default_storage
from django.db import transaction
from django.dispatch import receiver
from django_scopes import scope

from eventyay.base.models.event import AnonymizationFileDeletion, Event
from eventyay.base.signals import periodic_task


logger = logging.getLogger(__name__)


def flush_deletions(event_id: int, deletion_id: int | None = None) -> None:
    with scope(event=event_id):
        pending = AnonymizationFileDeletion.objects.filter(event_id=event_id)
        if deletion_id is not None:
            pending = pending.filter(pk=deletion_id)
        for entry in pending.iterator():
            default_storage.delete(entry.path)
            entry.delete()


def queue_deletion(event: Event, path: str) -> None:
    # Persist the path in the same transaction that clears its last live reference.
    entry = AnonymizationFileDeletion.objects.create(event=event, path=path)

    def delete_after_commit():
        try:
            flush_deletions(event.pk, entry.pk)
        except OSError:
            # The transaction is already committed. Keep the journal row for the periodic retry.
            logger.warning('File deletion %s for event %s will be retried', entry.pk, event.pk)

    transaction.on_commit(delete_after_commit, robust=True)


@receiver(periodic_task, dispatch_uid='anonymization.retry_file_deletions')
def retry_deletions(sender, **kwargs) -> None:
    events = Event.objects.filter(anonymizationfiledeletion__isnull=False)
    for event_id in events.values_list('pk', flat=True).distinct():
        try:
            flush_deletions(event_id)
        except OSError:
            logger.exception('Could not remove anonymized files for event %s', event_id)
