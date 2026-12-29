import json
import shutil
import subprocess
from io import BytesIO
from pathlib import Path

import pytest
from bs4 import BeautifulSoup
from django.urls import reverse
from django_scopes import scope
from pypdf import PdfReader
from reportlab.lib import pagesizes
from reportlab.pdfgen import canvas

from eventyay.base.models import Order, OrderPosition, Product
from eventyay.plugins.badges.exporters import BadgeRenderer
from eventyay.plugins.badges.models import BadgeLayout
from eventyay.plugins.badges.views import _open_layout_background
from eventyay.plugins.ticketoutputpdf.models import TicketLayout


def _enable_pdf_plugins(event):
    plugins = [p for p in event.get_plugins() if p]
    for module in ('eventyay.plugins.badges', 'eventyay.plugins.ticketoutputpdf'):
        if module not in plugins:
            plugins.append(module)
    event.plugins = ','.join(plugins)
    event.save(update_fields=['plugins'])


def _sample_layout(pinned=False):
    return [
        {
            'type': 'textarea',
            'left': '10.00',
            'bottom': '20.00',
            'fontsize': '16.0',
            'color': [0, 0, 0, 1],
            'fontfamily': 'Open Sans',
            'bold': False,
            'italic': False,
            'width': '50.00',
            'downward': False,
            'autofit_width': False,
            'content': 'event_name',
            'text': 'Sample Event',
            'rotation': 0,
            'align': 'left',
            'pinned': pinned,
        }
    ]


@pytest.mark.django_db
@pytest.mark.parametrize('kind', ['badges', 'tickets'])
def test_pdf_editors_expose_pin_and_group_text_controls(organizer_client, organizer, event, kind, settings):
    settings.SITE_URL = 'https://testserver'
    _enable_pdf_plugins(event)
    with scope(organizer=organizer):
        if kind == 'badges':
            layout = BadgeLayout.objects.create(event=event, name='Layout 1', default=True)
            url = reverse(
                'plugins:badges:edit',
                kwargs={'organizer': organizer.slug, 'event': event.slug, 'layout': layout.pk},
            )
        else:
            layout = TicketLayout.objects.create(event=event, name='Layout 1', default=True)
            url = reverse(
                'plugins:ticketoutputpdf:edit',
                kwargs={'organizer': organizer.slug, 'event': event.slug, 'layout': layout.pk},
            )

    response = organizer_client.get(url)
    assert response.status_code == 200
    doc = BeautifulSoup(response.content, 'lxml')

    pin_btn = doc.select_one('#toolbox-pin')
    assert pin_btn is not None
    assert pin_btn.select_one('.fa-thumb-tack') is not None
    assert doc.select_one('.text-format #toolbox-fontsize') is not None
    assert doc.select_one('.text-format #toolbox-col') is not None
    assert doc.select_one('.text-individual #toolbox-content') is not None
    assert doc.select_one('.text-individual #toolbox-textwidth') is not None
    assert doc.select_one('.text-individual #toolbox-textrotation') is not None


@pytest.mark.django_db
@pytest.mark.parametrize('kind', ['badges', 'tickets'])
def test_pdf_editors_persist_pinned_state(organizer_client, organizer, event, kind, settings):
    settings.SITE_URL = 'https://testserver'
    _enable_pdf_plugins(event)
    with scope(organizer=organizer):
        if kind == 'badges':
            layout = BadgeLayout.objects.create(event=event, name='Layout 1', default=True)
            url = reverse(
                'plugins:badges:edit',
                kwargs={'organizer': organizer.slug, 'event': event.slug, 'layout': layout.pk},
            )
        else:
            layout = TicketLayout.objects.create(event=event, name='Layout 1', default=True)
            url = reverse(
                'plugins:ticketoutputpdf:edit',
                kwargs={'organizer': organizer.slug, 'event': event.slug, 'layout': layout.pk},
            )

    posted_data = _sample_layout(pinned=True)
    resp = organizer_client.post(
        url,
        {'data': json.dumps(posted_data)},
        HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        follow=True,
    )
    assert resp.status_code == 200
    assert resp.json().get('status') == 'ok'

    with scope(organizer=organizer):
        layout.refresh_from_db()
        saved_layout = json.loads(layout.layout)
    assert len(saved_layout) == 1
    assert saved_layout[0].get('pinned') is True

    reload_doc = BeautifulSoup(organizer_client.get(url).content, 'lxml')
    reloaded_layout = json.loads(reload_doc.select_one('#editor-data').text)
    assert reloaded_layout[0].get('pinned') is True


