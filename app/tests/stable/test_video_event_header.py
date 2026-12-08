from django_scopes import scope

from eventyay.base.services.video_theme import build_video_theme_for_event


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
