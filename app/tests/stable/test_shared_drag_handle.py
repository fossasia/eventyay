from pathlib import Path

from django.template.loader import render_to_string


REPO_APP_DIR = Path(__file__).resolve().parents[2] / 'eventyay'
MDI_DRAG_VERTICAL_PATH = (
    'M9,3H11V5H9V3M13,3H15V5H13V3M9,7H11V9H9V7M13,7H15V9H13V7'
    'M9,11H11V13H9V11M13,11H15V13H13V11M9,15H11V17H9V15M13,15H15V17H13V15'
    'M9,19H11V21H9V19M13,19H15V21H13V19Z'
)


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


def test_drag_handle_dnd_mode():
    html = render_to_string(
        'common/includes/drag_handle.html',
        {'mode': 'dnd', 'label': 'Move question'},
    )

    assert '<button' in html
    assert "class='dragsort-handle dnd-sort-handle'" in html
    assert "draggable='true'" not in html
    assert "aria-label='Move question'" in html
    assert MDI_DRAG_VERTICAL_PATH in html

    decorative_html = render_to_string(
        'common/includes/drag_handle.html',
        {'mode': 'dnd', 'aria_hidden': True},
    )
    assert '<span' in decorative_html
    assert "class='dragsort-handle dnd-sort-handle'" in decorative_html
    assert "aria-hidden='true'" in decorative_html


def test_drag_handle_sortable_mode():
    html = render_to_string(
        'common/includes/drag_handle.html',
        {'mode': 'sortable', 'label': 'Reorder group'},
    )

    assert '<button' in html
    assert "class='dragsort-handle'" in html
    assert 'dragsort-button' not in html
    assert "draggable='true'" not in html
    assert "aria-label='Reorder group'" in html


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


def test_base_templates_include_shared_drag_handle_css():
    base_templates = (
        REPO_APP_DIR / 'orga/templates/orga/base.html',
        REPO_APP_DIR / 'control/templates/pretixcontrol/base.html',
        REPO_APP_DIR / 'eventyay_common/templates/eventyay_common/base.html',
    )
    for template_path in base_templates:
        assert 'common/css/_drag_handle.css' in template_path.read_text(encoding='utf-8')


def test_dragsort_assets_preserve_handle_and_set_row_drag_image():
    dragsort_css = (REPO_APP_DIR / 'static/orga/css/dragsort.css').read_text(encoding='utf-8')
    dragsort_js = (REPO_APP_DIR / 'static/orga/js/dragsort.js').read_text(encoding='utf-8')

    assert '.dragging .dragsort-button:not(.dragsort-handle)' in dragsort_css
    assert 'handle.classList.contains("dragsort-handle")' in dragsort_js
    assert 'evt.dataTransfer.setDragImage' in dragsort_js
