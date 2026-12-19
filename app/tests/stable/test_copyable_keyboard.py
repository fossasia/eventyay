import shutil
import subprocess
from pathlib import Path

import pytest
from bs4 import BeautifulSoup
from django.test import override_settings
from django.urls import reverse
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

    assert copyable('"quoted') == '"quoted'


@pytest.mark.django_db
@override_settings(COMPRESS_ENABLED=False, COMPRESS_OFFLINE=False)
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

    scripts = [script.get('src', '') for script in soup.find_all('script', src=True)]
    assert any(src.endswith('common/js/copy.js') for src in scripts)


@pytest.mark.django_db
@override_settings(COMPRESS_ENABLED=False, COMPRESS_OFFLINE=False)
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

    scripts = [script.get('src', '') for script in soup.find_all('script', src=True)]
    assert any(src.endswith('common/js/copy.js') for src in scripts)


@pytest.mark.django_db
@override_settings(COMPRESS_ENABLED=False, COMPRESS_OFFLINE=False)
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

    scripts = [script.get('src', '') for script in soup.find_all('script', src=True)]
    assert any(src.endswith('common/js/copy.js') for src in scripts)


def test_copy_js_supports_click_enter_and_space_without_double_firing_buttons():
    node = shutil.which('node')
    assert node, 'Node.js is required to test copy.js keyboard interactions.'

    copy_js_path = REPO_APP_DIR / 'static/common/js/copy.js'
    node_script = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const code = fs.readFileSync(process.argv[1], 'utf8');

function createElement(tagName, attrs, destination) {
    const listeners = {};
    const attributes = { ...attrs };
    return {
        tagName,
        title: attributes.title || '',
        dataset: { destination },
        listeners,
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
const buttonEl = createElement('BUTTON', { title: 'Copy link' }, 'https://example.com/invite');

const copiedValues = [];
const timers = [];

const sandbox = {
    onReady: (fn) => fn(),
    document: {
        querySelectorAll(selector) {
            assert.strictEqual(selector, '.copyable-text');
            return [spanEl, buttonEl];
        },
    },
    navigator: {
        clipboard: {
            writeText(text) {
                copiedValues.push(text);
                return Promise.resolve();
            },
        },
    },
    setTimeout: (fn, delay) => {
        timers.push({ fn, delay });
        return timers.length;
    },
};

vm.runInNewContext(code, sandbox, { filename: process.argv[1] });

(async () => {
    assert.strictEqual((spanEl.listeners.click || []).length, 1);
    assert.strictEqual((spanEl.listeners.keydown || []).length, 1);
    assert.strictEqual((buttonEl.listeners.click || []).length, 1);
    assert.strictEqual((buttonEl.listeners.keydown || []).length, 0);

    // Click on copyable span
    await spanEl.dispatch('click');
    assert.deepStrictEqual(copiedValues, ['ACCESS123']);
    assert.strictEqual(spanEl.title, 'Copied!');
    assert.strictEqual(spanEl.getAttribute('data-toggle'), 'tooltip');
    assert.strictEqual(timers.length, 1);
    assert.strictEqual(timers[0].delay, 1000);
    timers.pop().fn();
    assert.strictEqual(spanEl.title, 'Copy');
    assert.strictEqual(spanEl.getAttribute('data-toggle'), 'tooltip');

    // Enter on copyable span
    const enterResult = await spanEl.dispatch('keydown', { key: 'Enter' });
    assert.strictEqual(enterResult.defaultPrevented, true);
    assert.deepStrictEqual(copiedValues, ['ACCESS123', 'ACCESS123']);
    assert.strictEqual(spanEl.title, 'Copied!');
    timers.pop().fn();
    assert.strictEqual(spanEl.title, 'Copy');

    // Space on copyable span
    const spaceResult = await spanEl.dispatch('keydown', { key: ' ' });
    assert.strictEqual(spaceResult.defaultPrevented, true);
    assert.deepStrictEqual(copiedValues, ['ACCESS123', 'ACCESS123', 'ACCESS123']);
    assert.strictEqual(spanEl.title, 'Copied!');
    timers.pop().fn();
    assert.strictEqual(spanEl.title, 'Copy');

    // Repeated Space keydown prevents scroll without duplicate copies
    const repeatResult = await spanEl.dispatch('keydown', { key: ' ', repeat: true });
    assert.strictEqual(repeatResult.defaultPrevented, true);
    assert.deepStrictEqual(copiedValues, ['ACCESS123', 'ACCESS123', 'ACCESS123']);

    // Unrelated keys do not intercept default behavior or copy
    const tabResult = await spanEl.dispatch('keydown', { key: 'Tab' });
    assert.strictEqual(tabResult.defaultPrevented, false);
    assert.deepStrictEqual(copiedValues, ['ACCESS123', 'ACCESS123', 'ACCESS123']);

    // Button without initial tooltip toggles tooltip temporarily on click
    await buttonEl.dispatch('click');
    assert.deepStrictEqual(copiedValues, ['ACCESS123', 'ACCESS123', 'ACCESS123', 'https://example.com/invite']);
    assert.strictEqual(buttonEl.title, 'Copied!');
    assert.strictEqual(buttonEl.getAttribute('data-toggle'), 'tooltip');
    timers.pop().fn();
    assert.strictEqual(buttonEl.title, 'Copy link');
    assert.strictEqual(buttonEl.getAttribute('data-toggle'), null);
})().catch((err) => {
    console.error(err);
    process.exit(1);
});
"""
    subprocess.run([node, '-e', node_script, str(copy_js_path)], check=True)
