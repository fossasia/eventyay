from datetime import datetime, timezone as datetime_timezone
from types import SimpleNamespace

from django.contrib.auth.models import AnonymousUser
from django.test import RequestFactory
from django.utils import translation
from django.utils.translation import gettext
from django_scopes import scope
from i18nfield.strings import LazyI18nString

from eventyay.base.services.video_theme import build_video_theme_for_event, public_video_header_context
from eventyay.multidomain.views import VideoSPAView


def test_build_video_theme_header_pattern_and_logo_large(event):
    with scope(event=event):
        event.display_settings = {**event.display_settings, 'header_pattern': 'graph'}
        event.settings.set('logo_image_large', True)
        theme = build_video_theme_for_event(event)

    assert theme['header']['pattern'] == 'graph'
    assert theme['header']['logo_large'] is True


def test_build_video_theme_header_unknown_pattern(event):
    with scope(event=event):
        event.display_settings = {**event.display_settings, 'header_pattern': 'not-valid'}
        theme = build_video_theme_for_event(event)

    assert theme['header']['pattern'] == ''
    assert theme['header']['logo_large'] is False


def test_build_video_theme_header_pattern_not_a_string(event):
    with scope(event=event):
        event.display_settings = {'header_pattern': ['pcb']}
        theme = build_video_theme_for_event(event)

    assert theme['header']['pattern'] == ''


def test_build_video_theme_header_null_display_settings(event):
    with scope(event=event):
        event.display_settings = None
        theme = build_video_theme_for_event(event)

    assert theme['header']['pattern'] == ''
    assert theme['header']['logo_large'] is False


def test_public_header_lines_follow_the_start_page_in_each_language(event):
    event.date_from = datetime(2026, 6, 15, 15, 30, tzinfo=datetime_timezone.utc)
    event.date_to = datetime(2026, 6, 17, 18, 0, tzinfo=datetime_timezone.utc)
    event.locale = 'en'
    event.locale_array = 'en,de,ar,en-us'
    event.name = LazyI18nString({
        'en': 'Summer fair',
        'de': 'Sommerfest',
        'ar': 'معرض الصيف',
        'en-us': 'Summer fair',
    })
    event.save()
    with scope(event=event):
        event.settings.set('timezone', 'America/New_York')
        event.settings.set('show_times', True)
        event.settings.set('show_date_to', True)
        event.settings.set('locales', ['en', 'de', 'ar', 'en-us'])

    header = public_video_header_context(event)
    assert header['eventNames']['de'] == 'Sommerfest'
    assert header['eventNames']['ar'] == 'معرض الصيف'
    assert header['eventLocales'] == ['en', 'de', 'ar', 'en-us']

    english = header['publicHeaderLines']['en']['start']
    german = header['publicHeaderLines']['de']['start']
    arabic = header['publicHeaderLines']['ar']['start']
    american = header['publicHeaderLines']['en-us']['start']
    assert english != german
    assert english != arabic
    assert 'America/New York' in english
    assert 'a.m.' in american or 'p.m.' in american or 'AM' in american or 'PM' in american
    assert 'a.m.' not in english and 'p.m.' not in english and 'AM' not in english and 'PM' not in english
    with translation.override('de'):
        assert header['publicHeaderLines']['de']['end'].startswith(f'{gettext("To")} ')


def test_public_header_hides_same_day_end_and_omits_the_clock(event):
    event.date_from = datetime(2026, 6, 15, 9, 0, tzinfo=datetime_timezone.utc)
    event.date_to = datetime(2026, 6, 15, 18, 0, tzinfo=datetime_timezone.utc)
    event.save()
    with scope(event=event):
        event.settings.set('timezone', 'UTC')
        event.settings.set('show_times', False)
        event.settings.set('show_date_to', True)

    lines = public_video_header_context(event)['publicHeaderLines']['en']
    assert lines['end'] == ''
    assert '(' not in lines['start']
    assert '15' in lines['start']


def test_video_page_escapes_event_names_inside_the_script(event):
    event.name = LazyI18nString({'en': 'Fair</script><script>alert(1)</script>'})
    event.save()
    request = RequestFactory().get(f'/{event.organizer.slug}/{event.slug}/video/')
    request.user = AnonymousUser()
    request.session = SimpleNamespace(session_key=None)

    with scope(event=event):
        response = VideoSPAView.as_view()(
            request,
            organizer=event.organizer.slug,
            event=event.slug,
        )

    body = response.content.decode()
    assert response.status_code == 200
    assert r'\u003C/script\u003E' in body
    assert '<script>alert(1)</script>' not in body
