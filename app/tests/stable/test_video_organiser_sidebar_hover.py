import re
from pathlib import Path


APP_DIR = Path(__file__).resolve().parents[2]
ORGANISER_SIDEBAR_VUE = APP_DIR / 'eventyay' / 'webapp' / 'video' / 'src' / 'components' / 'OrganiserSidebar.vue'


def _extract_stylus_section(
    lines: list[str], selector: str, start_index: int = 0, exact_indent: int | None = None
) -> tuple[str, int]:
    for idx in range(start_index, len(lines)):
        line = lines[idx]
        if line.strip() == selector and (exact_indent is None or (len(line) - len(line.lstrip())) == exact_indent):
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
            return '\n'.join(collected), idx
    raise AssertionError(f'Selector {selector!r} not found')


def test_video_organiser_sidebar_event_entry_has_cohesive_hover_styles():
    source = ORGANISER_SIDEBAR_VUE.read_text(encoding='utf-8')
    style_match = re.search(r'<style[^>]*>(.*?)</style>', source, re.DOTALL)
    assert style_match is not None
    lines = style_match.group(1).splitlines()

    context_block, ctx_idx = _extract_stylus_section(lines, '.startpage-sidebar-context', exact_indent=1)
    context_lines = context_block.splitlines()

    hover_block, _ = _extract_stylus_section(context_lines, '&:hover, &:focus')
    assert re.search(
        r'^\t{4}background-color:\s*var\(--color-grey-pale,\s*#eeeeee\)\s*$',
        hover_block,
        re.MULTILINE,
    )
    assert re.search(
        r'^\t{4}color:\s*var\(--color-primary-text-dark,\s*#145a8c\)\s*$',
        hover_block,
        re.MULTILINE,
    )
    assert '.context-meta' not in hover_block

    badge_hover_block, _ = _extract_stylus_section(hover_block.splitlines(), '.context-icon-badge')
    assert re.search(
        r'^\t{5}background-color:\s*var\(--color-primary-text-dark,\s*#145a8c\)\s*$',
        badge_hover_block,
        re.MULTILINE,
    )

    name_block, _ = _extract_stylus_section(lines, '.context-name', start_index=ctx_idx)
    assert re.search(r'^\t+color:\s*inherit\s*$', name_block, re.MULTILINE)
    assert ':hover' not in name_block and ':focus' not in name_block

    meta_block, _ = _extract_stylus_section(lines, '.context-meta', start_index=ctx_idx)
    assert re.search(r'^\t+color:\s*var\(--color-text-lighter,\s*#777777\)\s*$', meta_block, re.MULTILINE)
    assert ':hover' not in meta_block and ':focus' not in meta_block
