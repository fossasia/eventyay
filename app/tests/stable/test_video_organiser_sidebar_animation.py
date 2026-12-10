import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest


APP_DIR = Path(__file__).resolve().parents[2]
VIDEO_DIR = APP_DIR / 'eventyay/webapp/video'
APP_VUE = VIDEO_DIR / 'src/App.vue'
ORGANISER_SIDEBAR_VUE = VIDEO_DIR / 'src/components/OrganiserSidebar.vue'
MQ_STYL = VIDEO_DIR / 'src/styles/media-queries.styl'
STYLUS_BIN = VIDEO_DIR / 'node_modules/.bin/stylus'

DEFAULT_BROWSER_PATHS = (
    '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
    '/Applications/Chromium.app/Contents/MacOS/Chromium',
    r'C:\Program Files\Google\Chrome\Application\chrome.exe',
    r'C:\Program Files (x86)\Google\Chrome\Application\chrome.exe',
)


def _find_browser() -> str | None:
    """Locate Chrome or Chromium via CHROME_BIN, PATH, or standard install paths."""
    chrome_bin = os.environ.get('CHROME_BIN', '').strip()
    if chrome_bin:
        return chrome_bin if Path(chrome_bin).is_file() else shutil.which(chrome_bin)

    for binary in ('google-chrome', 'chromium', 'chromium-browser', 'chrome', 'chrome.exe'):
        resolved = shutil.which(binary)
        if resolved:
            return resolved

    return next((candidate for candidate in DEFAULT_BROWSER_PATHS if Path(candidate).is_file()), None)


def _extract_stylus_block(vue_path: Path) -> str:
    match = re.search(r'<style lang="stylus">\n(.*?)\n</style>', vue_path.read_text(encoding='utf-8'), flags=re.S)
    assert match is not None, f'Missing <style lang="stylus"> block in {vue_path}'
    return match.group(1)


def _compile_sidebar_css() -> str:
    """Compile App.vue and OrganiserSidebar.vue Stylus blocks for headless Chrome checks."""
    if not STYLUS_BIN.is_file():
        pytest.skip('Video webapp stylus binary is required for browser animation checks')

    mq_source = MQ_STYL.read_text(encoding='utf-8')
    app_source = '\n'.join([
        '$clr-danger = #c44f4f',
        '$clr-primary-text-dark = #fff',
        'button-style(args...)\n\tbackground: transparent',
        'themed-button-primary(args...)\n\tbackground: #2185d0',
        mq_source,
        _extract_stylus_block(APP_VUE),
    ])
    sidebar_source = '\n'.join([
        'icon-button-style(args...)\n\tbackground: transparent',
        mq_source,
        _extract_stylus_block(ORGANISER_SIDEBAR_VUE),
    ])
    compiled_blocks = []
    for source in (app_source, sidebar_source):
        result = subprocess.run(
            [str(STYLUS_BIN)],
            input=source,
            text=True,
            capture_output=True,
            check=True,
            timeout=15,
        )
        compiled_blocks.append(result.stdout)
    return '\n'.join(compiled_blocks)


