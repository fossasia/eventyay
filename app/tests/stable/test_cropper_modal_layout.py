import re
from pathlib import Path

from bs4 import BeautifulSoup
from django.conf import settings


STATIC_ROOT = Path(settings.BASE_DIR) / 'static'
TEMPLATES_ROOT = Path(settings.BASE_DIR)

CROPPER_TEMPLATES = (
    TEMPLATES_ROOT / 'eventyay_common' / 'templates' / 'eventyay_common' / 'event' / 'settings.html',
    TEMPLATES_ROOT / 'eventyay_common' / 'templates' / 'eventyay_common' / 'account' / 'general-settings.html',
    TEMPLATES_ROOT / 'eventyay_common' / 'templates' / 'eventyay_common' / 'events' / 'meetup_create.html',
    TEMPLATES_ROOT / 'control' / 'templates' / 'pretixcontrol' / 'item' / 'index.html',
    TEMPLATES_ROOT / 'control' / 'templates' / 'pretixcontrol' / 'organizers' / 'edit.html',
)

CSS_COMMENT_RE = re.compile(r'/\*.*?\*/', re.DOTALL)


def parse_declarations(body: str) -> list[tuple[str, str]]:
    """Parse semicolon-delimited CSS declarations into (property, normalized value) pairs."""
    declarations: list[tuple[str, str]] = []
    for declaration in body.split(';'):
        if ':' not in declaration:
            continue
        prop, value = declaration.split(':', 1)
        declarations.append((prop.strip(), ' '.join(value.split())))
    return declarations


def iter_css_blocks(css_text: str) -> list[tuple[str, str]]:
    """Return top-level (prelude, body) blocks from a stylesheet with comments stripped."""
    stripped = CSS_COMMENT_RE.sub('', css_text)
    blocks: list[tuple[str, str]] = []
    idx = 0
    length = len(stripped)
    while idx < length:
        open_brace = stripped.find('{', idx)
        if open_brace == -1:
            break
        prelude = ' '.join(stripped[idx:open_brace].split())
        depth = 1
        cursor = open_brace + 1
        while cursor < length and depth > 0:
            if stripped[cursor] == '{':
                depth += 1
            elif stripped[cursor] == '}':
                depth -= 1
            cursor += 1
        body = stripped[open_brace + 1 : cursor - 1]
        if prelude:
            blocks.append((prelude, body))
        idx = cursor
    return blocks


def parse_css_rule_blocks(css_text: str) -> dict[str, list[tuple[str, str]]]:
    """Parse top-level CSS rules (excluding @-rule blocks) into selector -> declarations."""
    blocks: dict[str, list[tuple[str, str]]] = {}
    for prelude, body in iter_css_blocks(css_text):
        if not prelude.startswith('@'):
            blocks.setdefault(prelude, []).extend(parse_declarations(body))
    return blocks


def parse_css_media_blocks(css_text: str) -> dict[str, dict[str, list[tuple[str, str]]]]:
    """Parse @media blocks into media prelude -> {selector -> declarations}."""
    media_blocks: dict[str, dict[str, list[tuple[str, str]]]] = {}
    for prelude, body in iter_css_blocks(css_text):
        if prelude.startswith('@media'):
            media_blocks[prelude] = parse_css_rule_blocks(body)
    return media_blocks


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
    rules = parse_css_rule_blocks(css)

    assert ('z-index', '1300') in rules['#cropperModal']
    assert ('z-index', '1290') in rules['body.cropper-modal-open .modal-backdrop']

    dialog_rules = rules['#cropperModal .modal-dialog']
    assert ('margin', '16px auto') in dialog_rules
    assert ('width', 'calc(100% - 32px)') in dialog_rules
    assert ('max-width', '900px') in dialog_rules
    assert ('max-height', 'calc(100vh - 32px)') in dialog_rules
    assert ('max-height', 'calc(100dvh - 32px)') in dialog_rules
    assert ('display', 'flex') in dialog_rules
    assert ('flex-direction', 'column') in dialog_rules

    content_rules = rules['#cropperModal .modal-content']
    assert ('display', 'flex') in content_rules
    assert ('flex-direction', 'column') in content_rules
    assert ('max-height', 'calc(100vh - 32px)') in content_rules
    assert ('max-height', 'calc(100dvh - 32px)') in content_rules
    assert ('overflow', 'hidden') in content_rules

    chrome_rules = rules['#cropperModal .modal-header, #cropperModal .modal-footer']
    assert ('flex-shrink', '0') in chrome_rules

    body_rules = rules['#cropperModal .modal-body']
    assert ('flex', '1 1 auto') in body_rules
    assert ('min-height', '0') in body_rules
    assert ('overflow-y', 'auto') in body_rules

    img_container_rules = rules['#cropperModal .img-container']
    assert not any(prop == 'height' for prop, _ in img_container_rules)
    assert ('max-height', 'clamp(160px, calc(100vh - 220px), 500px)') in img_container_rules
    assert ('max-height', 'clamp(160px, calc(100dvh - 220px), 500px)') in img_container_rules
    assert ('overflow', 'hidden') in img_container_rules
    assert ('display', 'flex') in img_container_rules

    image_rules = rules['#cropperImage']
    assert ('display', 'block') in image_rules
    assert ('width', 'auto') in image_rules
    assert ('height', 'auto') in image_rules
    assert ('max-width', '100%') in image_rules
    assert ('max-height', 'clamp(160px, calc(100vh - 220px), 500px)') in image_rules
    assert ('max-height', 'clamp(160px, calc(100dvh - 220px), 500px)') in image_rules

    short_viewport_rules = parse_css_media_blocks(css)['@media (max-height: 260px)']
    assert ('max-height', 'none') in short_viewport_rules['#cropperModal .modal-dialog, #cropperModal .modal-content']
    assert ('overflow-y', 'visible') in short_viewport_rules['#cropperModal .modal-body']


def test_cropper_script_reparents_modal_to_body_and_tracks_open_state():
    script = (STATIC_ROOT / 'eventyay-common' / 'image_cropper.js').read_text(encoding='utf-8')

    assert 'document.body.appendChild(modalEl)' in script
    assert "document.body.classList.add('cropper-modal-open')" in script
    assert "document.body.classList.remove('cropper-modal-open')" in script
    assert 'shown.bs.modal.cropper' in script
    assert "image.removeAttribute('src')" in script
