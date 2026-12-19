import pytest
from django_scopes import scope

from eventyay.base.models import Room


@pytest.fixture
def rooms(event):
    with scope(event=event):
        return [
            Room.objects.create(event=event, name='Alpha', position=0),
            Room.objects.create(event=event, name='Beta', position=1),
        ]


@pytest.fixture
def orga_client(organizer_client, team):
    team.can_change_submissions = True
    team.save()
    return organizer_client


@pytest.mark.django_db
def test_room_reorder_requires_update_permission(orga_client, team, event, rooms):
    team.can_change_event_settings = False
    team.save()
    url = event.orga_urls.room_settings

    assert orga_client.get(url).status_code == 200
    response = orga_client.post(url, {'order': ','.join(str(room.pk) for room in reversed(rooms))})

    assert response.status_code == 404
    with scope(event=event):
        assert [Room.objects.get(pk=room.pk).position for room in rooms] == [0, 1]


@pytest.mark.django_db
def test_room_reorder_with_update_permission(orga_client, event, rooms):
    order = ','.join(str(room.pk) for room in reversed(rooms))
    response = orga_client.post(event.orga_urls.room_settings, {'order': order})

    assert response.status_code == 200
    with scope(event=event):
        assert [Room.objects.get(pk=room.pk).position for room in rooms] == [1, 0]
