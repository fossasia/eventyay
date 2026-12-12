from io import BytesIO, StringIO

import pytest
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.core.management import call_command
from django.db import connection, models, transaction
from django.test.utils import CaptureQueriesContext, isolate_apps
from django.utils.timezone import now
from django_scopes import scope
from PIL import Image

from eventyay.base.models import Event, Organizer, Product, Room
from eventyay.base.signals import register_image_backfill_targets
from eventyay.common.image import create_thumbnail, process_image
from eventyay.common.management.commands.backfill_images import IMAGE_TARGETS, Command, get_image_targets


def test_backfill_includes_remaining_image_fields():
    assert IMAGE_TARGETS['user'][1:] == ('avatar', True)
    assert IMAGE_TARGETS['profile_picture'][1:] == ('profile_picture', True)
    assert IMAGE_TARGETS['event_logo'][1] == 'logo'
    assert IMAGE_TARGETS['event_header_image'][1] == 'header_image'
    assert IMAGE_TARGETS['question_answer'][1] == 'answer_file'
    assert IMAGE_TARGETS['question_answer'][3] is True
    assert IMAGE_TARGETS['ticket_question_answer'][1] == 'file'
    assert IMAGE_TARGETS['ticket_question_answer'][3] is True


@pytest.fixture
def without_core_room_target(monkeypatch):
    # Core already processes Room.picture, so a plugin target for it would be ignored as a duplicate.
    # Removing core's target lets the tests use Room.picture as a stand-in for a plugin's image field.
    monkeypatch.delitem(IMAGE_TARGETS, 'room')


@pytest.fixture
def plugin_targets(without_core_room_target):
    def receiver(sender, **kwargs):
        return {
            'plugin_room_picture': (Room, 'picture', False),
            'event_logo': (Room, 'picture', False),
            'settings': (Room, 'picture', False),
        }

    register_image_backfill_targets.connect(receiver, dispatch_uid='test_backfill_plugin_targets')
    yield
    register_image_backfill_targets.disconnect(dispatch_uid='test_backfill_plugin_targets')


@pytest.fixture
def extra_receiver():
    connected = []

    def connect(receiver):
        uid = f'test_backfill_extra_receiver_{len(connected)}'
        register_image_backfill_targets.connect(receiver, dispatch_uid=uid)
        connected.append(uid)

    yield connect
    for uid in connected:
        register_image_backfill_targets.disconnect(dispatch_uid=uid)


def test_plugins_can_register_image_targets(plugin_targets):
    targets = get_image_targets()

    assert targets['plugin_room_picture'] == (Room, 'picture', False)
    # A plugin can't replace a core target or the settings pass.
    assert targets['event_logo'] == IMAGE_TARGETS['event_logo']
    assert 'settings' not in targets
    assert set(IMAGE_TARGETS) < set(targets)


def test_a_failing_receiver_does_not_drop_other_targets(plugin_targets, extra_receiver):
    def broken_receiver(sender, **kwargs):
        raise RuntimeError('plugin dependency missing')

    extra_receiver(broken_receiver)
    targets = get_image_targets()

    assert set(IMAGE_TARGETS) < set(targets)
    assert 'plugin_room_picture' in targets


def test_a_receiver_returning_a_non_dict_is_ignored(plugin_targets, extra_receiver):
    def list_receiver(sender, **kwargs):
        return [('list_room_picture', (Room, 'picture', False))]

    extra_receiver(list_receiver)
    targets = get_image_targets()
    help_text = StringIO()
    with pytest.raises(SystemExit):
        call_command('backfill_images', '--help', stdout=help_text)

    assert 'list_room_picture' not in targets
    assert 'plugin_room_picture' in targets


def test_malformed_plugin_targets_are_ignored(plugin_targets, extra_receiver):
    def malformed_receiver(sender, **kwargs):
        return {
            'too_short': (Room, 'picture'),
            'not_a_tuple': 'Room.picture',
            'not_a_model': (object, 'picture', False),
            'missing_field': (Room, 'no_such_field', False),
            'not_a_file_field': (Room, 'name', False),
            'field_name_not_a_string': (Room, ['picture'], False),
        }

    extra_receiver(malformed_receiver)
    targets = get_image_targets()

    assert not set(malformed_receiver(sender=None)) & set(targets)
    assert 'plugin_room_picture' in targets


