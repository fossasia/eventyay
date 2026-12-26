import io
import json
import time
from datetime import timedelta
from pathlib import Path

import pytest
from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.core.files.storage import FileSystemStorage, default_storage
from django.core.serializers.json import DjangoJSONEncoder
from django.test import Client
from django.urls import reverse
from django.utils.timezone import now
from django_scopes import scope
from PIL import Image

from eventyay.base.anonymizer import (
    ANONYMIZATION_VERSION,
    OrderContactAnonymizer,
    PaymentInfoAnonymizer,
    restore_rows,
)
from eventyay.base.models import (
    CartPosition,
    EventAnonymizationRun,
    EventAnonymizationSnapshotPart,
    EventDataRetention,
    Invoice,
    Order,
    OrderPosition,
    Product,
    Question,
    QuestionAnswer,
    Quota,
    SpeakerProfile,
    User,
    WaitingListEntry,
)
from eventyay.base.models.auth import StaffSession
from eventyay.base.models.orders import CachedCombinedTicket
from eventyay.base.services.anonymization_files import flush_deletions
from eventyay.base.services.anonymization_remediation import reapply_ticketing_anonymization
from eventyay.base.services.anonymization_trash import (
    EVENT_PART,
    part_path,
    purge_expired_snapshots,
    read_part,
    trash_storage,
    write_encrypted,
)
from eventyay.base.services.event_anonymization import (
    anonymize_event,
    event_record_groups,
    fill_profile_names_from_restored_accounts,
    groups_for_snapshot,
    process_order_ids,
    restore_snapshot,
)
from eventyay.base.services.organizer_creation import create_core_team
from eventyay.base.services.ticketing_retention import process_retention
from eventyay.base.settings import GlobalSettingsObject
from eventyay.base.signals import ticketing_data_restored
from eventyay.helpers.anonymization import is_anonymized_email
from eventyay.plugins.banktransfer.models import BankImportJob, BankTransaction
from eventyay.plugins.sendmail.models import EmailQueue, EmailQueueToUser


pytestmark = pytest.mark.django_db


@pytest.fixture
def ended_event(event, settings, tmp_path):
    event.date_from = event.date_to = now() - timedelta(days=40)
    event.save()
    settings.DATA_DIR = tmp_path
    return event


def make_order(event, code='FIRST'):
    return Order.objects.create(
        event=event,
        code=code,
        email='buyer@example.org',
        phone='+1234567890',
        total=23,
        expires=now(),
    )


def make_run(event):
    return EventAnonymizationRun.objects.create(event=event, trigger='manual', keep_trash=True)


def run_anonymization(event):
    return anonymize_event.apply(args=(event.pk, 'manual'), throw=True).get()


