from datetime import timedelta

from django.utils.timezone import now
from django_scopes import scope

from eventyay.base.models.room import AnonymousInvite


def test_short_invite_redirects_to_its_event_and_room_only_until_expiry(client, event, room):
    with scope(event=event):
        invite = AnonymousInvite.objects.create(
            event=event, room=room, expires=now() + timedelta(hours=1), short_token='aBC123'
        )

    path = f'/{invite.short_token}'
    response = client.get(path)
    assert response.status_code == 302
    assert response.url == (
        f'/{event.organizer.slug}/{event.slug}/video/standalone/{room.pk}/anonymous#invite={invite.short_token}'
    )

    with scope(event=event):
        invite.expires = now() - timedelta(minutes=1)
        invite.save(update_fields=['expires'])

    assert client.get(path).status_code == 404
    assert client.get('/aBC124').status_code == 404
