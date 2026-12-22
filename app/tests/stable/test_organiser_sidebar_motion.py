"""The Tickets and Talks organiser sidebars move like the Video one.

The Video organiser sidebar is the reference, so its timing and peek
shadow are read from its component and must appear in the other two.
"""

import re
import shutil
import subprocess
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[2] / 'eventyay'
VIDEO_APP = ROOT / 'webapp/video/src/App.vue'
VIDEO_SIDEBAR = ROOT / 'webapp/video/src/components/OrganiserSidebar.vue'
TICKETS_SCSS = ROOT / 'static/pretixcontrol/scss/_sidebar.scss'
TICKETS_HOVER = ROOT / 'static/pretixcontrol/css/sidebar-hover.css'
TICKETS_JS = ROOT / 'static/pretixcontrol/js/sb-admin-2.js'
TALKS_CSS = ROOT / 'static/orga/css/_layout.css'
TALKS_JS = ROOT / 'static/orga/js/sidebar.js'


def rule_body(css, selector):
    match = re.search(re.escape(selector) + r'\s*\{([^}]*)\}', css)
    assert match, f'no rule for {selector!r}'
    return match.group(1)


@pytest.fixture(scope='module')
def video():
    source = VIDEO_SIDEBAR.read_text()
    app_source = VIDEO_APP.read_text()
    easing = re.search(r'transition: width (0\.2s cubic-bezier\([^)]*\))', source).group(1)
    shadow = re.search(r'sidebar-collapsed:hover\s+width: 250px\s+box-shadow: ([^\n]+)', source).group(1).strip()
    mobile_width = re.search(r"\+below\('m'\)\s+z-index: \d+\s+width: ([^\n]+)", source).group(1).strip()
    mobile_shadow = (
        re.search(r"\+below\('m'\)\s+z-index: \d+\s+width: [^\n]+\s+box-shadow: ([^\n]+)", source).group(1).strip()
    )
    backdrop_bg = re.search(r'\n\t\.sidebar-backdrop\n[\s\S]*?background-color: ([^\n]+)', app_source).group(1).strip()
    return {
        'easing': easing,
        'shadow': shadow,
        'mobile_width': mobile_width,
        'mobile_shadow': mobile_shadow,
        'backdrop_bg': backdrop_bg,
    }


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


def test_tickets_phone_drawer_matches_video_width_shadow_and_backdrop(video):
    css = TICKETS_HOVER.read_text()
    phone = css[css.index('@media (max-width: 767px) {') :]
    closed_body = rule_body(phone, 'body.sidebar-minimized .sidebar')
    assert f'width: {video["mobile_width"]};' in closed_body
    assert f'box-shadow: {video["mobile_shadow"]};' in closed_body
    assert f'width: {video["mobile_width"]};' in rule_body(phone, 'body:not(.sidebar-minimized) .sidebar')
    backdrop_body = rule_body(css[css.index('\n.sidebar-backdrop') :], '.sidebar-backdrop')
    assert 'position: fixed;' in backdrop_body
    assert f'background-color: {video["backdrop_bg"]};' in backdrop_body
    assert 'z-index: 11;' in backdrop_body
    assert 'opacity: 0;' in backdrop_body
    assert 'opacity: 1;' in rule_body(phone, 'body:not(.sidebar-minimized) .sidebar-backdrop')
    desktop = css[css.index('@media (min-width: 768px) {\n  .sidebar-backdrop') :]
    assert 'display: none !important;' in rule_body(desktop, '.sidebar-backdrop')
    motion = css[css.index('@media (max-width: 767px) and (prefers-reduced-motion') :]
    assert 'opacity 0.2s' in rule_body(motion, 'body.sidebar-motion .sidebar-backdrop')
    assert 'transition-delay: 0s;' in rule_body(motion, 'body.sidebar-motion:not(.sidebar-minimized) .sidebar-backdrop')