def test_private_snapshot_round_trip(ended_event, django_capture_on_commit_callbacks):
    event = ended_event
    with scope(event=event, organizer=event.organizer):
        run = make_run(event)
        order = make_order(event)
        original_secret = order.secret
        order.log_action('eventyay.event.order.email.order_paid', data={'recipient': order.email})
        product = Product.objects.create(event=event, name='Ticket', default_price=23)
        Quota.objects.create(event=event, name='All', size=10).products.add(product)
        waiting = WaitingListEntry.objects.create(event=event, product=product, email='waiting@example.org')
        waiting.send_voucher()
        waiting.refresh_from_db()
        cart = CartPosition.objects.create(
            event=event,
            product=product,
            price=23,
            expires=event.date_to,
            attendee_email='cart@example.org',
        )
        message = EmailQueue.objects.create(event=event, bcc='bcc@example.org')
        recipient = EmailQueueToUser.objects.create(mail=message, email='mail@example.org', error='error@example.org')
        video = User.objects.create(
            event=event, token_id='attendee', client_id='client', email='video@example.org', fullname='Video Person'
        )
        video_profile = SpeakerProfile.objects.create(user=video, event=event)
        assert video_profile.display_name == 'Video Person'
        plugin_data = BankTransaction.objects.create(
            event=event,
            import_job=BankImportJob.objects.create(event=event),
            order=order,
            payer='Buyer',
            iban='DE0001',
            bic='TESTDE',
            reference='FIRST payment',
            amount=23,
            date='2026-01-01',
            checksum='transaction',
        )

        before = now()
        assert run_anonymization(event) == run.pk
        run.refresh_from_db()
        assert before + timedelta(days=30) <= run.snapshot_expires <= now() + timedelta(days=30)
        directory = run.snapshot_path
        storage = trash_storage()
        path = Path(storage.path(part_path(run, order.pk)))
        assert path.stat().st_mode & 0o777 == 0o600
        assert path.parent.stat().st_mode & 0o777 == 0o700
        assert b'buyer@example.org' not in path.read_bytes()
        assert read_part(run, order.pk)['order_contact']['order'][str(order.pk)]['email'] == 'buyer@example.org'

        for record in (order, waiting, cart, message, recipient, video, video_profile, plugin_data):
            record.refresh_from_db()
        assert video.fullname is None and video_profile.display_name is None
        assert order.is_anonymized and is_anonymized_email(order.email)
        assert order.secret != original_secret
        anonymized_at = order.last_modified
        assert waiting.email != 'waiting@example.org' and cart.attendee_email is None
        assert message.bcc == '' and recipient.error is None and video.email is None and plugin_data.payer == '█'
        assert order.all_logentries().get(action_type='eventyay.event.order.email.order_paid').shredded

        admin = User.objects.create_user('admin@example.org', is_staff=True)
        received = []

        def on_restore(sender, run, **kwargs):
            received.append((sender.pk, run.pk, Order.objects.get(pk=order.pk).email))

        ticketing_data_restored.connect(on_restore)
        try:
            with django_capture_on_commit_callbacks(execute=True):
                restore_snapshot(event, run.pk, admin)
        finally:
            ticketing_data_restored.disconnect(on_restore)

        for record in (order, waiting, cart, message, recipient, video, video_profile, plugin_data, run):
            record.refresh_from_db()
        assert video.fullname == 'Video Person' and video_profile.display_name == 'Video Person'
        assert received == [(event.pk, run.pk, 'buyer@example.org')]
        assert run.restored_at and run.snapshot_path == run.snapshot_key == ''
        assert not storage.exists(directory)
        assert not EventAnonymizationSnapshotPart.objects.filter(run=run).exists()
        assert not order.is_anonymized and order.email == 'buyer@example.org' and order.phone == '+1234567890'
        assert order.secret != original_secret and order.total == 23
        assert order.last_modified > anonymized_at
        assert waiting.email == 'waiting@example.org' and 'waiting@example.org' in waiting.voucher.comment
        assert cart.attendee_email == 'cart@example.org'
        assert message.bcc == 'bcc@example.org' and recipient.error == 'error@example.org'
        assert video.email == 'video@example.org' and video.token_id == 'attendee' and video.client_id == 'client'
        assert (plugin_data.payer, plugin_data.iban, plugin_data.bic, plugin_data.reference) == (
            'Buyer',
            'DE0001',
            'TESTDE',
            'FIRST payment',
        )
        assert order.all_logentries().get(action_type='eventyay.event.order.email.order_paid').parsed_data == {
            'recipient': 'buyer@example.org',
        }
        assert event.logentry_set.filter(action_type='eventyay.event.ticketing_data.restored', user=admin).count() == 1

        with pytest.raises(ValidationError):
            restore_snapshot(event, run.pk, admin)
        assert run_anonymization(event) == run.pk
        order.refresh_from_db()
        assert not order.is_anonymized


def test_retry_preserves_committed_parts_and_replaces_uncommitted_file(ended_event, monkeypatch):
    event = ended_event
    with scope(event=event, organizer=event.organizer):
        run = make_run(event)
        first = make_order(event)
        second = make_order(event, 'SECOND')
        original = OrderContactAnonymizer.anonymize_order

        def fail_second(handler, order):
            original(handler, order)
            if order.pk == second.pk:
                raise ValueError('interrupted')

        with monkeypatch.context() as patch:
            patch.setattr(OrderContactAnonymizer, 'anonymize_order', fail_second)
            assert anonymize_event.apply(args=(event.pk, 'manual'), throw=False).failed()
        run.refresh_from_db()
        assert run.status == run.Status.FAILED
        assert set(EventAnonymizationSnapshotPart.objects.filter(run=run).values_list('order_id', flat=True)) == {
            first.pk,
        }
        assert trash_storage().exists(part_path(run, second.pk))
        second.refresh_from_db()
        assert second.email == 'buyer@example.org'
        key, expiry = run.snapshot_key, run.snapshot_expires
        assert run_anonymization(event) == run.pk
        run.refresh_from_db()
        assert run.snapshot_key == key and run.snapshot_expires == expiry
        assert set(EventAnonymizationSnapshotPart.objects.filter(run=run).values_list('order_id', flat=True)) == {
            EVENT_PART,
            first.pk,
            second.pk,
        }
        assert read_part(run, first.pk)['order_contact']['order'][str(first.pk)]['email'] == 'buyer@example.org'
        assert read_part(run, second.pk)['order_contact']['order'][str(second.pk)]['email'] == 'buyer@example.org'


def test_storage_write_failure_does_not_anonymize_order(ended_event, monkeypatch):
    event = ended_event
    with scope(event=event, organizer=event.organizer):
        run = make_run(event)
        order = make_order(event)

        def no_storage(*args, **kwargs):
            raise OSError('storage unavailable')

        with monkeypatch.context() as patch:
            patch.setattr('eventyay.base.services.anonymization_trash.FileSystemStorage.save', no_storage)
            assert anonymize_event.apply(args=(event.pk, 'manual'), throw=False).failed()
        order.refresh_from_db()
        assert not order.is_anonymized and order.email == 'buyer@example.org'
        assert not EventAnonymizationSnapshotPart.objects.filter(run=run).exists()
        assert run_anonymization(event) == run.pk


