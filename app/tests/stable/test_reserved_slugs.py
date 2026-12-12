import re
from collections.abc import Iterable, Iterator

import pytest
from django.core.exceptions import ValidationError
from django.urls import URLPattern, URLResolver, get_resolver, resolve

from eventyay.base.forms.organizer_request import validate_request_slug
from eventyay.base.models import Organizer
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
@pytest.mark.parametrize('slug', ['common', 'page', 'pricing', 'video'])
def test_reserved_short_forms_cannot_be_requested(slug):
    with pytest.raises(ValidationError):
        validate_request_slug(slug)


@pytest.mark.django_db
def test_unreserved_short_form_can_be_requested():
    assert validate_request_slug('example-community') == 'example-community'


@pytest.mark.django_db
def test_organizer_pages_take_precedence_over_invite_links():
    assert resolve('/abcdef/').url_name == 'anonymous.invite.redirect'
    assert resolve('/abcdef').func.view_class is resolve('/abcdef/').func.view_class
    Organizer.objects.create(name='Token-shaped', slug='abcdef')
    assert resolve('/abcdef/').view_name == 'presale:organizer.index'


@pytest.mark.django_db
def test_organizer_update_only_validates_a_changed_slug():
    organizer = Organizer.objects.create(name='Existing', slug='page')
    Organizer.objects.create(name='Other', slug='taken-org')

    def form(slug):
        return OrganizerUpdateForm(instance=organizer, data={'name': 'Renamed', 'slug': slug}, change_slug=True)

    assert form('page').is_valid()
    assert not form('common').is_valid()
    assert not form('taken-org').is_valid()
