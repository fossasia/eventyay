import shutil
import subprocess
from pathlib import Path

from bs4 import BeautifulSoup
from django.template.loader import render_to_string


REPO_APP_DIR = Path(__file__).resolve().parents[2] / 'eventyay'


def test_drag_handle_labels_and_drag_state():
    default = BeautifulSoup(render_to_string('common/includes/drag_handle.html'), 'html.parser')
    button = default.select_one('button.dragsort-handle.dragsort-button[type="button"][draggable="true"]')
    assert button['aria-label'] == button['title'] == 'Move item'

    context = {'label': 'Move Alice', 'title': 'Drag to reorder'}
    custom = BeautifulSoup(render_to_string('common/includes/drag_handle.html', context), 'html.parser')
    assert custom.button['aria-label'] == 'Move Alice'
    assert custom.button['title'] == 'Drag to reorder'


def test_disabled_handle_is_inert_and_explains_why():
    context = {'disabled': True, 'disabled_label': 'Sorting disabled'}
    disabled = BeautifulSoup(render_to_string('common/includes/drag_handle.html', context), 'html.parser')
    assert disabled.select_one('button, [draggable="true"]') is None
    handle = disabled.select_one('[aria-disabled="true"]')
    assert handle['aria-label'] == handle['title'] == 'Sorting disabled'


def test_dragsort_sets_row_drag_image():
    node = shutil.which('node')
    assert node, 'Node.js is required to test dragsort.js dragstart behavior.'

    dragsort_js_path = REPO_APP_DIR / 'static/orga/js/dragsort.js'
    node_script = r"""
const assert = require('assert');
const fs = require('fs');
const vm = require('vm');

const code = fs.readFileSync(process.argv[1], 'utf8');
const docListeners = {};
const classListStub = () => ({ add() {}, remove() {} });
const bodyEl = { classList: classListStub() };

global.window = { scrollX: 0, scrollY: 0, alert() {} };
global.document = {
    cookie: '',
    readyState: 'complete',
    querySelector(sel) {
        if (sel === 'body') return bodyEl;
        return null;
    },
    addEventListener(type, fn) {
        docListeners[type] = docListeners[type] || [];
        docListeners[type].push(fn);
    },
    removeEventListener() {},
};
global.setTimeout = () => 0;

vm.runInThisContext(code, { filename: process.argv[1] });
assert.ok(Array.isArray(docListeners.dragstart) && docListeners.dragstart.length === 1);

const tableEl = { querySelectorAll: () => [] };
const tbodyEl = {
    tagName: 'TBODY',
    parentElement: tableEl,
    querySelectorAll: () => [],
    addEventListener() {},
    removeEventListener() {},
};
const rowRect = { left: 100, top: 200, right: 500, bottom: 248 };

function dispatchDragStart(handleClasses) {
    const setDragImageCalls = [];
    const handle = {
        classList: { contains: (cls) => handleClasses.includes(cls) },
        closest: (sel) => (sel === '.dragsort-button' ? handle : sel === '[dragsort-id]' ? row : null),
    };
    const row = {
        parentElement: tbodyEl,
        classList: classListStub(),
        getBoundingClientRect: () => rowRect,
        closest: (sel) => (sel === '[dragsort-url]' ? tbodyEl : null),
    };
    const evt = {
        target: handle,
        clientX: 112,
        clientY: 215,
        dataTransfer: {
            effectAllowed: '',
            setDragImage(img, x, y) {
                setDragImageCalls.push({ img, x, y });
            },
        },
    };
    docListeners.dragstart[0](evt);
    return { row, setDragImageCalls };
}

const handleResult = dispatchDragStart(['dragsort-button', 'dragsort-handle']);
assert.strictEqual(handleResult.setDragImageCalls.length, 1);
assert.strictEqual(handleResult.setDragImageCalls[0].img, handleResult.row);
assert.strictEqual(handleResult.setDragImageCalls[0].x, 12);
assert.strictEqual(handleResult.setDragImageCalls[0].y, 15);

const legacyResult = dispatchDragStart(['dragsort-button']);
assert.strictEqual(legacyResult.setDragImageCalls.length, 0);
"""
    subprocess.run([node, '-e', node_script, str(dragsort_js_path)], check=True)
