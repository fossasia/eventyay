"""The sidebar keeps one expanded/collapsed state across Home, Tickets and Talks."""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from django.test import override_settings

import eventyay


STATIC = Path(eventyay.__file__).parent / 'static'
SIDEBAR_STATE_JS = STATIC / 'common' / 'js' / 'sidebarState.js'
TALK_SIDEBAR_JS = STATIC / 'orga' / 'js' / 'sidebar.js'

# How the base templates include sidebarState.js.
BODY = {'data-collapsed-class': 'sidebar-minimized', 'data-mobile-query': '(max-width: 767px)'}
ASIDE = {'data-expanded-class': 'sidebar-uncollapsed', 'data-mobile-query': '(max-width: 768px)'}

# Runs sidebarState.js in a fresh context per scenario, with the browser parts it uses stubbed.
SIDEBAR_STATE_RUNNER = r"""
const vm = require('node:vm');
const fs = require('node:fs');
const source = fs.readFileSync(process.argv[1], 'utf8');

function run({ stored, mobile, attrs, initial, steps, brokenStorage }) {
    const store = new Map(stored === null ? [] : [['sidebar-minimized', stored]]);
    const classes = new Set(initial);
    const listeners = [];
    const media = { matches: mobile, addEventListener: (type, fn) => listeners.push(fn) };
    let warnings = 0;
    const context = {
        localStorage: brokenStorage
            ? { getItem() { throw new Error('denied'); }, setItem() { throw new Error('denied'); } }
            : { getItem: (k) => (store.has(k) ? store.get(k) : null), setItem: (k, v) => store.set(k, String(v)) },
        console: { warn: () => { warnings += 1; } },
        matchMedia: () => media,
        document: {
            currentScript: {
                getAttribute: (name) => (name in attrs ? attrs[name] : null),
                parentElement: { classList: { toggle: (c, on) => (on ? classes.add(c) : classes.delete(c)) } },
            },
        },
    };
    context.window = context;
    vm.createContext(context);
    vm.runInContext(source, context);
    const snapshots = [[...classes].sort()];
    for (const step of steps) {
        if ('save' in step) context.eventyaySidebarState.setCollapsed(step.save);
        if ('mobile' in step) {
            media.matches = step.mobile;
            listeners.forEach((fn) => fn());
        }
        snapshots.push([...classes].sort());
    }
    return { snapshots, stored: store.has('sidebar-minimized') ? store.get('sidebar-minimized') : null, warnings };
}

console.log(JSON.stringify(JSON.parse(process.argv[2]).map(run)));
"""

# Runs the Talks sidebar handlers with a stubbed DOM and records what they save.
TALK_SIDEBAR_RUNNER = r"""
const vm = require('node:vm');
const fs = require('node:fs');
const source = fs.readFileSync(process.argv[1], 'utf8');

function run({ mobile, actions }) {
    const classes = new Set();
    const saved = [];
    const handlers = { toggle: [], document: [] };
    const toggle = { addEventListener: (type, fn) => handlers.toggle.push(fn), contains: (el) => el === toggle };
    const sidebar = {
        classList: {
            add: (c) => classes.add(c),
            toggle: (c) => (classes.has(c) ? classes.delete(c) : classes.add(c)),
            contains: (c) => classes.has(c),
            remove: (c) => classes.delete(c),
        },
        contains: () => false,
        addEventListener() {},
        style: { removeProperty() {} },
    };
    const elements = {
        '[data-toggle=sidebar]': toggle,
        'aside.sidebar': sidebar,
        'nav.navbar': { getBoundingClientRect: () => ({ height: 50 }) },
    };
    const context = {
        onReady: (fn) => fn(),
        requestAnimationFrame: (fn) => fn(),
        addEventListener() {},
        matchMedia: () => ({ matches: mobile }),
        eventyaySidebarState: { setCollapsed: (collapsed) => saved.push(collapsed) },
        document: {
            querySelector: (selector) => elements[selector] || null,
            addEventListener: (type, fn) => handlers.document.push(fn),
        },
    };
    context.window = context;
    vm.createContext(context);
    vm.runInContext(source, context);
    const snapshots = [];
    for (const action of actions) {
        if (action === 'toggle') handlers.toggle.forEach((fn) => fn());
        if (action === 'outside-click') handlers.document.forEach((fn) => fn({ target: {} }));
        snapshots.push(classes.has('sidebar-uncollapsed'));
    }
    return { snapshots, saved };
}

console.log(JSON.stringify(JSON.parse(process.argv[2]).map(run)));
"""


def run_node(runner, script, scenarios):
    node = shutil.which('node')
    if not node:
        pytest.skip('node is not installed')
    proc = subprocess.run(
        [node, '-e', runner, str(script), json.dumps(scenarios)],
        check=True,
        capture_output=True,
        text=True,
    )
    return json.loads(proc.stdout)


