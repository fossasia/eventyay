import subprocess
from pathlib import Path

from bs4 import BeautifulSoup
from django.contrib.auth.models import AnonymousUser
from django.middleware.csrf import get_token
from django.template.loader import render_to_string
from django.test import override_settings

import eventyay


@override_settings(COMPRESS_ENABLED=False, COMPRESS_OFFLINE=False, COMPRESS_PRECOMPILERS=())
def test_system_config_renders_keyboard_accessible_copy_control(rf):
    request = rf.get('/')
    request.user = AnonymousUser()
    request.LANGUAGE_CODE = 'en'
    version = '1.0 "beta" & <preview>'
    context = {'request': request, 'csrf_token': get_token(request), 'eventyay_version': version}
    html = render_to_string('pretixcontrol/admin/systemconfig.html', context)
    page = BeautifulSoup(html, 'lxml')

    assert page.select_one('script[type="module"][src$="common/js/copy.js"]')
    span = page.select_one('span.copyable-text[role="button"][tabindex="0"]')
    assert span is not None
    assert span['data-destination'] == span.get_text(strip=True) == version


def test_copy_keys_activate_spans_once_and_leave_native_buttons_alone():
    copy_js = Path(eventyay.__file__).parent / 'static/common/js/copy.js'
    script = """
import assert from 'node:assert/strict'

function control(tagName, destination) {
    return Object.assign(new EventTarget(), { tagName, dataset: { destination } })
}
const span = control('SPAN', 'code')
const button = control('BUTTON', 'link')
globalThis.document = { querySelectorAll: () => [span, button] }

const copies = []
const clipboard = {
    writeText(value) {
        copies.push(value)
        return new Promise(() => {}) // Leave feedback pending while testing keyboard activation.
    }
}
Object.defineProperty(globalThis, 'navigator', { value: { clipboard } })
await import(process.argv[1])

function press(element, key, options = {}) {
    const event = Object.assign(new Event('keydown', { cancelable: true }), { key, ...options })
    element.dispatchEvent(event)
    return event.defaultPrevented
}

assert.equal(press(span, 'Enter'), true)
assert.deepEqual(copies, ['code'])
assert.equal(press(span, ' '), true)
assert.deepEqual(copies, ['code', 'code'])
assert.equal(press(span, ' ', { repeat: true }), true)
assert.equal(press(span, 'Enter', { ctrlKey: true }), false)
assert.equal(press(span, 'Tab'), false)
assert.equal(press(button, 'Enter'), false)
button.dispatchEvent(new Event('click'))
assert.deepEqual(copies, ['code', 'code', 'link'])
"""
    subprocess.run(['node', '--input-type=module', '-e', script, copy_js.as_uri()], check=True)
