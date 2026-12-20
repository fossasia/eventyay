import re
from collections.abc import Callable
from pathlib import Path


APP_DIR = Path(__file__).resolve().parents[2]
ORGANISER_SIDEBAR_VUE = APP_DIR / 'eventyay' / 'webapp' / 'video' / 'src' / 'components' / 'OrganiserSidebar.vue'
ALLOWED_HOVER_COLOR_RE = r'^color:\s*(?:var\(--color-primary-text-dark(?:,\s*#[0-9a-fA-F]+)?\)|#145a8c)\s*$'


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


def _extract_stylus_blocks(lines: list[str], selector_matcher: str | Callable[[str], bool]) -> list[list[str]]:
    """Return indented body line lists for every Stylus block matching selector_matcher."""
    predicate = (
        selector_matcher
        if callable(selector_matcher)
        else (lambda stripped: bool(re.search(selector_matcher, stripped)))
    )
    blocks: list[list[str]] = []
    for idx, line in enumerate(lines):
        stripped = line.strip()
        if not stripped or re.match(r'^[a-z-]+\s*:', stripped):
            continue
        if predicate(stripped):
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


def _extract_stylus_block(lines: list[str], selector_matcher: str | Callable[[str], bool]) -> list[str]:
    blocks = _extract_stylus_blocks(lines, selector_matcher)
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


def _has_hover_and_focus_selectors(selector: str, item_pattern: str) -> bool:
    """Return True if selector is a comma-separated list covering both :hover and :focus."""
    parts = [part.strip() for part in selector.split(',')]
    has_hover = any(re.search(item_pattern.format(pseudo='hover'), part) for part in parts)
    has_focus = any(re.search(item_pattern.format(pseudo='focus'), part) for part in parts)
    return has_hover and has_focus


def _hover_child_lines(context_lines: list[str], hover_lines: list[str], child_selector: str) -> list[str]:
    """Find hover/focus styling for a child selector, whether nested or written explicitly."""
    token = rf'{re.escape(child_selector)}(?![\w-])'
    return _extract_stylus_block(
        hover_lines,
        lambda s: any(re.search(rf'^(?:.*\s+)?{token}$', part.strip()) for part in s.split(',')),
    ) or _extract_stylus_block(
        context_lines,
        lambda s: _has_hover_and_focus_selectors(s, rf'^\.dropdown-toggle:{{pseudo}}(?![\w-])\s+(?:.*\s+)?{token}$'),
    )


def _all_hover_blocks(
    context_lines: list[str],
    hover_lines: list[str],
    child_lines: list[str],
    child_selector: str,
) -> list[list[str]]:
    """Collect any hover/focus blocks targeting child_selector, locally or via dropdown/context rules."""
    token = rf'{re.escape(child_selector)}(?![\w-])'
    return (
        _extract_stylus_blocks(child_lines, r':(?:hover|focus)(?![\w-])')
        + _extract_stylus_blocks(hover_lines, rf'(?:^|\s){token}')
        + _extract_stylus_blocks(context_lines, rf'(?:^{token}.*:(?:hover|focus)|:(?:hover|focus).*{token})')
    )


def test_video_organiser_sidebar_event_entry_has_cohesive_hover_styles():
    source = ORGANISER_SIDEBAR_VUE.read_text(encoding='utf-8')
    style_match = re.search(r'<style[^>]*>(.*?)</style>', source, re.DOTALL)
    assert style_match is not None
    style_lines = _merge_multiline_selectors(style_match.group(1).splitlines())

    context_blocks = _extract_stylus_blocks(style_lines, r'^\.startpage-sidebar-context(?![\w-])$')
    context_lines = next(
        (block for block in context_blocks if _extract_stylus_block(block, r'^\.dropdown-toggle(?![\w-])$')),
        [],
    )
    assert context_lines

    dropdown_lines = _extract_stylus_block(context_lines, r'^\.dropdown-toggle(?![\w-])$')
    hover_lines = _extract_stylus_block(
        dropdown_lines,
        lambda s: _has_hover_and_focus_selectors(s, r'^&:{pseudo}(?![\w-])$'),
    ) or _extract_stylus_block(
        context_lines,
        lambda s: _has_hover_and_focus_selectors(s, r'^\.dropdown-toggle:{pseudo}(?![\w-])$'),
    )
    assert hover_lines

    hover_decls = _direct_declarations(hover_lines)
    assert re.search(
        r'^background-color:\s*var\(--color-grey-pale,\s*(?:#eeeeee|#eee)\)\s*$',
        hover_decls,
        re.MULTILINE,
    )
    assert re.search(ALLOWED_HOVER_COLOR_RE, hover_decls, re.MULTILINE)

    badge_hover_lines = _hover_child_lines(context_lines, hover_lines, '.context-icon-badge')
    assert re.search(
        r'^background-color:\s*var\(--color-primary-text-dark,\s*#145a8c\)\s*$',
        _direct_declarations(badge_hover_lines),
        re.MULTILINE,
    )

    # Allow either inheriting .dropdown-toggle's hover/focus color or an explicit hover/focus rule on .context-name.
    name_lines = _extract_stylus_block(context_lines, r'^\.context-name(?![\w-])$')
    name_decls = _direct_declarations(name_lines)
    name_hover_lines = _hover_child_lines(context_lines, hover_lines, '.context-name')
    for block in _all_hover_blocks(context_lines, hover_lines, name_lines, '.context-name'):
        block_decls = _direct_declarations(block)
        if re.search(r'^color\s*:', block_decls, re.MULTILINE):
            assert re.search(ALLOWED_HOVER_COLOR_RE, block_decls, re.MULTILINE)

    inherits_hover_color = bool(re.search(r'^color:\s*inherit\s*$', name_decls, re.MULTILINE)) and not name_hover_lines
    has_explicit_hover_color = bool(
        re.search(ALLOWED_HOVER_COLOR_RE, _direct_declarations(name_hover_lines), re.MULTILINE)
    )
    assert inherits_hover_color or has_explicit_hover_color

    meta_lines = _extract_stylus_block(context_lines, r'^\.context-meta(?![\w-])$')
    meta_decls = _direct_declarations(meta_lines)
    assert re.search(r'^color:\s*var\(--color-text-lighter,\s*(?:#777777|#777)\)\s*$', meta_decls, re.MULTILINE)
    meta_hover_blocks = _all_hover_blocks(context_lines, hover_lines, meta_lines, '.context-meta')
    assert not any(re.search(r'^color\s*:', _direct_declarations(b), re.MULTILINE) for b in meta_hover_blocks)
