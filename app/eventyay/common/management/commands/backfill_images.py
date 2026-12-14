"""Compress stored raster images that exceed a size threshold.

Run on a server after deploying the image compression pipeline to shrink
existing uploads in place and regenerate thumbnails where applicable.

Usage::

    python manage.py backfill_images --backup-dir /path/to/safe/backup
    python manage.py backfill_images --dry-run
    python manage.py backfill_images --min-size-kb 500 --backup-dir /path/to/backup
"""

import logging
import os
import shutil
from contextlib import nullcontext

from django.conf import settings
from django.core.exceptions import FieldDoesNotExist
from django.core.files.storage import default_storage
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import FileField, Model
from django.db.models.constants import LOOKUP_SEP
from django.utils import timezone
from django_scopes import scopes_disabled

from eventyay.base.models import (
    Answer,
    Event,
    Event_SettingsStore,
    Organizer_SettingsStore,
    Product,
    QuestionAnswer,
    Room,
    Submission,
    User,
)
from eventyay.base.signals import register_image_backfill_targets
from eventyay.common.image import (
    get_thumbnail_field_names,
    invalidate_speaker_avatar_caches,
    is_svg_filename,
    process_image,
)
from eventyay.helpers.image_optimize import QUESTION_IMAGE_EXTENSIONS

logger = logging.getLogger(__name__)

IMAGE_TARGETS = {
    'user': (User, 'avatar', True),
    'profile_picture': (User, 'profile_picture', True),
    'submission': (Submission, 'image', False),
    'product': (Product, 'picture', False),
    'room': (Room, 'picture', False),
    'event_logo': (Event, 'logo', False),
    'event_header_image': (Event, 'header_image', False),
    'question_answer': (Answer, 'answer_file', False, True),
    'ticket_question_answer': (QuestionAnswer, 'file', False, True),
}


def get_image_targets():
    """Return core's image targets plus the ones installed plugins register."""
    targets = dict(IMAGE_TARGETS)
    registered_fields = {_stored_field(*target[:2]) for target in targets.values()}
    for receiver, response in register_image_backfill_targets.send_robust(sender=None):
        if isinstance(response, Exception):
            # One broken plugin shouldn't stop core and other plugins' images from being processed.
            logger.error('Could not load image backfill targets from %r', receiver, exc_info=response)
            continue
        # None is logged too: it usually means a receiver forgot to return its targets.
        if not isinstance(response, dict):
            logger.warning(
                'Ignoring image backfill targets from %r: expected a dict, got %s',
                receiver,
                type(response).__name__,
            )
            continue
        for name, target in response.items():
            if not isinstance(name, str) or not name:
                # argparse hands --model values over as strings, so such a target could never be selected.
                logger.warning(
                    'Ignoring image backfill target %r from %r: the name is not a non-empty string', name, receiver
                )
                continue
            if name in targets or name == 'settings':
                logger.warning('Ignoring image backfill target %r from %r: the name is already taken', name, receiver)
                continue
            problem = _plugin_target_problem(target)
            if problem:
                logger.warning('Ignoring image backfill target %r from %r: %s', name, receiver, problem)
                continue
            stored_field = _stored_field(*target[:2])
            if stored_field in registered_fields:
                # Processing the same field twice would re-encode an image that is still over the threshold.
                logger.warning(
                    'Ignoring image backfill target %r from %r: %s.%s is already processed',
                    name,
                    receiver,
                    stored_field[0].__name__,
                    stored_field[1],
                )
                continue
            targets[name] = target
            registered_fields.add(stored_field)
    return targets


def _stored_field(model, field_name):
    """Identify a field by the model that declares it, so proxies and subclasses match their parent."""
    field = model._meta.get_field(field_name)
    return field.model, field.name


def _parent_link_path(model, ancestor):
    """Return the lookup path from ``model`` to the row ``ancestor`` keeps its own columns on.

    Under multi-table inheritance the child's primary key doubles as the parent link only
    when Django promoted that link, so a child declaring its own key needs the link followed
    explicitly. ``_meta.get_ancestor_link()`` hands back one hop at a time, so a chain of
    parents has to be walked. Returns None when ``ancestor`` isn't above ``model``.
    """
    parts = []
    # A proxy has no parent links of its own; the concrete model it stands for does.
    current = model._meta.concrete_model
    # Every hop moves one level up a finite inheritance chain, so the walk terminates.
    while current is not ancestor:
        link = current._meta.get_ancestor_link(ancestor)
        if link is None:
            return None
        parts.append(link.name)
        current = link.related_model
    return LOOKUP_SEP.join(parts) if parts else None


