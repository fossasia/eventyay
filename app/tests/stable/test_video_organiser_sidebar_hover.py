import re
from pathlib import Path


APP_DIR = Path(__file__).resolve().parents[2]
ORGANISER_SIDEBAR_VUE = APP_DIR / 'eventyay' / 'webapp' / 'video' / 'src' / 'components' / 'OrganiserSidebar.vue'


def _merge_multiline_selectors(lines: list[str]) -> list[str]:
    merged: list[str] = []
    idx = 0
    while idx < len(lines):
        line = lines[idx]
        while line.rstrip().endswith(',') and idx + 1 < len(lines):
            idx += 1
            line = f'{line.rstrip()} {lines[idx].strip()}'
        merged.append(line)
        idx += 1
    return merged


def _extract_stylus_blocks(lines: list[str], selector_pattern: str) -> list[list[str]]:
    """Return indented body line lists for every Stylus block matching selector_pattern."""
    blocks: list[list[str]] = []
    for idx, line in enumerate(lines):
        stripped = line.strip()
        if not stripped or re.match(r'^[a-z-]+\s*:', stripped):
            continue
        if re.search(selector_pattern, stripped):
            base_indent = len(line) - len(line.lstrip())
            body: list[str] = []
            for next_line in lines[idx + 1 :]:
                if not next_line.strip():
                    continue
                if len(next_line) - len(next_line.lstrip()) <= base_indent:
                    break
                body.append(next_line)
            if body:
                blocks.append(body)
    return blocks


def _extract_stylus_block(lines: list[str], selector_pattern: str) -> list[str]:
    blocks = _extract_stylus_blocks(lines, selector_pattern)
    return blocks[0] if blocks else []


def _direct_declarations(lines: list[str]) -> str:
    """Return only top-level property declarations inside a Stylus block."""
    non_empty = [line for line in lines if line.strip()]
    if not non_empty:
        return ''
    min_indent = min(len(line) - len(line.lstrip()) for line in non_empty)
    return '\n'.join(
        line.strip()
        for line in non_empty
        if (len(line) - len(line.lstrip())) == min_indent and re.match(r'^[a-z-]+\s*:', line.strip())
    )


def _hover_child_lines(context_lines: list[str], hover_lines: list[str], child_selector: str) -> list[str]:
    """Find hover/focus styling for a child selector, whether nested or written explicitly."""
    escaped = re.escape(child_selector)
    return _extract_stylus_block(hover_lines, escaped) or _extract_stylus_block(
        context_lines, rf'\.dropdown-toggle:(?:hover|focus).*{escaped}'
    )


def test_video_organiser_sidebar_event_entry_has_cohesive_hover_styles():
    source = ORGANISER_SIDEBAR_VUE.read_text(encoding='utf-8')
    style_match = re.search(r'<style[^>]*>(.*?)</style>', source, re.DOTALL)
    assert style_match is not None
    style_lines = _merge_multiline_selectors(style_match.group(1).splitlines())

    context_blocks = _extract_stylus_blocks(style_lines, r'^\.startpage-sidebar-context$')
    context_lines = next(
        (block for block in context_blocks if _extract_stylus_block(block, r'^\.dropdown-toggle')),
        [],
    )
    assert context_lines

    dropdown_lines = _extract_stylus_block(context_lines, r'^\.dropdown-toggle$')
    hover_lines = _extract_stylus_block(dropdown_lines, r'&:hover.*&:focus|&:focus.*&:hover') or _extract_stylus_block(
        context_lines, r'\.dropdown-toggle:(?:hover|focus).*\.dropdown-toggle:(?:hover|focus)'
    )
    assert hover_lines

    hover_decls = _direct_declarations(hover_lines)
    assert re.search(
        r'^background-color:\s*var\(--color-grey-pale,\s*(?:#eeeeee|#eee)\)\s*$',
        hover_decls,
        re.MULTILINE,
    )
    assert re.search(r'^color:\s*var\(--color-primary-text-dark,\s*#145a8c\)\s*$', hover_decls, re.MULTILINE)

    badge_hover_lines = _hover_child_lines(context_lines, hover_lines, '.context-icon-badge')
    assert re.search(
        r'^background-color:\s*var\(--color-primary-text-dark,\s*#145a8c\)\s*$',
        _direct_declarations(badge_hover_lines),
        re.MULTILINE,
    )

    # Allow either inheriting .dropdown-toggle's hover/focus color or an explicit hover/focus rule on .context-name.
    name_decls = _direct_declarations(_extract_stylus_block(context_lines, r'^\.context-name$'))
    name_hover_lines = _hover_child_lines(context_lines, hover_lines, '.context-name')
    inherits_hover_color = bool(re.search(r'^color:\s*inherit\s*$', name_decls, re.MULTILINE)) and not name_hover_lines
    has_explicit_hover_color = bool(
        re.search(
            r'^color:\s*(?:var\(--color-primary-text-dark(?:,\s*#[0-9a-fA-F]+)?\)|#145a8c)\s*$',
            _direct_declarations(name_hover_lines),
            re.MULTILINE,
        )
    )
    assert inherits_hover_color or has_explicit_hover_color

    meta_decls = _direct_declarations(_extract_stylus_block(context_lines, r'^\.context-meta$'))
    assert re.search(r'^color:\s*var\(--color-text-lighter,\s*(?:#777777|#777)\)\s*$', meta_decls, re.MULTILINE)
    assert not _hover_child_lines(context_lines, hover_lines, '.context-meta')
