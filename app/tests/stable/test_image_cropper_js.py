"""Behaviour tests for the shared image cropper modal (static/eventyay-common/image_cropper.js).

The script is run in Node with a minimal fake DOM. FileReader, image decoding and
Cropper.js are replaced by fakes whose completion each scenario triggers explicitly,
so asynchronous orderings (out-of-order reads, cancel before load, decode errors)
are deterministic.
"""

import shutil
import subprocess
from pathlib import Path

import pytest

import eventyay


IMAGE_CROPPER_JS = Path(eventyay.__file__).parent / 'static' / 'eventyay-common' / 'image_cropper.js'

HARNESS = r"""
const assert = require('assert');
const fs = require('fs');
const vm = require('vm');

class FakeElement {
    constructor(id, props = {}) {
        this.id = id;
        this.style = {};
        this.hidden = false;
        this.disabled = false;
        this.value = '';
        this.textContent = '';
        this.attributes = {};
        this.listeners = {};
        this.jqHandlers = {};
        this.rects = [];
        this.rect = { width: 0, height: 0 };
        this.clientWidth = 0;
        this.clientHeight = 0;
        this.inserted = [];
        const classes = new Set();
        this.classList = {
            add: (c) => classes.add(c),
            remove: (c) => classes.delete(c),
            contains: (c) => classes.has(c),
        };
        Object.assign(this, props);
    }
    addEventListener(type, fn) {
        (this.listeners[type] = this.listeners[type] || []).push(fn);
    }
    removeEventListener(type, fn) {
        this.listeners[type] = (this.listeners[type] || []).filter((f) => f !== fn);
    }
    dispatch(type) {
        for (const fn of [...(this.listeners[type] || [])]) fn({ type, target: this });
    }
    listenerCount(type) {
        return (this.listeners[type] || []).length;
    }
    setAttribute(name, value) { this.attributes[name] = value; }
    getClientRects() { return this.rects; }
    getBoundingClientRect() { return this.rect; }
    querySelector(selector) { return this.children[selector] || null; }
    before(el) { this.inserted.push(el); }
    after() {}
}

// The image element: src assignment starts "decoding"; scenarios finish it.
const image = new FakeElement('cropperImage');
let imageSrc = '';
Object.defineProperty(image, 'src', {
    get: () => imageSrc,
    set: (value) => { imageSrc = value; image.complete = false; image.naturalWidth = 0; image.naturalHeight = 0; },
});
image.complete = false;
image.naturalWidth = 0;
image.naturalHeight = 0;
function finishImageLoad(width, height) {
    image.complete = true;
    image.naturalWidth = width;
    image.naturalHeight = height;
    image.dispatch('load');
}
function failImageLoad() {
    image.complete = true;
    image.naturalWidth = 0;
    image.naturalHeight = 0;
    image.dispatch('error');
}

const imageArea = new FakeElement('img-container', { clientWidth: 868, clientHeight: 465 });
const dialog = new FakeElement('modal-dialog', { rect: { width: 900, height: 617 } });
const content = new FakeElement('modal-content', { rect: { width: 900, height: 617 } });
const modal = new FakeElement('cropperModal', {
    children: { '.modal-dialog': dialog, '.modal-content': content, '.img-container': imageArea },
});
const saveBtn = new FakeElement('cropperSaveBtn');
const inputs = {};
for (const [id, name] of [
    ['id_settings-logo_image', 'settings-logo_image'],
    ['id_profile_picture', 'profile_picture'],
]) {
    inputs[id] = new FakeElement(id, { name });
}
const elements = { cropperModal: modal, cropperImage: image, cropperSaveBtn: saveBtn, ...inputs };
const body = new FakeElement('body');

global.document = {
    body,
    getElementById: (id) => elements[id] || null,
    createDocumentFragment: () => ({ appendChild() {} }),
    createElement: (tag) => new FakeElement(tag),
};

const windowListeners = new FakeElement('window');
global.window = {
    addEventListener: (t, f) => windowListeners.addEventListener(t, f),
    removeEventListener: (t, f) => windowListeners.removeEventListener(t, f),
};

const errors = [];
global.console = { ...console, error: (...args) => errors.push(args.join(' ')) };

const readers = [];
global.FileReader = class {
    constructor() { readers.push(this); }
    readAsDataURL(file) { this.file = file; }
    finish(result) { this.onload({ target: { result } }); }
    fail() { this.error = new Error('read failed'); this.onerror(); }
};

const croppers = [];
global.Cropper = class {
    constructor(img, options) {
        this.src = img.src;
        this.options = options;
        this.destroyed = false;
        croppers.push(this);
    }
    destroy() { this.destroyed = true; }
};
const liveCroppers = () => croppers.filter((c) => !c.destroyed);

// Minimal jQuery + Bootstrap 3 modal: handlers registered with .on/.one are
// called by trigger(), as Bootstrap 3 does with $.Event.
let showCalls = 0;
function wrap(el) {
    const api = {
        0: el,
        length: el ? 1 : 0,
        on(events, handler) {
            for (const ev of events.split(' ')) {
                (el.jqHandlers[ev] = el.jqHandlers[ev] || []).push({ handler, once: false });
            }
            return api;
        },
        one(ev, handler) {
            (el.jqHandlers[ev] = el.jqHandlers[ev] || []).push({ handler, once: true });
            return api;
        },
        trigger(ev, eventObj = {}) {
            const handlers = el.jqHandlers[ev] || [];
            el.jqHandlers[ev] = handlers.filter((h) => !h.once);
            for (const h of handlers) h.handler.call(el, eventObj);
            return api;
        },
        modal(arg) {
            if (arg === 'show') { showCalls += 1; el.rects = [{}]; }
            return api;
        },
        val(value) { el.value = value; return api; },
    };
    return api;
}
global.$ = function(arg) {
    if (typeof arg === 'function') { arg(); return undefined; }
    return wrap(elements[arg.replace(/^#/, '')]);
};
const $modal = wrap(modal);

vm.runInThisContext(fs.readFileSync(process.argv[1], 'utf8'), { filename: process.argv[1] });

function selectFile(inputId, name = 'photo.png', type = 'image/png') {
    const input = inputs[inputId];
    input.value = 'C:\\fakepath\\' + name;
    wrap(input).trigger('change', { target: { files: [{ name, type }] } });
    return readers[readers.length - 1];
}
function bootstrapShown() { $modal.trigger('shown.bs.modal'); }
function bootstrapHidden() { modal.rects = []; $modal.trigger('hidden.bs.modal'); }
function setViewport({ areaWidth, areaHeight, dialogWidth, contentHeight }) {
    imageArea.clientWidth = areaWidth;
    imageArea.clientHeight = areaHeight;
    dialog.rect = { width: dialogWidth, height: contentHeight };
    content.rect = { width: dialogWidth, height: contentHeight };
}
function resizeWindow() { windowListeners.dispatch('resize'); }
const errorElement = () => imageArea.inserted[0];
"""

