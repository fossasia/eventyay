import shutil
import subprocess
from pathlib import Path

import pytest
from bs4 import BeautifulSoup
from django.test import override_settings
from django.urls import reverse
from django.utils import translation
from django.utils.safestring import SafeString
from django_scopes import scope

from eventyay.base.models import Submission, SubmitterAccessCode
from eventyay.base.models.auth import StaffSession
from eventyay.common.templatetags.copyable import copyable


REPO_APP_DIR = Path(__file__).resolve().parents[2] / 'eventyay'


@pytest.fixture
def orga_client(organizer_client, team):
    team.can_change_submissions = True
    team.save(update_fields=['can_change_submissions'])
    return organizer_client


def test_copyable_filter_renders_keyboard_accessible_span():
    with translation.override('en'):
        rendered = copyable('ACCESS123')
        assert isinstance(rendered, SafeString)

        soup = BeautifulSoup(rendered, 'lxml')
        span = soup.find('span', class_='copyable-text')
        assert span is not None
        assert span.get('role') == 'button'
        assert span.get('tabindex') == '0'
        assert span.get('data-destination') == 'ACCESS123'
        assert span.get('data-toggle') == 'tooltip'
        assert span.get('data-placement') == 'top'
        assert span.get('title') == 'Copy'
        assert span.get_text(strip=True) == 'ACCESS123'

        quoted_rendered = copyable('<script>"quoted&')
        assert isinstance(quoted_rendered, SafeString)
        quoted_soup = BeautifulSoup(quoted_rendered, 'lxml')
        quoted_span = quoted_soup.find('span', class_='copyable-text')
        assert quoted_span is not None
        assert quoted_span.get('role') == 'button'
        assert quoted_span.get('tabindex') == '0'
        assert quoted_span.get('data-destination') == '<script>"quoted&'
        assert quoted_span.get_text(strip=True) == '<script>"quoted&'
        assert quoted_soup.find('script') is None


def _assert_copy_js_module_loaded(soup):
    copy_scripts = [
        script for script in soup.find_all('script', src=True) if script.get('src', '').endswith('common/js/copy.js')
    ]
    assert copy_scripts
    assert any(script.get('type') == 'module' for script in copy_scripts)


@pytest.mark.django_db
@override_settings(COMPRESS_ENABLED=False, COMPRESS_OFFLINE=False, COMPRESS_PRECOMPILERS=())
def test_access_code_list_renders_keyboard_accessible_copyable_code(orga_client, event):
    with scope(event=event):
        event.build_initial_data()
        SubmitterAccessCode.objects.create(event=event, code='KEYCOPY99')

    response = orga_client.get(event.cfp.urls.access_codes)
    assert response.status_code == 200

    soup = BeautifulSoup(response.content, 'lxml')
    code_span = soup.select_one('td span.copyable-text[data-destination="KEYCOPY99"]')
    assert code_span is not None
    assert code_span.get('role') == 'button'
    assert code_span.get('tabindex') == '0'
    assert code_span.get('data-toggle') == 'tooltip'
    assert code_span.get('title') == 'Copy'
    assert code_span.get_text(strip=True) == 'KEYCOPY99'

    link_button = soup.select_one('td.access-code-actions button.copyable-text')
    assert link_button is not None
    assert link_button.get('type') == 'button'

    _assert_copy_js_module_loaded(soup)


@pytest.mark.django_db
@override_settings(COMPRESS_ENABLED=False, COMPRESS_OFFLINE=False, COMPRESS_PRECOMPILERS=())
def test_submission_invitation_renders_keyboard_accessible_copyable_link(authenticated_client, event, user):
    with scope(event=event):
        event.build_initial_data()
        submission_type = event.submission_types.first()
        submission = Submission.objects.create(event=event, title='Accessible Talks', submission_type=submission_type)
        submission.speakers.add(user)
        invite_url = submission.urls.invite
        accept_url = submission.urls.accept_invitation.full()

    response = authenticated_client.get(invite_url)
    assert response.status_code == 200

    soup = BeautifulSoup(response.content, 'lxml')
    link_span = soup.select_one(f'span.copyable-text[data-destination="{accept_url}"]')
    assert link_span is not None
    assert link_span.get('role') == 'button'
    assert link_span.get('tabindex') == '0'
    assert link_span.get('title') == 'Copy'
    assert link_span.get_text(strip=True) == accept_url

    _assert_copy_js_module_loaded(soup)


@pytest.mark.django_db
@override_settings(COMPRESS_ENABLED=False, COMPRESS_OFFLINE=False, COMPRESS_PRECOMPILERS=())
def test_system_config_renders_keyboard_accessible_copyable_values(staff_client, staff_user):
    session = staff_client.session
    session.save()
    StaffSession.objects.create(
        user=staff_user,
        session_key=session.session_key,
        comment='test',
    )

    response = staff_client.get(reverse('eventyay_admin:admin.config'))
    assert response.status_code == 200

    soup = BeautifulSoup(response.content, 'lxml')
    copyable_spans = soup.select('span.copyable-text')
    assert copyable_spans
    for span in copyable_spans:
        assert span.get('role') == 'button'
        assert span.get('tabindex') == '0'
        assert span.get('data-destination') is not None

    _assert_copy_js_module_loaded(soup)


