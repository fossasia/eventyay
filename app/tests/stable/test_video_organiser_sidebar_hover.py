import re
from collections.abc import Callable
from pathlib import Path


APP_DIR = Path(__file__).resolve().parents[2]
ORGANISER_SIDEBAR_VUE = APP_DIR / 'eventyay' / 'webapp' / 'video' / 'src' / 'components' / 'OrganiserSidebar.vue'
ALLOWED_HOVER_COLOR_RE = r'^color:\s*(?:var\(--color-primary-text-dark(?:,\s*#[0-9a-fA-F]+)?\)|#145a8c)\s*$'
STATE_PSEUDO_RE = r':(?:hover|focus(?:-visible|-within)?)(?![\w-])'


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


def _extract_stylus_blocks(
    lines: list[str],
    selector_matcher: str | Callable[[str], bool],
    *,
    direct_only: bool = False,
) -> list[list[str]]:
    """Return body line lists for Stylus blocks matching selector_matcher."""
    non_empty = [line for line in lines if line.strip()]
    if not non_empty:
        return []
    target_indent = min(len(line) - len(line.lstrip()) for line in non_empty) if direct_only else None
    predicate = (
        selector_matcher
        if callable(selector_matcher)
        else (lambda stripped: bool(re.search(selector_matcher, stripped)))
    )
    blocks: list[list[str]] = []
    for idx, line in enumerate(lines):
        stripped = line.strip()
        if not stripped or stripped.startswith(('//', '/*')) or re.match(r'^[a-z-]+\s*:', stripped):
            continue
        base_indent = len(line) - len(line.lstrip())
        if target_indent is not None and base_indent != target_indent:
            continue
        if predicate(stripped):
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


def _extract_stylus_block(
    lines: list[str],
    selector_matcher: str | Callable[[str], bool],
    *,
    direct_only: bool = False,
) -> list[str]:
    blocks = _extract_stylus_blocks(lines, selector_matcher, direct_only=direct_only)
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


def _has_hover_and_focus_selectors(selector: str, part_matcher: Callable[[str, str], bool]) -> bool:
    """Return True if selector is a comma-separated list covering both :hover and :focus."""
    parts = [part.strip() for part in selector.split(',')]
    return any(part_matcher(part, 'hover') for part in parts) and any(part_matcher(part, 'focus') for part in parts)


def _unconditional_child_pattern(token: str, *, allow_indicator: bool = False) -> str:
    ancestor = r'(?:\.context-indicator(?:\s*>\s*|\s+))?' if allow_indicator else ''
    return rf'(?:&(?:\s*>\s*|\s+)|>\s*)?{ancestor}{token}'


def _is_unconditional_child(part: str, token: str, *, allow_indicator: bool = False) -> bool:
    return bool(re.fullmatch(_unconditional_child_pattern(token, allow_indicator=allow_indicator), part))


def _matches_flat_dropdown_child(part: str, pseudo: str, token: str, *, allow_indicator: bool = False) -> bool:
    ancestor = r'(?:\.context-indicator(?:\s*>\s*|\s+))?' if allow_indicator else ''
    return bool(re.fullmatch(rf'\.dropdown-toggle:{pseudo}(?![\w-])(?:\s*>\s*|\s+){ancestor}{token}', part))


def _hover_child_lines(
    context_lines: list[str],
    hover_lines: list[str],
    child_selector: str,
    *,
    allow_indicator: bool = False,
) -> list[str]:
    """Find unconditional hover/focus styling directly inside the combined hover/focus rule."""
    token = rf'{re.escape(child_selector)}(?![\w-])'
    direct_match = _extract_stylus_block(
        hover_lines,
        lambda s: any(
            _is_unconditional_child(part.strip(), token, allow_indicator=allow_indicator) for part in s.split(',')
        ),
        direct_only=True,
    )
    if direct_match:
        return direct_match
    if allow_indicator:
        for indicator_block in _extract_stylus_blocks(
            hover_lines,
            lambda s: any(
                _is_unconditional_child(part.strip(), r'\.context-indicator(?![\w-])') for part in s.split(',')
            ),
            direct_only=True,
        ):
            nested = _extract_stylus_block(
                indicator_block,
                lambda s: any(_is_unconditional_child(part.strip(), token) for part in s.split(',')),
                direct_only=True,
            )
            if nested:
                return nested
    return _extract_stylus_block(
        context_lines,
        lambda s: _has_hover_and_focus_selectors(
            s,
            lambda part, pseudo: _matches_flat_dropdown_child(part, pseudo, token, allow_indicator=allow_indicator),
        ),
        direct_only=True,
    )