def test_restore_rolls_back_when_any_part_cannot_be_read(
    ended_event, tmp_path, monkeypatch, django_capture_on_commit_callbacks
):
    ticket_storage = FileSystemStorage(location=tmp_path / 'tickets')
    monkeypatch.setattr(CachedCombinedTicket._meta.get_field('file'), 'storage', ticket_storage)
    event = ended_event
    with scope(event=event, organizer=event.organizer):
        run = make_run(event)
        first = make_order(event)
        second = make_order(event, 'SECOND')
        run_anonymization(event)
        run.refresh_from_db()
        admin = User.objects.create_user('admin@example.org', is_staff=True)
        cached = CachedCombinedTicket(order=first, provider='pdf', type='application/pdf', extension='pdf')
        cached.file.save('ticket.pdf', ContentFile(b'cached ticket'))
        ticket_path = cached.file.name
        storage = trash_storage()
        with storage.open(part_path(run, second.pk), 'rb') as handle:
            token = handle.read()
        # A valid token for the wrong row is also rejected.
        with storage.open(part_path(run, first.pk), 'rb') as handle:
            other_token = handle.read()
        Path(storage.path(part_path(run, second.pk))).write_bytes(other_token)
        with pytest.raises(ValidationError, match='cannot be read'):
            restore_snapshot(event, run.pk, admin)
        first.refresh_from_db()
        run.refresh_from_db()
        assert first.is_anonymized and is_anonymized_email(first.email)
        assert CachedCombinedTicket.objects.filter(pk=cached.pk).exists()
        assert ticket_storage.exists(ticket_path)
        assert not run.restored_at and run.snapshot_key
        assert not event.logentry_set.filter(action_type='eventyay.event.ticketing_data.restored').exists()
        Path(storage.path(part_path(run, second.pk))).write_bytes(token)
        with django_capture_on_commit_callbacks(execute=True):
            restore_snapshot(event, run.pk, admin)
            assert ticket_storage.exists(ticket_path)
        assert not CachedCombinedTicket.objects.filter(pk=cached.pk).exists()
        assert not ticket_storage.exists(ticket_path)
        first.refresh_from_db()
        assert first.email == 'buyer@example.org'


def test_restore_voucher_after_waiting_list_entry_deleted(ended_event):
    event = ended_event
    with scope(event=event, organizer=event.organizer):
        run = make_run(event)
        product = Product.objects.create(event=event, name='Ticket', default_price=23)
        Quota.objects.create(event=event, name='All', size=10).products.add(product)
        waiting = WaitingListEntry.objects.create(event=event, product=product, email='waiting@example.org')
        waiting.send_voucher()
        waiting.refresh_from_db()
        voucher = waiting.voucher
        original_comment = voucher.comment
        run_anonymization(event)
        voucher.refresh_from_db()
        assert voucher.comment != original_comment
        waiting.delete()

        admin = User.objects.create_user('admin@example.org', is_staff=True)
        restore_snapshot(event, run.pk, admin)
        voucher.refresh_from_db()
        assert voucher.comment == original_comment


def test_worker_with_stale_state_cannot_anonymize_without_requested_copy(ended_event):
    event = ended_event
    with scope(event=event, organizer=event.organizer):
        run = EventAnonymizationRun.objects.create(event=event, trigger='manual')
        order = make_order(event)
        EventAnonymizationRun.objects.filter(pk=run.pk).update(keep_trash=True)

        with pytest.raises(ValidationError, match='An encrypted copy is required'):
            process_order_ids(event, run, event.get_ticketing_anonymizers(), [order.pk])
        order.refresh_from_db()
        assert not order.is_anonymized and order.email == 'buyer@example.org'


def test_retry_can_drop_unwritten_copy_and_continue(
    ended_event, client, settings, mocker, django_capture_on_commit_callbacks
):
    settings.SITE_URL = 'https://testserver'
    event = ended_event
    owner = User.objects.create_user('owner@example.org')
    create_core_team(event.organizer, owner)
    client.force_login(owner)
    session = client.session
    session['eventyay_auth_login_time'] = time.time()
    session.save()
    enqueue = mocker.patch.object(anonymize_event, 'apply_async')
    mocker.patch('eventyay.base.services.anonymization_trash.FileSystemStorage.save', side_effect=OSError('offline'))
    with scope(event=event, organizer=event.organizer):
        run = make_run(event)
        order = make_order(event)
        assert anonymize_event.apply(args=(event.pk, 'manual'), throw=False).failed()
        run.refresh_from_db()
        assert run.snapshot_path and run.snapshot_key

    GlobalSettingsObject().settings.set('ticketing_retention_allow_trash', False)
    url = reverse('control:event.anonymize', kwargs={'organizer': event.organizer.slug, 'event': event.slug})
    with django_capture_on_commit_callbacks(execute=True):
        assert client.post(url, {'name': str(event.name), 'invoices_downloaded': 'on'}).status_code == 302
    enqueue.assert_called_once()
    with scope(event=event, organizer=event.organizer):
        run.refresh_from_db()
        assert not run.keep_trash and not run.snapshot_key and run.snapshot_expires <= now()

    assert anonymize_event.apply(**enqueue.call_args.kwargs, throw=True).get() == run.pk
    purge_expired_snapshots(sender=None)
    with scope(event=event, organizer=event.organizer):
        order.refresh_from_db()
        run.refresh_from_db()
        assert order.is_anonymized and not run.snapshot_path