def _plugin_target_problem(target):
    """Return why a plugin's target can't be processed, or None if it can."""
    if not isinstance(target, tuple) or len(target) not in (3, 4):
        return 'expected a (model, field_name, generate_thumbnail[, raster_only]) tuple'
    model, field_name = target[:2]
    # Model itself passes issubclass() but has no _meta, so it's rejected along with non-models.
    if not isinstance(model, type) or not issubclass(model, Model) or model is Model:
        return f'{model!r} is not a model'
    if model._meta.abstract:
        return f'{model.__name__} is abstract'
    if not isinstance(field_name, str):
        return f'field name {field_name!r} is not a string'
    try:
        field = model._meta.get_field(field_name)
    except FieldDoesNotExist:
        return f'{model.__name__} has no field {field_name!r}'
    if not isinstance(field, FileField):
        return f'{model.__name__}.{field_name} is not a file field'
    if target[2]:
        # Thumbnails are written to companion fields named after the image field.
        for name in get_thumbnail_field_names(field_name):
            try:
                thumbnail_field = model._meta.get_field(name)
            except FieldDoesNotExist:
                return f'{model.__name__} has no {name!r} field to store thumbnails in'
            if not isinstance(thumbnail_field, FileField):
                return f'{model.__name__}.{name} is not a file field'
    return None


SETTINGS_KEYS = [
    'logo_image',
    'event_logo_image',
    'event_preview_image',
    'og_image',
    'organizer_logo_image',
    'organizer_header_image',
    'invoice_logo_image',
    'startpage_header_image',
]

class MockImageFieldFile:
    def __init__(self, name, store=None):
        self._name = name
        self.storage = default_storage
        self.store = store

    @property
    def name(self):
        return self._name

    @name.setter
    def name(self, value):
        self._name = value
        if self.store:
            self.store.value = f'file://{value}'
            self.store.save(update_fields=['value'])

    def open(self, mode='rb'):
        return self.storage.open(self.name, mode)

    @property
    def size(self):
        return self.storage.size(self.name)

    @property
    def path(self):
        return self.storage.path(self.name)