def _all_state_blocks_for_child(
    context_lines: list[str],
    dropdown_state_blocks: list[list[str]],
    child_selector: str,
) -> list[list[str]]:
    """Collect any hover/focus/focus-visible blocks targeting child_selector across local and dropdown rules."""
    token = rf'{re.escape(child_selector)}(?![\w-])'
    child_blocks = _extract_stylus_blocks(context_lines, rf'^{token}$')
    blocks = [block for child in child_blocks for block in _extract_stylus_blocks(child, STATE_PSEUDO_RE)]
    for state_block in dropdown_state_blocks:
        blocks.extend(_extract_stylus_blocks(state_block, rf'(?:^|[\s>,]){token}'))
    blocks.extend(
        _extract_stylus_blocks(
            context_lines,
            rf'(?:(?:^|[\s>,]){token}.*{STATE_PSEUDO_RE}|{STATE_PSEUDO_RE}.*(?:^|[\s>,]){token})',
        )
    )
    return blocks


def test_video_organiser_sidebar_event_entry_has_cohesive_hover_styles():
    source = ORGANISER_SIDEBAR_VUE.read_text(encoding='utf-8')
    style_match = re.search(r'<style[^>]*>(.*?)</style>', source, re.DOTALL)
    assert style_match is not None
    style_lines = _merge_multiline_selectors(style_match.group(1).splitlines())

    sidebar_lines = _extract_stylus_block(style_lines, r'^\.c-organiser-sidebar(?![\w-])$', direct_only=True)
    context_blocks = _extract_stylus_blocks(sidebar_lines, r'^\.startpage-sidebar-context(?![\w-])$', direct_only=True)
    context_lines = next(
        (
            block
            for block in context_blocks
            if _extract_stylus_block(block, r'^\.dropdown-toggle(?![\w-])$', direct_only=True)
        ),
        [],
    )
    assert context_lines

    all_dropdown_blocks = _extract_stylus_blocks(context_lines, r'^\.dropdown-toggle(?![\w-])$', direct_only=True)
    hover_lines = next(
        (
            block
            for dropdown in all_dropdown_blocks
            for block in _extract_stylus_blocks(
                dropdown,
                lambda s: _has_hover_and_focus_selectors(
                    s, lambda part, pseudo: bool(re.search(rf'^&:{pseudo}(?![\w-])$', part))
                ),
                direct_only=True,
            )
        ),
        [],
    ) or _extract_stylus_block(
        context_lines,
        lambda s: _has_hover_and_focus_selectors(
            s, lambda part, pseudo: bool(re.search(rf'^\.dropdown-toggle:{pseudo}(?![\w-])$', part))
        ),
        direct_only=True,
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

    dropdown_state_blocks = [
        block for dropdown in all_dropdown_blocks for block in _extract_stylus_blocks(dropdown, STATE_PSEUDO_RE)
    ] + _extract_stylus_blocks(context_lines, rf'\.dropdown-toggle{STATE_PSEUDO_RE}')

    # Allow either inheriting .dropdown-toggle's hover/focus color or an explicit hover/focus rule on .context-name.
    name_decls = _direct_declarations(
        _extract_stylus_block(context_lines, r'^\.context-name(?![\w-])$', direct_only=True)
    )
    name_hover_lines = _hover_child_lines(context_lines, hover_lines, '.context-name', allow_indicator=True)
    for block in _all_state_blocks_for_child(context_lines, dropdown_state_blocks, '.context-name'):
        block_decls = _direct_declarations(block)
        if re.search(r'^color\s*:', block_decls, re.MULTILINE):
            assert re.search(ALLOWED_HOVER_COLOR_RE, block_decls, re.MULTILINE)

    inherits_hover_color = bool(re.search(r'^color:\s*inherit\s*$', name_decls, re.MULTILINE)) and not name_hover_lines
    has_explicit_hover_color = bool(
        re.search(ALLOWED_HOVER_COLOR_RE, _direct_declarations(name_hover_lines), re.MULTILINE)
    )
    assert inherits_hover_color or has_explicit_hover_color

    meta_decls = _direct_declarations(
        _extract_stylus_block(context_lines, r'^\.context-meta(?![\w-])$', direct_only=True)
    )
    assert re.search(r'^color:\s*var\(--color-text-lighter,\s*(?:#777777|#777)\)\s*$', meta_decls, re.MULTILINE)
    meta_state_blocks = _all_state_blocks_for_child(context_lines, dropdown_state_blocks, '.context-meta')
    assert not any(re.search(r'^color\s*:', _direct_declarations(b), re.MULTILINE) for b in meta_state_blocks)
