import pytest
from bs4 import BeautifulSoup
from django.http import HttpResponse
from django.test import Client
from django.urls import reverse
from django_scopes import scope

from eventyay.base.models import Room, Submission, SubmissionType, Track, User


@pytest.fixture
def orga_client(client: Client, user: User, team) -> Client:
    team.can_change_event_settings = True
    team.can_change_submissions = True
    team.save()
    client.force_login(user)
    return client


def assert_active_sort_link(response: HttpResponse, sort_key: str, icon: str) -> None:
    doc = BeautifulSoup(response.content, 'html.parser')
    active_links = doc.select('thead a.sort-link.sort-active[aria-current="true"]')
    assert len(active_links) == 1
    active = active_links[0]
    assert active['href'] == '?'
    assert icon in active.select_one('i.fa')['class']

    opposite_key = sort_key[1:] if sort_key.startswith('-') else f'-{sort_key}'
    header_cell = active.find_parent('th')
    assert header_cell is not None
    assert header_cell.select_one(f'a.sort-link[href="?sort={opposite_key}"]') is not None


@pytest.mark.django_db
def test_track_list_sorting(orga_client: Client, event) -> None:
    url = event.cfp.urls.tracks
    with scope(event=event):
        t1 = Track.objects.create(event=event, name='Beta Track', color='#111111', position=2)
        t2 = Track.objects.create(event=event, name='Alpha Track', color='#ffffff', position=1)
        t3 = Track.objects.create(event=event, name='Gamma Track', color='#000000', position=3)
        sub_type = event.submission_types.first()
        Submission.objects.create(event=event, title='Sub 1', track=t3, submission_type=sub_type)
        Submission.objects.create(event=event, title='Sub 2', track=t3, submission_type=sub_type)
        Submission.objects.create(event=event, title='Sub 3', track=t1, submission_type=sub_type)
        Submission.all_objects.create(event=event, title='Sub Draft', track=t2, submission_type=sub_type, state='draft')
        Submission.all_objects.create(
            event=event, title='Sub Deleted', track=t2, submission_type=sub_type, state='deleted'
        )

    # Default sort (no ?sort) preserves position order and enables reordering
    response = orga_client.get(url)
    assert response.status_code == 200
    assert response.context['can_reorder'] is True
    assert 'dragsort-button' in response.text
    pks = [t.pk for t in response.context['track_list']]
    assert pks == [t2.pk, t1.pk, t3.pk]

    # Sort by name ascending (a-z) disables reordering and marks the active sort link
    response = orga_client.get(f'{url}?sort=name')
    assert response.status_code == 200
    assert response.context['can_reorder'] is False
    assert 'dragsort-button' not in response.text
    assert 'Reset to default order' in response.text
    pks = [t.pk for t in response.context['track_list']]
    assert pks == [t2.pk, t1.pk, t3.pk]
    assert_active_sort_link(response, 'name', 'fa-caret-up')

    # Reordering via POST while field sort is active must be rejected
    reorder_res = orga_client.post(f'{url}?sort=name', {'order': f'{t1.pk},{t2.pk},{t3.pk}'})
    assert reorder_res.status_code == 400

    # Sort by name descending (z-a)
    response = orga_client.get(f'{url}?sort=-name')
    assert response.status_code == 200
    assert response.context['can_reorder'] is False
    assert 'dragsort-button' not in response.text
    pks = [t.pk for t in response.context['track_list']]
    assert pks == [t3.pk, t1.pk, t2.pk]
    assert_active_sort_link(response, '-name', 'fa-caret-down')

    # Sort by color ascending
    response = orga_client.get(f'{url}?sort=color')
    assert response.status_code == 200
    assert response.context['can_reorder'] is False
    pks = [t.pk for t in response.context['track_list']]
    assert pks == [t3.pk, t1.pk, t2.pk]
    assert_active_sort_link(response, 'color', 'fa-caret-up')

    # Sort by color descending
    response = orga_client.get(f'{url}?sort=-color')
    assert response.status_code == 200
    assert response.context['can_reorder'] is False
    pks = [t.pk for t in response.context['track_list']]
    assert pks == [t2.pk, t1.pk, t3.pk]
    assert_active_sort_link(response, '-color', 'fa-caret-down')

    # Sort by proposals descending (high to low)
    response = orga_client.get(f'{url}?sort=-proposals')
    assert response.status_code == 200
    assert response.context['can_reorder'] is False
    pks = [t.pk for t in response.context['track_list']]
    assert pks == [t3.pk, t1.pk, t2.pk]

    # Sort by proposals ascending (low to high)
    response = orga_client.get(f'{url}?sort=proposals')
    assert response.status_code == 200
    assert response.context['can_reorder'] is False
    pks = [t.pk for t in response.context['track_list']]
    assert pks == [t2.pk, t1.pk, t3.pk]