def test_expiry_revokes_restore_before_retrying_file_deletion(ended_event, monkeypatch):
    event = ended_event
    with scope(event=event, organizer=event.organizer):
        run = make_run(event)
        make_order(event)
        run_anonymization(event)
        run.refresh_from_db()
        directory = run.snapshot_path
        storage = trash_storage()
        admin = User.objects.create_user('admin@example.org', is_staff=True)
        assert storage.exists(directory)
        run.snapshot_expires = now()
        run.save(update_fields=['snapshot_expires'])
        with pytest.raises(ValidationError, match='no encrypted copy'):
            restore_snapshot(event, run.pk, admin)

        def no_storage(path):
            raise OSError('storage unavailable')

        with monkeypatch.context() as patch:
            patch.setattr('eventyay.base.services.anonymization_trash.delete_snapshot_files', no_storage)
            purge_expired_snapshots(sender=None)
        run.refresh_from_db()
        assert run.snapshot_key == '' and run.snapshot_path == directory and storage.exists(directory)
        assert not EventAnonymizationSnapshotPart.objects.filter(run=run).exists()
        purge_expired_snapshots(sender=None)
        run.refresh_from_db()
        assert run.snapshot_path == '' and not storage.exists(directory)


def test_missing_plugin_rolls_back_restore(ended_event, monkeypatch):
    event = ended_event
    with scope(event=event, organizer=event.organizer):
        run = make_run(event)
        order = make_order(event)
        run_anonymization(event)
        admin = User.objects.create_user('admin@example.org', is_staff=True)
        handlers = event.get_ticketing_anonymizers()
        del handlers[PaymentInfoAnonymizer.identifier]
        monkeypatch.setattr(event, 'get_ticketing_anonymizers', lambda: handlers)
        with pytest.raises(ValidationError, match='Install the plugins'):
            restore_snapshot(event, run.pk, admin)
        order.refresh_from_db()
        assert order.is_anonymized


def test_admin_restore_requires_active_staff_session_and_post(ended_event, client, settings):
    settings.SITE_URL = 'https://testserver'
    event = ended_event
    with scope(event=event, organizer=event.organizer):
        run = make_run(event)
        order = make_order(event)
        run_anonymization(event)
    index = reverse('eventyay_admin:admin.global.ticketing')
    legacy = reverse('eventyay_admin:admin.events.anonymization')
    retention = f'{index}#tab-data-retention'
    action = reverse('eventyay_admin:admin.events.anonymization.restore', kwargs={'pk': run.pk})

    regular = User.objects.create_user('regular@example.org')
    client.force_login(regular)
    assert client.get(index).status_code == 403
    assert client.post(action).status_code == 403

    admin = User.objects.create_user('admin@example.org', is_staff=True)
    client.force_login(admin)
    assert client.post(action).status_code == 302
    assert 'sudo' in client.get(index).url

    session_key = client.session.session_key
    StaffSession.objects.create(user=admin, session_key=session_key)
    response = client.get(index)
    assert client.get(legacy).url == retention
    assert response.status_code == 200
    assert 'id="tab-data-retention"' in response.content.decode()
    assert 'form="restore-trash-form"' in response.content.decode()
    assert f'formaction="{action}"' in response.content.decode()
    assert 'buyer@example.org' not in response.content.decode()
    assert client.get(action).status_code == 405

    csrf_client = Client(enforce_csrf_checks=True)
    csrf_client.cookies = client.cookies.copy()
    assert csrf_client.post(action).status_code == 403

    with scope(event=event, organizer=event.organizer):
        order.refresh_from_db()
        assert order.is_anonymized
    assert client.post(action).url == retention
    with scope(event=event, organizer=event.organizer):
        order.refresh_from_db()
        assert order.email == 'buyer@example.org'
    assert action not in client.get(index).content.decode()


@pytest.mark.parametrize('allow_trash', [True, False])
def test_scheduled_trash_respects_platform_settings_and_restore_disables_retention(
    ended_event, allow_trash, django_capture_on_commit_callbacks
):
    event = ended_event
    global_settings = GlobalSettingsObject().settings
    global_settings.set('ticketing_retention_allow_trash', allow_trash)
    global_settings.set('ticketing_retention_trash_days', 7)
    admin = User.objects.create_user('restore-admin@example.org', is_staff=True)
    with scope(event=event, organizer=event.organizer):
        policy = EventDataRetention.objects.create(event=event, enabled=True, days=30, keep_trash=True)
        order = make_order(event)
        started = now()
        with django_capture_on_commit_callbacks(execute=True):
            process_retention(event.pk)
        run = EventAnonymizationRun.objects.get(event=event)
        assert run.keep_trash is allow_trash
        order.refresh_from_db()
        assert order.is_anonymized
        if allow_trash:
            assert started + timedelta(days=7) <= run.snapshot_expires <= now() + timedelta(days=7)
            # Exercise the restore hook even if a pending schedule was enabled before recovery.
            EventDataRetention.objects.filter(pk=policy.pk).update(enabled=True)
            restore_snapshot(event, run.pk, admin)
            order.refresh_from_db()
            assert order.email == 'buyer@example.org'
            assert not order.is_anonymized
        else:
            assert run.snapshot_expires is None
            assert not run.snapshot_path
        policy.refresh_from_db()
        assert not policy.enabled