def test_talks_phone_drawer_matches_video_width_shadow_and_backdrop(video):
    css = TALKS_CSS.read_text()
    phone = css[css.index('@media (max-width: 768px) {\n  aside.sidebar') :]
    drawer_body = rule_body(phone, 'aside.sidebar')
    assert f'width: {video["mobile_width"]};' in drawer_body
    assert f'box-shadow: {video["mobile_shadow"]};' in drawer_body
    assert f'width: {video["mobile_width"]};' in rule_body(phone, 'aside.sidebar:focus-within')
    assert f'width: {video["mobile_width"]};' in rule_body(css, 'aside.sidebar:hover')
    backdrop_body = rule_body(phone, '.sidebar-backdrop')
    assert 'position: fixed;' in backdrop_body
    assert f'background-color: {video["backdrop_bg"]};' in backdrop_body
    assert 'z-index: 590;' in backdrop_body
    assert 'opacity: 0;' in backdrop_body
    assert 'opacity: 1;' in rule_body(phone, 'aside.sidebar.sidebar-uncollapsed ~ .sidebar-backdrop')
    desktop = css[css.index('@media (min-width: 769px) {\n  .sidebar-backdrop') :]
    assert 'display: none !important;' in rule_body(desktop, '.sidebar-backdrop')
    motion = css[css.index('@media (max-width: 768px) and (prefers-reduced-motion') :]
    assert 'opacity 0.2s' in rule_body(motion, 'aside.sidebar.sidebar-motion ~ .sidebar-backdrop')
    assert 'transition-delay: 0s;' in rule_body(
        motion, 'aside.sidebar.sidebar-motion.sidebar-uncollapsed ~ .sidebar-backdrop'
    )


