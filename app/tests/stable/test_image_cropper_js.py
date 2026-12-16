import shutil
import subprocess
from pathlib import Path

import pytest

import eventyay


IMAGE_CROPPER_JS = Path(eventyay.__file__).parent / 'static' / 'eventyay-common' / 'image_cropper.js'

# Runs image_cropper.js against a minimal fake DOM. FileReader, image decoding,
# Cropper.js and the Bootstrap modal are faked so each scenario decides when
# they complete.
HARNESS = r"""
const assert = require('assert');
const fs = require('fs');
const vm = require('vm');

function element(props = {}) {
    const listeners = {};
    return Object.assign({
        style: {},
        classList: { add() {}, remove() {} },
        rect: {},
        rects: [],
        children: {},
        addEventListener: (type, fn) => (listeners[type] = listeners[type] || []).push(fn),
        removeEventListener: (type, fn) => (listeners[type] = (listeners[type] || []).filter((f) => f !== fn)),
        dispatch: (type, event = {}) => (listeners[type] || []).slice().forEach((fn) => fn(event)),
        listenerCount: (type) => (listeners[type] || []).length,
        getClientRects() { return this.rects; },
        getBoundingClientRect() { return this.rect; },
        querySelector(selector) { return this.children[selector]; },
        after() {},
        before() {},
    }, props);
}

const image = element({ complete: false, naturalWidth: 0, naturalHeight: 0 });
let src = '';
Object.defineProperty(image, 'src', { get: () => src, set: (value) => { src = value; image.complete = false; } });
function loadImage(width, height) {
    Object.assign(image, { complete: true, naturalWidth: width, naturalHeight: height });
    image.dispatch('load');
}

const area = element();
const dialog = element();
const content = element();
const modal = element({ children: { '.modal-dialog': dialog, '.modal-content': content, '.img-container': area } });
const input = element({ name: 'settings-logo_image', value: 'C:\\fakepath\\photo.png' });
const elements = {
    cropperModal: modal,
    cropperImage: image,
    cropperSaveBtn: element(),
    'id_settings-logo_image': input,
};
function layout(areaWidth, areaHeight, dialogWidth, contentHeight) {
    Object.assign(area, { clientWidth: areaWidth, clientHeight: areaHeight });
    dialog.rect = { width: dialogWidth };
    content.rect = { height: contentHeight };
}

const bootstrapHandlers = {};
const addHandler = (type, handler) => (bootstrapHandlers[type] = bootstrapHandlers[type] || []).push(handler);
function bootstrapEvent(type) {
    const handlers = bootstrapHandlers[type] || [];
    bootstrapHandlers[type] = handlers.filter((h) => !h.once);
    handlers.forEach((h) => h.fn());
}
const win = element();
global.window = Object.assign(win, {
    jQuery: () => ({
        on(type, fn) { addHandler(type, { fn }); return this; },
        one(type, fn) { addHandler(type, { fn, once: true }); return this; },
        modal(action) { if (action === 'show') modal.rects = [{}]; return this; },
    }),
});
global.document = {
    readyState: 'complete',
    body: element(),
    getElementById: (id) => elements[id] || null,
    createElement: () => element(),
    createDocumentFragment: () => ({ appendChild() {} }),
};
const readers = [];
global.FileReader = class { constructor() { readers.push(this); } readAsDataURL() {} };
const croppers = [];
global.Cropper = class { constructor() { croppers.push(this); } destroy() {} };

vm.runInThisContext(fs.readFileSync(process.argv[1], 'utf8'));

// Selects a file and finishes reading it, which starts opening the modal.
function selectFile() {
    input.dispatch('change', { target: { files: [{ name: 'photo.png', type: 'image/png' }] } });
    readers[readers.length - 1].onload({ target: { result: 'data:image/png;base64,AAA' } });
}
function openWithFile() {
    selectFile();
    bootstrapEvent('shown.bs.modal');
}
"""

SCENARIOS = {
    'portrait_image_narrows_dialog': r"""
layout(868, 600, 900, 752);
openWithFile();
loadImage(1000, 1500);
assert.strictEqual(croppers.length, 1);
// The 600px tall area shows the image 400px wide; the dialog loses the 468px of empty width.
assert.strictEqual(dialog.style.maxWidth, 'min(432px, calc(100vw - 20px))');
assert.strictEqual(content.style.maxHeight, '');
""",
    'landscape_image_shortens_dialog': r"""
layout(868, 465, 900, 617);
openWithFile();
loadImage(3000, 1000);
assert.strictEqual(croppers.length, 1);
// The 868px wide area shows the image 289px tall; the dialog loses the 176px of empty height.
assert.strictEqual(content.style.maxHeight, '441px');
assert.strictEqual(dialog.style.maxWidth, '');
""",
    'viewport_reduction_after_opening_refits_dialog': r"""
layout(868, 465, 900, 617);
openWithFile();
loadImage(3000, 1000);
assert.strictEqual(content.style.maxHeight, '441px');
// The window gets shorter: the CSS layout now leaves an 868x200 image area.
layout(868, 200, 900, 352);
win.dispatch('resize');
assert.strictEqual(content.style.maxHeight, '', 'the height cap from the taller window must not remain');
assert.strictEqual(dialog.style.maxWidth, 'min(632px, calc(100vw - 20px))');
""",
    'cancel_before_image_load_creates_no_cropper': r"""
layout(868, 465, 900, 617);
selectFile();
// Cancel while the modal is fading in: Bootstrap 3 still fires the queued
// shown.bs.modal after hide.bs.modal, and hidden.bs.modal only at the end.
bootstrapEvent('hide.bs.modal');
bootstrapEvent('shown.bs.modal');
loadImage(3000, 1000);
assert.strictEqual(croppers.length, 0);
bootstrapEvent('hidden.bs.modal');
assert.strictEqual(input.value, '', 'cancelling clears the file input');
assert.strictEqual(image.listenerCount('load'), 0);
assert.strictEqual(win.listenerCount('resize'), 0);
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
