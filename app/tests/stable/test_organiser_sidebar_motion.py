"""Mobile organiser drawer visibility, width, shadows and backdrops."""

import re
from pathlib import Path

import pytest


STATIC = Path(__file__).resolve().parents[2] / 'eventyay' / 'static'


@pytest.mark.parametrize(
    ('stylesheet', 'breakpoint', 'selector'),
    [
        ('pretixcontrol/css/sidebar-hover.css', 767, 'body.sidebar-minimized .sidebar'),
        ('orga/css/_layout.css', 768, 'aside.sidebar'),
    ],
)
def test_closed_mobile_drawer_hides_links_even_with_reduced_motion(stylesheet, breakpoint, selector):
    css = (STATIC / stylesheet).read_text()
    media = f'@media (max-width: {breakpoint}px) {{'
    blocks = (section.split('\n}', 1)[0] for section in css.split(media)[1:])
    rules = [rule for block in blocks for rule in re.findall(re.escape(selector) + r'\s*\{([^}]*)\}', block)]
    assert any('visibility: hidden;' in rule for rule in rules)


@pytest.mark.parametrize(
    ('stylesheet', 'script'),
    [
        ('pretixcontrol/css/sidebar-hover.css', 'pretixcontrol/js/sb-admin-2.js'),
        ('orga/css/_layout.css', 'orga/js/sidebar.js'),
        ('pretixpresale/scss/startpage.scss', 'pretixpresale/js/startpage-sidebar.js'),
    ],
)
def test_mobile_drawer_backdrop(stylesheet, script):
    css = (STATIC / stylesheet).read_text()
    js = (STATIC / script).read_text()
    rules = re.findall(r'sidebar-backdrop\s*\{([^}]*)\}', css)
    assert any('background-color: rgba(0, 0, 0, 0.4);' in rule for rule in rules)
    assert any('opacity 0.2s' in rule for rule in rules)
    assert any('display: none !important;' in rule for rule in rules)
    assert 'sidebar-backdrop' in js
    assert 'backdrop.hidden' not in js


def test_video_mobile_drawer_width():
    video = (STATIC.parent / 'webapp/video/src/components/OrganiserSidebar.vue').read_text()
    assert re.search(r"\+below\('m'\)\s+[^\n]+\s+width: 250px\b", video)


@pytest.mark.parametrize(
    ('stylesheet', 'selector'),
    [
        ('pretixcontrol/css/sidebar-hover.css', 'body.sidebar-minimized .sidebar'),
        ('orga/css/_layout.css', 'aside.sidebar'),
    ],
)
def test_mobile_drawer_width_and_rtl_shadow(stylesheet, selector):
    css = (STATIC / stylesheet).read_text()
    rules = re.findall(re.escape(selector) + r'\s*\{([^}]*)\}', css)
    assert any('width: 250px;' in rule for rule in rules)
    rtl = re.findall(r'html\.rtl (?:aside)?\.sidebar\s*\{([^}]*)\}', css)
    assert any('box-shadow: -2px 0 5px rgba(0, 0, 0, 0.2);' in rule for rule in rtl)


def test_talks_mobile_drawer_shadow():
    css = (STATIC / 'orga/css/_layout.css').read_text()
    rules = re.findall(r'aside\.sidebar\s*\{([^}]*)\}', css)
    assert any('box-shadow: 2px 0 5px rgba(0, 0, 0, 0.2);' in rule for rule in rules)


def test_startpage_drawer_backdrop_is_hidden_only_in_print():
    # Start and Admin pages keep an off-canvas drawer even on desktop.
    scss = (STATIC / 'pretixpresale/scss/startpage.scss').read_text()
    assert re.search(r'@media print\s*\{\s*\.startpage-sidebar-backdrop\s*\{\s*display: none !important;', scss)
    opened = re.search(r'\.startpage-sidebar-open \.startpage-sidebar-backdrop\s*\{([^}]*)\}', scss)
    assert opened and 'pointer-events: auto;' in opened.group(1)