def test_failed_invoice_pdf_regeneration_keeps_existing_file(ended_event, mocker):
    from eventyay.base.services.invoices import invoice_pdf_task

    with scope(event=ended_event, organizer=ended_event.organizer):
        order = make_order(ended_event)
        invoice = Invoice.objects.create(
            organizer=ended_event.organizer, event=ended_event, order=order, invoice_no='0001'
        )
        invoice.file.save('original.pdf', ContentFile(b'%PDF-1.4 original'), save=True)
        original_name = invoice.file.name

    mocker.patch.object(
        type(ended_event.invoice_renderer),
        'generate',
        side_effect=RuntimeError('render failed'),
    )

    with pytest.raises(RuntimeError, match='render failed'):
        invoice_pdf_task.apply(args=(invoice.pk,), throw=True).get()

    with scope(event=ended_event, organizer=ended_event.organizer):
        invoice.refresh_from_db()
        assert invoice.file.name == original_name
        assert invoice.file.storage.exists(original_name)


def test_restore_accepts_event_copy_made_before_speaker_profile_group(ended_event):
    event = ended_event
    with scope(event=event, organizer=event.organizer):
        video = User.objects.create(event=event, token_id='attendee', email='video@example.org')
        removed = User.objects.create(event=event, token_id='removed', email='removed@example.org')
        profile = SpeakerProfile.objects.create(user=video, event=event)
        removed_profile = SpeakerProfile.objects.create(user=removed, event=event, removed_at=now())
        # An account the old copy does not contain, named only after the copy was made.
        untouched = User.objects.create(event=event, token_id='later', email='later@example.org')
        untouched_profile = SpeakerProfile.objects.create(user=untouched, event=event)
        untouched.fullname = 'Later Name'
        untouched.save(update_fields=['fullname'])
        assert profile.display_name is None

        groups = event_record_groups(event, now(), restoring=True)
        # A copy made before speaker profiles held a name: it has no profile group.
        old_copy = {name: {} for name in groups if name != 'video_speaker_profiles'}
        old_copy['video_users'] = {
            str(user.pk): {
                'profile': {},
                'token_id': user.token_id,
                'client_id': None,
                'fullname': name,
                'email': user.email,
            }
            for user, name in ((video, 'Video Person'), (removed, 'Removed Person'))
        }
        selected = groups_for_snapshot(groups, old_copy)
        assert 'video_speaker_profiles' not in selected
        restore_rows(selected, old_copy)
        fill_profile_names_from_restored_accounts(groups, old_copy)

        profile.refresh_from_db()
        removed_profile.refresh_from_db()
        assert profile.display_name == 'Video Person'
        assert removed_profile.display_name is None
        untouched_profile.refresh_from_db()
        assert untouched_profile.display_name is None
        assert groups_for_snapshot(groups, {name: {} for name in groups}).keys() == groups.keys()


def make_video_speaker(event, django_capture_on_commit_callbacks):
    user = User.objects.create(event=event, token_id='speaker', fullname='Video Speaker')
    photo = io.BytesIO()
    Image.new('RGB', (600, 600), color='red').save(photo, format='PNG')
    user.avatar.save('video.png', ContentFile(photo.getvalue()))
    with django_capture_on_commit_callbacks(execute=True):
        profile = SpeakerProfile.objects.create(user=user, event=event, photo_source='Me', photo_license='CC0')
    profile.refresh_from_db()
    assert profile.photo and default_storage.exists(profile.photo.name)
    return user, profile


@pytest.mark.parametrize('outcome', ['no_copy', 'restored', 'expired'])
def test_speaker_photo_is_cleared_and_its_file_removed_once_unrestorable(
    ended_event, settings, tmp_path, django_capture_on_commit_callbacks, outcome
):
    settings.MEDIA_ROOT = str(tmp_path / 'media')
    event = ended_event
    with scope(event=event, organizer=event.organizer):
        _user, profile = make_video_speaker(event, django_capture_on_commit_callbacks)
        photo_name = profile.photo.name
        run = EventAnonymizationRun.objects.create(event=event, trigger='manual', keep_trash=outcome != 'no_copy')

        with django_capture_on_commit_callbacks(execute=True):
            run_anonymization(event)

        profile.refresh_from_db()
        assert not profile.photo and profile.photo_source is None and profile.photo_license is None
        # With a copy, the file stays for as long as a restore is possible.
        assert default_storage.exists(photo_name) == (outcome != 'no_copy')
        if outcome == 'no_copy':
            return

        if outcome == 'restored':
            admin = User.objects.create_user('admin@example.org', is_staff=True)
            with django_capture_on_commit_callbacks(execute=True):
                restore_snapshot(event, run.pk, admin)
        else:
            EventAnonymizationRun.objects.filter(pk=run.pk).update(snapshot_expires=now() - timedelta(seconds=1))
            with django_capture_on_commit_callbacks(execute=True):
                purge_expired_snapshots(sender=None)

        profile.refresh_from_db()
        assert default_storage.exists(photo_name) == (outcome == 'restored')
        assert (profile.photo.name == photo_name) == (outcome == 'restored')
        assert (profile.photo_license == 'CC0') == (outcome == 'restored')


