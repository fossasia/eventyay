import pytest
from bs4 import BeautifulSoup
from django_scopes import scope

from eventyay.base.models import Room


@pytest.fixture
def orga_client(client, user, team):
    team.can_change_submissions = True
    team.save()
    client.force_login(user)
    return client


@pytest.fixture
def rooms(event):
    with scope(event=event):
        beta = Room.objects.create(event=event, name='Beta Room', capacity=100, position=1)
        alpha = Room.objects.create(event=event, name='Alpha Room', capacity=250, position=0)
        gamma = Room.objects.create(event=event, name='Gamma Room', capacity=50, position=2)
    return alpha, beta, gamma


def _parse(response):
    soup = BeautifulSoup(response.content.decode(), 'html.parser')
    return soup, soup.select('tbody tr[dragsort-id]')


def _positions(event):
    with scope(event=event):
        return list(
            Room.objects.filter(event=event).order_by('position').values_list('pk', 'position', 'sorting_priority')
        )


@pytest.mark.django_db
def test_default_order_shows_grip_handle_in_first_column(orga_client, event, rooms):
    url = str(event.orga_urls.room_settings)
    response = orga_client.get(url)

    assert response.status_code == 200
    soup, rows = _parse(response)
    tbody = soup.select_one('tbody[dragsort-url]')
    assert tbody is not None
    assert tbody['dragsort-url'] == url
    assert [row['dragsort-id'] for row in rows] == [str(room.pk) for room in rooms]
    for row in rows:
        cells = row.find_all('td', recursive=False)
        handle = cells[0].select_one('button.dragsort-button.dragsort-handle')
        assert handle is not None
        assert handle['draggable'] == 'true'
        assert handle['aria-label'] == f'Move {cells[1].a.get_text(strip=True)}'
        assert handle.select_one('svg.dragsort-handle-icon') is not None
    assert not soup.select('.dragsort-handle--disabled')
    assert not soup.select('.fa-arrows')


@pytest.mark.django_db
@pytest.mark.parametrize('sort', ['name', '-capacity'])
def test_custom_sort_shows_disabled_grip_handle(orga_client, event, rooms, sort):
    response = orga_client.get(event.orga_urls.room_settings, {'sort': sort})

    assert response.status_code == 200
    soup, rows = _parse(response)
    assert soup.select_one('tbody[dragsort-url]') is None
    assert not soup.select('.dragsort-button')
    assert len(rows) == len(rooms)
    for row in rows:
        handle = row.find('td').select_one('.dragsort-handle.dragsort-handle--disabled')
        assert handle is not None
        assert handle.name == 'span'
        assert handle['title'] == 'Reordering is only available in the default sort order.'
    assert 'Reset to default order' in response.content.decode()


@pytest.mark.django_db
def test_reorder_persists_position_and_notifies_consumers(
    orga_client, event, rooms, monkeypatch, django_capture_on_commit_callbacks
):
    notified = []

    async def fake_notify(event_id):
        notified.append(event_id)

    monkeypatch.setattr('eventyay.orga.views.schedule.notify_event_change', fake_notify)
    alpha, beta, gamma = rooms

    with django_capture_on_commit_callbacks(execute=True):
        response = orga_client.post(
            event.orga_urls.room_settings,
            {'order': f'{gamma.pk},{alpha.pk},{beta.pk}'},
        )

    assert response.status_code == 200
    assert _positions(event) == [(gamma.pk, 0, 1), (alpha.pk, 1, 2), (beta.pk, 2, 3)]
    assert notified == [event.id]
    _, rows = _parse(response)
    assert [row['dragsort-id'] for row in rows] == [str(gamma.pk), str(alpha.pk), str(beta.pk)]


@pytest.mark.django_db
def test_reorder_rejected_while_custom_sort_is_active(orga_client, event, rooms):
    alpha, beta, gamma = rooms
    before = _positions(event)

    response = orga_client.post(
        f'{event.orga_urls.room_settings}?sort=name',
        {'order': f'{gamma.pk},{alpha.pk},{beta.pk}'},
    )

    assert response.status_code == 400
    assert _positions(event) == before