@pytest.mark.django_db
def test_pinned_state_does_not_alter_rendered_pdf(organizer, event):
    _enable_pdf_plugins(event)
    with scope(organizer=organizer):
        layout_obj = BadgeLayout.objects.create(event=event, name='Layout 1', default=True)
        product = Product.objects.create(event=event, name='Standard', default_price=0)
        order = Order.objects.create(event=event, status=Order.STATUS_PAID, email='attendee@example.com', total=0)
        position = OrderPosition.objects.create(
            order=order,
            product=product,
            price=0,
            attendee_name_parts={'full_name': 'Alice Example'},
        )
        BadgeRenderer._register_fonts()

        def render_bytes(pinned):
            buf = BytesIO()
            with _open_layout_background(layout_obj) as bg:
                renderer = BadgeRenderer(event, _sample_layout(pinned=pinned), bg)
                pdf_canvas = canvas.Canvas(buf, pagesize=pagesizes.A4)
                renderer.draw_page(pdf_canvas, order, position)
                pdf_canvas.save()
                return renderer.render_background(buf, 'Badge').read()

        unpinned_pdf = render_bytes(pinned=False)
        pinned_pdf = render_bytes(pinned=True)

    unpinned_text = [page.extract_text() for page in PdfReader(BytesIO(unpinned_pdf)).pages]
    pinned_text = [page.extract_text() for page in PdfReader(BytesIO(pinned_pdf)).pages]
    assert len(unpinned_pdf) == len(pinned_pdf)
    assert unpinned_text == pinned_text


