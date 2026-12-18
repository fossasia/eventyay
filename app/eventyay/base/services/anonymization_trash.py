import json
import logging
import os
from contextlib import ExitStack
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.core.files.storage import FileSystemStorage, default_storage
from django.core.serializers.json import DjangoJSONEncoder
from django.db import transaction
from django.db.models import Q
from django.db.models.deletion import ProtectedError
from django.db.models.signals import post_delete, pre_delete
from django.dispatch import receiver
from django.utils.timezone import now
from django.utils.translation import gettext_lazy as _
from django_scopes import scope, scopes_disabled

from eventyay.base.models import EventAnonymizationRun, EventAnonymizationSnapshotPart
from eventyay.base.models.event import AnonymizationFileDeletion
from eventyay.base.models.profile import SPEAKER_PHOTO_FIELDS
from eventyay.base.settings import GlobalSettingsObject
from eventyay.base.signals import periodic_task


logger = logging.getLogger(__name__)
EVENT_PART = 0
SNAPSHOT_VERSION = 1


def trash_storage() -> FileSystemStorage:
    return FileSystemStorage(
        location=Path(settings.DATA_DIR) / 'private' / 'anonymization-trash',
        file_permissions_mode=0o600,
        directory_permissions_mode=0o700,
    )


def initialize_snapshot(run: EventAnonymizationRun) -> None:
    """Reserve the private directory and key before any order transaction writes to storage."""
    if run.keep_trash and run.snapshot_expires is None:
        run.snapshot_path = run.snapshot_path or uuid4().hex
        run.snapshot_key = Fernet.generate_key().decode('ascii')
        run.snapshot_expires = now() + timedelta(days=GlobalSettingsObject().settings.ticketing_retention_trash_days)
        run.save(update_fields=['snapshot_path', 'snapshot_key', 'snapshot_expires'])


def snapshot_is_live(run: EventAnonymizationRun) -> bool:
    return bool(run.snapshot_path and run.snapshot_key and run.snapshot_expires and run.snapshot_expires > now())


def should_save_snapshot(run: EventAnonymizationRun) -> bool:
    if run.keep_trash and not snapshot_is_live(run):
        raise ValidationError(_('An encrypted copy is required before anonymization can continue.'))
    return run.keep_trash


def part_path(run: EventAnonymizationRun, order_id: int) -> str:
    return f'{run.snapshot_path}/{order_id}.fernet'


def save_part(run: EventAnonymizationRun, order_id: int, data: dict) -> None:
    # Only the transaction holding the run lock writes files. A leftover file without
    # a committed part can be safely replaced after an interrupted attempt.
    EventAnonymizationSnapshotPart.objects.create(run=run, order_id=order_id)
    payload = {'version': SNAPSHOT_VERSION, 'run': run.pk, 'event': run.event_id, 'order': order_id, 'data': data}
    encrypted = Fernet(run.snapshot_key).encrypt(json.dumps(payload, cls=DjangoJSONEncoder).encode())
    storage = trash_storage()
    path = part_path(run, order_id)
    storage.delete(path)
    storage.save(path, ContentFile(encrypted))


def read_part(run: EventAnonymizationRun, order_id: int) -> dict:
    try:
        with trash_storage().open(part_path(run, order_id), 'rb') as handle:
            payload = json.loads(Fernet(run.snapshot_key).decrypt(handle.read()))
        if (
            payload['version'] == SNAPSHOT_VERSION
            and payload['run'] == run.pk
            and payload['event'] == run.event_id
            and payload['order'] == order_id
            and isinstance(payload['data'], dict)
        ):
            return payload['data']
    except (OSError, InvalidToken, ValueError, KeyError, TypeError):
        pass
    raise ValidationError(_('The encrypted copy is missing or cannot be read.'))


def part_exists(run: EventAnonymizationRun, order_id: int) -> bool:
    return EventAnonymizationSnapshotPart.objects.filter(run=run, order_id=order_id).exists()


def write_encrypted(run: EventAnonymizationRun, path: str, content: bytes) -> None:
    """Replace ``path`` in one step, so a crash never leaves a copy that is half written or missing."""
    storage = trash_storage()
    target = Path(storage.path(path))
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporary = target.with_name(f'.{target.name}.{uuid4().hex}.tmp')
    try:
        with open(temporary, 'xb') as handle:
            os.chmod(temporary, 0o600)
            handle.write(Fernet(run.snapshot_key).encrypt(content))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, target)
    finally:
        if temporary.exists():
            temporary.unlink()


def merge_missing(existing: dict, additions: dict, depth: int) -> bool:
    """
    Add the entries of ``additions`` that ``existing`` lacks, down to ``depth`` levels. Entries that exist
    already are never replaced: they hold the data from before the first anonymization, while additions are
    read later and may already be anonymized.
    """
    changed = False
    for key, value in additions.items():
        if key not in existing:
            existing[key] = value
            changed = True
        elif depth > 1 and isinstance(existing[key], dict) and isinstance(value, dict):
            changed = merge_missing(existing[key], value, depth - 1) or changed
    return changed


def update_part(run: EventAnonymizationRun, order_id: int, additions: dict) -> bool:
    """
    Add snapshot data that a newer anonymizer collects to an encrypted part written by an older version.

    Order parts map anonymizer identifiers to groups, the event part maps group names to rows. Only missing
    anonymizers and groups are added. Call this while holding the lock of the run.
    """
    data = read_part(run, order_id)
    if not merge_missing(data, additions, depth=1 if order_id == EVENT_PART else 2):
        return False
    payload = {'version': SNAPSHOT_VERSION, 'run': run.pk, 'event': run.event_id, 'order': order_id, 'data': data}
    write_encrypted(run, part_path(run, order_id), json.dumps(payload, cls=DjangoJSONEncoder).encode())
    return True


