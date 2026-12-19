from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from bs4 import BeautifulSoup
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django_scopes import scope

import eventyay
from eventyay.agenda.views.utils import speaker_profile_display_order
from eventyay.base.models import SpeakerProfile, User


ORDER_HELP = (
    'Speakers can be arranged in a custom order to determine their display order in the Featured '
    'Speakers section. This custom order is displayed by default. To reorder only featured speakers, '
    'use the Featured filter above.'
)


@pytest.fixture
def orga_client(client: Client, user: User, team) -> Client:
    team.can_change_submissions = True
    team.is_reviewer = False
    team.save()
    client.force_login(user)
    return client


@pytest.fixture
def viewer_client(client: Client, user: User, team) -> Client:
    """An organizer who can see the speaker list but not change speakers."""
    team.can_change_submissions = False
    team.is_reviewer = True
    team.save()
    client.force_login(user)
    return client


@pytest.fixture
def speakers(event):
    """Custom order Cy, Ada, Bea, Dan; Ada and Dan are featured."""
    with scope(event=event):
        return {
            name: SpeakerProfile.objects.create(
                event=event,
                user=User.objects.create_user(email=f'{name.lower()}@x.org', password='x', fullname=name),
                is_featured=name in ('Ada', 'Dan'),
                position=position,
            )
            for position, name in enumerate(('Cy', 'Ada', 'Bea', 'Dan'))
        }


def _list_names(response) -> list[str]:
    return [profile.user.fullname for profile in response.context['speakers']]


def _public_featured_names(event) -> list[str]:
    with scope(event=event):
        profiles = SpeakerProfile.objects.filter(event=event, is_featured=True).order_by(
            *speaker_profile_display_order()
        )
        return [profile.user.fullname for profile in profiles]


def _positions(event) -> dict[str, int]:
    with scope(event=event):
        return {profile.user.fullname: profile.position for profile in SpeakerProfile.objects.filter(event=event)}


def _header(response):
    return BeautifulSoup(response.content, 'html.parser').select_one('table.speaker-list-table thead')


def _clear_link(response):
    return _header(response).select_one('a.speaker-clear-sorting')


def _query(href: str) -> dict[str, list[str]]:
    return parse_qs(urlsplit(href).query)


@pytest.mark.django_db
def test_custom_order_is_default_with_info_icon_and_no_clear_button(orga_client, event, speakers):
    response = orga_client.get(event.orga_urls.speakers)

    assert response.status_code == 200
    assert _list_names(response) == ['Cy', 'Ada', 'Bea', 'Dan']
    assert f'dragsort-url="{event.orga_urls.speakers}"' in response.content.decode()
    assert _clear_link(response) is None

    info = _header(response).select_one('button.speaker-order-help')
    assert info is not None
    assert info['type'] == 'button'
    assert info['title'] == ORDER_HELP
    assert info['data-toggle'] == 'tooltip'
    # Keyboard and screen reader users get the same text through the description,
    # which sits outside the header so it is not read as part of the column header.
    page = BeautifulSoup(response.content, 'html.parser')
    description = page.select_one(f'#{info["aria-describedby"]}')
    assert description.get_text(strip=True) == ORDER_HELP
    assert description.find_parent('thead') is None
    assert description.find_parent('table') is None


@pytest.mark.django_db
@pytest.mark.parametrize('sort', ['speaker_name', '-accepted_submission_count', '-is_featured'])
def test_clear_sorting_button_shows_while_column_sorting_is_active(orga_client, event, speakers, sort):
    response = orga_client.get(event.orga_urls.speakers, {'sort': sort})

    link = _clear_link(response)
    assert link is not None
    assert link['aria-label'] == 'Clear sorting'
    assert 'dragsort-url' not in response.content.decode()
    assert _header(response).select_one('button.speaker-order-help') is not None


@pytest.mark.django_db
def test_clear_sorting_keeps_search_and_filters_and_restores_custom_order(orga_client, event, speakers):
    # Custom order Dan before Ada, so it differs from the alphabetical order.
    with scope(event=event):
        SpeakerProfile.objects.filter(pk=speakers['Dan'].pk).update(position=0)
        SpeakerProfile.objects.filter(pk=speakers['Cy'].pk).update(position=3)
    sorted_response = orga_client.get(
        event.orga_urls.speakers,
        {'sort': 'speaker_name', 'q': 'a', 'readiness': 'featured', 'page': '1'},
    )
    assert _list_names(sorted_response) == ['Ada', 'Dan']

    href = _clear_link(sorted_response)['href']
    assert _query(href) == {'q': ['a'], 'readiness': ['featured']}

    cleared = orga_client.get(f'{event.orga_urls.speakers}{href}')
    body = cleared.content.decode()
    assert cleared.status_code == 200
    assert _list_names(cleared) == ['Dan', 'Ada']
    assert f'dragsort-url="{event.orga_urls.speakers}?readiness=featured"' in body
    assert _clear_link(cleared) is None


@pytest.mark.django_db
def test_clicking_active_sort_link_still_clears_sorting(orga_client, event, speakers):
    response = orga_client.get(event.orga_urls.speakers, {'sort': 'speaker_name', 'q': 'a'})

    active = _header(response).select_one('a.sort-link.sort-active')
    assert _query(active['href']) == {'q': ['a']}
    assert _query(active['href']) == _query(_clear_link(response)['href'])


@pytest.mark.django_db
def test_temporary_column_sorting_does_not_change_saved_order(orga_client, event, speakers):
    before = _positions(event)

    for sort in ('speaker_name', '-speaker_name', '-is_featured', 'submission_count'):
        assert orga_client.get(event.orga_urls.speakers, {'sort': sort}).status_code == 200

    assert _positions(event) == before
    assert _list_names(orga_client.get(event.orga_urls.speakers)) == ['Cy', 'Ada', 'Bea', 'Dan']


