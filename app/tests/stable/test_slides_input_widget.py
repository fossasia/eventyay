import shutil
import subprocess
from pathlib import Path

import pytest
from bs4 import BeautifulSoup

from eventyay.common.forms.widgets import SlidesWidget


SLIDES_INPUT_JS = Path(__file__).resolve().parents[2] / 'eventyay' / 'static' / 'common' / 'js' / 'slides_input.js'


def render_slides_widget():
    widget = SlidesWidget()
    widget.max_items = 3
    widget.max_size = 10 * 1024 * 1024
    html = widget.render('slides', None, attrs={'id': 'id_slides'})
    return BeautifulSoup(html, 'html.parser')


def test_slides_widget_renders_one_picker_label():
    soup = render_slides_widget()

    labels = soup.find_all('label', attrs={'for': 'id_slides_files'})
    assert len(labels) == 1
    assert labels[0].get_text(strip=True) == 'Choose file'


def test_slides_widget_keeps_its_picker_inside_the_shared_wrapper():
    soup = render_slides_widget()

    wrapper = soup.select_one('.eventyay-file-pick-wrapper')
    assert wrapper is not None

    assert wrapper.find('label', attrs={'for': 'id_slides_files'}) is not None
    assert wrapper.find('input', attrs={'name': 'slides_files', 'id': 'id_slides_files'}) is not None
    assert wrapper.select_one('span.eventyay-file-name') is not None


def test_slides_widget_announces_the_picked_file_name():
    soup = render_slides_widget()

    span = soup.select_one('span.eventyay-file-name')
    assert span['aria-live'] == 'polite'


# The widget stores slide files in sessionStorage so a validation-error
# re-render can restore them. These tests run the real slides_input.js in
# Node's vm against a stubbed DOM. The stubbed FileReader records every
# instance and only delivers onload when the test says so, which makes the
# "read completes after the selection was discarded" race deterministic.
SLIDES_WIDGET_NODE_HARNESS = r"""
const assert = require('assert');
const fs = require('fs');
const vm = require('vm');

const source = fs.readFileSync(process.argv[1], 'utf8');

const storageKey = 'file_upload_id_slides_files';
const storage = new Map();
const sessionStorage = {
    getItem: (key) => (storage.has(key) ? storage.get(key) : null),
    setItem: (key, value) => storage.set(key, String(value)),
    removeItem: (key) => storage.delete(key),
};

const readers = [];
class FileReaderStub {
    static EMPTY = 0;
    static LOADING = 1;
    static DONE = 2;
    static INIT = 3;
    constructor() {
        this.readyState = FileReaderStub.EMPTY;
        this.result = null;
        this.onload = null;
        this.onerror = null;
        this.onabort = null;
        this.aborted = false;
        readers.push(this);
    }
    readAsDataURL(file) {
        this.readyState = FileReaderStub.LOADING;
        this.file = file;
    }
    abort() {
        this.aborted = true;
        this.readyState = FileReaderStub.DONE;
        if (this.onabort) {
            this.onabort({ target: this });
        }
    }
    // Models a read whose completion task was queued before it was
    // invalidated, so onload can still be delivered after abort().
    complete(result) {
        this.readyState = FileReaderStub.DONE;
        this.result = result;
        if (this.onload) {
            this.onload({ target: this });
        }
    }
}

const rafQueue = [];
const timeoutQueue = [];
const requestAnimationFrame = (callback) => rafQueue.push(callback);
const setTimeout = (callback) => timeoutQueue.push(callback);

function flushDeferredWork() {
    let guard = 0;
    while ((rafQueue.length > 0 || timeoutQueue.length > 0) && guard < 100) {
        guard += 1;
        while (rafQueue.length > 0) {
            rafQueue.shift()();
        }
        while (timeoutQueue.length > 0) {
            timeoutQueue.shift()();
        }
    }
}

const inputListeners = {};
const formListeners = {};

const label = {
    textContent: 'No file chosen',
    dataset: {},
    classList: { add() {}, remove() {} },
};
const errorMsg = { style: { display: 'none' } };
const storageWarningMsg = { style: { display: 'none' } };
const input = {
    files: [],
    value: '',
    form: {
        addEventListener: (type, callback) => { formListeners[type] = callback; },
    },
    addEventListener: (type, callback) => { inputListeners[type] = callback; },
    getAttribute: (name) => (name === 'data-maxsize' ? String(10 * 1024 * 1024) : null),
    closest: () => ({ addEventListener: () => {} }),
    click: () => {},
};

const widget = {
    getAttribute: (name) => {
        if (name === 'data-id') return 'id_slides_files';
        if (name === 'data-is-re-render') return 'false';
        return null;
    },
};

const elements = {
    id_slides_files: input,
    id_slides_files_label: label,
    id_slides_files_error: errorMsg,
    id_slides_files_storage_warning: storageWarningMsg,
};

const documentListeners = {};
const document = {
    addEventListener: (type, callback) => { documentListeners[type] = callback; },
    querySelectorAll: (selector) => (selector === '.slides-input-widget' ? [widget] : []),
    getElementById: (id) => elements[id] || null,
};

const sandbox = {
    document,
    sessionStorage,
    FileReader: FileReaderStub,
    requestAnimationFrame,
    setTimeout,
    console: { warn: () => {}, log: () => {}, error: () => {} },
};
vm.runInNewContext(source, sandbox);
documentListeners.DOMContentLoaded();

function makeFile(name, size) {
    return { name, size, type: 'application/pdf' };
}

function selectFiles(files) {
    input.files = files;
    inputListeners.change();
}

function resetForm() {
    input.files = [];
    formListeners.reset();
}
"""