class SnapshotFiles:
    """
    Encrypted copies of stored files that an anonymizer removes, such as uploaded answers. They are kept
    next to the order's part, so restoring can bring them back and purging the copy deletes them.
    """

    def __init__(self, run: EventAnonymizationRun, order_id: int, rollback: ExitStack | None = None):
        self.run = run
        self.order_id = order_id
        self.rollback = rollback

    def track_restore(self, file) -> None:
        if self.rollback is not None:
            self.rollback.callback(self._remove_restore, file.storage, file.name)

    def _remove_restore(self, storage, name: str) -> None:
        # ExitStack runs after the restore transaction rolls back, while the event is still scoped.
        try:
            storage.delete(name)
        except OSError:
            AnonymizationFileDeletion.objects.create(event_id=self.run.event_id, path=name)
            logger.warning('Queued failed restore cleanup for run %s', self.run.pk)

    def path(self, key: str) -> str:
        return f'{self.run.snapshot_path}/{self.order_id}-{key}.fernet'

    def save(self, key: str, content: bytes) -> None:
        write_encrypted(self.run, self.path(key), content)

    def read(self, key: str) -> bytes | None:
        try:
            with trash_storage().open(self.path(key), 'rb') as handle:
                return Fernet(self.run.snapshot_key).decrypt(handle.read())
        except FileNotFoundError:
            return None
        except (OSError, InvalidToken) as error:
            raise ValidationError(_('The encrypted copy is missing or cannot be read.')) from error


def delete_snapshot_files(path: str) -> None:
    storage = trash_storage()
    try:
        directories, files = storage.listdir(path)
    except FileNotFoundError:
        return
    if directories:
        raise OSError('Unexpected directory in anonymization trash')
    for name in files:
        storage.delete(f'{path}/{name}')
    storage.delete(path)


def delete_speaker_photos_on_commit(rows) -> None:
    """Delete anonymized speaker photo files once the current transaction commits."""
    names = [row[field] for row in rows for field in SPEAKER_PHOTO_FIELDS if row.get(field)]

    def _delete() -> None:
        for name in names:
            try:
                default_storage.delete(name)
            except OSError:
                logger.warning('Could not delete anonymized speaker photo %s', name)

    if names:
        transaction.on_commit(_delete, robust=True)


def delete_expired_speaker_photos(run: EventAnonymizationRun) -> None:
    """Delete the photo files named by an encrypted copy that can no longer be restored."""
    try:
        data = read_part(run, EVENT_PART)
    except ValidationError:
        logger.warning('Could not read speaker photo names for anonymization run %s', run.pk)
        return
    delete_speaker_photos_on_commit(data.get('video_speaker_profiles', {}).values())


def purge_snapshot(event_id: int, run_id: int) -> None:
    with scope(event=event_id):
        with transaction.atomic():
            run = EventAnonymizationRun.objects.select_for_update().filter(pk=run_id, event_id=event_id).first()
            if not run or not run.snapshot_path:
                return
            if not run.restored_at and (run.snapshot_expires is None or snapshot_is_live(run)):
                return
            path, expires = run.snapshot_path, run.snapshot_expires
            # Read the names before the key is dropped. A run that never finished has
            # no event part and kept its speaker profiles.
            if not run.restored_at and run.snapshot_key and run.status == run.Status.COMPLETED:
                delete_expired_speaker_photos(run)
            # Revoke access before storage cleanup. If deletion fails, the path is kept for the next pass.
            run.snapshot_key = ''
            run.save(update_fields=['snapshot_key'])
            EventAnonymizationSnapshotPart.objects.filter(run=run).delete()

        with transaction.atomic():
            run = EventAnonymizationRun.objects.select_for_update().filter(pk=run_id, event_id=event_id).first()
            if run and run.snapshot_path == path and run.snapshot_expires == expires and not run.snapshot_key:
                delete_snapshot_files(path)
                run.snapshot_path = ''
                run.save(update_fields=['snapshot_path'])


@receiver(periodic_task, dispatch_uid='purge_event_anonymization_trash')
def purge_expired_snapshots(sender, **kwargs) -> None:
    with scopes_disabled():
        candidates = list(
            EventAnonymizationRun.objects.filter(Q(snapshot_expires__lte=now()) | Q(restored_at__isnull=False))
            .exclude(snapshot_path='')
            .values_list('event_id', 'pk')
        )
    for event_id, run_id in candidates:
        try:
            purge_snapshot(event_id, run_id)
        except OSError:
            logger.exception('Could not clean up the encrypted copy for anonymization run %s', run_id)


@receiver(pre_delete, sender=EventAnonymizationRun)
def protect_pending_file_deletions(sender, instance, **kwargs) -> None:
    # Event-wide runs hold their own deletion journal, including expired cart uploads.
    with scope(event=instance.event_id):
        run = sender.objects.select_for_update().filter(pk=instance.pk)
        pending = run.values_list('pending_file_deletions', flat=True)
        if pending.first():
            raise ProtectedError(_('Retry the pending file deletions before deleting this run.'), [instance])


@receiver(post_delete, sender=EventAnonymizationRun)
def delete_removed_run_snapshot(sender, instance, **kwargs) -> None:
    if instance.snapshot_path:
        transaction.on_commit(lambda: delete_snapshot_files(instance.snapshot_path), robust=True)
