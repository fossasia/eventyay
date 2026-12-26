import pytest
from django_scopes import scope

from eventyay.base.models.auth import User
from eventyay.core.permissions import Permission
from eventyay.eventyay_common.video.permissions import video_attendee_trait


@pytest.mark.django_db
def test_ban_revokes_direct_messaging_even_with_attendee_traits(event):
    with scope(event=event):
        user = User.objects.create(event=event, profile={}, traits=['attendee', video_attendee_trait(event.slug)])
        assert Permission.EVENT_CHAT_DIRECT in event.get_all_permissions(user)[event]

        user.moderation_state = User.ModerationState.BANNED
        assert Permission.EVENT_CHAT_DIRECT not in event.get_all_permissions(user)[event]
