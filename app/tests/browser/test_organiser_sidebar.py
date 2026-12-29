"""Exercise the real sidebar assets in isolated browser fixtures.

Install the Video app npm dependencies and Playwright browsers before running.
"""

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest


STATIC = Path(__file__).resolve().parents[2] / 'eventyay' / 'static'


def unavailable(reason):
    if os.environ.get('CI'):
        pytest.fail(reason)
    pytest.skip(reason)


@pytest.fixture(scope='module', params=['chromium', 'firefox', 'webkit'])
def sidebar_browser(request):
    try:
        from playwright import sync_api as playwright
    except ImportError:
        unavailable('Install Playwright to run sidebar flows')
    with playwright.sync_playwright() as driver:
        try:
            browser = driver[request.param].launch()
        except playwright.Error as exc:
            if "Executable doesn't exist" in str(exc):
                unavailable(f'Install Playwright {request.param} to run sidebar flows')
            raise
        yield browser
        browser.close()


@pytest.fixture(params=[375, 1280], ids=['mobile', 'desktop'])
def sidebar_page(sidebar_browser, request):
    mobile = request.param == 375
    page = sidebar_browser.new_page(
        viewport={'width': request.param, 'height': 812},
        has_touch=mobile,
        is_mobile=mobile and sidebar_browser.browser_type.name != 'firefox',
    )
    page.set_default_timeout(3000)
    yield page
    page.close()


TICKETS = 'control/templates/pretixcontrol/base.html'


@pytest.mark.parametrize(
    ('area', 'template'),
    [
        ('tickets', TICKETS),
        ('event-home', 'eventyay_common/templates/eventyay_common/base.html'),
        ('admin', 'control/templates/pretixcontrol/admin/base.html'),
        ('talks', 'orga/templates/orga/base.html'),
        ('start', 'presale/templates/pretixpresale/startpage_base.html'),
        ('admin-pages', 'control/templates/pretixcontrol/admin/pages/base.html'),
    ],
    ids=['tickets', 'event-home', 'admin', 'talks', 'start', 'admin-pages'],
)
def test_drawer_backdrop_flow(sidebar_page, area, template):
    import sass
    from playwright.sync_api import expect

    page = sidebar_page
    source = (STATIC.parent / template).read_text()
    if area == 'admin':
        assert '{% extends "pretixcontrol/base.html" %}' in source
        source = (STATIC.parent / TICKETS).read_text()

    # Use the actual controls and drawer containers without rendering unrelated navigation.
    button = re.search(r'<button[^>]*id="sidebar-toggle"[^>]*>', source).group()
    start = area in ('start', 'admin-pages')
    if start:
        markup = re.search(r'<aside[^>]*id="startpage-sidebar"[^>]*>', source).group() + '</aside>'
        markup += re.search(r'<div\b[^>]*class="startpage-sidebar-backdrop"[^>]*></div>', source).group()
    elif area == 'talks':
        markup = re.search(r'<aside[^>]*\bsidebar\b[^>]*>', source).group() + '</aside>'
    else:
        markup = re.search(r'<div class="[^"]*\bsidebar\b[^"]*" role="navigation">', source).group() + '</div>'
    if area == 'talks':
        markup = f'<div id="page-wrapper">{markup}</div>'
    page.set_content(
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        '<style>:root { --navbar-height: 50px } .sidebar { min-height: 100px }</style>'
        '<body class="sidebar-minimized"><nav class="navbar" style="height:50px">'
        f'{button}Menu</button></nav>{markup}'
    )
    if start:
        script = 'pretixpresale/js/startpage-sidebar.js'
        page.add_style_tag(content=sass.compile(filename=str(STATIC / 'pretixpresale/scss/startpage.scss')))
        opened = 'body.startpage-sidebar-open #startpage-sidebar:not([inert])'
    elif area == 'talks':
        script = 'orga/js/sidebar.js'
        page.add_style_tag(path=STATIC / 'orga/css/_layout.css')
        page.evaluate('() => { window.onReady = fn => fn() }')
        opened = 'aside.sidebar-uncollapsed'
    else:
        script = 'pretixcontrol/js/sb-admin-2.js'
        assert 'pretixcontrol/css/sidebar-hover.css' in source
        page.add_style_tag(
            content=sass.compile(
                string='@import "pretixbase/scss/variables"; @import "pretixcontrol/scss/sidebar";',
                include_paths=[str(STATIC)],
            )
        )
        page.add_style_tag(path=STATIC / 'pretixcontrol/css/sidebar-hover.css')
        page.add_script_tag(path=STATIC / 'jquery/js/jquery-3.7.1.min.js')
        # The fixture has no nested navigation for the menu plugin.
        page.evaluate('() => { $.fn.metisMenu = function () { return this } }')
        opened = 'body:not(.sidebar-minimized) .sidebar'
    assert script in source
    page.add_script_tag(path=STATIC / script)
    backdrop = page.locator('.startpage-sidebar-backdrop' if start else '.sidebar-backdrop')
    expect(backdrop).to_have_count(1)
    if start:
        assert backdrop.get_attribute('hidden') is None
    sidebar = page.locator('#startpage-sidebar' if start else '.sidebar')
    toggle = page.locator('#sidebar-toggle')
    if page.viewport_size['width'] == 375:
        check_mobile_drawer(page, toggle, page.locator(opened), backdrop)
    else:
        if not start:
            check_desktop_peek(page, sidebar)
        toggle.click()
        expect(page.locator(opened)).to_have_count(1)
        expect(sidebar).to_have_css('width', '250px')
        expect(backdrop).to_have_css('display', 'none')
        if start:
            # Outside clicks still close the desktop drawer without dimming the page.
            page.mouse.click(600, 400)
            expect(page.locator(opened)).to_have_count(0)


