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


@pytest.fixture(scope='module')
def sidebar_browser():
    playwright = pytest.importorskip('playwright.sync_api')
    with playwright.sync_playwright() as driver:
        try:
            browser = driver.chromium.launch()
        except playwright.Error as exc:
            if "Executable doesn't exist" in str(exc):
                pytest.skip('Install Playwright Chromium to run sidebar flows')
            raise
        yield browser
        browser.close()


@pytest.mark.parametrize(
    ('area', 'template'),
    [
        ('tickets', None),
        ('talks', None),
        ('start', 'presale/templates/pretixpresale/startpage_base.html'),
        ('admin', 'control/templates/pretixcontrol/admin/pages/base.html'),
    ],
)
def test_drawer_backdrop_flow(sidebar_browser, area, template):
    import sass
    from playwright.sync_api import expect

    page = sidebar_browser.new_page(viewport={'width': 375, 'height': 812}, has_touch=True)
    page.set_default_timeout(3000)
    markup = '<aside class="sidebar"></aside>'
    if template:
        source = (STATIC.parent / template).read_text()
        markup = '<aside class="startpage-sidebar" id="startpage-sidebar" inert></aside>'
        markup += re.search(r'<div\b[^>]*class="startpage-sidebar-backdrop"[^>]*></div>', source).group()
    page.set_content(
        '<body class="sidebar-minimized"><nav class="navbar" style="height:50px">'
        '<button id="sidebar-toggle" data-toggle="sidebar">Menu</button></nav>' + markup
    )
    if template:
        page.add_style_tag(content=sass.compile(filename=str(STATIC / 'pretixpresale/scss/startpage.scss')))
        page.add_script_tag(path=STATIC / 'pretixpresale/js/startpage-sidebar.js')
        opened = 'body.startpage-sidebar-open #startpage-sidebar:not([inert])'
    elif area == 'tickets':
        page.add_style_tag(path=STATIC / 'pretixcontrol/css/sidebar-hover.css')
        page.add_script_tag(path=STATIC / 'jquery/js/jquery-3.7.1.min.js')
        # The fixture has no nested navigation for the menu plugin.
        page.evaluate('() => { $.fn.metisMenu = function () { return this } }')
        page.add_script_tag(path=STATIC / 'pretixcontrol/js/sb-admin-2.js')
        opened = 'body:not(.sidebar-minimized) .sidebar'
    else:
        page.add_style_tag(path=STATIC / 'orga/css/_layout.css')
        page.evaluate('() => { window.onReady = fn => fn() }')
        page.add_script_tag(path=STATIC / 'orga/js/sidebar.js')
        opened = 'aside.sidebar-uncollapsed'

    backdrop = page.locator('.startpage-sidebar-backdrop' if template else '.sidebar-backdrop')
    toggle = page.locator('#sidebar-toggle')
    drawer = page.locator(opened)
    expect(backdrop).to_have_count(1)
    if template:
        assert backdrop.get_attribute('hidden') is None
    expect(backdrop).to_be_hidden()
    toggle.tap()
    expect(drawer).to_have_count(1)
    expect(backdrop).to_be_visible()
    expect(backdrop).to_have_css('opacity', '1')
    # Tap outside the 250px drawer and ensure the backdrop receives the event.
    assert backdrop.evaluate('(el) => document.elementFromPoint(340, 400) === el')
    page.touchscreen.tap(340, 400)
    expect(drawer).to_have_count(0)
    expect(backdrop).to_be_hidden()

    page.set_viewport_size({'width': 1280, 'height': 812})
    toggle.click()
    expect(drawer).to_have_count(1)
    expect(backdrop).to_be_hidden()
    expect(backdrop).to_have_css('display', 'none')
    page.close()