@pytest.mark.django_db
def test_track_list_sorting_multilingual(orga_client: Client, user: User, event) -> None:
    url = event.cfp.urls.tracks
    with scope(event=event):
        event.locales = ['en', 'de']
        event.settings.locales = ['en', 'de']
        event.save()
        # t1 is Beta in English, Alpha in German
        t1 = Track.objects.create(
            event=event, name={'en': 'Beta Track', 'de': 'Alpha Schiene'}, color='#111111', position=1
        )
        # t2 is Alpha in English, Beta in German
        t2 = Track.objects.create(
            event=event, name={'en': 'Alpha Track', 'de': 'Beta Schiene'}, color='#222222', position=2
        )

    # In English: "Alpha Track" (t2) < "Beta Track" (t1)
    user.locale = 'en'
    user.save()
    response = orga_client.get(f'{url}?sort=name')
    assert response.status_code == 200
    pks = [t.pk for t in response.context['track_list']]
    assert pks == [t2.pk, t1.pk]

    # In German: "Alpha Schiene" (t1) < "Beta Schiene" (t2)
    user.locale = 'de'
    user.save()
    response = orga_client.get(f'{url}?sort=name')
    assert response.status_code == 200
    pks = [t.pk for t in response.context['track_list']]
    assert pks == [t1.pk, t2.pk]


@pytest.mark.django_db
def test_submission_type_list_sorting(orga_client: Client, event) -> None:
    url = event.cfp.urls.types
    with scope(event=event):
        default_type = event.cfp.default_type
        default_type.position = 0
        default_type.save()
        st1 = SubmissionType.objects.create(event=event, name='Workshop', default_duration=120, position=2)
        st2 = SubmissionType.objects.create(event=event, name='Keynote', default_duration=60, position=1)
        st3 = SubmissionType.objects.create(event=event, name='Lightning Talk', default_duration=15, position=3)
        # Create proposals
        Submission.objects.create(event=event, title='Sub A', submission_type=st3)
        Submission.objects.create(event=event, title='Sub B', submission_type=st3)
        Submission.objects.create(event=event, title='Sub C', submission_type=st1)
        Submission.all_objects.create(event=event, title='Sub Draft 2', submission_type=st2, state='draft')
        Submission.all_objects.create(event=event, title='Sub Deleted 2', submission_type=st2, state='deleted')

    # Default sort (no ?sort) preserves position order and enables reordering
    response = orga_client.get(url)
    assert response.status_code == 200
    assert response.context['can_reorder'] is True
    assert 'dragsort-button' in response.text
    pks = [st.pk for st in response.context['submissiontype_list']]
    assert pks == [default_type.pk, st2.pk, st1.pk, st3.pk]

    # Sort by name ascending (a-z) disables reordering and marks the active sort link
    response = orga_client.get(f'{url}?sort=name')
    assert response.status_code == 200
    assert response.context['can_reorder'] is False
    assert 'dragsort-button' not in response.text
    assert 'Reset to default order' in response.text
    names = [st.name for st in response.context['submissiontype_list']]
    assert names == sorted(names, key=str)
    assert_active_sort_link(response, 'name', 'fa-caret-up')

    # Reordering via POST while field sort is active must be rejected
    reorder_res = orga_client.post(f'{url}?sort=name', {'order': f'{st1.pk},{st2.pk},{st3.pk}'})
    assert reorder_res.status_code == 400

    # Sort by name descending (z-a)
    response = orga_client.get(f'{url}?sort=-name')
    assert response.status_code == 200
    assert response.context['can_reorder'] is False
    assert 'dragsort-button' not in response.text
    names = [st.name for st in response.context['submissiontype_list']]
    assert names == sorted(names, key=str, reverse=True)
    assert_active_sort_link(response, '-name', 'fa-caret-down')

    # Sort by default_duration descending (high to low)
    response = orga_client.get(f'{url}?sort=-default_duration')
    assert response.status_code == 200
    assert response.context['can_reorder'] is False
    durations = [st.default_duration for st in response.context['submissiontype_list']]
    assert durations == sorted(durations, reverse=True)

    # Sort by default_duration ascending (low to high)
    response = orga_client.get(f'{url}?sort=default_duration')
    assert response.status_code == 200
    assert response.context['can_reorder'] is False
    durations = [st.default_duration for st in response.context['submissiontype_list']]
    assert durations == sorted(durations)

    # Sort by proposals descending (high to low)
    response = orga_client.get(f'{url}?sort=-proposals')
    assert response.status_code == 200
    assert response.context['can_reorder'] is False
    proposals = [st.proposals for st in response.context['submissiontype_list']]
    assert proposals == sorted(proposals, reverse=True)

    # Sort by proposals ascending (low to high)
    response = orga_client.get(f'{url}?sort=proposals')
    assert response.status_code == 200
    assert response.context['can_reorder'] is False
    proposals = [st.proposals for st in response.context['submissiontype_list']]
    assert proposals == sorted(proposals)