def test_pinning_during_inflight_save_keeps_editor_dirty():
    node = shutil.which('node')
    assert node, 'Node.js is required to test editor.js save state tracking.'

    js_path = Path(__file__).resolve().parents[2] / 'eventyay' / 'static' / 'pretixcontrol' / 'js' / 'ui' / 'editor.js'
    node_script = r"""
const assert = require('assert');
const fs = require('fs');
const vm = require('vm');

const code = fs.readFileSync(process.argv[1], 'utf8');
const pendingPosts = [];
const elements = {};
const vals = { '#toolbox-content': 'event_name', '#pdf-info-locale': 'en', '#toolbox-fontsize': '16.0' };
const makeJq = (sel) => {
    if (typeof sel === 'function') return {};
    const key = typeof sel === 'object' ? '__obj' : sel;
    if (elements[key]) return elements[key];
    const jq = {
        length: 1,
        val: (v) => {
            if (v !== undefined) { vals[key] = v; return jq; }
            return key === '#toolbox-content option' ? 'event_name' : vals[key] || '';
        },
        data: (k, v) => (v !== undefined ? ((jq['_' + k] = v), jq) : jq['_' + k]),
        text: (v) => (v !== undefined ? ((jq._t = v), jq) : jq._t || 'Save'),
        attr: (k) => (key === '#toolbox-content option' && k === 'data-sample' ? 'Sample Event' : ''),
        prop: (k, v) => (v === undefined ? false : jq),
        is: () => false, hasClass: () => false,
        filter: (fn) => { if (fn) fn.call(jq); return jq; },
        first: () => jq, find: () => jq, closest: () => jq, prepend: () => jq,
        html: () => jq, css: () => jq, toggleClass: () => jq, toggle: () => jq,
        append: () => jq, remove: () => jq, bind: () => jq,
    };
    return (elements[key] = jq);
};
makeJq.trim = (s) => (s || '').trim();
makeJq.post = (_url, payload, cb) => { pendingPosts.push({ payload, cb }); return { fail: () => ({}) }; };

const pinBtn = { classList: { toggle() {}, remove() {} }, setAttribute() {} };
const fontEl = { id: 'toolbox-fontsize', value: '16.0' };
const noop = () => {};
const sandbox = {
    $: makeJq, jQuery: makeJq, gettext: (s) => s, PDFJS: {}, alert: noop, setTimeout: noop, console,
    window: { location: { href: 'http://testserver/editor' }, setTimeout: noop },
    document: {
        activeElement: null, querySelectorAll: () => [], addEventListener: noop,
        getElementById: (id) => ({ 'toolbox-pin': pinBtn, 'toolbox-fontsize': fontEl }[id] || null),
        createElement: () => ({ getContext: () => ({ measureText: () => ({ width: 10 }) }) }),
    },
    fabric: {
        util: {
            createClass: (_p, def) => Object.assign(function () {}, { prototype: def }),
            object: { extend: Object.assign },
        },
        Image: noop, Rect: noop, Textbox: noop, Object: { _fromObject: noop },
        Color: function () { return { _source: [0, 0, 0, 1] }; },
    },
};
vm.createContext(sandbox);
vm.runInContext(code, sandbox);

const editor = sandbox.editor;
const textObj = {
    type: 'textarea', left: 10, top: 20, width: 100, height: 20, scaleX: 1, scaleY: 1,
    fill: 'rgb(0,0,0)', fontSize: 16, maxFontPt: 16, lineHeight: 1, fontFamily: 'Open Sans',
    fontWeight: 'normal', fontStyle: 'normal', downward: false, autofit_width: false,
    content: 'event_name', text: 'Sample Event', angle: 0, textAlign: 'left',
    pinned: false, lockRotation: false,
    set(k, v) { this[k] = v; }, setCoords: noop, rotate(r) { this.angle = r; }, initDimensions: noop, _clearCache: noop,
};
editor.pdf_page = { userUnit: 1 };
editor.pdf_scale = 1;
editor.pdf_viewport = { width: 595, height: 842 };
editor.fabric = {
    getObjects: () => [textObj],
    getActiveObject: () => textObj,
    getActiveObjects: () => [textObj],
    renderAll: noop,
};
editor.history = [editor.dump()];

// Pinning during an in-flight save must keep editor.dirty true.
editor.dirty = true;
editor._save();
const firstSave = pendingPosts.shift();
assert.strictEqual(JSON.parse(firstSave.payload.data)[0].pinned, false);
editor._toggle_pin();
assert.strictEqual(textObj.pinned, true);
firstSave.cb({ status: 'ok' });
assert.strictEqual(editor.dirty, true);

// Control: saving with no concurrent edits clears editor.dirty.
editor._save();
const secondSave = pendingPosts.shift();
assert.strictEqual(JSON.parse(secondSave.payload.data)[0].pinned, true);
secondSave.cb({ status: 'ok' });
assert.strictEqual(editor.dirty, false);

// Pre-blur toolbox input edit during an in-flight save must keep editor.dirty true.
editor._save();
const thirdSave = pendingPosts.shift();
vals['#toolbox-fontsize'] = '24.0';
editor._update_values_from_toolbox({ type: 'input', target: fontEl });
assert.strictEqual(textObj.maxFontPt, 24);
thirdSave.cb({ status: 'ok' });
assert.strictEqual(editor.dirty, true);
"""
    subprocess.run([node, '-e', node_script, str(js_path)], check=True)


@pytest.mark.django_db
def test_pdf_editors_reject_non_string_flow_group(organizer_client, organizer, event, settings):
    settings.SITE_URL = 'https://testserver'
    _enable_pdf_plugins(event)
    with scope(organizer=organizer):
        layout = BadgeLayout.objects.create(event=event, name='Layout 1', default=True)
        url = reverse(
            'plugins:badges:edit',
            kwargs={'organizer': organizer.slug, 'event': event.slug, 'layout': layout.pk},
        )

    bad_layout = _sample_layout()
    bad_layout[0]['flow_group'] = ['invalid-list']

    save_resp = organizer_client.post(
        url,
        {'data': json.dumps(bad_layout)},
        HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        follow=True,
    )
    assert save_resp.status_code == 400
    assert save_resp.json().get('status') == 'error'

    preview_resp = organizer_client.post(
        url,
        {'preview': '1', 'data': json.dumps(bad_layout)},
        follow=True,
    )
    assert preview_resp.status_code == 400