# Answers, files and remediation of data anonymized by an older version (issue #8513)


def make_attendee(event, order):
    product = Product.objects.create(event=event, name='Ticket', default_price=23)
    position = OrderPosition.objects.create(
        order=order,
        product=product,
        price=23,
        attendee_name_parts={'_legacy': 'Jane Doe'},
        job_title='Head of Things',
        positionid=1,
    )
    text = QuestionAnswer.objects.create(
        orderposition=position,
        question=Question.objects.create(event=event, question='Needs', type=Question.TYPE_TEXT),
        answer='Jane Doe is vegan',
    )
    upload = QuestionAnswer.objects.create(
        orderposition=position,
        question=Question.objects.create(event=event, question='CV', type=Question.TYPE_FILE),
        answer='',
    )
    upload.file.save('cv.pdf', ContentFile(b'%PDF Jane Doe CV'), save=False)
    QuestionAnswer.objects.filter(pk=upload.pk).update(file=upload.file.name, answer=f'file://{upload.file.name}')
    upload.refresh_from_db()
    return position, text, upload


def test_answers_and_uploaded_files_are_restored_from_the_encrypted_copy(
    ended_event, settings, tmp_path, django_capture_on_commit_callbacks
):
    settings.MEDIA_ROOT = str(tmp_path / 'media')
    event = ended_event
    with scope(event=event, organizer=event.organizer):
        run = make_run(event)
        order = make_order(event)
        position, text, upload = make_attendee(event, order)
        invoice = Invoice.objects.create(
            organizer=event.organizer, event=event, order=order, invoice_no='0001', introductory_text='Hello Jane'
        )
        stored_name = upload.file.name

        with django_capture_on_commit_callbacks(execute=True):
            run_anonymization(event)
        run.refresh_from_db()
        for record in (position, text, upload):
            record.refresh_from_db()
        assert position.job_title is None and text.answer == '█' and upload.answer == '█' and not upload.file
        invoice.refresh_from_db()
        assert not invoice.introductory_text
        assert not default_storage.exists(stored_name)
        # Only the encrypted copy should remain.
        files = list(Path(trash_storage().path(run.snapshot_path)).iterdir())
        assert not any(b'Jane Doe' in path.read_bytes() for path in files)

        admin = User.objects.create_user('admin@example.org', is_staff=True)
        with django_capture_on_commit_callbacks(execute=True):
            restore_snapshot(event, run.pk, admin)
        for record in (order, position, text, upload):
            record.refresh_from_db()
        assert not order.is_anonymized and order.anonymization_version == 0
        assert position.job_title == 'Head of Things' and text.answer == 'Jane Doe is vegan'
        invoice.refresh_from_db()
        assert invoice.introductory_text == 'Hello Jane'
        assert upload.file.name != stored_name
        assert upload.answer == f'file://{upload.file.name}'
        assert upload.file and upload.file.read() == b'%PDF Jane Doe CV'


def make_old_version_copy(run, order, position, text):
    """Make the state an older version left behind: the new groups missing from the copy, the data in place."""
    data = read_part(run, order.pk)
    del data['question_answers']
    del data['attendees']['positions_extra']
    del data['order_logs']['log_users']
    payload = {'version': 1, 'run': run.pk, 'event': run.event_id, 'order': order.pk, 'data': data}
    write_encrypted(run, part_path(run, order.pk), json.dumps(payload, cls=DjangoJSONEncoder).encode())
    for name in trash_storage().listdir(run.snapshot_path)[1]:
        if name.startswith(f'{order.pk}-'):
            trash_storage().delete(f'{run.snapshot_path}/{name}')
    Order.objects.filter(pk=order.pk).update(anonymization_version=0)
    type(position).all.filter(pk=position.pk).update(job_title='Head of Things')
    QuestionAnswer.objects.filter(pk=text.pk).update(answer='Jane Doe is vegan')


