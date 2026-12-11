import re
import shutil
import subprocess
from html.parser import HTMLParser
from pathlib import Path

from compressor.offline.django import DjangoParser
from django.conf import settings
from django.template import Context
from django.template.loader import render_to_string
from django.test import override_settings


REPO_APP_DIR = Path(__file__).resolve().parents[2] / 'eventyay'
MDI_DRAG_VERTICAL_PATH = (
    'M9,3H11V5H9V3M13,3H15V5H13V3M9,7H11V9H9V7M13,7H15V9H13V7'
    'M9,11H11V13H9V11M13,11H15V13H13V11M9,15H11V17H9V15M13,15H15V17H13V15'
    'M9,19H11V21H9V19M13,19H15V21H13V19Z'
)
HTML_COMMENT_RE = re.compile(r'<!--.*?-->', re.DOTALL)
CSS_COMMENT_RE = re.compile(r'/\*.*?\*/', re.DOTALL)


class _StylesheetLinkParser(HTMLParser):
    """Collect active <link rel="stylesheet" href="..."> targets outside HTML comments."""

    def __init__(self):
        super().__init__()
        self.hrefs: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() != 'link':
            return
        attr_map = {key.lower(): value or '' for key, value in attrs}
        rel_tokens = attr_map.get('rel', '').lower().split()
        if 'stylesheet' in rel_tokens and attr_map.get('href'):
            self.hrefs.append(attr_map['href'])


def test_drag_handle_default_dragsort_mode():
    html = render_to_string('common/includes/drag_handle.html', {})

    assert '<button' in html
    assert "type='button'" in html
    assert "draggable='true'" in html
    assert "class='dragsort-button dragsort-handle'" in html
    assert "title='Move item'" in html
    assert "aria-label='Move item'" in html
    assert "viewBox='0 0 24 24'" in html
    assert "width='24'" in html
    assert "height='24'" in html
    assert MDI_DRAG_VERTICAL_PATH in html


def test_drag_handle_custom_label_and_title():
    html = render_to_string(
        'common/includes/drag_handle.html',
        {'label': 'Move Alice', 'title': 'Drag to reorder'},
    )

    assert "aria-label='Move Alice'" in html
    assert "title='Drag to reorder'" in html


def test_drag_handle_disabled_state():
    html = render_to_string(
        'common/includes/drag_handle.html',
        {'disabled': True, 'disabled_label': 'Sorting disabled'},
    )

    assert '<span' in html
    assert '<button' not in html
    assert "class='dragsort-handle disabled'" in html
    assert "aria-disabled='true'" in html
    assert "draggable='true'" not in html
    assert "title='Sorting disabled'" in html
    assert "aria-label='Sorting disabled'" in html
    assert MDI_DRAG_VERTICAL_PATH in html


def test_shared_drag_handle_css_matches_video_handle():
    css_text = (REPO_APP_DIR / 'static/common/css/_drag_handle.css').read_text(encoding='utf-8')

    assert 'width: 24px;' in css_text
    assert 'height: 24px;' in css_text
    assert 'user-select: none;' in css_text
    assert 'cursor: row-resize;' in css_text
    assert '.dragsort-handle.disabled' in css_text
    assert 'cursor: auto;' in css_text


@override_settings(COMPRESS_ENABLED=False, COMPRESS_OFFLINE=False)
def test_base_templates_include_shared_drag_handle_css():
    base_templates = (
        'orga/base.html',
        'pretixcontrol/base.html',
        'eventyay_common/base.html',
    )
    parser = DjangoParser(charset='utf-8')
    context = Context(parser.get_init_context(getattr(settings, 'COMPRESS_OFFLINE_CONTEXT', {})))

    for template_name in base_templates:
        template = parser.parse(template_name)
        compress_nodes = [
            node for node in parser.walk_nodes(template, context=context)
            if node.__class__.__name__ == 'CompressorNode'
        ]
        rendered_blocks = '\n'.join(
            node.nodelist.render(context) for node in compress_nodes
        )
        link_parser = _StylesheetLinkParser()
        link_parser.feed(HTML_COMMENT_RE.sub('', rendered_blocks))
        assert any(href.endswith('common/css/_drag_handle.css') for href in link_parser.hrefs), (
            f'{template_name} is missing an active stylesheet link for common/css/_drag_handle.css'
        )


def test_dragsort_assets_preserve_handle_and_set_row_drag_image():
    dragsort_css = CSS_COMMENT_RE.sub(
        '',
        (REPO_APP_DIR / 'static/orga/css/dragsort.css').read_text(encoding='utf-8'),
    )
    assert '.dragging .dragsort-button:not(.dragsort-handle)' in dragsort_css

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