def test_a_field_that_is_already_processed_is_not_registered_twice(extra_receiver):
    def duplicate_receiver(sender, **kwargs):
        return {'plugin_event_logo': (Event, 'logo', False)}

    extra_receiver(duplicate_receiver)
    targets = get_image_targets()

    assert 'plugin_event_logo' not in targets
    assert targets['event_logo'] == IMAGE_TARGETS['event_logo']


@isolate_apps('eventyay.base')
def test_a_proxy_of_an_already_processed_model_is_not_registered_twice(extra_receiver):
    class EventProxy(Event):
        class Meta:
            app_label = 'base'
            proxy = True

    def proxy_receiver(sender, **kwargs):
        return {'plugin_event_proxy_logo': (EventProxy, 'logo', False)}

    extra_receiver(proxy_receiver)
    targets = get_image_targets()

    # The proxy's logo is stored in the same column as core's Event.logo.
    assert 'plugin_event_proxy_logo' not in targets


@isolate_apps('eventyay.base')
def test_an_abstract_model_target_is_ignored(plugin_targets, extra_receiver):
    class AbstractUpload(models.Model):
        picture = models.FileField()

        class Meta:
            app_label = 'base'
            abstract = True

    def abstract_receiver(sender, **kwargs):
        return {'plugin_abstract_picture': (AbstractUpload, 'picture', False)}

    extra_receiver(abstract_receiver)
    targets = get_image_targets()

    assert 'plugin_abstract_picture' not in targets
    assert 'plugin_room_picture' in targets


def test_handle_works_without_add_arguments(room_with_picture):
    out = StringIO()
    command = Command(stdout=out)
    command.handle(dry_run=True, min_size_kb=0, model=['room'])

    assert f'WOULD compress Room pk={room_with_picture.pk}' in out.getvalue()


def test_get_image_targets_does_not_change_core_targets(plugin_targets):
    get_image_targets()

    assert 'plugin_room_picture' not in IMAGE_TARGETS


def png_file(color):
    buffer = BytesIO()
    Image.new('RGB', (60, 60), color=color).save(buffer, format='PNG')
    return ContentFile(buffer.getvalue())


@pytest.fixture
def room_with_picture(db):
    organizer = Organizer.objects.create(name='Dummy', slug='dummy')
    event = Event.objects.create(organizer=organizer, name='Test Event', slug='test-event', date_from=now())
    with scope(event=event):
        room = Room.objects.create(event=event, name='Stage')
        room.picture.save('stage.png', png_file('blue'), save=True)
    return room


@pytest.fixture
def product_with_picture(room_with_picture):
    event = room_with_picture.event
    with scope(event=event):
        # No category: Product's default ordering then needs an outer join to the category table.
        product = Product.objects.create(event=event, name='Ticket', default_price=10)
        product.picture.save('ticket.png', png_file('green'), save=True)
    return product


def dry_run(*args):
    out = StringIO()
    call_command('backfill_images', '--dry-run', '--min-size-kb', '0', *args, stdout=out)
    return out.getvalue()


def test_model_option_processes_only_the_selected_plugin_target(
    plugin_targets, room_with_picture, product_with_picture
):
    output = dry_run('--model', 'plugin_room_picture')

    assert f'WOULD compress Room pk={room_with_picture.pk}' in output
    # Other targets with stored pictures are left alone.
    assert 'WOULD compress Product' not in output
    assert 'dry_run=1' in output


def test_a_target_accepted_by_model_option_is_processed_even_if_the_receiver_then_fails(
    without_core_room_target, extra_receiver, room_with_picture
):
    calls = []

    def flaky_receiver(sender, **kwargs):
        calls.append(sender)
        if len(calls) > 1:
            raise RuntimeError('plugin dependency missing')
        return {'flaky_room_picture': (Room, 'picture', False)}

    extra_receiver(flaky_receiver)
    output = dry_run('--model', 'flaky_room_picture')

    assert f'WOULD compress Room pk={room_with_picture.pk}' in output
    assert len(calls) == 1


def test_plugin_targets_are_processed_without_model_option(plugin_targets, room_with_picture):
    output = dry_run()

    # Core's room target is removed, so the plugin's target is the only one that lists the picture.
    assert output.count(f'WOULD compress Room pk={room_with_picture.pk}') == 1


def test_product_pictures_can_be_locked_for_processing(product_with_picture):
    output = dry_run('--model', 'product')

    assert f'WOULD compress Product pk={product_with_picture.pk}' in output