@pytest.mark.django_db
def test_featured_filter_reorder_keeps_other_speakers_and_updates_public_order(orga_client, event, speakers):
    assert _public_featured_names(event) == ['Ada', 'Dan']

    saved = orga_client.post(
        f'{event.orga_urls.speakers}?readiness=featured',
        {'order': f'{speakers["Dan"].pk},{speakers["Ada"].pk}'},
    )
    assert saved.status_code == 204

    positions = _positions(event)
    assert positions['Cy'] == 0
    assert positions['Bea'] == 2
    assert positions['Dan'] < positions['Ada']
    assert _public_featured_names(event) == ['Dan', 'Ada']
    # The order persists after a reload, in the full list and in the filtered list.
    assert _list_names(orga_client.get(event.orga_urls.speakers)) == ['Cy', 'Dan', 'Bea', 'Ada']
    assert _list_names(orga_client.get(event.orga_urls.speakers, {'readiness': 'featured'})) == ['Dan', 'Ada']


@pytest.mark.django_db
def test_searched_list_reorder_preserves_relative_order_of_hidden_speakers(orga_client, event, speakers):
    searched = orga_client.get(event.orga_urls.speakers, {'q': 'a'})
    assert _list_names(searched) == ['Ada', 'Bea', 'Dan']
    assert 'dragsort-url' in searched.content.decode()

    saved = orga_client.post(
        event.orga_urls.speakers,
        {'order': f'{speakers["Dan"].pk},{speakers["Ada"].pk},{speakers["Bea"].pk}'},
    )
    assert saved.status_code == 204

    # Cy was hidden by the search and keeps its place in front.
    assert _list_names(orga_client.get(event.orga_urls.speakers)) == ['Cy', 'Dan', 'Ada', 'Bea']
    assert _public_featured_names(event) == ['Dan', 'Ada']


def _mobile_bar(response):
    return BeautifulSoup(response.content, 'html.parser').select_one('.speaker-order-mobile')


@pytest.mark.django_db
def test_mobile_bar_shows_info_and_labelled_clear_sorting_outside_the_header(orga_client, event, speakers):
    unsorted = _mobile_bar(orga_client.get(event.orga_urls.speakers))
    assert unsorted.find_parent('table') is None
    assert unsorted.select_one('button.speaker-order-help') is not None
    assert unsorted.select_one('a.speaker-clear-sorting') is None

    sorted_response = orga_client.get(event.orga_urls.speakers, {'sort': 'speaker_name', 'q': 'a'})
    clear = _mobile_bar(sorted_response).select_one('a.speaker-clear-sorting')
    assert clear.get_text(strip=True) == 'Clear sorting'
    assert _query(clear['href']) == {'q': ['a']}
    # Only one element carries the description id, shared by both info buttons.
    assert len(BeautifulSoup(sorted_response.content, 'html.parser').select('#speaker-order-help-text')) == 1


@pytest.mark.django_db
def test_new_speaker_order_texts_are_translatable():
    root = Path(eventyay.__file__).parent / 'orga' / 'templates' / 'orga' / 'speaker'
    list_template = (root / 'list.html').read_text(encoding='utf-8')
    help_template = (root / 'fragment_order_help.html').read_text(encoding='utf-8')
    clear_template = (root / 'fragment_clear_sorting.html').read_text(encoding='utf-8')
    assert f"{{% translate '{ORDER_HELP}' as order_help %}}" in list_template
    assert "{% translate 'About the custom speaker order' %}" in help_template
    assert "{% translate 'Clear sorting' as clear_label %}" in clear_template


@pytest.mark.django_db
@pytest.mark.parametrize(
    ('params', 'order'),
    [
        ('', ('Dan', 'Cy', 'Ada', 'Bea')),
        ('?readiness=featured', ('Dan', 'Ada')),
    ],
)
def test_order_save_locks_event_speakers_before_reading_positions(orga_client, event, speakers, params, order):
    table = SpeakerProfile._meta.db_table
    with CaptureQueriesContext(connection) as queries:
        saved = orga_client.post(
            f'{event.orga_urls.speakers}{params}', {'order': ','.join(str(speakers[name].pk) for name in order)}
        )
    assert saved.status_code == 204

    profile_queries = [q['sql'] for q in queries.captured_queries if f'"{table}"' in q['sql']]
    first_read = next(i for i, sql in enumerate(profile_queries) if '"position"' in sql)
    lock = next(i for i, sql in enumerate(profile_queries) if 'FOR UPDATE' in sql)
    # Concurrent saves wait for this lock, so they read the order saved here.
    assert lock < first_read
    assert '"position"' not in profile_queries[lock]

    positions = _positions(event)
    assert len(set(positions.values())) == len(positions)


@pytest.mark.django_db
@pytest.mark.parametrize('sort', ['', 'speaker_name'])
def test_view_only_organizers_get_the_order_help_next_to_the_name_header(viewer_client, event, speakers, sort):
    response = viewer_client.get(event.orga_urls.speakers, {'sort': sort} if sort else {})
    assert response.status_code == 200
    header = _header(response)
    assert header.select_one('th.dragsort-handle-column') is None

    name_header = header.select_one('th.speaker-list-name-cell')
    info = name_header.select_one('button.speaker-order-help')
    assert info is not None
    assert info['title'] == ORDER_HELP
    page = BeautifulSoup(response.content, 'html.parser')
    assert page.select_one(f'#{info["aria-describedby"]}').get_text(strip=True) == ORDER_HELP
    assert (name_header.select_one('a.speaker-clear-sorting') is not None) == bool(sort)
    # The mobile bar has the help too.
    assert _mobile_bar(response).select_one('button.speaker-order-help') is not None