def test_tickets_and_talks_scripts_create_and_handle_backdrop():
    node = shutil.which('node')
    assert node, 'Node.js is required to test sidebar backdrop behavior.'

    node_script = r"""
const assert = require('assert');
const fs = require('fs');
const vm = require('vm');

function makeClassList(initial = []) {
    const set = new Set(initial);
    return {
        add: (...cls) => cls.forEach((c) => set.add(c)),
        remove: (...cls) => cls.forEach((c) => set.delete(c)),
        toggle: (c, force) => {
            if (force === undefined) {
                if (set.has(c)) { set.delete(c); return false; }
                set.add(c); return true;
            }
            if (force) { set.add(c); return true; }
            set.delete(c); return false;
        },
        contains: (c) => set.has(c),
    };
}

function makeElement(tag, classes = []) {
    const listeners = {};
    const attrs = {};
    const children = [];
    const el = {
        tagName: tag.toUpperCase(),
        className: classes.join(' '),
        classList: makeClassList(classes),
        style: { setProperty() {}, removeProperty() {} },
        parentNode: null,
        children,
        setAttribute(k, v) { attrs[k] = String(v); },
        getAttribute(k) { return attrs[k] ?? null; },
        addEventListener(type, fn) {
            listeners[type] = listeners[type] || [];
            listeners[type].push(fn);
        },
        dispatchClick() {
            const event = { target: el, preventDefault() {}, stopPropagation() {} };
            (listeners.click || []).forEach((fn) => fn(event));
        },
        contains(other) { return other === el || children.includes(other); },
        closest() { return null; },
        getBoundingClientRect() { return { height: 50 }; },
        insertBefore(node, ref) {
            node.parentNode = el;
            const idx = children.indexOf(ref);
            if (idx === -1) children.push(node);
            else children.splice(idx, 0, node);
            return node;
        },
        insertAdjacentElement(pos, node) {
            if (pos === 'afterend' && el.parentNode) {
                node.parentNode = el.parentNode;
                const idx = el.parentNode.children.indexOf(el);
                el.parentNode.children.splice(idx + 1, 0, node);
            }
            return node;
        },
        appendChild(node) {
            node.parentNode = el;
            children.push(node);
            return node;
        },
    };
    return el;
}

// 1. Test Tickets (sb-admin-2.js)
{
    let isMobile = true;
    const body = makeElement('body', ['sidebar-minimized']);
    const nav = makeElement('nav', ['navbar']);
    const sidebar = makeElement('div', ['sidebar']);
    const toggle = makeElement('button');
    nav.appendChild(sidebar);
    body.appendChild(nav);

    const makeJq = (target) => {
        const items = target == null ? [] : Array.isArray(target) ? target : [target];
        const jq = {
            length: items.length,
            0: items[0],
            on() { return jq; },
            bind() { return jq; },
            off() { return jq; },
            css() { return jq; },
            outerHeight() { return 50; },
            scrollTop() { return 0; },
            metisMenu() { return jq; },
            parent() { return makeJq([]); },
            closest() { return makeJq([]); },
            hasClass: (c) => Boolean(items[0] && items[0].classList.contains(c)),
            addClass: (c) => { items.forEach((el) => el.classList && el.classList.add(c)); return jq; },
            removeClass: (c) => { items.forEach((el) => el.classList && el.classList.remove(c)); return jq; },
            toggleClass: (c) => { items.forEach((el) => el.classList && el.classList.toggle(c)); return jq; },
        };
        return jq;
    };
    const $ = (arg) => {
        if (typeof arg === 'function') { arg(); return; }
        if (arg === 'body') return makeJq(body);
        if (arg === '.sidebar') return makeJq(sidebar);
        if (arg === '.navbar') return makeJq(nav);
        if (arg === '#sidebar-toggle') return makeJq(toggle);
        return makeJq([]);
    };

    const cssStub = { supports: () => true };
    const sandbox = {
        $,
        CSS: cssStub,
        window: {
            innerHeight: 812,
            screen: { height: 812 },
            matchMedia: () => ({ matches: isMobile }),
            requestAnimationFrame: () => 0,
            CSS: cssStub,
        },
        document: {
            body,
            documentElement: { style: { setProperty() {} } },
            createElement: (tag) => makeElement(tag),
        },
        sessionStorage: { getItem: () => null, setItem() {} },
        setTimeout,
        clearTimeout,
    };
    sandbox.window.window = sandbox.window;
    vm.runInNewContext(fs.readFileSync(process.argv[1], 'utf8'), sandbox, { filename: process.argv[1] });

    assert.strictEqual(nav.children.length, 2, 'Tickets backdrop should be inserted inside nav before sidebar');
    const backdrop = nav.children[0];
    assert.strictEqual(backdrop.className, 'sidebar-backdrop');
    assert.strictEqual(backdrop.getAttribute('aria-hidden'), 'true');
    assert.strictEqual(nav.children[1], sidebar);

    // Open mobile drawer, then click backdrop -> drawer closes
    body.classList.remove('sidebar-minimized');
    backdrop.dispatchClick();
    assert.strictEqual(
        body.classList.contains('sidebar-minimized'),
        true,
        'Tapping Tickets backdrop must close drawer',
    );

    // On desktop, clicking backdrop must not mutate state
    isMobile = false;
    body.classList.remove('sidebar-minimized');
    backdrop.dispatchClick();
    assert.strictEqual(body.classList.contains('sidebar-minimized'), false, 'Desktop backdrop click must be a no-op');
}

// 2. Test Talks (sidebar.js)
{
    let isMobile = true;
    const wrapper = makeElement('div');
    const sidebar = makeElement('aside', ['sidebar']);
    const navbar = makeElement('nav', ['navbar']);
    const toggle = makeElement('button');
    wrapper.appendChild(sidebar);

    const sandbox = {
        onReady: (fn) => fn(),
        localStorage: {},
        window: {
            matchMedia: () => ({ matches: isMobile }),
            addEventListener() {},
        },
        document: {
            createElement: (tag) => makeElement(tag),
            addEventListener() {},
            querySelector(sel) {
                if (sel === '[data-toggle=sidebar]') return toggle;
                if (sel === 'aside.sidebar') return sidebar;
                if (sel === 'nav.navbar') return navbar;
                return null;
            },
        },
        requestAnimationFrame: () => 0,
    };
    vm.runInNewContext(fs.readFileSync(process.argv[2], 'utf8'), sandbox, { filename: process.argv[2] });

    assert.strictEqual(wrapper.children.length, 2, 'Talks backdrop should be inserted after aside.sidebar');
    const backdrop = wrapper.children[1];
    assert.strictEqual(backdrop.className, 'sidebar-backdrop');
    assert.strictEqual(backdrop.getAttribute('aria-hidden'), 'true');

    // Open drawer via toggle button, then click backdrop -> drawer closes
    toggle.dispatchClick();
    assert.strictEqual(sidebar.classList.contains('sidebar-uncollapsed'), true);
    backdrop.dispatchClick();
    assert.strictEqual(
        sidebar.classList.contains('sidebar-uncollapsed'),
        false,
        'Tapping Talks backdrop must close drawer',
    );

    // On desktop, clicking backdrop must not mutate state
    isMobile = false;
    sidebar.classList.add('sidebar-uncollapsed');
    backdrop.dispatchClick();
    assert.strictEqual(
        sidebar.classList.contains('sidebar-uncollapsed'),
        true,
        'Desktop backdrop click must be a no-op',
    );
}
"""
    subprocess.run([node, '-e', node_script, str(TICKETS_JS), str(TALKS_JS)], check=True)