RESET_RACE_SCENARIO = r"""
// Reset must invalidate an in-flight read: the discarded PDF must not
// reappear in sessionStorage when its deferred load completes after the reset.
selectFiles([makeFile('a.pdf', 1024)]);
assert.strictEqual(readers.length, 1);
assert.strictEqual(readers[0].readyState, FileReaderStub.LOADING);

resetForm();
assert.strictEqual(readers[0].aborted, true, 'reset must abort the in-flight read');

flushDeferredWork();

readers[0].complete('data:application/pdf;base64,QUJDRA==');

assert.strictEqual(sessionStorage.getItem(storageKey), null, 'stale read must not repopulate sessionStorage');
assert.strictEqual(label.textContent, 'No file chosen');
assert.strictEqual(storageWarningMsg.style.display, 'none');
assert.strictEqual(errorMsg.style.display, 'none');
"""

RESELECTION_RACE_SCENARIO = r"""
// A newer selection must invalidate the previous in-flight read: A must
// never reach sessionStorage, and only B's data may be stored.
selectFiles([makeFile('a.pdf', 1024)]);
const readerA = readers[0];

selectFiles([makeFile('b.pdf', 2048)]);
const readerB = readers[1];
assert.strictEqual(readerA.aborted, true, 'selecting B must abort A in-flight read');
assert.strictEqual(label.textContent, 'b.pdf');

readerA.complete('data:application/pdf;base64,QUJDRA==');
assert.strictEqual(sessionStorage.getItem(storageKey), null, 'A must not write to sessionStorage');

readerB.complete('data:application/pdf;base64,RGVmR0hJ');
const stored = JSON.parse(sessionStorage.getItem(storageKey));
assert.strictEqual(stored.length, 1);
assert.strictEqual(stored[0].name, 'b.pdf');
"""

REPLACEMENT_RACE_SCENARIOS = {
    'oversized': r"""
// Replacing an in-flight read with an oversized selection must invalidate it
// without clobbering the error state the replacement rendered.
selectFiles([makeFile('a.pdf', 1024)]);
const readerA = readers[0];

selectFiles([makeFile('too-big.pdf', 11 * 1024 * 1024)]);
assert.strictEqual(readerA.aborted, true, 'oversized selection must abort A in-flight read');
assert.strictEqual(errorMsg.style.display, 'block');
assert.strictEqual(label.textContent, 'No file chosen');

readerA.complete('data:application/pdf;base64,QUJDRA==');
assert.strictEqual(sessionStorage.getItem(storageKey), null, 'stale read must not write to sessionStorage');
assert.strictEqual(errorMsg.style.display, 'block', 'stale read must not clobber the error state');
assert.strictEqual(storageWarningMsg.style.display, 'none');
""",
    'empty': r"""
// Replacing an in-flight read with an empty selection (cleared input) must
// invalidate it: the discarded file must not be stored or announced again.
selectFiles([makeFile('a.pdf', 1024)]);
const readerA = readers[0];

selectFiles([]);
assert.strictEqual(readerA.aborted, true, 'empty selection must abort A in-flight read');
assert.strictEqual(label.textContent, 'No file chosen');

readerA.complete('data:application/pdf;base64,QUJDRA==');
assert.strictEqual(sessionStorage.getItem(storageKey), null, 'stale read must not write to sessionStorage');
assert.strictEqual(label.textContent, 'No file chosen', 'stale read must not restore the discarded file name');
assert.strictEqual(errorMsg.style.display, 'none');
assert.strictEqual(storageWarningMsg.style.display, 'none');
""",
    'oversize-2mb': r"""
// Replacing an in-flight read with a >2MB selection (skipped by design) must
// invalidate it without clobbering the storage warning it rendered.
selectFiles([makeFile('a.pdf', 1024)]);
const readerA = readers[0];

selectFiles([makeFile('large.pdf', 3 * 1024 * 1024)]);
assert.strictEqual(readerA.aborted, true, 'oversize selection must abort A in-flight read');
assert.strictEqual(storageWarningMsg.style.display, 'block');

readerA.complete('data:application/pdf;base64,QUJDRA==');
assert.strictEqual(sessionStorage.getItem(storageKey), null, 'stale read must not write to sessionStorage');
assert.strictEqual(storageWarningMsg.style.display, 'block', 'stale read must not clobber the warning state');
""",
}


def run_slides_widget_scenario(scenario):
    node = shutil.which('node')
    if not node:
        pytest.skip('node is not installed')

    subprocess.run([node, '-e', SLIDES_WIDGET_NODE_HARNESS + scenario, str(SLIDES_INPUT_JS)], check=True)


def test_reset_invalidates_inflight_file_read():
    run_slides_widget_scenario(RESET_RACE_SCENARIO)


def test_new_selection_invalidates_previous_inflight_read():
    run_slides_widget_scenario(RESELECTION_RACE_SCENARIO)


@pytest.mark.parametrize('variant', ['oversized', 'empty', 'oversize-2mb'])
def test_replacement_selection_invalidates_inflight_read(variant):
    run_slides_widget_scenario(REPLACEMENT_RACE_SCENARIOS[variant])