def test_pdf_editor_js_flow_group_toolbox_and_serialization():
    node = shutil.which('node')
    if not node:
        pytest.skip('node binary not available')
    js_path = (
        Path(__file__).resolve().parents[2]
        / 'eventyay'
        / 'static'
        / 'pretixcontrol'
        / 'js'
        / 'ui'
        / 'editor.js'
    )
    node_script = r"""
const assert = require('assert');
const fs = require('fs');
const vm = require('vm');

const code = fs.readFileSync(process.argv[1], 'utf8');
const elements = {};
const vals = { '#toolbox-content': 'event_name', '#pdf-info-locale': 'en', '#toolbox-fontsize': '16.0' };
const makeJq = (sel) => {
    if (typeof sel === 'function') return {};
    const key = typeof sel === 'object' ? '__obj' : sel;
    if (elements[key]) return elements[key];
    const jq = {
        length: 1,
        val: (v) => {
            if (v !== undefined) { vals[key] = v; return jq; }
            return key === '#toolbox-content option' ? 'event_name' : vals[key] || '';
        },
        data: (k, v) => (v !== undefined ? ((jq['_' + k] = v), jq) : jq['_' + k]),
        text: (v) => (v !== undefined ? ((jq._t = v), jq) : jq._t || 'Save'),
        attr: (k) => (key === '#toolbox-content option' && k === 'data-sample' ? 'Sample Event' : ''),
        prop: (k, v) => (v === undefined ? false : jq),
        is: () => false, hasClass: () => false,
        filter: (fn) => { if (fn) fn.call(jq); return jq; },
        first: () => jq, find: () => jq, closest: () => jq, prepend: () => jq,
        html: () => jq, css: () => jq, toggleClass: () => jq, toggle: () => jq,
        hide: () => jq, show: () => jq,
        append: () => jq, remove: () => jq, bind: () => jq,
    };
    return (elements[key] = jq);
};
makeJq.trim = (s) => (s || '').trim();

const makeDirBtn = (dir) => {
    const classes = new Set(dir === 'down' ? ['active'] : []);
    const attrs = { 'data-flow-direction': dir, 'aria-pressed': dir === 'down' ? 'true' : 'false' };
    return {
        getAttribute: (k) => attrs[k] || null,
        setAttribute: (k, v) => { attrs[k] = String(v); },
        classList: {
            contains: (c) => classes.has(c),
            toggle: (c, force) => {
                if (force) classes.add(c);
                else classes.delete(c);
            },
        },
    };
};
const dirBtns = ['down', 'up', 'left', 'right'].map(makeDirBtn);
const flowDirContainer = {
    querySelector: (sel) => {
        if (sel === 'button.active[data-flow-direction]') {
            return dirBtns.find((b) => b.classList.contains('active')) || null;
        }
        return null;
    },
    querySelectorAll: () => dirBtns,
};
const lockRow = { style: {} };
const lockEl = { checked: false, closest: () => lockRow };
const adoptEl = { checked: true };
const toolboxEl = {
    attrs: {},
    setAttribute(k, v) { this.attrs[k] = v; },
    removeAttribute(k) { delete this.attrs[k]; },
    classList: { toggle() {}, remove() {}, add() {} },
};
const joinBtn = { style: {} };
const leaveBtn = { style: {} };

let canvasObjects = [];
const noop = () => {};
function MockTextarea(text, opts) {
    Object.assign(this, opts || {}, {
        type: 'textarea',
        text: text || '',
        height: 20,
        scaleX: 1,
        scaleY: 1,
        fill: 'rgb(0,0,0)',
        fontSize: 16,
        maxFontPt: 16,
        angle: 0,
        textAlign: 'left',
    });
}
MockTextarea.prototype.set = function (k, v) { this[k] = v; };
MockTextarea.prototype.setCoords = noop;
MockTextarea.prototype.setControlsVisibility = noop;
MockTextarea.prototype.setControlVisible = noop;
MockTextarea.prototype.rotate = function (r) { this.angle = r; };
MockTextarea.prototype.initDimensions = noop;
MockTextarea.prototype._clearCache = noop;

const sandbox = {
    $: makeJq, jQuery: makeJq, gettext: (s) => s, PDFJS: {}, alert: noop, setTimeout: noop, console,
    window: { location: { href: 'http://testserver/editor' }, setTimeout: noop },
    document: {
        activeElement: null, querySelectorAll: () => [], addEventListener: noop,
        getElementById: (id) => ({
            'toolbox': toolboxEl,
            'toolbox-flow-direction': flowDirContainer,
            'toolbox-flow-lock': lockEl,
            'toolbox-flow-adopt': adoptEl,
            'toolbox-flow-join': joinBtn,
            'toolbox-flow-leave': leaveBtn,
        }[id] || null),
        createElement: () => ({ getContext: () => ({ measureText: () => ({ width: 10 }) }) }),
    },
    fabric: {
        util: {
            createClass: (_p, def) => Object.assign(function () {}, { prototype: def }),
            object: { extend: Object.assign },
        },
        Image: noop, Rect: noop, Textbox: noop, Textarea: MockTextarea, Object: { _fromObject: noop },
        Color: function () { return { _source: [0, 0, 0, 1] }; },
    },
};
vm.createContext(sandbox);
vm.runInContext(code, sandbox);
sandbox.fabric.Textarea = MockTextarea;

const editor = sandbox.editor;
const makeItem = (content, top, lock) => new MockTextarea('Sample', {
    left: 10, top, width: 100, content, downward: true,
    flow_group: 'group-a', flow_lock: lock, flow_direction: 'down', flow_adopt_slot_style: true,
});
const memberA = makeItem('attendee_name', 20, true);
const memberB = makeItem('job_title', 50, false);
canvasObjects = [memberA, memberB];

editor.pdf_page = { userUnit: 1 };
editor.pdf_scale = 1;
editor.pdf_viewport = { width: 595, height: 842 };
editor.fabric = {
    getObjects: () => canvasObjects,
    getActiveObject: () => memberB,
    getActiveObjects: () => [memberB],
    clear: () => { canvasObjects = []; },
    add: (o) => { canvasObjects.push(o); },
    setActiveObject: noop,
    renderAll: noop,
};
editor.history = [editor.dump()];

// Sync aria-pressed when switching direction to 'right' and applying across group.
dirBtns.forEach((b) => {
    const active = b.getAttribute('data-flow-direction') === 'right';
    b.classList.toggle('active', active);
    b.setAttribute('aria-pressed', active ? 'true' : 'false');
});
editor._apply_flow_toolbox_to_objects('direction');
assert.strictEqual(memberA.flow_direction, 'right');
assert.strictEqual(memberB.flow_direction, 'right');
assert.strictEqual(memberA.flow_lock, true);
assert.strictEqual(memberB.flow_lock, false);

// Disable style adoption across all group members without altering locks.
adoptEl.checked = false;
editor._apply_flow_toolbox_to_objects('adopt');
assert.strictEqual(memberA.flow_adopt_slot_style, false);
assert.strictEqual(memberB.flow_adopt_slot_style, false);
assert.strictEqual(memberA.flow_lock, true);

// _update_flow_toolbox must sync aria-pressed on direction buttons and lock checkbox state.
editor._update_flow_toolbox([memberA]);
const rightBtn = dirBtns.find((b) => b.getAttribute('data-flow-direction') === 'right');
const downBtn = dirBtns.find((b) => b.getAttribute('data-flow-direction') === 'down');
assert.strictEqual(rightBtn.getAttribute('aria-pressed'), 'true');
assert.strictEqual(downBtn.getAttribute('aria-pressed'), 'false');
assert.strictEqual(lockEl.checked, true);

// Serialization round-trip via dump() -> load() must preserve all flow properties.
const dumped = editor.dump();
assert.strictEqual(dumped[0].flow_group, 'group-a');
assert.strictEqual(dumped[0].flow_lock, true);
assert.strictEqual(dumped[0].flow_direction, 'right');
assert.strictEqual(dumped[0].flow_adopt_slot_style, false);

editor.load(dumped);
assert.strictEqual(canvasObjects.length, 2);
assert.strictEqual(canvasObjects[0].flow_group, 'group-a');
assert.strictEqual(canvasObjects[0].flow_lock, true);
assert.strictEqual(canvasObjects[0].flow_direction, 'right');
assert.strictEqual(canvasObjects[0].flow_adopt_slot_style, false);
assert.strictEqual(canvasObjects[1].flow_lock, false);
assert.strictEqual(canvasObjects[1].flow_direction, 'right');
"""
    subprocess.run([node, '-e', node_script, str(js_path)], check=True)