def test_remediation_adds_new_data_to_the_old_copy_without_replacing_it(
    ended_event, settings, tmp_path, django_capture_on_commit_callbacks
):
    settings.MEDIA_ROOT = str(tmp_path / 'media')
    event = ended_event
    with scope(event=event, organizer=event.organizer):
        buyer = User.objects.create_user('buyer-account@example.org', fullname='Buyer Account')
        run = make_run(event)
        order = make_order(event)
        position, text, upload = make_attendee(event, order)
        order.log_action('eventyay.event.order.comment', user=buyer, data={'new_comment': 'Hi'})
        QuestionAnswer.objects.filter(pk=upload.pk).update(file=None, answer='')

        with django_capture_on_commit_callbacks(execute=True):
            run_anonymization(event)
        run.refresh_from_db()
        log = order.all_logentries().get(action_type='eventyay.event.order.comment')
        make_old_version_copy(run, order, position, text)
        type(log).all.filter(pk=log.pk).update(user=buyer)
        run.records_version = 0
        run.save(update_fields=['records_version'])
        original_email = read_part(run, order.pk)['order_contact']['order'][str(order.pk)]['email']

        dry = reapply_ticketing_anonymization(event, dry_run=True)
        assert (dry.orders, dry.order_codes, dry.event_records) == (1, [order.code], True)
        text.refresh_from_db()
        assert text.answer == 'Jane Doe is vegan'

        result = reapply_ticketing_anonymization(event)
        assert (result.orders, result.event_records) == (1, True)
        for record in (order, position, text, run, log):
            record.refresh_from_db()
        assert order.anonymization_version == ANONYMIZATION_VERSION == run.records_version
        assert position.job_title is None and text.answer == '█' and log.user is None
        copy = read_part(run, order.pk)
        # The original order contact stays; the newly removed data is added.
        assert copy['order_contact']['order'][str(order.pk)]['email'] == original_email == 'buyer@example.org'
        assert copy['question_answers']['answers'][str(text.pk)]['answer'] == 'Jane Doe is vegan'
        assert order.all_logentries().filter(action_type='eventyay.event.order.anonymization.reapplied').count() == 1

        again = reapply_ticketing_anonymization(event)
        assert (again.orders, again.event_records) == (0, False)

        admin = User.objects.create_user('admin@example.org', is_staff=True)
        with django_capture_on_commit_callbacks(execute=True):
            restore_snapshot(event, run.pk, admin)
        for record in (order, position, text, log):
            record.refresh_from_db()
        assert order.email == 'buyer@example.org' and position.job_title == 'Head of Things'
        assert text.answer == 'Jane Doe is vegan' and log.user == buyer


def test_remediation_of_an_order_anonymized_on_its_own(ended_event, mailoutbox):
    from eventyay.base.services.anonymize import anonymize_order

    event = ended_event
    with scope(event=event, organizer=event.organizer):
        order = make_order(event)
        position, text, _upload = make_attendee(event, order)
        anonymize_order(order)
        Order.objects.filter(pk=order.pk).update(anonymization_version=0)
        type(position).all.filter(pk=position.pk).update(job_title='Head of Things')
        type(text).objects.filter(pk=text.pk).update(answer='Jane Doe is vegan')
        mailoutbox.clear()

        result = reapply_ticketing_anonymization(event)
        assert result.orders == 1 and not result.event_records
        for record in (order, position, text):
            record.refresh_from_db()
        assert order.anonymization_version == ANONYMIZATION_VERSION
        assert position.job_title is None and text.answer == '█'
        assert not mailoutbox
        assert reapply_ticketing_anonymization(event).orders == 0


def test_remediation_command_reports_and_applies(ended_event, capsys):
    from django.core.management import call_command

    from eventyay.base.services.anonymize import anonymize_order

    event = ended_event
    with scope(event=event, organizer=event.organizer):
        order = make_order(event)
        anonymize_order(order)
        Order.objects.filter(pk=order.pk).update(anonymization_version=0)

    call_command('reapply_ticketing_anonymization', organizer=event.organizer.slug, event=event.slug, dry_run=True)
    assert order.code in capsys.readouterr().out
    order.refresh_from_db()
    assert order.anonymization_version == 0
    call_command('reapply_ticketing_anonymization', organizer=event.organizer.slug)
    order.refresh_from_db()
    assert order.anonymization_version > 0


def test_failed_run_resumes_over_an_outdated_order_with_a_part(ended_event, settings, tmp_path, monkeypatch):
    settings.MEDIA_ROOT = str(tmp_path / 'media')
    event = ended_event
    with scope(event=event, organizer=event.organizer):
        run = make_run(event)
        order = make_order(event)
        position, text, upload = make_attendee(event, order)
        run_anonymization(event)
        run.refresh_from_db()
        make_old_version_copy(run, order, position, text)
        # A run fails before it writes the event part, which completes it.
        EventAnonymizationSnapshotPart.objects.filter(run=run, order_id=EVENT_PART).delete()
        trash_storage().delete(part_path(run, EVENT_PART))
        EventAnonymizationRun.objects.filter(pk=run.pk).update(
            status=EventAnonymizationRun.Status.FAILED, finished=None
        )

        run_anonymization(event)
        for record in (order, text, run):
            record.refresh_from_db()
        assert run.status == EventAnonymizationRun.Status.COMPLETED
        assert order.anonymization_version == ANONYMIZATION_VERSION and text.answer == '█'
        assert read_part(run, order.pk)['question_answers']['answers'][str(text.pk)]['answer'] == 'Jane Doe is vegan'


