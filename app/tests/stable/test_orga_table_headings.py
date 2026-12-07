import re

import pytest
from django.http import HttpResponse
from django.test import Client
from django.urls import reverse

from eventyay.base.models import User


@pytest.fixture
def orga_client(client: Client, user: User, team) -> Client:
    team.can_change_event_settings = True
    team.can_change_submissions = True
    team.save()
    client.force_login(user)
    return client


def _thead(response: HttpResponse) -> str:
    return response.content.decode().split('<thead>')[1].split('</thead>')[0]


def _extract_links(thead: str) -> list[str]:
    return re.findall(r'<a\b[^>]*>.*?</a>', thead, flags=re.DOTALL)


def _active_sort_hrefs(thead: str) -> list[str]:
    return re.findall(r'<a href="([^"]*)" class="sort-link sort-active" aria-current="true"', thead)


@pytest.mark.django_db
@pytest.mark.parametrize(
    ('url_name', 'expected_headings', 'sort_key', 'expected_link_count'),
    [
        ('orga:schedule.rooms.list', ('Name', 'Capacity'), 'name', 4),
        ('orga:cfp.tracks.list', ('Track', 'Color', 'Proposals'), 'color', 6),
        ('orga:cfp.types.list', ('Session type', 'Proposals', 'Default duration'), '-default_duration', 6),
    ],
)
def test_orga_list_table_headings_are_plain_text_with_sort_links(
    orga_client: Client,
    event,
    url_name: str,
    expected_headings: tuple[str, ...],
    sort_key: str,
    expected_link_count: int,
) -> None:
    url = reverse(url_name, kwargs={'organizer': event.organizer.slug, 'event': event.slug})
    response = orga_client.get(url, {'page': '1'})

    assert response.status_code == 200
    thead = _thead(response)
    links = _extract_links(thead)

    assert len(links) == expected_link_count
    assert all('class="sort-link' in link for link in links)
    assert all('page=' not in link for link in links)

    for heading in expected_headings:
        assert heading in thead
        assert not any(heading in link for link in links)

    for link in links:
        title = re.search(r'title="([^"]+)"', link)
        assert title is not None
        assert f'aria-label="{title.group(1)}"' in link
        assert 'aria-hidden="true"' in link

    sorted_response = orga_client.get(url, {'sort': sort_key})
    assert sorted_response.status_code == 200
    sorted_thead = _thead(sorted_response)
    assert _active_sort_hrefs(sorted_thead) == [f'?sort={sort_key}']
