"""Regression tests for the online-event email placeholder preview."""

import re
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlparse

from eventyay.base.email import generate_sample_video_url
from eventyay.base.templatetags.rich_text import is_placeholder_html_sample


def make_event(venueless_url):
    return SimpleNamespace(
        slug='demo-event',
        organizer=SimpleNamespace(slug='demo-organizer'),
        settings=SimpleNamespace(venueless_url=venueless_url),
    )


def sample_href(sample):
    match = re.search(r'href="([^"]+)"', str(sample))
    assert match is not None
    return match.group(1)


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
    assert 'class="button"' in sample
    assert sample.endswith('>Join online event</a>')

    parsed_url = urlparse(sample_href(sample))
    assert parsed_url.scheme == 'https'
    assert parsed_url.netloc == 'video.example'
    assert parsed_url.path == '/demo-organizer/demo-event/video/'
    assert parsed_url.fragment.startswith('token=')
    assert parsed_url.fragment.partition('token=')[2]


def test_generate_sample_video_url_supports_token_url_templates():
    event = make_event('https://video.example/join/{token}')

    with patch('eventyay.multidomain.urlreverse.mainreverse') as mainreverse:
        sample = generate_sample_video_url(event)

    mainreverse.assert_not_called()
    assert is_placeholder_html_sample(sample)
    assert sample.endswith('" class="button">Join online event</a>')

    parsed_url = urlparse(sample_href(sample))
    assert parsed_url.scheme == 'https'
    assert parsed_url.netloc == 'video.example'
    assert parsed_url.path.startswith('/join/')
    assert parsed_url.path.rsplit('/', 1)[-1]
    assert '{token}' not in sample


def test_generate_sample_video_url_falls_back_for_malformed_templates():
    malformed_templates = (
        'https://video.example/join/{token}/{unknown}',
        'https://video.example/join/{token}{',
    )

    for template in malformed_templates:
        event = make_event(template)
        with patch(
            'eventyay.multidomain.urlreverse.mainreverse',
            return_value='/demo-organizer/demo-event/video/',
        ) as mainreverse:
            sample = generate_sample_video_url(event)

        mainreverse.assert_called_once()
        assert is_placeholder_html_sample(sample)
        parsed_url = urlparse(sample_href(sample))
        assert parsed_url.scheme == 'https'
        assert parsed_url.netloc == 'video.example'
        assert parsed_url.fragment.startswith('token=')
        assert parsed_url.fragment.partition('token=')[2]
        assert '{token}' not in sample


def test_generate_sample_video_url_rejects_unsafe_schemes():
    event = make_event('javascript:alert(1)//{token}')

    with patch('eventyay.base.email.settings.SITE_URL', 'https://fallback.example'), patch(
        'eventyay.multidomain.urlreverse.mainreverse',
        return_value='/demo-organizer/demo-event/video/',
    ) as mainreverse:
        sample = generate_sample_video_url(event)

    mainreverse.assert_called_once()
    parsed_url = urlparse(sample_href(sample))
    assert parsed_url.scheme == 'https'
    assert parsed_url.netloc == 'fallback.example'
    assert 'javascript:' not in sample
    assert is_placeholder_html_sample(sample)