def test_a_plugin_model_without_an_objects_manager_is_processed(plugin_targets, room_with_picture, monkeypatch):
    # A plugin model may name its default manager something other than `objects`.
    monkeypatch.delattr(Room, 'objects')

    output = dry_run('--model', 'plugin_room_picture')

    assert f'WOULD compress Room pk={room_with_picture.pk}' in output


@isolate_apps('eventyay.base')
def test_an_inherited_field_locks_the_parent_row(without_core_room_target, extra_receiver, room_with_picture):
    class StageRoom(Room):
        class Meta:
            app_label = 'base'

    with connection.schema_editor() as editor:
        editor.create_model(StageRoom)
    stage = StageRoom(room_ptr=room_with_picture)
    stage.save_base(raw=True)

    def child_receiver(sender, **kwargs):
        return {'plugin_stage_picture': (StageRoom, 'picture', False)}

    extra_receiver(child_receiver)
    with CaptureQueriesContext(connection) as queries:
        output = dry_run('--model', 'plugin_stage_picture')

    assert f'WOULD compress StageRoom pk={room_with_picture.pk}' in output
    # The picture is stored on the Room row, so that row must be locked too, not only the child's.
    room_table = connection.ops.quote_name(Room._meta.db_table)
    assert any(f'FOR UPDATE OF {room_table}' in query['sql'] for query in queries.captured_queries)


@isolate_apps('eventyay.base')
def test_an_inherited_field_locks_the_parent_row_when_the_keys_differ(
    without_core_room_target, extra_receiver, room_with_picture
):
    # A child that declares its own primary key keeps the parent link as a separate field,
    # so its key says nothing about which parent row holds the picture.
    class CodedStageRoom(Room):
        code = models.CharField(max_length=20, primary_key=True)

        class Meta:
            app_label = 'base'

    with connection.schema_editor() as editor:
        editor.create_model(CodedStageRoom)
    stage = CodedStageRoom(code='stage-a', room_ptr=room_with_picture)
    stage.save_base(raw=True)
    assert stage.pk != room_with_picture.pk

    def child_receiver(sender, **kwargs):
        return {'plugin_coded_stage_picture': (CodedStageRoom, 'picture', False)}

    extra_receiver(child_receiver)
    with CaptureQueriesContext(connection) as queries:
        output = dry_run('--model', 'plugin_coded_stage_picture')

    assert f'WOULD compress CodedStageRoom pk={stage.pk}' in output
    room_table = connection.ops.quote_name(Room._meta.db_table)
    parent_locks = [q['sql'] for q in queries.captured_queries if f'FOR UPDATE OF {room_table}' in q['sql']]
    assert parent_locks, 'the parent row holding the picture was never locked'
    # The parent is reached through the inheritance link, so the lock names Room's own key.
    assert any(str(room_with_picture.pk) in sql for sql in parent_locks)


class VisibleUploadManager(models.Manager):
    def get_queryset(self):
        return super().get_queryset().filter(hidden=False)


def create_tables(*model_classes):
    with connection.schema_editor() as editor:
        for model_class in model_classes:
            editor.create_model(model_class)


@pytest.mark.parametrize('name', [1, ''])
def test_a_target_whose_name_cannot_be_selected_is_ignored(without_core_room_target, extra_receiver, name):
    def unnamed_receiver(sender, **kwargs):
        return {name: (Room, 'picture', False)}

    extra_receiver(unnamed_receiver)
    targets = get_image_targets()

    assert name not in targets


def test_a_target_on_the_base_model_class_is_ignored(plugin_targets, extra_receiver):
    def base_model_receiver(sender, **kwargs):
        # Model itself has no _meta, so reading it would abort the whole command.
        return {'plugin_base_model': (models.Model, 'picture', False)}

    extra_receiver(base_model_receiver)
    targets = get_image_targets()

    assert 'plugin_base_model' not in targets
    assert 'plugin_room_picture' in targets