def run_sidebar_state(stored, mobile, attrs, initial, steps=(), broken_storage=False):
    scenario = {
        'stored': stored,
        'mobile': mobile,
        'attrs': attrs,
        'initial': list(initial),
        'steps': list(steps),
        'brokenStorage': broken_storage,
    }
    return run_node(SIDEBAR_STATE_RUNNER, SIDEBAR_STATE_JS, [scenario])[0]


@pytest.mark.parametrize(
    ('stored', 'mobile', 'attrs', 'initial', 'expected'),
    [
        # Home and Tickets: <body class="sidebar-minimized"> in the template.
        (None, False, BODY, ['sidebar-minimized'], ['sidebar-minimized']),
        ('true', False, BODY, ['sidebar-minimized'], ['sidebar-minimized']),
        ('false', False, BODY, ['sidebar-minimized'], []),
        ('false', True, BODY, ['sidebar-minimized'], ['sidebar-minimized']),
        # Talks: <aside class="sidebar"> without the expanded class in the template.
        (None, False, ASIDE, [], []),
        ('true', False, ASIDE, [], []),
        ('false', False, ASIDE, [], ['sidebar-uncollapsed']),
        ('false', True, ASIDE, [], []),
    ],
)
def test_saved_state_is_applied_while_the_page_is_parsed(stored, mobile, attrs, initial, expected):
    result = run_sidebar_state(stored, mobile, attrs, initial)

    assert result['snapshots'] == [expected]
    assert result['stored'] == stored, 'Loading a page must not change the saved state'


def test_saving_uses_the_shared_key():
    result = run_sidebar_state(None, False, BODY, ['sidebar-minimized'], steps=[{'save': False}])
    assert result['stored'] == 'false'

    result = run_sidebar_state('false', False, ASIDE, [], steps=[{'save': True}])
    assert result['stored'] == 'true'


def test_crossing_the_mobile_breakpoint_restores_the_saved_state():
    result = run_sidebar_state('false', True, ASIDE, [], steps=[{'mobile': False}, {'mobile': True}, {'mobile': False}])

    assert result['snapshots'] == [[], ['sidebar-uncollapsed'], [], ['sidebar-uncollapsed']]
    assert result['stored'] == 'false'


def test_unavailable_storage_keeps_the_sidebar_collapsed_and_logs_it():
    result = run_sidebar_state(None, False, BODY, ['sidebar-minimized'], steps=[{'save': False}], broken_storage=True)

    assert result['snapshots'] == [['sidebar-minimized'], ['sidebar-minimized']]
    assert result['warnings'] == 2


def test_talk_sidebar_saves_desktop_toggles_only():
    desktop, mobile = run_node(
        TALK_SIDEBAR_RUNNER,
        TALK_SIDEBAR_JS,
        [
            {'mobile': False, 'actions': ['toggle', 'toggle']},
            {'mobile': True, 'actions': ['toggle', 'outside-click']},
        ],
    )

    assert desktop == {'snapshots': [True, False], 'saved': [False, True]}
    # Opening and closing the mobile menu leaves the desktop preference alone.
    assert mobile == {'snapshots': [True, False], 'saved': []}


def find_state_script(html):
    match = re.search(r'<script src="[^"]*common/js/sidebarState\.js"([^>]*)></script>', html)
    assert match, 'sidebarState.js is not included'
    attributes = match.group(1)
    assert not re.search(r'\b(defer|async)\b|type="module"', attributes), 'It must run while the page is parsed'
    return match, attributes


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
@pytest.mark.parametrize('path', ['/control/event/{organizer}/{event}/', '/common/event/{organizer}/{event}/'])
def test_ticket_and_home_pages_apply_the_state_before_the_sidebar(organizer_client, organizer, event, path):
    response = organizer_client.get(path.format(organizer=organizer.slug, event=event.slug))

    assert response.status_code == 200
    html = response.content.decode()
    match, attributes = find_state_script(html)
    assert 'data-collapsed-class="sidebar-minimized"' in attributes
    assert html.index('<body') < match.start() < html.index('class="navbar-default sidebar hidden-print"')


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_talk_pages_apply_the_state_before_the_sidebar_content(organizer_client):
    response = organizer_client.get('/orga/event/')

    assert response.status_code == 200
    html = response.content.decode()
    match, attributes = find_state_script(html)
    assert 'data-expanded-class="sidebar-uncollapsed"' in attributes
    aside = '<aside class="nav flex-column sidebar d-print-none">'
    assert re.search(re.escape(aside) + r'\s*<script src="[^"]*sidebarState\.js"', html)
