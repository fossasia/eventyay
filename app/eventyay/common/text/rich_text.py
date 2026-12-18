"""Helpers for rich-text / HTML field content."""

from __future__ import annotations

import html
import re
from html.parser import HTMLParser

from django.utils.html import strip_tags


# Zero-width / format characters that look empty but survive str.strip().
_INVISIBLE_CHARS_RE = re.compile('[\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff\u00ad]')
# Block tags produced by the rich-text editor, which always wraps content in them.
_RICH_TEXT_TAG_RE = re.compile(
    r'</?(?:p|br|hr|div|h[1-6]|ul|ol|li|blockquote|pre|table|thead|tbody|tr|td|th)(?:\s[^<>]*)?/?>',
    re.IGNORECASE,
)
# Inline HTML tags recognized only when paired with a closing tag, so prose mentioning e.g. <a> stays untouched.
_INLINE_OPEN_TAG_RE = re.compile(
    r'<(a|abbr|acronym|b|code|del|em|i|mark|s|small|span|strong|sub|sup|u|script|style)(?:\s[^<>]*)?>',
    re.IGNORECASE,
)
_FENCE_OPEN_RE = re.compile(r'^ {0,3}(`{3,}|~{3,})(.*)$')
_FENCE_CLOSE_RE = re.compile(r'^ {0,3}(`{3,}|~{3,})[ \t]*$')
_BACKTICK_RUN_RE = re.compile(r'`+')
_BOUNDARY_TOKEN_RE = re.compile(
    r'\n\n|<(/?)(p|div|h[1-6]|ul|ol|li|blockquote|pre|table|thead|tbody|tr|td|th)(?:\s[^<>]*)?>',
    re.IGNORECASE,
)
_LIST_LINE_RE = re.compile(r'\s*(?:- |\d+\. )')
_LIST_MARKER_SPACING_RE = re.compile(r'^(\s*(?:- |\d+\. ))\s+')
_WHITESPACE_RE = re.compile(r'\s+')
_EXTRA_BLANK_LINES_RE = re.compile(r'\n{3,}')
# Private-use characters that mark preformatted text, whose indentation must be kept.
PRE_START = '\ue000'
PRE_END = '\ue001'
BLOCK_TAGS = {'p', 'div', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'blockquote', 'pre', 'table'}
LIST_TAGS = {'ul', 'ol'}
SKIPPED_TAGS = {'script', 'style'}


def is_empty_rich_text(value) -> bool:
    """Return True when value is empty or only whitespace / empty HTML tags."""
    if value is None:
        return True
    text = html.unescape(strip_tags(str(value)))
    text = _INVISIBLE_CHARS_RE.sub('', text).replace('\xa0', ' ').strip()
    return not text


