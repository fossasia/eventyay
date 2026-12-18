"""Helpers for rich-text / HTML field content."""

from __future__ import annotations

import html
import re
from collections import deque
from html.parser import HTMLParser

from django.utils.html import strip_tags


# Zero-width / format characters that look empty but survive str.strip().
_INVISIBLE_CHARS_RE = re.compile(
    '[\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff\u00ad]'
)
# Block and void tags produced by the rich-text editor.
_RICH_TEXT_TAG_RE = re.compile(
    r'</?(?:p|br|hr|div|h[1-6]|ul|ol|li|blockquote|pre|table|thead|tbody|tr|td|th)(?:\s[^<>]*)?/?>',
    re.IGNORECASE,
)
# Inline HTML tags treated as HTML only when paired with a matching closing tag,
# so plain prose mentioning e.g. "Use <a> tags carefully" stays untouched.
_INLINE_OPEN_TAG_RE = re.compile(
    r'<(a|abbr|acronym|b|code|del|em|i|mark|s|small|span|strong|sub|sup|u|script|style)(?:\s[^<>]*)?>',
    re.IGNORECASE,
)
_INLINE_CLOSE_TAG_RE = re.compile(
    r'</(a|abbr|acronym|b|code|del|em|i|mark|s|small|span|strong|sub|sup|u|script|style)\s*>',
    re.IGNORECASE,
)
_FENCE_OPEN_RE = re.compile(r'^ {0,3}(`{3,}|~{3,})(.*)$')
_FENCE_CLOSE_RE = re.compile(r'^ {0,3}(`{3,}|~{3,})[ \t]*$')
_BACKTICK_RUN_RE = re.compile(r'`+')
_PARAGRAPH_BREAK_RE = re.compile(r'\r?\n\r?\n')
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
    if open_fence is not None:
        ranges.append((open_fence[2], len(value)))
    return ranges


def find_inline_code_ranges_in_segment(value: str, seg_start: int, seg_end: int) -> list[tuple[int, int]]:
    """Return non-overlapping inline backtick code spans within a paragraph segment in O(n) time."""
    if '`' not in value[seg_start:seg_end]:
        return []
    runs = [(m.start(), m.end()) for m in _BACKTICK_RUN_RE.finditer(value, seg_start, seg_end)]
    if len(runs) < 2:
        return []
    by_length: dict[int, deque[int]] = {}
    for idx, (start, end) in enumerate(runs):
        by_length.setdefault(end - start, deque()).append(idx)

    ranges: list[tuple[int, int]] = []
    idx = 0
    while idx < len(runs):
        start, end = runs[idx]
        length = end - start
        queue = by_length[length]
        while queue and queue[0] <= idx:
            queue.popleft()
        if queue:
            close_idx = queue.popleft()
            ranges.append((start, runs[close_idx][1]))
            idx = close_idx + 1
        else:
            idx += 1
    return ranges


def protect_markdown_code(value: str) -> tuple[str, dict[str, str], re.Pattern[str] | None]:
    """Replace Markdown fenced and inline code spans with unique placeholders."""
    if '`' not in value and '~~~' not in value:
        return value, {}, None

    fenced_ranges = find_fenced_code_ranges(value)
    all_ranges: list[tuple[int, int]] = []
    cursor = 0
    for f_start, f_end in fenced_ranges:
        all_ranges.extend(find_inline_code_ranges_in_paragraphs(value, cursor, f_start))
        all_ranges.append((f_start, f_end))
        cursor = f_end
    all_ranges.extend(find_inline_code_ranges_in_paragraphs(value, cursor, len(value)))

    if not all_ranges:
        return value, {}, None

    start_marker = '\ue010'
    end_marker = '\ue011'
    while start_marker in value or end_marker in value:
        start_marker += '_'
        end_marker += '_'

    parts: list[str] = []
    replacements: dict[str, str] = {}
    pos = 0
    for idx, (start, end) in enumerate(all_ranges):
        parts.append(value[pos:start])
        token = f'{start_marker}{idx}{end_marker}'
        replacements[token] = value[start:end]
        parts.append(token)
        pos = end
    parts.append(value[pos:])
    restore_re = re.compile(rf'{re.escape(start_marker)}\d+{re.escape(end_marker)}')
    return ''.join(parts), replacements, restore_re


def find_inline_code_ranges_in_paragraphs(value: str, start: int, end: int) -> list[tuple[int, int]]:
    """Find inline backtick spans without crossing blank-line paragraph boundaries."""
    if start >= end or '`' not in value[start:end]:
        return []
    ranges: list[tuple[int, int]] = []
    para_start = start
    for brk in _PARAGRAPH_BREAK_RE.finditer(value, start, end):
        ranges.extend(find_inline_code_ranges_in_segment(value, para_start, brk.start()))
        para_start = brk.end()
    ranges.extend(find_inline_code_ranges_in_segment(value, para_start, end))
    return ranges


def has_html_markup(value: str) -> bool:
    """Return True when value contains block/void HTML tags or paired inline HTML tags."""
    if _RICH_TEXT_TAG_RE.search(value):
        return True
    last_close: dict[str, int] = {}
    for close_match in _INLINE_CLOSE_TAG_RE.finditer(value):
        last_close[close_match.group(1).lower()] = close_match.start()
    if not last_close:
        return False
    for open_match in _INLINE_OPEN_TAG_RE.finditer(value):
        tag = open_match.group(1).lower()
        if last_close.get(tag, -1) >= open_match.end():
            return True
    return False


def rich_text_to_plain_text(value) -> str:
    """Convert rich-text HTML to plain text, keeping paragraphs, line breaks, lists and link targets.

    Used where HTML cannot be rendered, such as iCal descriptions and CSV exports. Values without
    rich-text markup (plain text or Markdown) are returned completely unchanged.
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