@isolate_apps('eventyay.base')
def test_a_thumbnail_target_needs_thumbnail_fields(plugin_targets, extra_receiver):
    class ThumbnailedUpload(models.Model):
        picture = models.FileField()
        picture_thumbnail = models.FileField(null=True)
        picture_thumbnail_tiny = models.FileField(null=True)

        class Meta:
            app_label = 'base'

    def thumbnail_receiver(sender, **kwargs):
        return {
            # Room has no picture_thumbnail fields, so thumbnail generation would crash the run.
            'plugin_room_thumbnails': (Room, 'name', True),
            'plugin_room_picture_thumbnails': (Room, 'picture', True),
            'plugin_thumbnailed_upload': (ThumbnailedUpload, 'picture', True),
        }

    extra_receiver(thumbnail_receiver)
    targets = get_image_targets()

    assert 'plugin_room_picture_thumbnails' not in targets
    assert 'plugin_room_thumbnails' not in targets
    assert targets['plugin_thumbnailed_upload'] == (ThumbnailedUpload, 'picture', True)


@isolate_apps('eventyay.base')
def test_rows_hidden_by_the_default_manager_are_processed(db, extra_receiver):
    class HiddenUpload(models.Model):
        picture = models.FileField()
        hidden = models.BooleanField(default=False)

        objects = VisibleUploadManager()

        class Meta:
            app_label = 'base'

    create_tables(HiddenUpload)
    upload = HiddenUpload(hidden=True)
    upload.picture.save('hidden.png', png_file('red'), save=True)

    def hidden_receiver(sender, **kwargs):
        return {'plugin_hidden_upload': (HiddenUpload, 'picture', False)}

    extra_receiver(hidden_receiver)
    output = dry_run('--model', 'plugin_hidden_upload')

    assert f'WOULD compress HiddenUpload pk={upload.pk}' in output


@isolate_apps('eventyay.base')
def test_a_parent_row_hidden_by_its_default_manager_is_still_locked(db, extra_receiver):
    class HiddenParent(models.Model):
        picture = models.FileField()
        hidden = models.BooleanField(default=False)

        objects = VisibleUploadManager()

        class Meta:
            app_label = 'base'

    class VisibleChild(HiddenParent):
        objects = models.Manager()

        class Meta:
            app_label = 'base'

    create_tables(HiddenParent, VisibleChild)
    child = VisibleChild(hidden=True)
    child.picture.save('child.png', png_file('red'), save=True)

    def child_receiver(sender, **kwargs):
        return {'plugin_visible_child': (VisibleChild, 'picture', False)}

    extra_receiver(child_receiver)
    with CaptureQueriesContext(connection) as queries:
        output = dry_run('--model', 'plugin_visible_child')

    assert f'WOULD compress VisibleChild pk={child.pk}' in output
    parent_table = connection.ops.quote_name(HiddenParent._meta.db_table)
    assert any(f'FOR UPDATE OF {parent_table}' in q['sql'] for q in queries.captured_queries)


@isolate_apps('eventyay.base')
def test_a_field_inherited_through_two_levels_locks_the_row_that_stores_it(
    without_core_room_target, extra_receiver, room_with_picture
):
    class StageRoom(Room):
        class Meta:
            app_label = 'base'

    class MainStageRoom(StageRoom):
        class Meta:
            app_label = 'base'

    create_tables(StageRoom, MainStageRoom)
    stage = StageRoom(room_ptr=room_with_picture)
    stage.save_base(raw=True)
    main_stage = MainStageRoom(stageroom_ptr=stage)
    main_stage.save_base(raw=True)

    def child_receiver(sender, **kwargs):
        return {'plugin_main_stage_picture': (MainStageRoom, 'picture', False)}

    extra_receiver(child_receiver)
    with CaptureQueriesContext(connection) as queries:
        output = dry_run('--model', 'plugin_main_stage_picture')

    assert f'WOULD compress MainStageRoom pk={room_with_picture.pk}' in output
    room_table = connection.ops.quote_name(Room._meta.db_table)
    assert any(f'FOR UPDATE OF {room_table}' in q['sql'] for q in queries.captured_queries)


@isolate_apps('eventyay.base')
def test_a_proxy_of_a_child_model_locks_the_row_that_stores_the_field(
    without_core_room_target, extra_receiver, room_with_picture
):
    class StageRoom(Room):
        class Meta:
            app_label = 'base'

    class StageRoomProxy(StageRoom):
        class Meta:
            app_label = 'base'
            proxy = True

    create_tables(StageRoom)
    stage = StageRoom(room_ptr=room_with_picture)
    stage.save_base(raw=True)

    def proxy_receiver(sender, **kwargs):
        return {'plugin_stage_proxy_picture': (StageRoomProxy, 'picture', False)}

    extra_receiver(proxy_receiver)
    with CaptureQueriesContext(connection) as queries:
        output = dry_run('--model', 'plugin_stage_proxy_picture')

    assert f'WOULD compress StageRoomProxy pk={room_with_picture.pk}' in output
    room_table = connection.ops.quote_name(Room._meta.db_table)
    assert any(f'FOR UPDATE OF {room_table}' in q['sql'] for q in queries.captured_queries)


