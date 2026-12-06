import re

from types import SimpleNamespace

from django.contrib.messages import constants
from django.contrib.messages.storage.fallback import FallbackStorage
from django.template.loader import get_template, render_to_string
from django.test import RequestFactory, override_settings

ALERT_PATTERN = re.compile(
    r'<div class="alert alert-dismissible (?P<classes>[^"]+)" role="(?P<role>[^"]+)">'
    r'.*?<div class="flash-message-text">(?P<text>.*?)</div>',
    re.DOTALL,
)
AUTH_CARD_PATTERN = re.compile(
    r'<div class="card card-inverse card-(?P<tag>[^ "]+) flash-card mb-3 text-center" role="(?P<role>alert|status)">'
    r'(?P<body>.*?)</div>',
    re.DOTALL,
)


def render_flashes(*levels, flash_linebreaks=False):
    request = RequestFactory().get('/')
    request.session = {}
    storage = FallbackStorage(request)
    request._messages = storage
    for level, text in levels:
        storage.add(level, text)
    context = {'messages': storage}
    if flash_linebreaks:
        context['flash_linebreaks'] = True
    return render_to_string('common/includes/flash_messages.html', context)


def test_flash_messages_are_dismissible_and_keep_their_tags():
    html = render_flashes(
        (constants.SUCCESS, 'Saved ok'),
        (constants.ERROR, 'Could not save'),
    )

    alerts = {match.group('text'): match for match in ALERT_PATTERN.finditer(html)}
    assert alerts['Saved ok'].group('classes') == 'alert-success'
    assert alerts['Saved ok'].group('role') == 'status'
    assert alerts['Could not save'].group('classes') == 'alert-danger'
    assert alerts['Could not save'].group('role') == 'alert'
    assert html.count('data-dismiss="alert"') == 2
    assert html.count('type="button"') == 2
    assert html.count('aria-label="Close"') == 2


def test_flash_messages_escape_text():
    html = render_flashes(
        (constants.SUCCESS, '<img src=x onerror=alert(1)>'),
        (constants.ERROR, '"><script>alert(1)</script>'),
    )

    assert '&lt;img src=x onerror=alert(1)&gt;' in html
    assert '&lt;script&gt;alert(1)&lt;/script&gt;' in html
    assert '<img src=x' not in html
    assert '<script>alert' not in html


def test_flash_messages_keep_line_breaks_when_requested():
    html = render_flashes((constants.WARNING, 'Line one\nLine two'), flash_linebreaks=True)

    assert 'Line one<br>Line two' in html
    assert 'alert-warning' in html
    assert 'role="status"' in html
    assert 'data-dismiss="alert"' in html


def test_flash_messages_include_is_empty_without_messages():
    html = render_to_string('common/includes/flash_messages.html', {})

    assert html.strip() == ''


def test_flash_bases_use_the_shared_include_and_close_handler():
    includes = [
        'orga/base.html',
        'pretixcontrol/base.html',
        'eventyay_common/base.html',
        'eventyay_common/auth/base.html',
        'common/base.html',
        'common/base_public.html',
        'pretixpresale/event/base.html',
        'pretixpresale/organizers/base.html',
        'pretixpresale/startpage_base.html',
    ]
    scripts = [
        'orga/base.html',
        'orga/auth/base.html',
        'pretixcontrol/base.html',
        'eventyay_common/base.html',
        'eventyay_common/auth/base.html',
        'common/base.html',
        'common/base_public.html',
        'pretixpresale/startpage_base.html',
    ]

    for name in includes:
        source = get_template(name).template.source
        assert 'common/includes/flash_messages.html' in source

    for name in scripts:
        source = get_template(name).template.source
        assert 'common/js/dismissAlert.js' in source

    auth = get_template('orga/auth/base.html').template.source
    assert 'flash-card' in auth
    assert 'data-dismiss="alert"' in auth


@override_settings(COMPRESS_ENABLED=False, COMPRESS_OFFLINE=False)
def test_orga_auth_flash_cards_use_severity_roles():
    request = RequestFactory().get('/')
    request.event = SimpleNamespace(visible_primary_color='', visible_logo_url='')
    request.session = {}
    storage = FallbackStorage(request)
    storage.add(constants.SUCCESS, 'Saved ok')
    storage.add(constants.ERROR, 'Could not save')
    html = render_to_string(
        'orga/auth/base.html',
        {
            'messages': storage,
            'html_locale': 'en',
            'site_name': 'eventyay',
            'request': request,
        },
    )

    cards = {
        'Saved ok': next(match for match in AUTH_CARD_PATTERN.finditer(html) if 'Saved ok' in match.group('body')),
        'Could not save': next(
            match for match in AUTH_CARD_PATTERN.finditer(html) if 'Could not save' in match.group('body')
        ),
    }
    assert cards['Saved ok'].group('tag') == 'alert-success'
    assert cards['Saved ok'].group('role') == 'status'
    assert 'Could not save' not in cards['Saved ok'].group('body')
    assert cards['Could not save'].group('tag') == 'alert-danger'
    assert cards['Could not save'].group('role') == 'alert'
    assert 'Saved ok' not in cards['Could not save'].group('body')
