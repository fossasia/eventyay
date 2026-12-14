import re
from pathlib import Path


APP_DIR = Path(__file__).resolve().parents[2]
VIDEO_SRC_DIR = APP_DIR / 'eventyay' / 'webapp' / 'video' / 'src'
ADMIN_ROOMS_VUE = VIDEO_SRC_DIR / 'views' / 'admin' / 'rooms' / 'index.vue'
PROVIDER_DROPDOWN_VUE = VIDEO_SRC_DIR / 'components' / 'VideoProviderDropdown.vue'
MENU_DROPDOWN_VUE = VIDEO_SRC_DIR / 'components' / 'MenuDropdown.vue'


def _extract_block(source: str, tag: str) -> str:
    match = re.search(rf'<{tag}[^>]*>(.*?)</{tag}>', source, re.DOTALL)
    assert match is not None, f'Expected <{tag}> block'
    return match.group(1)


def _extract_stylus_section(style_block: str, selector: str) -> str:
    lines = style_block.splitlines()
    for idx, line in enumerate(lines):
        if line.strip() == selector:
            base_indent = len(line) - len(line.lstrip())
            collected = []
            for next_line in lines[idx + 1 :]:
                stripped = next_line.strip()
                if not stripped:
                    continue
                indent = len(next_line) - len(next_line.lstrip())
                if indent <= base_indent:
                    break
                collected.append(next_line)
            return '\n'.join(collected)
    raise AssertionError(f'Selector {selector!r} not found')


def test_admin_rooms_dropdowns_use_fixed_strategy_and_non_clipping_overflow():
    source = ADMIN_ROOMS_VUE.read_text(encoding='utf-8')
    template = _extract_block(source, 'template')
    style = _extract_block(source, 'style')

    for dropdown_class in ('create-room-mobile', 'create-room-desktop'):
        match = re.search(
            rf'VideoProviderDropdown\.{dropdown_class}\((.*?)\n\t+\)',
            template,
            re.DOTALL,
        )
        assert match is not None, f'Missing VideoProviderDropdown.{dropdown_class}'
        assert 'strategy="fixed"' in match.group(1)

    rooms_style = _extract_stylus_section(style, '.c-admin-rooms')
    assert re.search(r'^\toverflow-x:\s*clip\s*$', rooms_style, re.MULTILINE)
    assert 'overflow-x: hidden' not in rooms_style
    assert not re.search(r'^\toverflow-y:\s*(auto|hidden|scroll)\b', rooms_style, re.MULTILINE)


def test_video_provider_dropdown_scrolls_internally_and_forwards_strategy():
    provider_source = PROVIDER_DROPDOWN_VUE.read_text(encoding='utf-8')
    provider_template = _extract_block(provider_source, 'template')
    provider_style = _extract_block(provider_source, 'style')

    assert ':strategy="strategy"' in provider_template

    menu_style = _extract_stylus_section(provider_style, '.provider-menu')
    assert re.search(r'max-height:\s*50vh\b', menu_style)
    assert re.search(r'overflow-y:\s*auto\b', menu_style)

    option_style = _extract_stylus_section(provider_style, '.provider-option')
    assert re.search(r'flex:\s*none\b', option_style)

    menu_source = MENU_DROPDOWN_VUE.read_text(encoding='utf-8')
    assert 'strategy: this.strategy' in menu_source