def check_desktop_peek(page, sidebar):
    from playwright.sync_api import expect

    expect(sidebar).to_have_css('width', '45px')
    sidebar.hover()
    expect(sidebar).to_have_css('width', '250px')
    page.mouse.move(600, 400)
    expect(sidebar).to_have_css('width', '45px')


def check_mobile_drawer(page, toggle, drawer, backdrop):
    from playwright.sync_api import expect

    expect(backdrop).to_be_hidden()
    toggle.tap()
    expect(drawer).to_have_count(1)
    expect(drawer).to_have_css('width', '250px')
    expect(backdrop).to_be_visible()
    toggle.tap()
    expect(drawer).to_have_count(0)
    expect(backdrop).to_be_hidden()
    toggle.tap()
    expect(drawer).to_have_count(1)
    expect(backdrop).to_have_css('opacity', '1')
    # Tap outside the 250px drawer and ensure the backdrop receives the event.
    assert backdrop.evaluate('(el) => document.elementFromPoint(340, 400) === el')
    page.touchscreen.tap(340, 400)
    expect(drawer).to_have_count(0)
    expect(backdrop).to_be_hidden()


@pytest.fixture(scope='module')
def video_fixture():
    video = STATIC.parent / 'webapp/video'
    node = shutil.which('node')
    if (
        not node
        or subprocess.run(
            [node, '-e', 'for (const pkg of ["vue", "pug", "stylus"]) require.resolve(pkg)'],
            cwd=video,
            capture_output=True,
            check=False,
        ).returncode
    ):
        unavailable('Install the Video app npm dependencies to run its browser flows')
    fixture = Path(__file__).with_name('video_sidebar_fixture.cjs')
    return json.loads(subprocess.check_output([node, fixture], cwd=video))


def test_video_drawer_flow(sidebar_page, video_fixture):
    from playwright.sync_api import expect

    page = sidebar_page
    page.set_content('<meta name="viewport" content="width=device-width, initial-scale=1"><div class="v-app"></div>')
    page.add_style_tag(content=video_fixture['css'])
    page.add_script_tag(path=video_fixture['vue'])
    page.add_script_tag(content=video_fixture['mount'])
    toggle = page.locator('.navbar-toggle-sidebar')
    sidebar = page.locator('.c-organiser-sidebar')
    backdrop = page.locator('.sidebar-backdrop')
    if page.viewport_size['width'] == 375:
        check_mobile_drawer(page, toggle, page.locator('.sidebar-mobile-open'), backdrop)
    else:
        check_desktop_peek(page, sidebar)
        toggle.click()
        expect(sidebar).to_have_css('width', '250px')
        expect(backdrop).to_have_count(0)
