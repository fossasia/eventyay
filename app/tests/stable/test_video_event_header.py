import json
import re
from datetime import UTC, datetime

import pytest
from bs4 import BeautifulSoup
from django.utils.translation import override

from eventyay.base.services.video_theme import build_video_theme_for_event


@pytest.mark.django_db
@pytest.mark.parametrize('show_times,show_date_to', [(False, False), (False, True), (True, True)])
@pytest.mark.parametrize('language', ['en', 'de'])
def test_video_header_matches_event_title_and_dates(client, event, show_times, show_date_to, language):
    event.date_from = datetime(2026, 12, 1, 23, 30, tzinfo=UTC)
    event.date_to = datetime(2026, 12, 3, 2, 0, tzinfo=UTC)
    event.save(update_fields=['date_from', 'date_to'])
    event.settings.set('timezone', 'Asia/Kolkata')
    event.settings.set('show_times', show_times)
    event.settings.set('show_date_to', show_date_to)

    response = client.get(f'/{event.organizer.slug}/{event.slug}/', HTTP_ACCEPT_LANGUAGE=language)
    assert response.status_code == 200
    page = BeautifulSoup(response.content, 'html.parser')
    with override(language):
        video = BeautifulSoup(build_video_theme_for_event(event)['header']['text_html'], 'html.parser')

    def header_links(soup):
        return [
            (link.get_text(' ', strip=True), link['href'])
            for link in soup.select('.event-title, .event-date-line')
        ]

    assert header_links(video) == header_links(page)
    assert len(video.select('.event-date-line')) == (2 if show_date_to else 1)
    assert ('Wednesday' if language == 'en' else 'Mittwoch') in video.get_text()
    if show_times:
        assert 'Asia/Kolkata' in video.get_text()


@pytest.mark.django_db
def test_video_header_escapes_title_and_omits_same_day_end(event):
    event.name = '<img src=x onerror=alert(1)>'
    event.date_from = datetime(2026, 12, 1, 23, 30, tzinfo=UTC)
    event.date_to = datetime(2026, 12, 2, 2, 0, tzinfo=UTC)
    event.settings.set('timezone', 'Asia/Kolkata')
    event.settings.set('show_date_to', True)

    header = BeautifulSoup(build_video_theme_for_event(event)['header']['text_html'], 'html.parser')

    assert header.select_one('.event-title').get_text() == str(event.name)
    assert not header.select('img')
    assert len(header.select('.event-date-line')) == 1


@pytest.mark.django_db
@pytest.mark.parametrize(
    'logo,header_image',
    [('', ''), ('pub/logo.svg', ''), ('', 'pub/header.jpg'), ('pub/logo.svg', 'pub/header.jpg')],
)
def test_video_header_uses_current_event_design(client, event, logo, header_image):
    event.settings.set('event_logo_image', logo)
    event.settings.set('logo_image', header_image)
    event.settings.set('logo_image_large', True)
    event.settings.set('header_background_color', '#123456')
    event.settings.set('header_text_color', '#ffeedd')
    event.display_settings['header_pattern'] = 'pcb'
    event.config = {'theme': {'header': {'logo_url': '/stale-logo.png'}, 'colors': {'header_background': '#ffffff'}}}
    event.save(update_fields=['display_settings', 'config'])

    page = client.get(f'/{event.organizer.slug}/{event.slug}/')
    assert page.status_code == 200
    page = BeautifulSoup(page.content, 'html.parser')
    theme = build_video_theme_for_event(event)
    assert theme['colors']['header_background'] == '#123456'
    assert theme['colors']['header_text'] == '#ffeedd'
    assert theme['header']['pattern'] in page.select_one('#top-bg')['class']
    assert theme['header']['logo_large'] is True
    for selector, key in [('#event-logo', 'logo_url'), ('#header-image', 'image_url')]:
        image = page.select_one(selector)
        assert theme['header'][key] == (image['src'] if image else '')

    # Check the payload delivered by the public SPA view, including after removing branding.
    event.settings.set('event_logo_image', '')
    event.settings.set('logo_image', '')
    event.settings.set('header_background_color', '#654321')
    response = client.get(f'/{event.organizer.slug}/{event.slug}/video/')
    assert response.status_code == 200
    injected = re.search(r'window\.eventyay=(\{.*?\})</script>', response.content.decode(), re.S)
    assert injected, response.content[:800]
    theme = json.loads(injected.group(1))['theme']
    assert theme['header']['logo_url'] == ''
    assert theme['header']['image_url'] == ''
    assert theme['colors']['header_background'] == '#654321'