@pytest.mark.django_db
def test_room_list_sorting(orga_client: Client, event) -> None:
    url = reverse(
        'orga:schedule.rooms.list',
        kwargs={'organizer': event.organizer.slug, 'event': event.slug},
    )
    with scope(event=event):
        r1 = Room.objects.create(event=event, name='Beta Room', capacity=100, position=2)
        r2 = Room.objects.create(event=event, name='Alpha Room', capacity=250, position=1)
        r3 = Room.objects.create(event=event, name='Gamma Room', capacity=50, position=3)

    # Default sort (no ?sort) preserves position order and enables reordering
    response = orga_client.get(url)
    assert response.status_code == 200
    assert response.context['can_reorder'] is True
    assert 'dragsort-button' in response.text
    pks = [r.pk for r in response.context['room_list']]
    assert pks == [r2.pk, r1.pk, r3.pk]

    # Sort by name ascending (a-z) disables manual reordering and marks the active sort link
    response = orga_client.get(f'{url}?sort=name')
    assert response.status_code == 200
    assert response.context['can_reorder'] is False
    assert 'dragsort-button' not in response.text
    assert 'Reset to default order' in response.text
    pks = [r.pk for r in response.context['room_list']]
    assert pks == [r2.pk, r1.pk, r3.pk]
    assert_active_sort_link(response, 'name', 'fa-caret-up')

    # Reordering via POST while field sort is active must be rejected
    reorder_res = orga_client.post(f'{url}?sort=name', {'order': f'{r1.pk},{r2.pk},{r3.pk}'})
    assert reorder_res.status_code == 400

    # Sort by name descending (z-a)
    response = orga_client.get(f'{url}?sort=-name')
    assert response.status_code == 200
    assert response.context['can_reorder'] is False
    assert 'dragsort-button' not in response.text
    pks = [r.pk for r in response.context['room_list']]
    assert pks == [r3.pk, r1.pk, r2.pk]
    assert_active_sort_link(response, '-name', 'fa-caret-down')

    # Sort by capacity ascending
    response = orga_client.get(f'{url}?sort=capacity')
    assert response.status_code == 200
    assert response.context['can_reorder'] is False
    pks = [r.pk for r in response.context['room_list']]
    assert pks == [r3.pk, r1.pk, r2.pk]

    # Sort by capacity descending (high to low)
    response = orga_client.get(f'{url}?sort=-capacity')
    assert response.status_code == 200
    assert response.context['can_reorder'] is False
    pks = [r.pk for r in response.context['room_list']]
    assert pks == [r2.pk, r1.pk, r3.pk]


@pytest.mark.django_db
def test_room_list_sorting_multilingual(orga_client: Client, user: User, event) -> None:
    url = reverse(
        'orga:schedule.rooms.list',
        kwargs={'organizer': event.organizer.slug, 'event': event.slug},
    )
    with scope(event=event):
        event.locales = ['en', 'de']
        event.settings.locales = ['en', 'de']
        event.save()
        # r1 is Beta in English, Alpha in German
        r1 = Room.objects.create(event=event, name={'en': 'Beta Room', 'de': 'Alpha Raum'}, position=1)
        # r2 is Alpha in English, Beta in German
        r2 = Room.objects.create(event=event, name={'en': 'Alpha Room', 'de': 'Beta Raum'}, position=2)
        # r3 has only English, tests fallback in German
        r3 = Room.objects.create(event=event, name={'en': 'Gamma Room'}, position=3)

    # In English: "Alpha Room" (r2) < "Beta Room" (r1) < "Gamma Room" (r3)
    user.locale = 'en'
    user.save()
    response = orga_client.get(f'{url}?sort=name')
    assert response.status_code == 200
    pks = [r.pk for r in response.context['room_list']]
    assert pks == [r2.pk, r1.pk, r3.pk]

    # In German: "Alpha Raum" (r1) < "Beta Raum" (r2) < "Gamma Room" (r3 fallback)
    user.locale = 'de'
    user.save()
    response = orga_client.get(f'{url}?sort=name')
    assert response.status_code == 200
    pks = [r.pk for r in response.context['room_list']]
    assert pks == [r1.pk, r2.pk, r3.pk]


@pytest.mark.django_db
def test_room_list_sorting_malformed_brace_text(orga_client: Client, event) -> None:
    url = reverse(
        'orga:schedule.rooms.list',
        kwargs={'organizer': event.organizer.slug, 'event': event.slug},
    )
    with scope(event=event):
        # Create rooms with malformed brace-prefixed strings and plain strings
        r1 = Room.objects.create(event=event, name='{Room', position=1)
        r2 = Room.objects.create(event=event, name='Alpha Room', position=2)
        r3 = Room.objects.create(event=event, name='{Room}', position=3)
        r4 = Room.objects.create(event=event, name={'en': 'Beta Room'}, position=4)
        r5 = Room.objects.create(event=event, name='{"en": invalid}', position=5)

    # Must sort safely without raising database JSON syntax errors
    response = orga_client.get(f'{url}?sort=name')
    assert response.status_code == 200
    pks = [r.pk for r in response.context['room_list']]
    assert set(pks) == {r1.pk, r2.pk, r3.pk, r4.pk, r5.pk}
    assert pks.index(r2.pk) < pks.index(r4.pk)