def test_a_converted_original_is_kept_until_the_new_name_is_committed(
    room_with_picture, django_capture_on_commit_callbacks
):
    original_name = room_with_picture.picture.name

    with django_capture_on_commit_callbacks() as callbacks:
        assert process_image(image=room_with_picture.picture)

    assert room_with_picture.picture.name != original_name
    # Until the transaction commits, the original is still on disk.
    assert default_storage.exists(original_name)
    # Saving a Room also queues an unrelated cache callback that needs Redis, so run only the delete.
    deletes = [callback for callback in callbacks if callback.__qualname__.startswith('_delete_after_commit')]
    assert len(deletes) == 1
    deletes[0]()
    assert not default_storage.exists(original_name)
    assert default_storage.exists(room_with_picture.picture.name)


def test_a_rolled_back_conversion_keeps_the_original(room_with_picture, django_capture_on_commit_callbacks):
    original_name = room_with_picture.picture.name

    with django_capture_on_commit_callbacks(execute=True) as callbacks:
        with pytest.raises(RuntimeError), transaction.atomic():
            assert process_image(image=room_with_picture.picture)
            raise RuntimeError('commit failed')

    assert callbacks == []
    room_with_picture.refresh_from_db()
    assert room_with_picture.picture.name == original_name
    assert default_storage.exists(original_name)


@isolate_apps('eventyay.base')
def test_regenerating_a_thumbnail_removes_the_previous_file(db, django_capture_on_commit_callbacks):
    class ThumbnailedUpload(models.Model):
        picture = models.FileField()
        picture_thumbnail = models.FileField(null=True)
        picture_thumbnail_tiny = models.FileField(null=True)

        class Meta:
            app_label = 'base'

    create_tables(ThumbnailedUpload)
    upload = ThumbnailedUpload()
    upload.picture.save('poster.png', png_file('blue'), save=True)

    with django_capture_on_commit_callbacks(execute=True):
        first = create_thumbnail(upload.picture, 'tiny').name
    with django_capture_on_commit_callbacks(execute=True):
        second = create_thumbnail(upload.picture, 'tiny').name

    assert first != second
    assert not default_storage.exists(first)
    assert default_storage.exists(second)


@isolate_apps('eventyay.base')
def test_a_stale_instance_does_not_restore_a_deleted_thumbnail(db, django_capture_on_commit_callbacks):
    class ThumbnailedUpload(models.Model):
        picture = models.FileField()
        picture_thumbnail = models.FileField(null=True)
        picture_thumbnail_tiny = models.FileField(null=True)

        class Meta:
            app_label = 'base'

    create_tables(ThumbnailedUpload)
    upload = ThumbnailedUpload()
    upload.picture.save('poster.png', png_file('blue'), save=True)
    with django_capture_on_commit_callbacks(execute=True):
        old_default = create_thumbnail(upload.picture, 'default').name

    # A task loaded the row before the backfill regenerated the default thumbnail.
    stale = ThumbnailedUpload.objects.get(pk=upload.pk)
    fresh = ThumbnailedUpload.objects.get(pk=upload.pk)
    with django_capture_on_commit_callbacks(execute=True):
        new_default = create_thumbnail(fresh.picture, 'default').name
    assert not default_storage.exists(old_default)

    with django_capture_on_commit_callbacks(execute=True):
        create_thumbnail(stale.picture, 'tiny')

    upload.refresh_from_db()
    assert upload.picture_thumbnail.name == new_default
    assert default_storage.exists(upload.picture_thumbnail.name)
    assert upload.picture_thumbnail_tiny.name


def test_a_receiver_returning_none_is_logged_and_skipped(plugin_targets, extra_receiver, caplog):
    def forgetful_receiver(sender, **kwargs):
        pass

    extra_receiver(forgetful_receiver)
    targets = get_image_targets()

    assert 'plugin_room_picture' in targets
    assert any('expected a dict, got NoneType' in record.getMessage() for record in caplog.records)