def _run_chrome_probe(
    tmp_path: Path,
    *,
    compiled_css: str,
    measure_js: str,
    width: int,
    height: int,
    extra_chrome_args: tuple[str, ...] = (),
) -> dict:
    """Render the video organiser layout inside an iframe in headless Chrome and return JSON metrics."""
    browser = _find_browser()
    if browser is None:
        pytest.skip('Chrome or Chromium is required for browser animation checks')

    (tmp_path / 'sidebar.css').write_text(compiled_css, encoding='utf-8')
    (tmp_path / 'page.html').write_text(
        """<!doctype html>
        <meta charset="utf-8">
        <link rel="stylesheet" href="sidebar.css">
        <div class="v-app">
          <div class="app-content is-admin-view sidebar-collapsed" id="admin-content">Main</div>
          <div class="app-content sidebar-collapsed" id="attendee-content">Room</div>
          <aside class="c-organiser-sidebar sidebar-collapsed" id="sidebar">
            <div class="startpage-sidebar-inner" id="inner">
              <div class="startpage-sidebar-context">
                <a class="dropdown-toggle" href="#" id="ctx-link">
                  <span class="context-icon-badge">V</span>
                  <div class="context-indicator" id="ctx-ind">
                    <span class="context-name">Event Name</span>
                    <span class="context-meta">Dec 10 – 12, 2026</span>
                  </div>
                </a>
              </div>
              <ul class="startpage-sidebar-nav">
                <li>
                  <a class="nav-link" href="#" id="first-link">
                    <span class="sidebar-text" id="first-label">Video Overview</span>
                  </a>
                </li>
                <li class="nav-fold">
                  <div class="has-children">
                    <a class="nav-link nav-link-inner" href="#">
                      <span class="sidebar-text">Rooms & Stages</span>
                    </a>
                    <button class="arrow-btn" type="button" id="open-arrow" aria-expanded="true"></button>
                  </div>
                  <div class="nav-sub-list" id="open-sub">
                    <a class="nav-sub-link" href="#"><span>All Rooms</span></a>
                  </div>
                </li>
                <li class="nav-fold">
                  <div class="has-children">
                    <a class="nav-link nav-link-inner" href="#">
                      <span class="sidebar-text">Chat rooms</span>
                    </a>
                    <button class="arrow-btn" type="button" id="closed-arrow" aria-expanded="false"></button>
                  </div>
                  <div class="nav-sub-list" id="closed-sub" style="display: none;">
                    <a class="nav-sub-link" href="#"><span>All Channels</span></a>
                  </div>
                </li>
              </ul>
            </div>
          </aside>
        </div>
        """,
        encoding='utf-8',
    )
    (tmp_path / 'measure.js').write_text(measure_js, encoding='utf-8')
    harness = tmp_path / 'index.html'
    harness.write_text(
        f'<!doctype html><iframe src="page.html" width="{width}" height="{height}"></iframe>'
        '<script src="measure.js"></script>',
        encoding='utf-8',
    )

    result = subprocess.run(
        [
            browser,
            '--headless',
            '--disable-dev-shm-usage',
            '--allow-file-access-from-files',
            *extra_chrome_args,
            f'--user-data-dir={tmp_path / "chrome"}',
            '--dump-dom',
            harness.as_uri(),
        ],
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    match = re.search(r'<body>(\{.*?\})</body>', result.stdout, flags=re.S)
    assert match is not None, result.stdout
    return json.loads(match.group(1))


def test_video_organiser_sidebar_matches_tickets_contracts():
    """OrganiserSidebar.vue and App.vue match Tickets' snap toggle, peek, and reduced-motion rules."""
    app_vue = APP_VUE.read_text(encoding='utf-8')
    sidebar_vue = ORGANISER_SIDEBAR_VUE.read_text(encoding='utf-8')

    admin_block = re.search(r'&\.is-admin-view\n(.*?)\n\t\t\+above', app_vue, flags=re.S)
    assert admin_block is not None
    assert 'transition: none' in admin_block.group(1)

    assert '@keyframes organiser-sidebar-hold-width' in sidebar_vue
    assert 'sidebar-collapse-snap' in sidebar_vue
    assert '&:focus-within' in sidebar_vue
    assert '(hover: hover)' in sidebar_vue
    assert '(prefers-reduced-motion: no-preference)' in sidebar_vue
    assert '(prefers-reduced-motion: reduce)' in sidebar_vue
    assert '2px 0 8px rgba(0, 0, 0, 0.15)' not in sidebar_vue
    assert 'z-index: 160' not in sidebar_vue


def test_video_organiser_sidebar_desktop_snap_and_focus_peek(tmp_path):
    """Desktop organiser sidebar snaps on toggle and peeks via :focus-within without shifting content."""
    compiled_css = _compile_sidebar_css()
    measure_js = """
    window.addEventListener('load', () => {
        const doc = document.querySelector('iframe').contentDocument;
        const win = document.querySelector('iframe').contentWindow;
        const cs = (el) => win.getComputedStyle(el);
        const sb = doc.getElementById('sidebar');
        const inner = doc.getElementById('inner');
        const admin = doc.getElementById('admin-content');
        const attendee = doc.getElementById('attendee-content');
        const openSub = doc.getElementById('open-sub');
        const closedSub = doc.getElementById('closed-sub');
        const openArrow = doc.getElementById('open-arrow');
        const firstLabel = doc.getElementById('first-label');
        const ctxInd = doc.getElementById('ctx-ind');
        const ctxLink = doc.getElementById('ctx-link');

        const collapsed = {
            sbWidth: cs(sb).width,
            sbTransition: cs(sb).transition,
            sbShadow: cs(sb).boxShadow,
            sbZ: cs(sb).zIndex,
            adminTransition: cs(admin).transition,
            adminPaddingLeft: cs(admin).paddingLeft,
            attendeeTransition: cs(attendee).transition,
            openSubDisplay: cs(openSub).display,
            closedSubDisplay: cs(closedSub).display,
            arrowDisplay: cs(openArrow).display,
            labelDisplay: cs(firstLabel).display,
            ctxDisplay: cs(ctxInd).display,
        };

        ctxLink.focus();
        const focused = {
            sbShadow: cs(sb).boxShadow,
            sbZ: cs(sb).zIndex,
            innerAnim: cs(inner).animationName,
            innerMinWidth: cs(inner).minWidth,
            adminPaddingLeft: cs(admin).paddingLeft,
            openSubDisplay: cs(openSub).display,
            closedSubDisplay: cs(closedSub).display,
            arrowDisplay: cs(openArrow).display,
            labelDisplay: cs(firstLabel).display,
            ctxDisplay: cs(ctxInd).display,
        };
        ctxLink.blur();

        sb.classList.remove('sidebar-collapsed');
        admin.classList.remove('sidebar-collapsed');
        const expanded = {
            sbTransition: cs(sb).transition,
            sbWidth: cs(sb).width,
            adminPaddingLeft: cs(admin).paddingLeft,
        };

        sb.classList.add('sidebar-collapsed', 'sidebar-collapse-snap');
        const snappedCollapseTransition = cs(sb).transition;
        void sb.offsetWidth;
        const snappedCollapseWidth = cs(sb).width;

        document.body.textContent = JSON.stringify({
            collapsed,
            focused,
            expanded,
            snappedCollapseTransition,
            snappedCollapseWidth,
        });
    });
    """
    payload = _run_chrome_probe(
        tmp_path,
        compiled_css=compiled_css,
        measure_js=measure_js,
        width=1280,
        height=800,
    )
    assert payload['collapsed'] == {
        'sbWidth': '45px',
        'sbTransition': 'width 0.2s cubic-bezier(0.4, 0, 0.2, 1)',
        'sbShadow': 'none',
        'sbZ': '100',
        'adminTransition': 'none',
        'adminPaddingLeft': '45px',
        'attendeeTransition': 'padding-left 0.2s cubic-bezier(0.4, 0, 0.2, 1)',
        'openSubDisplay': 'none',
        'closedSubDisplay': 'none',
        'arrowDisplay': 'none',
        'labelDisplay': 'none',
        'ctxDisplay': 'none',
    }
    assert payload['focused'] == {
        'sbShadow': 'none',
        'sbZ': '100',
        'innerAnim': 'organiser-sidebar-hold-width',
        'innerMinWidth': '250px',
        'adminPaddingLeft': '45px',
        'openSubDisplay': 'flex',
        'closedSubDisplay': 'none',
        'arrowDisplay': 'flex',
        'labelDisplay': 'block',
        'ctxDisplay': 'flex',
    }
    assert payload['expanded'] == {
        'sbTransition': 'none',
        'sbWidth': '250px',
        'adminPaddingLeft': '250px',
    }
    assert payload['snappedCollapseTransition'] == 'none'
    assert payload['snappedCollapseWidth'] == '45px'


def test_video_organiser_sidebar_reduced_motion_skips_animation(tmp_path):
    """When prefers-reduced-motion is reduce, width transition and hold-width animation are skipped."""
    compiled_css = _compile_sidebar_css()
    measure_js = """
    window.addEventListener('load', () => {
        const doc = document.querySelector('iframe').contentDocument;
        const win = document.querySelector('iframe').contentWindow;
        const cs = (el) => win.getComputedStyle(el);
        const sb = doc.getElementById('sidebar');
        const inner = doc.getElementById('inner');
        const beforeTransition = cs(sb).transition;
        doc.getElementById('ctx-link').focus();
        const focusedWidth = cs(sb).width;
        const focusedAnim = cs(inner).animationName;
        document.body.textContent = JSON.stringify({
            beforeTransition,
            focusedWidth,
            focusedAnim,
        });
    });
    """
    payload = _run_chrome_probe(
        tmp_path,
        compiled_css=compiled_css,
        measure_js=measure_js,
        width=1280,
        height=800,
        extra_chrome_args=('--force-prefers-reduced-motion',),
    )
    assert payload == {
        'beforeTransition': 'none',
        'focusedWidth': '250px',
        'focusedAnim': 'none',
    }


def test_video_organiser_sidebar_mobile_stays_off_canvas_drawer(tmp_path):
    """Phone viewports keep the off-canvas drawer without desktop rail or peek behavior."""
    compiled_css = _compile_sidebar_css()
    measure_js = """
    window.addEventListener('load', () => {
        const doc = document.querySelector('iframe').contentDocument;
        const win = document.querySelector('iframe').contentWindow;
        const cs = (el) => win.getComputedStyle(el);
        const sb = doc.getElementById('sidebar');
        const closedWidth = cs(sb).width;
        const closedTransition = cs(sb).transition;
        const closedTransform = cs(sb).transform;
        doc.getElementById('ctx-link').focus();
        const focusedWidth = cs(sb).width;
        const focusedLabelDisplay = cs(doc.getElementById('first-label')).display;

        const openDrawer = sb.cloneNode(true);
        openDrawer.id = 'sidebar-open';
        openDrawer.classList.add('sidebar-mobile-open');
        sb.parentElement.appendChild(openDrawer);
        const openTransform = cs(openDrawer).transform;

        document.body.textContent = JSON.stringify({
            closedWidth,
            closedTransition,
            closedTransform,
            focusedWidth,
            focusedLabelDisplay,
            openTransform,
        });
    });
    """
    payload = _run_chrome_probe(
        tmp_path,
        compiled_css=compiled_css,
        measure_js=measure_js,
        width=375,
        height=812,
    )
    assert payload['closedWidth'] == payload['focusedWidth']
    assert payload['closedWidth'] != '45px'
    assert payload['closedTransition'] == 'transform 0.2s cubic-bezier(0.4, 0, 0.2, 1)'
    assert payload['focusedLabelDisplay'] == 'block'
    assert payload['closedTransform'] != 'matrix(1, 0, 0, 1, 0, 0)'
    assert payload['openTransform'] == 'matrix(1, 0, 0, 1, 0, 0)'
