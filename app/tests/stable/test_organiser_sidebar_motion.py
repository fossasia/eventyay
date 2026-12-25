"""The Tickets and Talks organiser sidebars move like the Video one.

The Video organiser sidebar is the reference, so its timing and peek
shadow are read from its component and must appear in the other two.
"""

import re
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[2] / 'eventyay'
VIDEO_SIDEBAR = ROOT / 'webapp/video/src/components/OrganiserSidebar.vue'
TICKETS_SCSS = ROOT / 'static/pretixcontrol/scss/_sidebar.scss'
TICKETS_HOVER = ROOT / 'static/pretixcontrol/css/sidebar-hover.css'
TICKETS_JS = ROOT / 'static/pretixcontrol/js/sb-admin-2.js'
TALKS_CSS = ROOT / 'static/orga/css/_layout.css'
TALKS_JS = ROOT / 'static/orga/js/sidebar.js'
STARTPAGE_SCSS = ROOT / 'static/pretixpresale/scss/startpage.scss'
STARTPAGE_JS = ROOT / 'static/pretixpresale/js/startpage-sidebar.js'


def rule_body(css, selector):
    match = re.search(re.escape(selector) + r'\s*\{([^}]*)\}', css)
    assert match, f'no rule for {selector!r}'
    return match.group(1)


@pytest.fixture(scope='module')
def video():
    source = VIDEO_SIDEBAR.read_text()
    easing = re.search(r'transition: width (0\.2s cubic-bezier\([^)]*\))', source).group(1)
    shadow = re.search(r'sidebar-collapsed:hover\s+width: 250px\s+box-shadow: ([^\n]+)', source).group(1).strip()
    return {'easing': easing, 'shadow': shadow}


def test_tickets_toggle_animates_rail_and_content_together(video):
    css = TICKETS_HOVER.read_text()
    assert f'width {video["easing"]}' in rule_body(css, 'body.sidebar-motion .sidebar')
    assert f'margin {video["easing"]}' in rule_body(css, 'body.sidebar-motion #page-wrapper')
    assert 'transition: none' not in TICKETS_SCSS.read_text()


def test_tickets_peek_has_video_shadow_and_no_width_hold(video):
    css = TICKETS_HOVER.read_text()
    assert f'box-shadow: {video["shadow"]};' in rule_body(css, 'body.sidebar-minimized .sidebar:hover')
    assert f'box-shadow: {video["shadow"]};' in rule_body(css, 'body.sidebar-minimized .sidebar:focus-within')
    assert 'sidebar-hold-width' not in css


def test_tickets_top_entry_icon_keeps_its_size_while_the_rail_moves():
    css = TICKETS_HOVER.read_text()
    assert 'flex-shrink: 0;' in rule_body(css, '.sidebar .context-selector .dropdown-toggle > .fa-stack')
    assert 'min-width: 0;' in rule_body(css, '.sidebar .context-selector .context-indicator')


def test_talks_toggle_animates_rail_and_content_together(video):
    css = TALKS_CSS.read_text()
    assert f'width {video["easing"]}' in rule_body(css, 'aside.sidebar.sidebar-motion')
    # margin covers RTL, where the content offset is margin-right.
    assert f'margin {video["easing"]}' in rule_body(css, 'aside.sidebar.sidebar-motion ~ #page-content')


def test_talks_peek_has_video_shadow_and_no_width_hold(video):
    css = TALKS_CSS.read_text()
    assert f'box-shadow: {video["shadow"]};' in rule_body(css, 'aside.sidebar:not(.sidebar-uncollapsed):hover')
    assert f'box-shadow: {video["shadow"]};' in rule_body(css, 'aside.sidebar:not(.sidebar-uncollapsed):focus-within')
    assert 'sidebar-hold-width' not in css


def test_talks_phone_drawer_slides_instead_of_toggling_display(video):
    css = TALKS_CSS.read_text()
    motion = css[css.index('@media (max-width: 768px) and (prefers-reduced-motion') :]
    closing = rule_body(motion, 'aside.sidebar.sidebar-motion')
    assert f'transform {video["easing"]}' in closing
    assert 'visibility 0s linear 0.2s' in closing
    # Opening shows the drawer at once instead of after the slide.
    assert 'transition-delay: 0s;' in rule_body(motion, 'aside.sidebar.sidebar-motion.sidebar-uncollapsed')
    assert 'transform: translateX(0);' in rule_body(css, 'aside.sidebar-uncollapsed')