def test_kiosk_accounts_keep_their_tokens_and_platform_profiles_stay(ended_event):
    event = ended_event
    with scope(event=event, organizer=event.organizer):
        make_run(event)
        kiosk = User.objects.create(event=event, token_id='kiosk', type=User.UserType.KIOSK, fullname='Kiosk 1')
        platform = User.objects.create_user('speaker@example.org', fullname='Platform Speaker')
        platform_profile = SpeakerProfile.objects.create(user=platform, event=event)
        run_anonymization(event)
        kiosk.refresh_from_db()
        platform.refresh_from_db()
        platform_profile.refresh_from_db()
        assert kiosk.token_id == 'kiosk' and kiosk.fullname == 'Kiosk 1'
        assert platform.email == 'speaker@example.org' and platform.fullname == 'Platform Speaker'


def test_expired_cart_answers_and_form_data_are_removed(ended_event, settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path / 'media')
    event = ended_event
    with scope(event=event, organizer=event.organizer):
        run = make_run(event)
        product = Product.objects.create(event=event, name='Ticket', default_price=23)
        cart = CartPosition.objects.create(
            event=event,
            product=product,
            price=23,
            expires=event.date_to,
            meta_info=json.dumps({'question_form_data': {'badge_field_overrides': {'name': 'Jane'}}}),
        )
        answer = QuestionAnswer.objects.create(
            cartposition=cart,
            question=Question.objects.create(event=event, question='Needs', type=Question.TYPE_TEXT),
            answer='Jane Doe is vegan',
        )
        upload = QuestionAnswer.objects.create(
            cartposition=cart,
            question=Question.objects.create(event=event, question='CV', type=Question.TYPE_FILE),
            answer='',
        )
        upload.file.save('cv.pdf', ContentFile(b'Jane Doe'), save=False)
        name = upload.file.name
        QuestionAnswer.objects.filter(pk=upload.pk).update(file=name, answer=f'file://{name}')
        run_anonymization(event)
        upload.refresh_from_db()
        assert not upload.file and upload.answer == '█'
        assert not default_storage.exists(name)
        answer.refresh_from_db()
        cart.refresh_from_db()
        run.refresh_from_db()
        assert answer.answer == '█'
        assert 'Jane' not in (cart.meta_info or '')
        assert read_part(run, EVENT_PART)['cart_answers'][str(answer.pk)]['answer'] == 'Jane Doe is vegan'


@pytest.mark.parametrize('offline', [True, False])
def test_restore_failure_removes_new_uploads(
    ended_event, settings, tmp_path, django_capture_on_commit_callbacks, offline, mocker
):
    settings.MEDIA_ROOT = str(tmp_path / 'media')
    event = ended_event
    with scope(event=event, organizer=event.organizer):
        run = make_run(event)
        order = make_order(event)
        make_attendee(event, order)
        with django_capture_on_commit_callbacks(execute=True):
            run_anonymization(event)
        run.refresh_from_db()
        trash_storage().delete(part_path(run, EVENT_PART))
        admin = User.objects.create_user('admin@example.org', is_staff=True)
        before = {path for path in tmp_path.rglob('*') if path.is_file()}
        if offline:
            delete = mocker.patch.object(default_storage, 'delete', side_effect=OSError('offline'))
        with pytest.raises(ValidationError):
            restore_snapshot(event, run.pk, admin)
        if offline:
            mocker.stop(delete)
            assert {path for path in tmp_path.rglob('*') if path.is_file()} > before
            flush_deletions(event.pk)
        assert {path for path in tmp_path.rglob('*') if path.is_file()} == before
        order.refresh_from_db()
        assert order.is_anonymized


def test_missing_upload_aborts_encrypted_anonymization(ended_event, settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path / 'media')
    event = ended_event
    with scope(event=event, organizer=event.organizer):
        make_run(event)
        order = make_order(event)
        _, _, upload = make_attendee(event, order)
        upload.file.storage.delete(upload.file.name)
        with pytest.raises(FileNotFoundError):
            run_anonymization(event)
        order.refresh_from_db()
        assert not order.is_anonymized


def test_remediation_skips_cart_outside_original_snapshot(ended_event):
    event = ended_event
    with scope(event=event, organizer=event.organizer):
        run = make_run(event)
        product = Product.objects.create(event=event, name='Ticket', default_price=23)
        meta = json.dumps({'question_form_data': {'badge_field_overrides': {'name': 'Jane'}}})
        cart = CartPosition.objects.create(
            event=event, product=product, price=23, expires=now() + timedelta(hours=1), meta_info=meta
        )
        answer = QuestionAnswer.objects.create(
            cartposition=cart, question=Question.objects.create(event=event, question='Name'), answer='Jane'
        )
        run_anonymization(event)
        run.refresh_from_db()
        assert str(cart.pk) not in read_part(run, EVENT_PART)['carts']
        cart.expires = run.finished
        cart.save(update_fields=['expires'])
        run.records_version = 0
        run.save(update_fields=['records_version'])
        assert reapply_ticketing_anonymization(event).event_records
        cart.refresh_from_db()
        answer.refresh_from_db()
        assert cart.meta_info == meta and answer.answer == 'Jane'