class Command(BaseCommand):
    help = 'Compress stored raster images larger than a threshold and regenerate thumbnails.'

    def add_arguments(self, parser):
        # Collected once per run, so handle() processes exactly the targets --model accepted.
        self.image_targets = get_image_targets()
        parser.add_argument(
            '--dry-run',
            action='store_true',
            help='List files that would be compressed without modifying storage.',
        )
        parser.add_argument(
            '--min-size-kb',
            type=int,
            default=getattr(settings, 'IMAGE_BACKFILL_MIN_SIZE_KB', 500),
            help='Only process raster images larger than this many kilobytes.',
        )
        parser.add_argument(
            '--backup-dir',
            type=str,
            help='Directory outside of MEDIA_ROOT to store original files before compression. Required unless --dry-run is set.',
        )
        parser.add_argument(
            '--model',
            action='append',
            choices=list(self.image_targets.keys()) + ['settings'],
            help='Only process specific models. Can be specified multiple times.',
        )

    def _backup_file(self, image, backup_dir, prefix):
        if not backup_dir:
            return
        os.makedirs(backup_dir, exist_ok=True)
        basename = os.path.basename(image.name)
        backup_filename = f'{prefix}_{timezone.now():%Y%m%d%H%M%S%f}_{basename}'
        backup_path = os.path.join(backup_dir, backup_filename)
        
        with image.open('rb') as f:
            with open(backup_path, 'wb') as out_f:
                shutil.copyfileobj(f, out_f)
        
        self.stdout.write(f'Backed up to {backup_path}')

    def handle(self, *args, dry_run=False, min_size_kb=500, backup_dir=None, **options):
        if not dry_run and not backup_dir:
            raise CommandError('--backup-dir is required unless --dry-run is set to prevent data loss.')
            
        if backup_dir:
            backup_abs = os.path.abspath(backup_dir)
            media_abs = os.path.abspath(settings.MEDIA_ROOT)
            if backup_abs == media_abs or backup_abs.startswith(media_abs + os.sep):
                raise CommandError(f'--backup-dir ({backup_abs}) must not be inside MEDIA_ROOT ({media_abs}).')
                
        # add_arguments() fills this when the command runs through call_command() or the CLI.
        image_targets = getattr(self, 'image_targets', None) or get_image_targets()
        models_to_process = options.get('model') or list(image_targets.keys()) + ['settings']

        min_bytes = min_size_kb * 1024
        stats = {'compressed': 0, 'failed': 0, 'skipped': 0, 'dry_run': 0}

        def process_image_field(
            image,
            model_name,
            pk,
            generate_thumbnail,
            raster_only=False,
            model=None,
            field_name=None,
        ):
            expected_name = image.name
            lock = transaction.atomic() if model else nullcontext()
            with lock:
                if model:
                    declaring_model = model._meta.get_field(field_name).model
                    if declaring_model._meta.db_table != model._meta.db_table:
                        # A field inherited from a multi-table parent is stored on the parent's row,
                        # which locking the child row alone doesn't cover. The child's own primary key
                        # is the parent's only when Django promoted the parent link, so a child that
                        # declares its own key has to be followed through the link instead.
                        link_path = _parent_link_path(model, declaring_model)
                        if link_path is None:
                            logger.warning(
                                'Not locking the %s row for %s pk=%s: no parent link to follow',
                                declaring_model.__name__,
                                model.__name__,
                                pk,
                            )
                        else:
                            parent_pk = model._base_manager.filter(pk=pk).values_list(link_path, flat=True).first()
                            # exists() would drop the FOR UPDATE clause, so the row itself is fetched.
                            parent_locked = parent_pk is not None and list(
                                declaring_model._base_manager.select_for_update(of=('self',))
                                .filter(pk=parent_pk)
                                .values_list('pk', flat=True)
                            )
                            if not parent_locked:
                                # The row holding the file is gone, so there is nothing left to compress.
                                stats['skipped'] += 1
                                return
                    # Lock only this row: a model's default ordering can join nullable relations
                    # (Product orders by category__position), which FOR UPDATE can't lock.
                    # The base manager is used here and in the scan below because a plugin's default
                    # manager may hide rows whose files still need compressing.
                    instance = model._base_manager.select_for_update(of=('self',)).filter(pk=pk).first()
                    if not instance:
                        stats['skipped'] += 1
                        return
                    image = getattr(instance, field_name)
                    if image.name != expected_name:
                        stats['skipped'] += 1
                        return

                if not image or not image.name or is_svg_filename(image.name):
                    stats['skipped'] += 1
                    return

                if raster_only and os.path.splitext(image.name)[1].lower() not in QUESTION_IMAGE_EXTENSIONS:
                    stats['skipped'] += 1
                    return

                try:
                    size = image.size
                except (NotImplementedError, AttributeError, OSError):
                    stats['failed'] += 1
                    logger.exception('Could not read size for %s on %s pk=%s', image.name, model_name, pk)
                    self.stderr.write(self.style.ERROR(f'FAILED size read: {model_name} pk={pk} file={image.name}'))
                    return

                if size <= min_bytes:
                    stats['skipped'] += 1
                    return

                try:
                    location = image.path
                except (NotImplementedError, AttributeError):
                    location = 'remote storage'

                if dry_run:
                    stats['dry_run'] += 1
                    self.stdout.write(f'WOULD compress {model_name} pk={pk} name={image.name} location={location} size={size / 1024:.2f} KB')
                    return

                try:
                    self._backup_file(image, backup_dir, prefix=f'{model_name}_{pk}')
                except OSError as e:
                    stats['failed'] += 1
                    self.stderr.write(self.style.ERROR(f'FAILED backup: {model_name} pk={pk} file={image.name} error={e}'))
                    return False

                if process_image(image=image, generate_thumbnail=generate_thumbnail):
                    stats['compressed'] += 1
                    try:
                        new_size = image.size
                    except (NotImplementedError, AttributeError, OSError):
                        new_size = 'unknown'

                    size_kb = f'{size / 1024:.2f} KB'
                    new_size_kb = f'{new_size / 1024:.2f} KB' if isinstance(new_size, int) else 'unknown'

                    self.stdout.write(
                        self.style.SUCCESS(
                            f'Compressed {model_name} pk={pk} name={image.name} location={location} (size: {size_kb} -> {new_size_kb})'
                        )
                    )
                    return True
                stats['failed'] += 1
                self.stderr.write(self.style.ERROR(f'FAILED compress: {model_name} pk={pk} file={image.name}'))
                return False

        with scopes_disabled():
            # 1. Process regular models
            for model_key, target in image_targets.items():
                if model_key not in models_to_process:
                    continue
                model, field_name, generate_thumbnail, *target_options = target
                raster_only = bool(target_options and target_options[0])
                queryset = model._base_manager.exclude(**{f'{field_name}__isnull': True}).exclude(**{field_name: ''})
                for instance in queryset.iterator(chunk_size=200):
                    image = getattr(instance, field_name)
                    success = process_image_field(
                        image,
                        model.__name__,
                        instance.pk,
                        generate_thumbnail,
                        raster_only,
                        model,
                        field_name,
                    )
                    if success and model is User:
                        invalidate_speaker_avatar_caches(instance)
                        
            # 2. Process settings
            if 'settings' in models_to_process:
                for store_model, name in [(Event_SettingsStore, 'EventSettings'), (Organizer_SettingsStore, 'OrganizerSettings')]:
                    for store in store_model.objects.filter(key__in=SETTINGS_KEYS).iterator(chunk_size=200):
                        if not store.value.startswith('file://'):
                            continue
                            
                        file_path = store.value[7:]
                        if not default_storage.exists(file_path):
                            continue
                            
                        image = MockImageFieldFile(file_path, store=store)
                        process_image_field(image, name, store.object_id, generate_thumbnail=False)

        self.stdout.write(
            self.style.SUCCESS(
                'Done. compressed=%(compressed)s failed=%(failed)s skipped=%(skipped)s dry_run=%(dry_run)s' % stats
            )
        )
