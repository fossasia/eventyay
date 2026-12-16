from pathlib import Path

from bs4 import BeautifulSoup
from django.conf import settings


STATIC_ROOT = Path(settings.BASE_DIR) / 'static'
TEMPLATES_ROOT = Path(settings.BASE_DIR)

CROPPER_TEMPLATES = [
    TEMPLATES_ROOT / 'eventyay_common' / 'templates' / 'eventyay_common' / 'event' / 'settings.html',
    TEMPLATES_ROOT / 'eventyay_common' / 'templates' / 'eventyay_common' / 'account' / 'general-settings.html',
    TEMPLATES_ROOT / 'eventyay_common' / 'templates' / 'eventyay_common' / 'events' / 'meetup_create.html',
    TEMPLATES_ROOT / 'control' / 'templates' / 'pretixcontrol' / 'item' / 'index.html',
    TEMPLATES_ROOT / 'control' / 'templates' / 'pretixcontrol' / 'organizers' / 'edit.html',
]


def test_cropper_templates_avoid_inline_layout_overrides():
    for template_path in CROPPER_TEMPLATES:
        content = template_path.read_text(encoding='utf-8')
        soup = BeautifulSoup(content, 'html.parser')
        modal = soup.select_one('#cropperModal')
        assert modal is not None, f'Expected #cropperModal in {template_path}'
        assert not modal.has_attr('style'), f'Unexpected inline style on #cropperModal in {template_path}'

        dialog = modal.select_one('.modal-dialog')
        assert dialog is not None, f'Expected .modal-dialog in {template_path}'
        assert not dialog.has_attr('style'), f'Unexpected inline style on .modal-dialog in {template_path}'

        img_container = modal.select_one('.img-container')
        assert img_container is not None, f'Expected .img-container in {template_path}'
        assert not img_container.has_attr('style'), f'Unexpected inline style on .img-container in {template_path}'

        cropper_image = modal.select_one('#cropperImage')
        assert cropper_image is not None, f'Expected #cropperImage in {template_path}'
        assert not cropper_image.has_attr('style'), f'Unexpected inline style on #cropperImage in {template_path}'

        assert 'image_cropper.js' in content, f'Expected image_cropper.js in {template_path}'


def test_cropper_modal_css_is_viewport_responsive_and_above_sidebar():
    css = (STATIC_ROOT / 'eventyay-common' / 'css' / 'settings.css').read_text(encoding='utf-8')

    assert 'z-index: 1300;' in css
    assert 'body.cropper-modal-open .modal-backdrop' in css
    assert 'z-index: 1290;' in css
    assert 'max-height: calc(100vh - 32px);' in css
    assert 'max-height: calc(100dvh - 32px);' in css
    assert 'flex-shrink: 0;' in css
    assert 'overflow-y: auto;' in css
    assert 'clamp(160px, calc(100dvh - 220px), 500px)' in css


def test_cropper_script_reparents_modal_to_body_and_tracks_open_state():
    script = (STATIC_ROOT / 'eventyay-common' / 'image_cropper.js').read_text(encoding='utf-8')

    assert 'document.body.appendChild(modalEl)' in script
    assert "document.body.classList.add('cropper-modal-open')" in script
    assert "document.body.classList.remove('cropper-modal-open')" in script
    assert 'shown.bs.modal.cropper' in script
    assert "image.removeAttribute('src')" in script
