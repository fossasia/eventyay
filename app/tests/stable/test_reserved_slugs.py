import re
from collections.abc import Iterable, Iterator
from datetime import timedelta

import pytest
from django.core.exceptions import ValidationError
from django.test import AsyncClient
from django.urls import URLPattern, URLResolver, get_resolver, resolve, reverse
from django.utils.timezone import now
from django_scopes import scope

from eventyay.base.forms.organizer_request import OrganizerRequestForm, validate_request_slug
from eventyay.base.models import Organizer
from eventyay.base.models.room import AnonymousInvite
from eventyay.base.validators import EventSlugBanlistValidator, OrganizerSlugBanlistValidator
from eventyay.control.forms.organizer_forms import OrganizerUpdateForm


# Lower-case form of the short forms that Organizer.slug and Event.slug accept.
SLUG = re.compile(r'[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?')
ORGANIZER_PREFIX = re.compile(r'(?:<orgslug:organizer>|\(\?P<organizer>[^)]*\))/')


def routes(patterns: Iterable[URLPattern | URLResolver], prefix: str = '') -> Iterator[str]:
    for pattern in patterns:
        route = prefix + str(pattern.pattern).lstrip('^')
        if isinstance(pattern, URLResolver):
            yield from routes(pattern.url_patterns, route)
        else:
            yield route


def first_segment_with_paths_below(route: str) -> str | None:
    segment, slash, _ = route.partition('/')
    return segment if slash and SLUG.fullmatch(segment) else None


def test_organizer_short_forms_exclude_app_paths():
    # Organizer pages are /<short form>/ and /<short form>/<event>/. A path such as /pricing/ or
    # /video/event/... answers before them, so its first segment must not be a short form.
    used = {first_segment_with_paths_below(route) for route in routes(get_resolver().url_patterns)}
    assert used - {None} - set(OrganizerSlugBanlistValidator.banlist) == set()


def test_event_short_forms_exclude_organizer_paths():
    # Event pages are /<organizer>/<short form>/, matched after the organizer's own paths
    # such as /<organizer>/widget/... and /<organizer>/events/ical/.
    used = set()
    for route in routes(get_resolver().url_patterns):
        if match := ORGANIZER_PREFIX.match(route):
            used.add(first_segment_with_paths_below(route[match.end() :]))
    assert used - {None} - set(EventSlugBanlistValidator.banlist) == set()


@pytest.mark.django_db
@pytest.mark.parametrize(
    'slug',
    ['common', 'page', 'pricing', 'video', 'e', 'ws', 'wp-admin', 'phpmyadmin'],
)
def test_reserved_short_forms_cannot_be_requested(slug):
    with pytest.raises(ValidationError):
        validate_request_slug(slug)


@pytest.mark.django_db
@pytest.mark.parametrize('slug', ['common', 'page'])
def test_reserved_short_forms_rejected_by_request_form_and_slug_endpoint(client, slug):
    data = {
        'name': 'Jane Example',
        'email': 'jane@example.com',
        'affiliation': 'Example community',
        'events': 'A local meetup',
        'organizer_name': 'Example',
        'slug': slug,
    }
    form = OrganizerRequestForm(data=data)
    assert not form.is_valid()
    assert 'slug' in form.errors

    response = client.get(reverse('organizer_request.slug'), {'slug': slug})
    assert response.status_code == 200
    assert response.json()['available'] is False


@pytest.mark.parametrize('slug', ['Common', 'WP-Admin', 'PhpMyAdmin'])
def test_organizer_short_forms_are_reserved_in_any_case(slug):
    # Create a new organizer and the admin forms accept upper-case short forms, and the web server
    # blocks scanner paths such as /WP-Admin/ in any case.
    with pytest.raises(ValidationError):
        Organizer._meta.get_field('slug').run_validators(slug)


@pytest.mark.django_db
def test_unreserved_short_form_can_be_requested():
    assert validate_request_slug('example-community') == 'example-community'


INVITE_TOKEN = 'Ab3dEf'


@pytest.fixture
def invite(room):
    with scope(event=room.event):
        return AnonymousInvite.objects.create(
            short_token=INVITE_TOKEN,
            event=room.event,
            room=room,
            expires=now() + timedelta(days=1),
        )


def room_url(invite):
    event = invite.event
    return (
        f'/{event.organizer.slug}/{event.slug}/video/standalone/{invite.room_id}/anonymous#invite={invite.short_token}'
    )


def test_invite_links_share_the_organizer_route():
    # Resolving the path must not query the database, so the invite is looked up later.
    assert resolve(f'/{INVITE_TOKEN}/').view_name == 'presale:organizer.index'


@pytest.mark.django_db
def test_invite_link_redirects_to_its_room(client, invite):
    response = client.get(f'/{INVITE_TOKEN}/')
    assert response.status_code == 302
    assert response['Location'] == room_url(invite)

    # Invite links are issued without a trailing slash, and open the room in one redirect.
    response = client.get(f'/{INVITE_TOKEN}')
    assert response.status_code == 302
    assert response['Location'] == room_url(invite)


@pytest.mark.django_db
def test_unknown_and_expired_invite_links_are_not_found(client, invite):
    assert client.get('/Zz9yXw/').status_code == 404
    assert client.get('/Zz9yXw').status_code == 404

    invite.expires = now() - timedelta(minutes=1)
    with scope(event=invite.event):
        invite.save()
    assert client.get(f'/{INVITE_TOKEN}/').status_code == 404
    assert client.get(f'/{INVITE_TOKEN}').status_code == 404


@pytest.mark.django_db
def test_live_invite_links_take_precedence_over_organizer_pages(client, invite):
    Organizer.objects.create(name='Token-shaped', slug=INVITE_TOKEN.lower())

    response = client.get(f'/{INVITE_TOKEN}/')
    assert response.status_code == 302
    assert response['Location'] == room_url(invite)

    invite.expires = now() - timedelta(minutes=1)
    with scope(event=invite.event):
        invite.save()
    # Organizer pages match the short form case-insensitively, like before.
    response = client.get(f'/{INVITE_TOKEN}/')
    assert response.status_code == 302
    assert response['Location'] == f'/{INVITE_TOKEN.lower()}/'
    response = client.get(f'/{INVITE_TOKEN}')
    assert response.status_code == 301
    assert response['Location'] == f'/{INVITE_TOKEN}/'


@pytest.mark.django_db
def test_token_shaped_organizer_page_is_reachable_without_an_invite(client):
    Organizer.objects.create(name='Token-shaped', slug='meetup')

    assert client.get('/meetup/').status_code == 200
    response = client.get('/meetup')
    assert response.status_code == 301
    assert response['Location'] == '/meetup/'


@pytest.mark.django_db
@pytest.mark.asyncio
async def test_invite_shaped_paths_work_under_asgi():
    # Under ASGI, URL resolution runs inside the event loop, where a database query
    # raises SynchronousOnlyOperation.
    response = await AsyncClient().get('/Zz9yXw/')
    assert response.status_code == 404
    response = await AsyncClient().get('/Zz9yXw')
    assert response.status_code == 404


@pytest.mark.django_db
def test_organizer_update_only_validates_a_changed_slug():
    organizer = Organizer.objects.create(name='Existing', slug='page')
    Organizer.objects.create(name='Other', slug='taken-org')

    def form(slug):
        return OrganizerUpdateForm(instance=organizer, data={'name': 'Renamed', 'slug': slug}, change_slug=True)

    assert form('page').is_valid()
    assert not form('common').is_valid()
    assert not form('taken-org').is_valid()
