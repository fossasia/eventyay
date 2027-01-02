"""Routing, locale selection and visibility on public event pages."""

from unittest.mock import patch
from urllib.parse import urlsplit

import pytest
from django.test import override_settings
from django_scopes import scope

from eventyay.base.models import Event, OrganizerFollower
from eventyay.presale.context import contextprocessor


pytestmark = pytest.mark.django_db


@override_settings(
    CACHES={'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache', 'LOCATION': 'presale-social-image'}}
)
def test_presale_social_image_skips_thumbnail_lookup_until_invalidated(rf, event: Event) -> None:
    def presale_context():
        request = rf.get('/')
        request.event = Event.objects.get(pk=event.pk)
        return contextprocessor(request)

    with scope(event=event), patch('eventyay.base.models.event.get_thumbnail') as get_thumbnail:
        event.settings.presale_css_file = 'presale.css'
        event.settings.og_image = 'file://pub/social.png'
        original = 'https://example.com/original.png'
        updated = 'https://example.com/updated.png'
        get_thumbnail.return_value.thumb.url = original
        assert presale_context()['social_image'] == original

        get_thumbnail.return_value.thumb.url = updated
        cached = presale_context()
        assert cached['social_image'] == original
        assert get_thumbnail.call_count == 1

        cached['event'].cache.delete('social_image_url')
        assert presale_context()['social_image'] == updated
        assert get_thumbnail.call_count == 2


@pytest.mark.parametrize(('target', 'destination'), [('/past/', '/past/'), ('https://example.org/', '/')])
def test_locale_change_only_redirects_locally(authenticated_client, user, settings, target, destination):
    response = authenticated_client.get('/locale/set', {'locale': 'de', 'next': target})
    assert response.status_code == 302
    assert response.url == destination
    assert response.cookies[settings.LANGUAGE_COOKIE_NAME].value == 'de'
    user.refresh_from_db()
    assert user.locale == 'de'


@pytest.mark.parametrize('destination', ['/', '/upcoming/', '/past/'])
def test_legacy_event_list_redirects_to_public_page(client, destination):
    response = client.get(f'/all-events{destination}', follow=True)
    assert response.redirect_chain == [(destination, 301)]
    assert response.status_code == 200


def test_followed_events_requires_login(client):
    response = client.get('/followed-events/')
    assert response.status_code == 302
    assert urlsplit(response.url).path.startswith('/login')


def test_followed_events_only_lists_public_events_from_followed_organizers(authenticated_client, user, event):
    url = '/followed-events/'
    assert authenticated_client.get(url).context['organizer_groups'] == []
    OrganizerFollower.objects.create(user=user, organizer=event.organizer)
    response = authenticated_client.get(url)
    assert response.status_code == 200
    assert response.context['organizer_groups'] == [{'organizer': event.organizer, 'events': [event]}]

    with scope(event=event):
        event.testmode = True
        event.save(update_fields=['testmode'])
    assert authenticated_client.get(url).context['organizer_groups'] == []


@pytest.mark.parametrize('path', ['/unknown/{event}/', '/{organizer}/unknown/', '/unknown/unknown/'])
def test_unknown_organizer_or_event_is_not_public(client, event, path):
    response = client.get(path.format(organizer=event.organizer.slug, event=event.slug))
    assert response.status_code == 404


def test_robots_excludes_order_and_checkout_pages(client):
    response = client.get('/robots.txt')
    assert response.status_code == 200
    assert 'text/plain' in response['Content-Type']
    assert {'Disallow: */order/*', 'Disallow: */checkout/*'} <= set(response.content.decode().splitlines())