class PlainTextHTMLParser(HTMLParser):
    """Collect the text of rich-text HTML, keeping paragraphs, line breaks, lists and link targets."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.lists = []
        self.link_href = None
        self.link_start = 0
        self.pre_depth = 0
        self.skip_depth = 0

    def handle_starttag(self, tag, attrs):
        if tag in BLOCK_TAGS:
            if not self.lists:
                self.parts.append('\n\n')
            else:
                # A list item may hold several blocks; put each one after the first on a new line.
                item_text = ''.join(self.parts[self.lists[-1]['item_start'] :])
                if item_text.strip() and not item_text.endswith('\n'):
                    self.parts.append('\n')
        if tag in SKIPPED_TAGS:
            self.skip_depth += 1
        elif tag == 'br':
            self.parts.append('\n')
        elif tag == 'hr':
            self.parts.append('\n\n')
        elif tag in LIST_TAGS:
            if not self.lists:
                self.parts.append('\n\n')
            start = dict(attrs).get('start') if tag == 'ol' else None
            try:
                count = int(start) - 1
            except (TypeError, ValueError):
                count = 0
            self.lists.append({'ordered': tag == 'ol', 'count': count, 'item_start': len(self.parts)})
        elif tag == 'li':
            if not self.lists:
                self.lists.append({'ordered': False, 'count': 0, 'item_start': len(self.parts)})
            current = self.lists[-1]
            current['count'] += 1
            marker = f'{current["count"]}. ' if current['ordered'] else '- '
            self.parts.append('\n' + '  ' * (len(self.lists) - 1) + marker)
            current['item_start'] = len(self.parts)
        elif tag == 'a':
            self.link_href = dict(attrs).get('href')
            self.link_start = len(self.parts)
        elif tag == 'pre':
            self.pre_depth += 1
            self.parts.append(PRE_START)

    def handle_endtag(self, tag):
        if tag in SKIPPED_TAGS:
            if self.skip_depth:
                self.skip_depth -= 1
            return
        if tag == 'pre' and self.pre_depth:
            self.pre_depth -= 1
            self.parts.append(PRE_END)
        if tag in BLOCK_TAGS and not self.lists:
            self.parts.append('\n\n')
        elif tag == 'tr':
            self.parts.append('\n')
        elif tag in ('td', 'th'):
            self.parts.append(' ')
        elif tag in LIST_TAGS and self.lists:
            self.lists.pop()
            if not self.lists:
                self.parts.append('\n\n')
        elif tag == 'a' and self.link_href:
            label = ''.join(self.parts[self.link_start :]).strip()
            if self.link_href not in label:
                self.parts.append(f' ({self.link_href})')
            self.link_href = None

    def handle_data(self, data):
        if self.skip_depth:
            return
        if not self.pre_depth:
            data = _WHITESPACE_RE.sub(' ', data)
        self.parts.append(data)


def find_fenced_code_ranges(value: str) -> list[tuple[int, int]]:
    """Return character ranges of Markdown fenced code blocks in linear time."""
    if '```' not in value and '~~~' not in value:
        return []
    ranges: list[tuple[int, int]] = []
    open_fence: tuple[str, int, int] | None = None
    offset = 0
    for line in value.splitlines(keepends=True):
        stripped = line.rstrip('\r\n')
        line_end = offset + len(line)
        if open_fence is None:
            match = _FENCE_OPEN_RE.match(stripped)
            if match:
                fence, info = match.groups()
                if not (fence[0] == '`' and '`' in info):
                    open_fence = (fence[0], len(fence), offset)
        else:
            match = _FENCE_CLOSE_RE.match(stripped)
            if match:
                fence = match.group(1)
                if fence[0] == open_fence[0] and len(fence) >= open_fence[1]:
                    ranges.append((open_fence[2], offset + len(stripped)))
                    open_fence = None
        offset = line_end
    return ranges


def compute_backtick_scopes(
    value: str, seg_start: int, seg_end: int, runs: list[tuple[int, int]]
) -> list[tuple[int, int]]:
    """Assign a (paragraph_id, block_node_id) scope to each backtick run in linear time."""
    scopes: list[tuple[int, int]] = []
    para_id = 0
    stack: list[tuple[str, int]] = []
    open_counts: dict[str, int] = {}
    current_node = 0
    next_node_id = 1
    run_idx = 0
    num_runs = len(runs)

    for match in _BOUNDARY_TOKEN_RE.finditer(value, seg_start, seg_end):
        boundary_pos = match.start()
        while run_idx < num_runs and runs[run_idx][0] < boundary_pos:
            scopes.append((para_id, current_node))
            run_idx += 1
        if run_idx == num_runs:
            return scopes
        token = match.group(0)
        if token == '\n\n':
            para_id += 1
            continue
        if token.endswith('/>'):
            continue
        is_closing = bool(match.group(1))
        tag = match.group(2).lower()
        if not is_closing:
            stack.append((tag, current_node))
            open_counts[tag] = open_counts.get(tag, 0) + 1
            current_node = next_node_id
            next_node_id += 1
        elif open_counts.get(tag, 0) > 0:
            matched_pos = next(i for i in range(len(stack) - 1, -1, -1) if stack[i][0] == tag)
            _, current_node = stack[matched_pos]
            for popped_tag, _ in stack[matched_pos:]:
                open_counts[popped_tag] -= 1
            del stack[matched_pos:]
        else:
            para_id += 1

    while run_idx < num_runs:
        scopes.append((para_id, current_node))
        run_idx += 1
    return scopes


def find_inline_code_ranges_in_segment(value: str, seg_start: int, seg_end: int) -> list[tuple[int, int]]:
    """Return character ranges of matched inline backtick code spans in a non-fenced segment."""
    if '`' not in value[seg_start:seg_end]:
        return []
    runs = [(m.start(), m.end()) for m in _BACKTICK_RUN_RE.finditer(value, seg_start, seg_end)]
    if len(runs) < 2:
        return []
    scopes = compute_backtick_scopes(value, seg_start, seg_end, runs)
    by_key: dict[tuple[int, tuple[int, int]], list[int]] = {}
    for idx, ((start, end), scope_id) in enumerate(zip(runs, scopes, strict=True)):
        by_key.setdefault((end - start, scope_id), []).append(idx)
    next_cursor = dict.fromkeys(by_key, 0)
    ranges: list[tuple[int, int]] = []
    idx = 0
    while idx < len(runs):
        start, end = runs[idx]
        key = (end - start, scopes[idx])
        positions = by_key[key]
        cursor = next_cursor[key]
        while cursor < len(positions) and positions[cursor] <= idx:
            cursor += 1
        next_cursor[key] = cursor
        if cursor < len(positions):
            close_idx = positions[cursor]
            ranges.append((start, runs[close_idx][1]))
            next_cursor[key] = cursor + 1
            idx = close_idx + 1
            continue
        idx += 1
    return ranges


def find_markdown_code_ranges(value: str) -> list[tuple[int, int]]:
    """Return sorted, non-overlapping ranges of Markdown fenced blocks and inline code spans."""
    fenced_ranges = find_fenced_code_ranges(value)
    if '`' not in value:
        return fenced_ranges
    all_ranges: list[tuple[int, int]] = []
    pos = 0
    for f_start, f_end in fenced_ranges:
        all_ranges.extend(find_inline_code_ranges_in_segment(value, pos, f_start))
        all_ranges.append((f_start, f_end))
        pos = f_end
    all_ranges.extend(find_inline_code_ranges_in_segment(value, pos, len(value)))
    return all_ranges


def protect_markdown_code(value: str) -> tuple[str, dict[str, str], re.Pattern[str] | None]:
    """Replace Markdown code regions with unique placeholders so HTML parsing leaves them untouched."""
    ranges = find_markdown_code_ranges(value)
    if not ranges:
        return value, {}, None
    decoded = html.unescape(value)
    marker = '\ue002'
    while marker in value or marker in decoded:
        marker += '\ue002'
    end_marker = '\ue003'
    while end_marker in value or end_marker in decoded:
        end_marker += '\ue003'
    replacements: dict[str, str] = {}
    parts: list[str] = []
    pos = 0
    for idx, (start, end) in enumerate(ranges):
        token = f'{marker}{idx}{end_marker}'
        replacements[token] = value[start:end]
        parts.append(value[pos:start])
        parts.append(token)
        pos = end
    parts.append(value[pos:])
    restore_re = re.compile(rf'{re.escape(marker)}\d+{re.escape(end_marker)}')
    return ''.join(parts), replacements, restore_re


def has_html_markup(value: str) -> bool:
    """Return True when value contains block HTML tags or paired inline HTML tags."""
    if _RICH_TEXT_TAG_RE.search(value):
        return True
    checked_tags: set[str] = set()
    for match in _INLINE_OPEN_TAG_RE.finditer(value):
        tag = match.group(1).lower()
        if tag in checked_tags:
            continue
        checked_tags.add(tag)
        if re.search(rf'</{tag}\s*>', value[match.end() :], re.IGNORECASE):
            return True
    return False


def has_rich_text_markup(value: str) -> bool:
    """Return True when value contains block or paired inline HTML outside Markdown code."""
    protected, _, _ = protect_markdown_code(value)
    return has_html_markup(protected)


def rich_text_to_plain_text(value) -> str:
    """Convert rich-text HTML to plain text, keeping paragraphs, line breaks, lists and link targets.

    Used where HTML cannot be rendered, such as iCal descriptions. Values without rich-text
    markup (plain text or Markdown) are returned unchanged.
    """
    if value is None:
        return ''
    value = str(value)
    protected, code_tokens, restore_re = protect_markdown_code(value)
    if not has_html_markup(protected):
        return value
    parser = PlainTextHTMLParser()
    parser.feed(protected)
    parser.close()
    text = ''.join(parser.parts).replace('\xa0', ' ')
    lines = []
    in_pre = False
    for raw_line in text.splitlines():
        keep_indent = in_pre or PRE_START in raw_line
        in_pre = keep_indent and PRE_END not in raw_line
        line = raw_line.replace(PRE_START, '').replace(PRE_END, '')
        if keep_indent:
            lines.append(line.rstrip())
        elif _LIST_LINE_RE.match(line):
            lines.append(_LIST_MARKER_SPACING_RE.sub(r'\1', line.rstrip()))
        else:
            lines.append(line.strip())
    result = _EXTRA_BLANK_LINES_RE.sub('\n\n', '\n'.join(lines)).strip()
    if restore_re is not None:
        result = restore_re.sub(lambda match: code_tokens.get(match.group(0), match.group(0)), result)
    return result