def test_pdf_editor_js_paste_rotates_flow_group_while_load_and_undo_preserve_ids():
    node = shutil.which('node')
    if not node:
        pytest.skip('node binary not available')
    js_path = (
        Path(__file__).resolve().parents[2]
        / 'eventyay'
        / 'static'
        / 'pretixcontrol'
        / 'js'
        / 'ui'
        / 'editor.js'
    )
    node_script = r"""
const assert = require('assert');
const fs = require('fs');
const vm = require('vm');

const code = fs.readFileSync(process.argv[1], 'utf8');
const elements = {};
const vals = { '#toolbox-content': 'event_name', '#pdf-info-locale': 'en', '#toolbox-fontsize': '16.0' };
const makeJq = (sel) => {
    if (typeof sel === 'function') return {};
    const key = typeof sel === 'object' ? '__obj' : sel;
    if (elements[key]) return elements[key];
    const jq = {
        length: 1,
        val: (v) => {
            if (v !== undefined) { vals[key] = v; return jq; }
            return key === '#toolbox-content option' ? 'event_name' : vals[key] || '';
        },
        data: (k, v) => (v !== undefined ? ((jq['_' + k] = v), jq) : jq['_' + k]),
        text: (v) => (v !== undefined ? ((jq._t = v), jq) : jq._t || 'Save'),
        attr: (k) => (key === '#toolbox-content option' && k === 'data-sample' ? 'Sample Event' : ''),
        prop: (k, v) => (v === undefined ? false : jq),
        is: () => false, hasClass: () => false,
        filter: (fn) => { if (fn) fn.call(jq); return jq; },
        first: () => jq, find: () => jq, closest: () => jq, prepend: () => jq,
        html: () => jq, css: () => jq, toggleClass: () => jq, toggle: () => jq,
        hide: () => jq, show: () => jq,
        append: () => jq, remove: () => jq, bind: () => jq,
    };
    return (elements[key] = jq);
};
makeJq.trim = (s) => (s || '').trim();

let canvasObjects = [];
let activeObject = null;
const noop = () => {};
function MockTextarea(text, opts) {
    Object.assign(this, opts || {}, {
        type: 'textarea',
        text: text || '',
        height: 20,
        scaleX: 1,
        scaleY: 1,
        fill: 'rgb(0,0,0)',
        fontSize: 16,
        maxFontPt: 16,
        angle: 0,
        textAlign: 'left',
    });
}
MockTextarea.prototype.set = function (k, v) { this[k] = v; };
MockTextarea.prototype.setCoords = noop;
MockTextarea.prototype.setControlsVisibility = noop;
MockTextarea.prototype.rotate = function (r) { this.angle = r; };
MockTextarea.prototype.initDimensions = noop;
MockTextarea.prototype._clearCache = noop;
MockTextarea.prototype.getBoundingRect = function () {
    return { left: this.left || 0, top: this.top || 0, width: this.width || 0, height: this.height || 0 };
};

function MockActiveSelection(objs) {
    this.type = 'activeSelection';
    this._objs = objs;
}
MockActiveSelection.prototype.getObjects = function () { return this._objs; };
MockActiveSelection.prototype.setCoords = noop;
MockActiveSelection.prototype.getBoundingRect = function () {
    return { left: 0, top: 0, width: 100, height: 100 };
};

const sandbox = {
    $: makeJq, jQuery: makeJq, gettext: (s) => s, PDFJS: {}, alert: noop, setTimeout: noop, console,
    window: { location: { href: 'http://testserver/editor' }, setTimeout: noop },
    document: {
        activeElement: null, querySelector: () => null, querySelectorAll: () => [], addEventListener: noop,
        getElementById: () => null,
        createElement: () => ({ getContext: () => ({ measureText: () => ({ width: 10 }) }) }),
    },
    fabric: {
        util: {
            createClass: (_p, def) => Object.assign(function () {}, { prototype: def }),
            object: { extend: Object.assign },
        },
        Image: noop, Rect: noop, Textbox: noop, ActiveSelection: MockActiveSelection,
        Object: { _fromObject: noop },
        Color: function () { return { _source: [0, 0, 0, 1] }; },
    },
};
vm.createContext(sandbox);
vm.runInContext(code, sandbox);
sandbox.fabric.Textarea = MockTextarea;

const editor = sandbox.editor;
const makeItem = (content, top, group, lock) => new MockTextarea('Sample', {
    left: 10, top, width: 100, content, downward: true,
    flow_group: group || '', flow_lock: !!lock,
    flow_direction: group ? 'down' : '', flow_adopt_slot_style: !!group,
});
const memberA = makeItem('attendee_name', 20, 'group-a', true);
const memberB = makeItem('job_title', 50, 'group-a', false);
const ungrouped = makeItem('event_name', 80, '', false);
canvasObjects = [memberA, memberB, ungrouped];

editor.pdf_page = { userUnit: 1 };
editor.pdf_scale = 1;
editor.pdf_viewport = { width: 595, height: 842 };
editor.fabric = {
    getObjects: () => canvasObjects,
    getActiveObject: () => activeObject,
    getActiveObjects: () => (
        activeObject && activeObject.type === 'activeSelection'
            ? activeObject.getObjects()
            : (activeObject ? [activeObject] : [])
    ),
    clear: () => { canvasObjects = []; activeObject = null; },
    add: (o) => { canvasObjects.push(o); },
    setActiveObject: (o) => { activeObject = o; },
    discardActiveObject: () => { activeObject = null; },
    renderAll: noop,
};
editor.history = [editor.dump()];
editor._history_pos = 0;

// Copy and paste a flow group twice: each paste gets its own fresh shared flow_group id.
activeObject = new MockActiveSelection([memberA, memberB]);
editor._copy();
editor._paste();
assert.strictEqual(canvasObjects.length, 5);
const paste1Group = canvasObjects[3].flow_group;
assert.ok(paste1Group && paste1Group !== 'group-a');
assert.strictEqual(canvasObjects[4].flow_group, paste1Group);
assert.strictEqual(canvasObjects[3].flow_lock, true);
assert.strictEqual(canvasObjects[4].flow_lock, false);
assert.strictEqual(canvasObjects[0].flow_group, 'group-a');

editor._paste();
assert.strictEqual(canvasObjects.length, 7);
const paste2Group = canvasObjects[5].flow_group;
assert.ok(paste2Group && paste2Group !== 'group-a' && paste2Group !== paste1Group);
assert.strictEqual(canvasObjects[6].flow_group, paste2Group);

// Copying and pasting an ungrouped item leaves it without a flow_group.
activeObject = ungrouped;
editor._copy();
editor._paste();
assert.strictEqual(canvasObjects.length, 8);
assert.strictEqual(canvasObjects[7].flow_group, '');
assert.strictEqual(editor.dump()[7].flow_group, undefined);

// Undo and load leave saved/history flow_group ids intact.
editor._undo();
assert.strictEqual(canvasObjects.length, 7);
assert.strictEqual(canvasObjects[0].flow_group, 'group-a');
assert.strictEqual(canvasObjects[3].flow_group, paste1Group);
assert.strictEqual(canvasObjects[5].flow_group, paste2Group);

editor.load(editor.history[0]);
assert.strictEqual(canvasObjects.length, 3);
assert.strictEqual(canvasObjects[0].flow_group, 'group-a');
assert.strictEqual(canvasObjects[1].flow_group, 'group-a');
assert.strictEqual(canvasObjects[2].flow_group, '');
"""
    subprocess.run([node, '-e', node_script, str(js_path)], check=True)
