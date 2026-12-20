"""Regression tests for the online-event email placeholder preview."""

from types import SimpleNamespace
from unittest.mock import patch

from eventyay.base.email import generate_sample_video_url
from eventyay.base.templatetags.rich_text import is_placeholder_html_sample


def make_event(venueless_url):
    return SimpleNamespace(
        slug='demo-event',
        organizer=SimpleNamespace(slug='demo-organizer'),
        settings=SimpleNamespace(venueless_url=venueless_url),
    )


def test_generate_sample_video_url_uses_configured_host_and_main_route():
    event = make_event('https://video.example/old-base-path')

    with patch(
        'eventyay.multidomain.urlreverse.mainreverse',
        return_value='/demo-organizer/demo-event/video/',
    ) as mainreverse:
        sample = generate_sample_video_url(event)

    mainreverse.assert_called_once_with(
        'video.spa',
        kwargs={'organizer': 'demo-organizer', 'event': 'demo-event'},
    )
    assert is_placeholder_html_sample(sample)
    assert sample.startswith(
        '<a href="https://video.example/demo-organizer/demo-event/video/#token='
    )
    assert 'class="button"' in sample
    assert sample.endswith('>Join online event</a>')


def test_generate_sample_video_url_supports_token_url_templates():
    event = make_event('https://video.example/join/{token}')

    with patch('eventyay.multidomain.urlreverse.mainreverse') as mainreverse:
        sample = generate_sample_video_url(event)

    mainreverse.assert_not_called()
    assert is_placeholder_html_sample(sample)
    assert sample.startswith('<a href="https://video.example/join/')
    assert sample.endswith('" class="button">Join online event</a>')
    assert '{token}' not in sample
