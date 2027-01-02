from decimal import Decimal

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils.timezone import now
from django_scopes import scope

from eventyay.base.models import Event, Product, Quota
from eventyay.base.signals import event_copy_data


@pytest.mark.django_db
def test_event_copy_uses_picture_basename_and_passes_quota_map(event, organizer):
    captured = {}

    def receiver(sender, **kwargs):
        captured['quota_map'] = kwargs.get('quota_map')

    event_copy_data.connect(receiver, dispatch_uid='test_event_copy_quota_map')
    clone_options = {
        'clone_common_data': False,
        'clone_settings': False,
        'clone_talk_data': False,
        'clone_payment_settings': False,
        'clone_questions': False,
        'clone_checkin_lists': False,
    }
    try:
        with scope(event=event, organizer=organizer):
            product = Product.objects.create(event=event, name='Ticket', default_price=Decimal('10.00'))
            product.picture.save(
                'nested/path/photo.png',
                SimpleUploadedFile('photo.png', b'picture-bytes', content_type='image/png'),
            )
            quota = Quota.objects.create(event=event, name='Main', size=100)
            quota.items.add(product)

        clone = Event.objects.create(
            organizer=organizer,
            name='Cloned',
            slug='cloned-event',
            date_from=now(),
        )
        clone.copy_data_from(event, clone_options=clone_options)

        with scope(event=clone, organizer=organizer):
            cloned_product = Product.objects.get(event=clone)
            assert cloned_product.picture.name.endswith('photo.png')
            assert 'nested/path/nested' not in cloned_product.picture.name
            cloned_product.picture.open()
            assert cloned_product.picture.read() == b'picture-bytes'

        assert isinstance(captured['quota_map'], dict)
        assert quota.pk in captured['quota_map']
        assert captured['quota_map'][quota.pk].event_id == clone.pk
    finally:
        event_copy_data.disconnect(dispatch_uid='test_event_copy_quota_map')


@pytest.mark.django_db
def test_event_copy_passes_empty_quota_map_when_no_quotas(event, organizer):
    captured = {}

    def receiver(sender, **kwargs):
        captured['quota_map'] = kwargs.get('quota_map')

    event_copy_data.connect(receiver, dispatch_uid='test_event_copy_empty_quota_map')
    try:
        with scope(event=event, organizer=organizer):
            Product.objects.create(event=event, name='Ticket', default_price=Decimal('5.00'))

        clone = Event.objects.create(
            organizer=organizer,
            name='Cloned Empty Quota',
            slug='cloned-empty-quota',
            date_from=now(),
        )
        clone.copy_data_from(
            event,
            clone_options={
                'clone_common_data': False,
                'clone_settings': False,
                'clone_talk_data': False,
                'clone_payment_settings': False,
                'clone_questions': False,
                'clone_checkin_lists': False,
            },
        )
        assert captured['quota_map'] == {}
    finally:
        event_copy_data.disconnect(dispatch_uid='test_event_copy_empty_quota_map')