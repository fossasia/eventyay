import re
import shutil
import subprocess
from pathlib import Path

import pytest
from bs4 import BeautifulSoup

import eventyay


IMAGE_CROPPER_JS = Path(eventyay.__file__).parent / 'static' / 'eventyay-common' / 'image_cropper.js'
SETTINGS_CSS = Path(eventyay.__file__).parent / 'static' / 'eventyay-common' / 'css' / 'settings.css'
TEMPLATES_ROOT = Path(eventyay.__file__).parent / 'eventyay_common' / 'templates' / 'eventyay_common'
CROPPER_TEMPLATES = (
    TEMPLATES_ROOT / 'account' / 'general-settings.html',
    TEMPLATES_ROOT / 'event' / 'settings.html',
)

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
const modalInstance = { adjustDialog() { modal.style.paddingLeft = '15px'; } };
const win = element();
global.window = Object.assign(win, {
    jQuery: () => ({
        on(type, fn) { addHandler(type, { fn }); return this; },
        one(type, fn) { addHandler(type, { fn, once: true }); return this; },
        data(key) { return key === 'bs.modal' ? modalInstance : undefined; },
        modal(action) { if (action === 'show') { modalInstance.adjustDialog(); modal.rects = [{}]; } return this; },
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
assert.strictEqual(dialog.style.maxWidth, 'min(432px, 100%)');
assert.strictEqual(content.style.maxHeight, '');
assert.strictEqual(modal.style.paddingLeft, undefined, 'adjustDialog() must not add asymmetric modal padding');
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
assert.strictEqual(dialog.style.maxWidth, 'min(632px, 100%)');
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


@pytest.mark.parametrize('template_path', CROPPER_TEMPLATES, ids=lambda p: str(p.relative_to(TEMPLATES_ROOT)))
def test_cropper_template_delegates_layout_to_stylesheet(template_path):
    html = template_path.read_text(encoding='utf-8')
    doc = BeautifulSoup(html, 'html.parser')

    modal = doc.select_one('#cropperModal')
    assert modal is not None
    assert modal.get('style') is None

    dialog = modal.select_one('.modal-dialog')
    img_container = modal.select_one('.img-container')
    cropper_image = modal.select_one('#cropperImage')
    assert dialog is not None and dialog.get('style') is None
    assert img_container is not None and img_container.get('style') is None
    assert cropper_image is not None and cropper_image.get('style') is None
    assert modal.select_one('#cropperSaveBtn') is not None
    assert 'eventyay-common/image_cropper.js' in html
    assert 'vendored/cropperjs/cropper.min.css' in html


def test_cropper_modal_css_stacking_centering_and_viewport_bounds():
    css = SETTINGS_CSS.read_text(encoding='utf-8')
    # Strip CSS comments so assertions check active rules only.
    css = re.sub(r'/\*.*?\*/', '', css, flags=re.S)

    assert '!important' not in re.search(r'#cropperModal\s*\{[^}]*\}', css).group(0)
    assert re.search(r'#cropperModal\s*\{[^}]*z-index:\s*1300\s*;', css)
    assert re.search(r'#cropperModal\s*\{[^}]*padding:\s*10px\s*;', css)
    assert re.search(r'body\.cropper-open\s+\.modal-backdrop\s*\{[^}]*z-index:\s*1290\s*;', css)
    assert re.search(r'#cropperModal\s+\.modal-dialog\s*\{[^}]*display:\s*flex\s*;', css)
    assert re.search(r'#cropperModal\s+\.modal-dialog\s*\{[^}]*align-items:\s*center\s*;', css)
    assert re.search(r'#cropperModal\s+\.modal-dialog\s*\{[^}]*width:\s*100%\s*;', css)
    assert re.search(r'#cropperModal\s+\.modal-dialog\s*\{[^}]*min-height:\s*100%\s*;', css)
    assert re.search(r'#cropperModal\s+\.modal-dialog\s*\{[^}]*margin:\s*0\s+auto\s*;', css)
    assert re.search(r'#cropperModal\s+\.modal-content\s*\{[^}]*height:\s*calc\(100dvh\s*-\s*20px\)\s*;', css)
    assert re.search(r'#cropperModal\s+\.modal-content\s*\{[^}]*max-height:\s*680px\s*;', css)
    assert re.search(r'@media\s*\(min-width:\s*768px\)\s*\{[^@]*padding:\s*20px\s*;', css)
    assert re.search(r'@media\s*\(min-width:\s*768px\)\s*\{[^@]*height:\s*calc\(100dvh\s*-\s*40px\)\s*;', css)
    # Ensure no !important was introduced anywhere in the cropper CSS block.
    cropper_block = css[css.index('#cropperModal'):css.index('.thumbnailed-file-initial-hidden')]
    assert '!important' not in cropper_block
    assert 'calc(100vw - 20px)' not in IMAGE_CROPPER_JS.read_text(encoding='utf-8')