@pytest.mark.parametrize('script', [TICKETS_JS, TALKS_JS])
def test_motion_is_enabled_only_after_load(script):
    source = script.read_text()
    deferred = r'requestAnimationFrame\([^;]*requestAnimationFrame\([^;]*classList\.add\(.sidebar-motion.\)'
    assert re.search(deferred, source)


@pytest.mark.parametrize(
    ('script', 'toggle'),
    [
        (TICKETS_JS, r"\$body\.toggleClass\('sidebar-minimized'\)"),
        (TALKS_JS, r'sidebar\.classList\.toggle\(cls\)'),
    ],
)
def test_first_toggle_turns_motion_on_before_changing_state(script, toggle):
    # A click before the deferred frames still animates.
    source = script.read_text()
    assert re.search(r'classList\.add\(.sidebar-motion.\);?\s*' + toggle, source)


def test_tickets_closed_phone_drawer_leaves_the_tab_order(video):
    css = TICKETS_HOVER.read_text()
    phone = css[css.index('@media (max-width: 767px) {') :]
    assert 'visibility: hidden;' in rule_body(phone, 'body.sidebar-minimized .sidebar')
    motion = css[css.index('@media (max-width: 767px) and (prefers-reduced-motion') :]
    closing = rule_body(motion, 'body.sidebar-motion .sidebar')
    assert f'transform {video["easing"]}' in closing
    assert 'visibility 0s linear 0.2s' in closing
    # Opening shows the drawer at once instead of after the slide.
    assert 'transition-delay: 0s;' in rule_body(motion, 'body.sidebar-motion:not(.sidebar-minimized) .sidebar')


@pytest.mark.parametrize('base', ['pretixcontrol/base.html', 'eventyay_common/base.html'])
def test_tickets_sidebar_pages_load_the_motion_styles(base):
    # eventyay_common/base.html renders the Tickets event home.
    template = next(ROOT.glob(f'*/templates/{base}')).read_text()
    assert 'pretixcontrol/css/sidebar-hover.css' in template


def test_phone_drawers_use_250px_width():
    video_mobile = VIDEO_SIDEBAR.read_text().split("+below('m')", 1)[1]
    assert 'width: 250px' in video_mobile.splitlines()[2]
    assert 'width: 250px;' in rule_body(TICKETS_HOVER.read_text(), 'body.sidebar-minimized .sidebar')
    talks_css = TALKS_CSS.read_text()
    talks_phone = talks_css[talks_css.index('@media (max-width: 768px) {\n  aside.sidebar') :]
    assert 'width: 250px;' in rule_body(talks_phone, 'aside.sidebar')


def test_talks_phone_drawer_has_shadow():
    talks_css = TALKS_CSS.read_text()
    talks_phone = talks_css[talks_css.index('@media (max-width: 768px) {\n  aside.sidebar') :]
    assert 'box-shadow: 2px 0 5px rgba(0, 0, 0, 0.2);' in rule_body(talks_phone, 'aside.sidebar')
    assert 'box-shadow: -2px 0 5px rgba(0, 0, 0, 0.2);' in rule_body(talks_phone, 'html.rtl aside.sidebar')


@pytest.mark.parametrize(('css_path', 'script_path'), [(TICKETS_HOVER, TICKETS_JS), (TALKS_CSS, TALKS_JS)])
def test_phone_drawers_have_dimmed_backdrop(css_path, script_path):
    css = css_path.read_text()
    assert '.sidebar-backdrop' in css
    assert 'background-color: rgba(0, 0, 0, 0.4);' in css
    assert 'display: none !important;' in css
    assert 'sidebar-backdrop' in script_path.read_text()


def test_startpage_backdrop_matches_tint_and_fade():
    scss = STARTPAGE_SCSS.read_text()
    assert 'background-color: rgba(0, 0, 0, 0.4);' in rule_body(scss, '.startpage-sidebar-backdrop')
    assert 'opacity 0.2s' in scss
    assert 'backdrop.hidden' not in STARTPAGE_JS.read_text()
