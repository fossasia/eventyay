import pytest
from bs4 import BeautifulSoup
from bs4.element import Tag
from django.http import HttpResponse
from django.test import Client
from django.urls import reverse
from django_scopes import scope

from eventyay.base.models import Event, Room, User


ACTIVE_HANDLE = "class='dragsort-button dragsort-handle'"
DISABLED_HANDLE = "class='dragsort-handle disabled'"


@pytest.fixture
def orga_client(client: Client, user: User, team) -> Client:
    team.can_change_event_settings = True
    team.can_change_submissions = True
    team.save()
    client.force_login(user)
    return client


def rooms_url(event: Event) -> str:
    return reverse('orga:schedule.rooms.list', kwargs={'organizer': event.organizer.slug, 'event': event.slug})


def create_rooms(event: Event, *names: str) -> list[Room]:
    with scope(event=event):
        return [Room.objects.create(event=event, name=name, position=index) for index, name in enumerate(names)]


def room_rows(response: HttpResponse) -> list[Tag]:
    return list(BeautifulSoup(response.content, 'html.parser').select('tr[dragsort-id]'))


@pytest.mark.django_db
def test_room_list_uses_shared_drag_handle_in_leading_column(orga_client: Client, event) -> None:
    create_rooms(event, 'Alpha Room', 'Beta Room')

    response = orga_client.get(rooms_url(event))
    body = response.content.decode()

    assert response.status_code == 200
    assert body.count(ACTIVE_HANDLE) == 2
    assert body.count("class='dragsort-handle-icon'") == 2
    assert DISABLED_HANDLE not in body
    assert 'fa-arrows' not in body
    assert 'btn-primary dragsort-button' not in body
    assert f'dragsort-url="{event.orga_urls.room_settings}"' in body

    header = BeautifulSoup(body, 'html.parser').select_one('thead th')
    assert 'dragsort-handle-column' in header['class']
    assert header.select_one('.sr-only').text == 'Order'

    rows = room_rows(response)
    assert len(rows) == 2
    for row, name in zip(rows, ('Alpha Room', 'Beta Room')):
        handle_cell, name_cell = row.find_all('td', recursive=False)[:2]
        assert 'dragsort-handle-column' in handle_cell['class']
        assert handle_cell.select_one('button.dragsort-handle[draggable="true"]')
        assert name_cell.select_one('a').text == name


@pytest.mark.django_db
@pytest.mark.parametrize(
    ('query', 'selector', 'label_template'),
    [
        ({}, 'button.dragsort-handle', 'Move {name}'),
        ({'sort': 'name'}, 'span.dragsort-handle', '{name}: reordering is only available in the default sort order.'),
    ],
    ids=['active', 'disabled'],
)
def test_room_list_drag_handle_label_names_the_room_without_double_escaping(
    orga_client: Client, event, query: dict[str, str], selector: str, label_template: str
) -> None:
    name = "Hall <A> & O'Neil"
    create_rooms(event, name)

    response = orga_client.get(rooms_url(event), query)
    handle = BeautifulSoup(response.content, 'html.parser').select_one(f'tr[dragsort-id] {selector}')

    assert response.status_code == 200
    assert handle['aria-label'] == label_template.format(name=name)
    assert '<A>' not in response.content.decode()


@pytest.mark.django_db
def test_room_list_drag_handle_is_disabled_when_custom_sort_is_active(orga_client: Client, event) -> None:
    create_rooms(event, 'Alpha Room', 'Beta Room')

    response = orga_client.get(rooms_url(event), {'sort': 'name'})
    body = response.content.decode()

    assert response.status_code == 200
    assert body.count(DISABLED_HANDLE) == 2
    assert ACTIVE_HANDLE not in body
    assert 'dragsort-url' not in body
    rows = room_rows(response)
    assert len(rows) == 2
    for row, name in zip(rows, ('Alpha Room', 'Beta Room')):
        handle = row.select_one('.dragsort-handle')
        assert handle.name == 'span'
        assert handle['aria-disabled'] == 'true'
        assert handle['aria-label'] == f'{name}: reordering is only available in the default sort order.'
        assert handle['title'] == handle['aria-label']
        assert not row.select('[draggable], [tabindex], button.dragsort-button')


@pytest.mark.django_db
def test_room_list_empty_state_spans_every_column(orga_client: Client, event) -> None:
    response = orga_client.get(rooms_url(event))
    soup = BeautifulSoup(response.content, 'html.parser')

    assert response.status_code == 200
    assert not soup.select('tr[dragsort-id]')
    assert int(soup.select_one('tbody td')['colspan']) == len(soup.select('thead th'))


@pytest.mark.django_db
def test_room_list_drag_order_is_saved_and_consumers_are_notified(
    orga_client: Client, event, django_capture_on_commit_callbacks, monkeypatch
) -> None:
    alpha, beta, gamma = create_rooms(event, 'Alpha Room', 'Beta Room', 'Gamma Room')
    notified: list[int] = []

    async def record_notification(event_id: int) -> None:
        notified.append(event_id)

    monkeypatch.setattr('eventyay.orga.views.schedule.notify_event_change', record_notification)

    with django_capture_on_commit_callbacks(execute=True):
        saved = orga_client.post(rooms_url(event), {'order': f'{gamma.pk},{alpha.pk},{beta.pk}'})

    assert saved.status_code == 200
    assert notified == [event.pk]
    with scope(event=event):
        stored = {room.pk: (room.position, room.sorting_priority) for room in Room.objects.filter(event=event)}
    assert stored == {gamma.pk: (0, 1), alpha.pk: (1, 2), beta.pk: (2, 3)}

    reloaded = orga_client.get(rooms_url(event))
    assert [room.pk for room in reloaded.context['room_list']] == [gamma.pk, alpha.pk, beta.pk]
    assert reloaded.content.decode().count(ACTIVE_HANDLE) == 3