def test_copyable_role_button_css_preserves_inline_styles():
    base_css = (REPO_APP_DIR / 'static/common/css/base.css').read_text(encoding='utf-8')
    fonts_css = (REPO_APP_DIR / 'static/common/css/_fonts.css').read_text(encoding='utf-8')
    main_scss = (REPO_APP_DIR / 'static/pretixcontrol/scss/main.scss').read_text(encoding='utf-8')

    assert 'span.copyable-text[role="button"]' in base_css
    for prop in (
        'display: inline;',
        'font-size: inherit;',
        'font-weight: inherit;',
        'font-family: inherit;',
        'line-height: inherit;',
        'user-select: auto;',
        'border: 0;',
        'background: transparent;',
        'color: inherit;',
        'padding: 0;',
        '&:focus-visible',
    ):
        assert prop in base_css

    assert '[role="button"]:not(.copyable-text)' in fonts_css
    assert 'span.copyable-text[role="button"]' in main_scss


def test_copy_js_supports_click_enter_and_space_without_double_firing_buttons():
    node = shutil.which('node')
    assert node, 'Node.js is required to test copy.js keyboard interactions.'

    copy_js_path = REPO_APP_DIR / 'static/common/js/copy.js'
    node_script = r"""
const assert = require('node:assert/strict');
const { pathToFileURL } = require('node:url');

function createElement(tagName, attrs, destination) {
    const listeners = {};
    const attributes = { ...attrs };
    return {
        tagName,
        title: attributes.title || '',
        dataset: { destination },
        listeners,
        hasAttribute(name) {
            return Object.prototype.hasOwnProperty.call(attributes, name);
        },
        getAttribute(name) {
            return Object.prototype.hasOwnProperty.call(attributes, name) ? attributes[name] : null;
        },
        setAttribute(name, value) {
            attributes[name] = String(value);
        },
        removeAttribute(name) {
            delete attributes[name];
        },
        addEventListener(type, fn) {
            listeners[type] = listeners[type] || [];
            listeners[type].push(fn);
        },
        async dispatch(type, eventOverrides = {}) {
            let defaultPrevented = false;
            const event = {
                key: '',
                repeat: false,
                altKey: false,
                ctrlKey: false,
                metaKey: false,
                preventDefault() {
                    defaultPrevented = true;
                },
                ...eventOverrides,
            };
            for (const fn of listeners[type] || []) {
                fn(event);
            }
            await Promise.resolve();
            await Promise.resolve();
            return { defaultPrevented };
        },
    };
}

const spanEl = createElement(
    'SPAN',
    { 'data-toggle': 'tooltip', title: 'Copy', role: 'button', tabindex: '0' },
    'ACCESS123',
);
const bootstrapSpanEl = createElement(
    'SPAN',
    { 'data-toggle': 'tooltip', 'data-original-title': 'Copy', role: 'button', tabindex: '0' },
    'SYSCONFIG',
);
const buttonEl = createElement('BUTTON', { title: 'Copy link' }, 'https://example.com/invite');

const copiedValues = [];
const timers = new Map();
let nextTimerId = 1;
let rejectNextCopy = false;
const consoleErrors = [];

globalThis.document = {
    readyState: 'complete',
    querySelectorAll(selector) {
        assert.strictEqual(selector, '.copyable-text');
        return [spanEl, bootstrapSpanEl, buttonEl];
    },
};
Object.defineProperty(globalThis, 'navigator', {
    value: {
        clipboard: {
            writeText(text) {
                if (rejectNextCopy) {
                    rejectNextCopy = false;
                    return Promise.reject(new Error('Clipboard blocked'));
                }
                copiedValues.push(text);
                return Promise.resolve();
            },
        },
    },
    configurable: true,
});
globalThis.setTimeout = (fn, delay) => {
    const id = nextTimerId++;
    timers.set(id, { fn, delay });
    return id;
};
globalThis.clearTimeout = (id) => {
    timers.delete(id);
};
const originalConsoleError = console.error;
console.error = (...args) => {
    consoleErrors.push(args.join(' '));
};

(async () => {
    const mod = await import(pathToFileURL(process.argv[1]).href);
    assert.strictEqual(typeof mod.initCopyable, 'function');
    assert.strictEqual(typeof mod.performCopy, 'function');

    // Calling initCopyable again must not double-bind listeners
    mod.initCopyable(globalThis.document);

    assert.strictEqual((spanEl.listeners.click || []).length, 1);
    assert.strictEqual((spanEl.listeners.keydown || []).length, 1);
    assert.strictEqual((bootstrapSpanEl.listeners.click || []).length, 1);
    assert.strictEqual((bootstrapSpanEl.listeners.keydown || []).length, 1);
    assert.strictEqual((buttonEl.listeners.click || []).length, 1);
    assert.strictEqual((buttonEl.listeners.keydown || []).length, 0);

    // Click on copyable span
    await spanEl.dispatch('click');
    assert.deepStrictEqual(copiedValues, ['ACCESS123']);
    assert.strictEqual(spanEl.title, 'Copied!');
    assert.strictEqual(spanEl.getAttribute('data-toggle'), 'tooltip');
    assert.strictEqual(timers.size, 1);
    const [firstTimerId, firstTimer] = timers.entries().next().value;
    assert.strictEqual(firstTimer.delay, 1000);
    timers.delete(firstTimerId);
    firstTimer.fn();
    assert.strictEqual(spanEl.title, 'Copy');
    assert.strictEqual(spanEl.getAttribute('data-toggle'), 'tooltip');

    // Overlapping Enter activations reset the timer and restore original 'Copy' title
    const enter1 = await spanEl.dispatch('keydown', { key: 'Enter' });
    assert.strictEqual(enter1.defaultPrevented, true);
    assert.strictEqual(spanEl.title, 'Copied!');
    assert.strictEqual(timers.size, 1);
    const firstOverlapId = timers.keys().next().value;

    const enter2 = await spanEl.dispatch('keydown', { key: 'Enter' });
    assert.strictEqual(enter2.defaultPrevented, true);
    assert.strictEqual(spanEl.title, 'Copied!');
    assert.strictEqual(timers.has(firstOverlapId), false);
    assert.strictEqual(timers.size, 1);
    const [secondOverlapId, secondOverlapTimer] = timers.entries().next().value;
    timers.delete(secondOverlapId);
    secondOverlapTimer.fn();
    assert.strictEqual(spanEl.title, 'Copy');
    assert.deepStrictEqual(copiedValues, ['ACCESS123', 'ACCESS123', 'ACCESS123']);

    // Space on copyable span
    const spaceResult = await spanEl.dispatch('keydown', { key: ' ' });
    assert.strictEqual(spaceResult.defaultPrevented, true);
    assert.strictEqual(spanEl.title, 'Copied!');
    for (const [id, t] of timers.entries()) {
        timers.delete(id);
        t.fn();
    }
    assert.strictEqual(spanEl.title, 'Copy');

    // Repeated Space keydown prevents scroll without duplicate copies
    const repeatResult = await spanEl.dispatch('keydown', { key: ' ', repeat: true });
    assert.strictEqual(repeatResult.defaultPrevented, true);
    assert.strictEqual(copiedValues.length, 4);

    // Modifier combos and unrelated keys do not intercept or copy
    const cmdSpace = await spanEl.dispatch('keydown', { key: ' ', metaKey: true });
    assert.strictEqual(cmdSpace.defaultPrevented, false);
    const tabResult = await spanEl.dispatch('keydown', { key: 'Tab' });
    assert.strictEqual(tabResult.defaultPrevented, false);
    assert.strictEqual(copiedValues.length, 4);

    // Bootstrap 3 tooltip (data-original-title) updates and restores across overlapping copies
    await bootstrapSpanEl.dispatch('keydown', { key: 'Enter' });
    assert.strictEqual(bootstrapSpanEl.getAttribute('data-original-title'), 'Copied!');
    assert.strictEqual(bootstrapSpanEl.title, '');
    await bootstrapSpanEl.dispatch('keydown', { key: ' ' });
    assert.strictEqual(bootstrapSpanEl.getAttribute('data-original-title'), 'Copied!');
    for (const [id, t] of timers.entries()) {
        timers.delete(id);
        t.fn();
    }
    assert.strictEqual(bootstrapSpanEl.getAttribute('data-original-title'), 'Copy');

    // Button without initial tooltip restores title and removes data-toggle even on overlapping clicks
    await buttonEl.dispatch('click');
    await buttonEl.dispatch('click');
    assert.strictEqual(buttonEl.title, 'Copied!');
    assert.strictEqual(buttonEl.getAttribute('data-toggle'), 'tooltip');
    assert.strictEqual(timers.size, 1);
    for (const [id, t] of timers.entries()) {
        timers.delete(id);
        t.fn();
    }
    assert.strictEqual(buttonEl.title, 'Copy link');
    assert.strictEqual(buttonEl.getAttribute('data-toggle'), null);

    // Clipboard failure logs error and leaves title unchanged
    rejectNextCopy = true;
    await spanEl.dispatch('click');
    assert.strictEqual(spanEl.title, 'Copy');
    assert.strictEqual(consoleErrors.length, 1);
})()
    .catch((err) => {
        originalConsoleError(err);
        process.exit(1);
    });
"""
    subprocess.run([node, '-e', node_script, str(copy_js_path)], check=True)