SCENARIOS = {
    'successful_load_initialises_cropper': r"""
const reader = selectFile('id_settings-logo_image');
assert.strictEqual(saveBtn.disabled, true, 'Apply is disabled while the image loads');
reader.finish('data:image/png;base64,AAA');
assert.strictEqual(showCalls, 1);
assert.ok(body.classList.contains('cropper-open'), 'backdrop stacking class is set while open');
bootstrapShown();
assert.strictEqual(croppers.length, 0, 'no cropper before the image is decoded');
finishImageLoad(3000, 1000);
assert.strictEqual(croppers.length, 1);
assert.strictEqual(croppers[0].src, 'data:image/png;base64,AAA');
assert.strictEqual(croppers[0].options.aspectRatio, 1920 / 640);
assert.strictEqual(croppers[0].options.viewMode, 1);
assert.strictEqual(saveBtn.disabled, true, 'Apply stays disabled until Cropper.js is ready');
croppers[0].options.ready();
assert.strictEqual(saveBtn.disabled, false);
assert.strictEqual(errors.length, 0);
""",
    'image_already_decoded_when_modal_is_shown': r"""
const reader = selectFile('id_profile_picture');
reader.finish('data:image/png;base64,BBB');
finishImageLoad(800, 800);
bootstrapShown();
assert.strictEqual(croppers.length, 1);
assert.strictEqual(croppers[0].options.aspectRatio, 1);
""",
    'portrait_image_caps_dialog_width': r"""
setViewport({ areaWidth: 868, areaHeight: 600, dialogWidth: 900, contentHeight: 752 });
const reader = selectFile('id_settings-logo_image');
reader.finish('data:image/png;base64,P');
bootstrapShown();
finishImageLoad(1000, 1500);
// 600px tall area -> 400px wide image; the dialog loses the 468px of empty width.
assert.strictEqual(dialog.style.maxWidth, 'min(432px, calc(100vw - 20px))');
assert.strictEqual(content.style.maxHeight, '');
assert.strictEqual(content.style.height, undefined, 'no fixed pixel height is set');
""",
    'portrait_image_keeps_minimum_width_for_buttons': r"""
setViewport({ areaWidth: 868, areaHeight: 300, dialogWidth: 900, contentHeight: 452 });
const reader = selectFile('id_settings-logo_image');
reader.finish('data:image/png;base64,P');
bootstrapShown();
finishImageLoad(500, 3000);
assert.strictEqual(dialog.style.maxWidth, 'min(352px, calc(100vw - 20px))');
""",
    'landscape_image_caps_dialog_height': r"""
setViewport({ areaWidth: 868, areaHeight: 465, dialogWidth: 900, contentHeight: 617 });
const reader = selectFile('id_settings-logo_image');
reader.finish('data:image/png;base64,L');
bootstrapShown();
finishImageLoad(3000, 1000);
// 868px wide area -> 289px tall image; the dialog loses the 176px of empty height.
assert.strictEqual(content.style.maxHeight, '441px');
assert.strictEqual(dialog.style.maxWidth, '');
// Only max-height is set, so the viewport-relative CSS height still applies.
assert.strictEqual(content.style.height, undefined);
""",
    'viewport_reduction_after_open_refits_dialog': r"""
setViewport({ areaWidth: 868, areaHeight: 465, dialogWidth: 900, contentHeight: 617 });
const reader = selectFile('id_settings-logo_image');
reader.finish('data:image/png;base64,L');
bootstrapShown();
finishImageLoad(3000, 1000);
assert.strictEqual(content.style.maxHeight, '441px');
assert.strictEqual(windowListeners.listenerCount('resize'), 1);
// The window gets much shorter: the CSS layout now gives a 868x200 image area.
setViewport({ areaWidth: 868, areaHeight: 200, dialogWidth: 900, contentHeight: 352 });
resizeWindow();
assert.strictEqual(content.style.maxHeight, '', 'the stale height cap from the taller viewport is removed');
assert.strictEqual(dialog.style.maxWidth, 'min(632px, calc(100vw - 20px))');
// And taller again.
setViewport({ areaWidth: 868, areaHeight: 465, dialogWidth: 900, contentHeight: 617 });
resizeWindow();
assert.strictEqual(content.style.maxHeight, '441px');
assert.strictEqual(dialog.style.maxWidth, '');
""",
    'out_of_order_selections_use_newest_file': r"""
const first = selectFile('id_settings-logo_image', 'old.png');
const second = selectFile('id_profile_picture', 'new.png');
second.finish('data:image/png;base64,NEW');
bootstrapShown();
first.finish('data:image/png;base64,OLD');
// A late read of an older file does not replace the newer image.
assert.strictEqual(image.src, 'data:image/png;base64,NEW');
finishImageLoad(500, 500);
assert.strictEqual(croppers.length, 1);
assert.strictEqual(croppers[0].src, 'data:image/png;base64,NEW');
assert.strictEqual(croppers[0].options.aspectRatio, 1, 'the cropper uses the newest input (profile picture, 1:1)');
assert.strictEqual(showCalls, 1);
""",
    'new_selection_while_open_replaces_cropper': r"""
const first = selectFile('id_settings-logo_image');
first.finish('data:image/png;base64,ONE');
bootstrapShown();
finishImageLoad(3000, 1000);
croppers[0].options.ready();
assert.strictEqual(saveBtn.disabled, false);
const second = selectFile('id_profile_picture');
assert.strictEqual(croppers[0].destroyed, true, 'the old cropper is removed as soon as another file is chosen');
assert.strictEqual(saveBtn.disabled, true, 'Apply cannot apply the old crop to the new input');
croppers[0].options.ready();
assert.strictEqual(saveBtn.disabled, true, 'a late ready() of the old cropper does not re-enable Apply');
second.finish('data:image/png;base64,TWO');
finishImageLoad(400, 400);
assert.strictEqual(liveCroppers().length, 1);
assert.strictEqual(liveCroppers()[0].src, 'data:image/png;base64,TWO');
""",
    'cancel_before_image_load_creates_no_cropper': r"""
const reader = selectFile('id_settings-logo_image');
reader.finish('data:image/png;base64,SLOW');
bootstrapShown();
assert.strictEqual(image.listenerCount('load'), 1);
bootstrapHidden();
assert.strictEqual(image.listenerCount('load'), 0);
assert.strictEqual(image.listenerCount('error'), 0);
finishImageLoad(3000, 1000);
assert.strictEqual(croppers.length, 0, 'no cropper is created after the modal was closed');
assert.strictEqual(inputs['id_settings-logo_image'].value, '', 'cancelling clears the file input');
assert.ok(!body.classList.contains('cropper-open'));
// Reopening with another file works normally.
const again = selectFile('id_settings-logo_image');
again.finish('data:image/png;base64,AGAIN');
bootstrapShown();
finishImageLoad(3000, 1000);
assert.strictEqual(croppers.length, 1);
assert.strictEqual(croppers[0].src, 'data:image/png;base64,AGAIN');
""",
    'cancel_before_file_read_finishes': r"""
const reader = selectFile('id_settings-logo_image');
bootstrapHidden();
reader.finish('data:image/png;base64,LATE');
assert.strictEqual(image.src, '', 'a read finishing after cancel does not load the image');
assert.strictEqual(showCalls, 0, 'nor reopen the modal');
""",
    'decode_failure_shows_error_and_blocks_apply': r"""
const reader = selectFile('id_settings-logo_image', 'broken.png');
reader.finish('data:image/png;base64,NOTANIMAGE');
bootstrapShown();
failImageLoad();
assert.strictEqual(croppers.length, 0);
assert.strictEqual(saveBtn.disabled, true);
const errorEl = errorElement();
assert.ok(errorEl && !errorEl.hidden, 'an error message is shown in the modal');
assert.strictEqual(errorEl.attributes.role, 'alert');
assert.match(errorEl.textContent, /could not be loaded/);
assert.strictEqual(image.listenerCount('load'), 0);
assert.strictEqual(image.listenerCount('error'), 0);
assert.ok(errors.some((e) => e.includes('could not be loaded')), 'the failure is logged');
// Closing resets the state; the next valid file works and hides the error.
bootstrapHidden();
assert.strictEqual(errorEl.hidden, true);
assert.strictEqual(saveBtn.disabled, false);
const next = selectFile('id_settings-logo_image');
next.finish('data:image/png;base64,GOOD');
bootstrapShown();
finishImageLoad(3000, 1000);
assert.strictEqual(croppers.length, 1);
assert.strictEqual(errorEl.hidden, true);
""",
    'decode_failure_before_modal_is_shown': r"""
const reader = selectFile('id_settings-logo_image', 'broken.png');
reader.finish('data:image/png;base64,NOTANIMAGE');
failImageLoad();
bootstrapShown();
assert.strictEqual(croppers.length, 0);
assert.ok(errorElement() && !errorElement().hidden);
""",
    'stale_decode_failure_is_ignored': r"""
const first = selectFile('id_settings-logo_image', 'broken.png');
first.finish('data:image/png;base64,BROKEN');
bootstrapShown();
const second = selectFile('id_profile_picture', 'good.png');
image.dispatch('error');
assert.strictEqual(errorElement(), undefined, 'no error is shown for a file that is no longer selected');
second.finish('data:image/png;base64,GOOD');
finishImageLoad(500, 500);
assert.strictEqual(croppers.length, 1);
assert.strictEqual(croppers[0].src, 'data:image/png;base64,GOOD');
""",
    'stale_file_read_failure_is_ignored': r"""
// The read fails while Bootstrap is still opening the modal, and the user
// selects another file before shown.bs.modal fires.
const failed = selectFile('id_settings-logo_image', 'unreadable.png');
failed.fail();
const next = selectFile('id_profile_picture', 'good.png');
bootstrapShown();
assert.strictEqual(errorElement(), undefined, 'no error is shown for a file that is no longer selected');
next.finish('data:image/png;base64,GOOD');
finishImageLoad(500, 500);
assert.strictEqual(croppers.length, 1);
// Same when the modal is closed instead.
bootstrapHidden();
const again = selectFile('id_settings-logo_image', 'unreadable.png');
again.fail();
bootstrapHidden();
bootstrapShown();
assert.strictEqual(errorElement(), undefined);
""",
    'file_read_failure_shows_error': r"""
const reader = selectFile('id_settings-logo_image', 'unreadable.png');
reader.fail();
assert.strictEqual(showCalls, 1, 'the modal opens to show the error');
bootstrapShown();
assert.ok(errorElement() && !errorElement().hidden);
assert.strictEqual(saveBtn.disabled, true);
assert.ok(errors.some((e) => e.includes('unreadable.png')));
""",
    'closing_removes_all_listeners_and_state': r"""
const reader = selectFile('id_settings-logo_image');
reader.finish('data:image/png;base64,X');
bootstrapShown();
finishImageLoad(3000, 1000);
croppers[0].options.ready();
assert.strictEqual(windowListeners.listenerCount('resize'), 1);
assert.ok(content.style.maxHeight);
bootstrapHidden();
assert.strictEqual(windowListeners.listenerCount('resize'), 0);
assert.strictEqual(image.listenerCount('load'), 0);
assert.strictEqual(image.listenerCount('error'), 0);
assert.strictEqual(croppers[0].destroyed, true);
assert.strictEqual(content.style.maxHeight, '');
assert.strictEqual(dialog.style.maxWidth, '');
assert.ok(!body.classList.contains('cropper-open'));
assert.strictEqual(saveBtn.disabled, false);
// Opening and closing repeatedly never accumulates resize listeners.
for (let i = 0; i < 3; i++) {
    const r = selectFile('id_settings-logo_image');
    r.finish('data:image/png;base64,R' + i);
    bootstrapShown();
    finishImageLoad(3000, 1000);
    assert.strictEqual(windowListeners.listenerCount('resize'), 1);
    bootstrapHidden();
}
assert.strictEqual(windowListeners.listenerCount('resize'), 0);
""",
    'gif_files_bypass_the_cropper': r"""
selectFile('id_settings-logo_image', 'anim.gif', 'image/gif');
assert.strictEqual(readers.length, 0);
assert.strictEqual(showCalls, 0);
assert.strictEqual(inputs['id_settings-logo_image'].value, 'C:\\fakepath\\anim.gif');
""",
}


@pytest.mark.parametrize('scenario', sorted(SCENARIOS))
def test_image_cropper(scenario):
    node = shutil.which('node')
    assert node, 'Node.js is required to test image_cropper.js.'
    result = subprocess.run(
        [node, '-e', HARNESS + SCENARIOS[scenario], str(IMAGE_CROPPER_JS)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
