import pytest
from django.contrib.auth.models import AnonymousUser
from django_scopes import scope
from rest_framework.request import Request
from rest_framework.test import APIRequestFactory

from eventyay.api.serializers.speaker import SpeakerSerializer
from eventyay.api.webhooks import get_all_webhook_events


class SpeakerSerializerWithoutAvatarUrl(SpeakerSerializer):
    def get_fields(self):
        fields = super().get_fields()
        fields.pop('avatar_url', None)
        return fields


def test_event_deleted_webhook_label_is_distinct():
    events = get_all_webhook_events()
    assert 'pretix.event.deleted' in events
    assert 'pretix.event.changed' in events
    assert str(events['pretix.event.deleted'].verbose_name) != str(events['pretix.event.changed'].verbose_name)
    assert 'deleted' in str(events['pretix.event.deleted'].verbose_name).lower()


@pytest.mark.django_db
def test_speaker_serializer_handles_missing_avatar_url(event):
    request = Request(APIRequestFactory().get('/'))
    request.user = AnonymousUser()
    request.event = event
    with scope(event=event):
        fields = dict(event.cfp.fields)
        fields['avatar'] = {**fields.get('avatar', {}), 'visibility': 'do_not_ask'}
        event.cfp.fields = fields
        event.cfp.save(update_fields=['fields'])
        serializer = SpeakerSerializer(context={'request': request})
        missing_avatar = SpeakerSerializerWithoutAvatarUrl(context={'request': request})
    assert 'avatar_url' not in serializer.fields
    assert 'avatar_url' not in missing_avatar.fields
