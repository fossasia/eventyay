from datetime import timedelta

import pytest
from bs4 import BeautifulSoup
from django.http import HttpResponse
from django.test import Client
from django.urls import reverse
from django_scopes import scope
from i18nfield.strings import LazyI18nString

from eventyay.base.models import Event, OrganizerFollower
from eventyay.base.models.auth import StaffSession
from eventyay.base.models.page import Page
from eventyay.base.settings import GlobalSettingsObject
from eventyay.common.branding import PLATFORM_NAME_SETTING


pytestmark = pytest.mark.django_db


def uses_discovery(response: HttpResponse) -> bool:
    assert response.status_code == 200
    return 'discovery-homepage' in BeautifulSoup(response.content, 'html.parser').body.get('class', [])


def test_admin_can_enable_and_restore_classic_start_page(staff_client, staff_user):
    StaffSession.objects.create(user=staff_user, session_key=staff_client.session.session_key, comment='Test')
    admin_url = reverse('eventyay_admin:admin.pages')
    public_url = reverse('presale:index')
    visitor = Client()
    initial = visitor.get(public_url)
    assert initial.context['discovery_homepage'] is False
    assert initial.context['custom_startpage_header'] is False
    assert not uses_discovery(initial)

    for enabled in (True, False):
        data = {'page_locales': ['en']}
        if enabled:
            data['startpage_discovery'] = 'on'
        saved = staff_client.post(admin_url, data)
        assert saved.status_code == 302
        assert saved.url == admin_url
        form = BeautifulSoup(staff_client.get(admin_url).content, 'html.parser')
        checkbox = form.select_one('input[type=checkbox][name=startpage_discovery]')
        assert checkbox.has_attr('checked') is enabled
        assert uses_discovery(visitor.get(public_url)) is enabled


def test_organizer_cannot_enable_discovery(organizer_client):
    response = organizer_client.post(reverse('eventyay_admin:admin.pages'), {'startpage_discovery': 'on'})
    assert response.status_code == 403
    assert GlobalSettingsObject().settings.get('startpage_discovery') is False


@pytest.mark.parametrize('enabled', [False, True])
def test_search_includes_public_events_outside_curated_lists(client, event, enabled):
    GlobalSettingsObject().settings.set('startpage_discovery', enabled)
    with scope(event=event):
        event.startpage_visible = False
        event.save(update_fields=['startpage_visible'])
    url = reverse('presale:index')
    assert event not in client.get(url).context['upcoming_events']
    response = client.get(url, {'q': event.slug})
    assert response.context['events'] == [event]
    assert uses_discovery(response) is enabled
    assert str(event.name) in response.content.decode()
    results = client.get(url, {'q': event.slug, 'format': 'json'}).json()['results']
    assert [item['name'] for item in results] == [str(event.name)]
    assert set(results[0]) == {'name', 'url', 'date', 'image'}


def test_discovery_preserves_custom_header_and_followed_events(authenticated_client, user, organizer, event):
    settings = GlobalSettingsObject().settings
    settings.set('startpage_discovery', True)
    settings.set('startpage_header_text', LazyI18nString({'en': 'Community calendar'}))
    OrganizerFollower.objects.create(user=user, organizer=organizer)
    response = authenticated_client.get(reverse('presale:index'))
    assert response.context['custom_startpage_header'] is True
    assert b'Community calendar' in response.content
    assert response.context['followed_upcoming_events'] == [event]
    assert reverse('presale:events.followed') in response.content.decode()

    for route in ('presale:events.followed', 'presale:events.upcoming', 'presale:events.past'):
        assert not uses_discovery(authenticated_client.get(reverse(route)))


def test_admin_pins_ticket_without_reordering_events(staff_client, staff_user, event):
    StaffSession.objects.create(user=staff_user, session_key=staff_client.session.session_key, comment='Test')
    with scope(event=event):
        later = Event.objects.create(
            organizer=event.organizer,
            name='Later event',
            slug='later',
            date_from=event.date_from + timedelta(days=10),
            date_to=event.date_to + timedelta(days=10),
            live=True,
            is_public=True,
        )
    admin_url = reverse('eventyay_admin:admin.pages')
    data = {'page_locales': ['en'], 'startpage_discovery': 'on', 'startpage_ticket_event': str(later.pk)}
    assert staff_client.post(admin_url, data).status_code == 302
    visitor = Client()
    response = visitor.get('/')
    assert response.context['upcoming_events'] == [event, later]
    assert response.context['header_ticket_event'] == later
    assert 'Later event' in BeautifulSoup(response.content, 'html.parser').select_one('.discovery-ticket').text
    with scope(event=later):
        later.is_public = False
        later.save(update_fields=['is_public'])
    assert visitor.get('/').context['header_ticket_event'] == event
    assert staff_client.post(admin_url, data).context['form'].has_error('startpage_ticket_event')
    data['startpage_ticket_event'] = ''
    assert staff_client.post(admin_url, data).status_code == 302
    assert not GlobalSettingsObject().settings.get('startpage_ticket_event')


@pytest.mark.parametrize('field', ['live', 'startpage_visible', 'testmode', 'ended'])
def test_unavailable_pinned_ticket_is_omitted(client, event, field):
    settings = GlobalSettingsObject().settings
    settings.set('startpage_discovery', True)
    settings.set('startpage_ticket_event', str(event.pk))
    with scope(event=event):
        if field == 'ended':
            event.date_from -= timedelta(days=40)
            event.date_to -= timedelta(days=40)
        else:
            setattr(event, field, field == 'testmode')
        event.save()
    assert client.get('/').context['header_ticket_event'] is None


@pytest.mark.parametrize('enabled', [False, True])
def test_start_page_escapes_page_titles_and_uses_platform_branding(client, enabled):
    settings = GlobalSettingsObject().settings
    settings.set('startpage_discovery', enabled)
    settings.set(PLATFORM_NAME_SETTING, LazyI18nString({'en': 'Community Events'}))
    Page.objects.create(
        title=LazyI18nString({'en': '<b>Terms</b>'}),
        slug='terms',
        text=LazyI18nString({'en': 'Text'}),
        link_on_website_start_page=True,
        link_in_header=True,
        link_in_footer=True,
    )
    response = client.get(reverse('presale:index'))
    assert uses_discovery(response) is enabled
    html = BeautifulSoup(response.content, 'html.parser')
    page_links = html.select(f'a[href="{reverse("page", kwargs={"slug": "terms"})}"]')
    assert page_links
    assert all(link.select_one('b') is None for link in page_links)
    assert all(link.get_text(strip=True) == '<b>Terms</b>' for link in page_links)
    if enabled:
        brands = html.select('.discovery-brand')
        assert len(brands) == 2
        for brand in brands:
            assert brand.get_text(strip=True) == 'Community Events'
            assert brand.img['src'] == response.context['platform_icon_url']
