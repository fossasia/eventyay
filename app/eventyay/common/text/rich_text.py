"""Helpers for rich-text / HTML field content."""

from __future__ import annotations

import heapq
import html
import re
import uuid
from collections import deque
from dataclasses import dataclass, field
from html.parser import HTMLParser

from django.utils.html import strip_tags


# Zero-width / format characters that look empty but survive str.strip().
_INVISIBLE_CHARS_RE = re.compile(
    '[\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff\u00ad]'
)
# Quoted-aware HTML attribute sequence with mutually exclusive alternatives (linear-time, no backtracking).
_HTML_ATTRS = r'(?:\s(?:[^<>"\']|"[^"]*"|\'[^\']*\')*)?'
# Block/container HTML tags that separate paragraphs and break mismatched inline code spans.
_BLOCK_HTML_TAGS = (
    'p|div|h[1-6]|ul|ol|li|blockquote|pre|table|thead|tbody|tfoot|tr|td|th|'
    'section|article|aside|header|footer|nav|main|figure|figcaption|details|summary|dl|dt|dd'
)
# Paired HTML tags (block + inline) recognized only when a matching closing tag appears later,
# so plain prose mentioning e.g. "Use <p> tags carefully" or "Use <a> tags carefully" stays untouched.
_PAIRED_HTML_TAGS = (
    f'{_BLOCK_HTML_TAGS}|'
    'a|abbr|acronym|b|big|center|cite|code|del|em|font|i|ins|kbd|mark|q|s|samp|small|span|strike|'
    'strong|sub|sup|tt|u|var|script|style'
)
_PAIRED_OPEN_TAG_RE = re.compile(rf'<({_PAIRED_HTML_TAGS}){_HTML_ATTRS}>', re.IGNORECASE)
_PAIRED_CLOSE_TAG_RE = re.compile(rf'</({_PAIRED_HTML_TAGS})\s*>', re.IGNORECASE)
# Void HTML tags: self-closing (<br/>, <hr/>), with attributes (<img src=...>, <br class=...>),
# or inline <br>/<hr> attached directly to surrounding text (not bare prose references like "Use <br> tags").
_VOID_HTML_TAG_RE = re.compile(
    r'<(?:br|hr)(?:\s(?:[^<>"\']|"[^"]*"|\'[^\']*\')*|/\s*)>|'
    r'<img(?:\s(?:[^<>"\']|"[^"]*"|\'[^\']*\')*|/\s*)>|'
    r'(?<!\s)<(?:br|hr)>|<(?:br|hr)>(?!\s)',
    re.IGNORECASE,
)
_ANY_RECOGNIZED_TAG_RE = re.compile(
    rf'</?(?:{_PAIRED_HTML_TAGS}){_HTML_ATTRS}>|'
    r'<(?:br|hr|img)(?:\s(?:[^<>"\']|"[^"]*"|\'[^\']*\')*|/\s*)>',
    re.IGNORECASE,
)
_FENCE_OPEN_RE = re.compile(r' {0,3}(`{3,}|~{3,})(.*)$')
_FENCE_CLOSE_RE = re.compile(r' {0,3}(`{3,}|~{3,})[ \t]*$')
_BLANK_LINE_RE = re.compile(r'\r?\n\r?\n')
_RAW_HTML_BLOCK_TAG_RE = re.compile(
    rf'<(pre|script|style){_HTML_ATTRS}>|</(pre|script|style)\s*>',
    re.IGNORECASE,
)
_BACKTICK_RUN_RE = re.compile(r'`+')
_SCOPE_BOUNDARY_RE = re.compile(
    rf'\r?\n\r?\n|<(/?)({_BLOCK_HTML_TAGS}){_HTML_ATTRS}>',
    re.IGNORECASE,
)
_MD_QUOTE_PREFIX_RE = re.compile(r' {0,3}> ?')
_MD_LIST_PREFIX_RE = re.compile(r' {0,3}(?:[-*+]|\d{1,9}[.)]) +')
_LIST_LINE_RE = re.compile(r'\s*(?:- |\d+\. )')
_LIST_MARKER_SPACING_RE = re.compile(r'^(\s*(?:- |\d+\. ))\s+')
_WHITESPACE_RE = re.compile(r'\s+')
_HORIZONTAL_WHITESPACE_RE = re.compile(r'[ \t\f\v]+')
_EXTRA_BLANK_LINES_RE = re.compile(r'\n{3,}')
# Private-use characters that mark preformatted text, whose indentation must be kept.
PRE_START = '\ue000'
PRE_END = '\ue001'
BLOCK_TAGS = {
    'p',
    'div',
    'h1',
    'h2',
    'h3',
    'h4',
    'h5',
    'h6',
    'blockquote',
    'pre',
    'table',
    'section',
    'article',
    'aside',
    'header',
    'footer',
    'nav',
    'main',
    'figure',
    'figcaption',
    'details',
    'summary',
    'dl',
    'dt',
    'dd',
}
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

    def __init__(self, *, preserve_newlines: bool = False):
        super().__init__(convert_charrefs=True)
        self.preserve_newlines = preserve_newlines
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
        elif tag == 'img':
            alt = dict(attrs).get('alt')
            if alt:
                self.parts.append(alt)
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
            if self.preserve_newlines:
                data = _HORIZONTAL_WHITESPACE_RE.sub(' ', data.replace('\r\n', '\n').replace('\r', '\n'))
            else:
                data = _WHITESPACE_RE.sub(' ', data)
        self.parts.append(data)


def _append_indent_step(steps: list[tuple[str, int]], width: int) -> None:
    if steps and steps[-1][0] == 'indent':
        steps[-1] = ('indent', steps[-1][1] + width)
    else:
        steps.append(('indent', width))


def parse_markdown_container_prefix(line: str) -> tuple[int, tuple[tuple[str, int], ...]]:
    """Scan leading Markdown blockquote/list prefixes without slicing in O(n) time.

    Returns (content_start_pos, ordered_steps) where each step is ('quote', 1) or ('indent', width),
    with adjacent indentation steps coalesced into a single width.
    """
    pos = 0
    length = len(line)
    steps: list[tuple[str, int]] = []
    while pos < length:
        quote_match = _MD_QUOTE_PREFIX_RE.match(line, pos)
        if quote_match:
            steps.append(('quote', 1))
            pos = quote_match.end()
            continue
        list_match = _MD_LIST_PREFIX_RE.match(line, pos)
        if list_match:
            _append_indent_step(steps, list_match.end() - pos)
            pos = list_match.end()
            continue
        if line.startswith('    ', pos):
            _append_indent_step(steps, 4)
            pos += 4
            continue
        if line[pos] == '\t':
            _append_indent_step(steps, 4)
            pos += 1
            continue
        break
    return pos, tuple(steps)


def consume_matching_container_prefix(line: str, steps: tuple[tuple[str, int], ...]) -> int | None:
    """Replay the opener's container steps in exact order on a subsequent line.

    Returns None when a required blockquote marker is missing or a non-blank line
    lacks the opener's required indentation (signaling container termination).
    Blank lines inside an indentation-only container stay open.
    """
    pos = 0
    length = len(line)
    for kind, amount in steps:
        if kind == 'quote':
            quote_match = _MD_QUOTE_PREFIX_RE.match(line, pos)
            if not quote_match:
                return None
            pos = quote_match.end()
        else:
            remaining = amount
            while remaining > 0 and pos < length:
                if line[pos] == ' ':
                    pos += 1
                    remaining -= 1
                elif line[pos] == '\t':
                    pos += 1
                    remaining = max(0, remaining - 4)
                else:
                    return None
    return pos


def find_matched_raw_html_opens(value: str) -> list[tuple[int, int]]:
    """Return sorted (open_start, close_end) pairs for matched <pre>/<script>/<style> blocks."""
    if '<' not in value:
        return []
    open_stacks: dict[str, list[int]] = {}
    matched: list[tuple[int, int]] = []
    for match in _RAW_HTML_BLOCK_TAG_RE.finditer(value):
        open_tag = match.group(1)
        if open_tag is not None:
            if match.group(0)[:-1].rstrip().endswith('/'):
                continue
            open_stacks.setdefault(open_tag.lower(), []).append(match.start())
        else:
            close_tag = match.group(2).lower()
            stack = open_stacks.get(close_tag)
            if stack:
                matched.append((stack.pop(), match.end()))
    matched.sort()
    return matched


def is_backslash_escaped(value: str, pos: int) -> bool:
    """Return True when the character at pos is preceded by an odd number of backslashes."""
    backslashes = 0
    idx = pos - 1
    while idx >= 0 and value[idx] == '\\':
        backslashes += 1
        idx -= 1
    return backslashes % 2 == 1


@dataclass
class _RawHtmlScanState:
    matched_opens: list[tuple[int, int]]
    raw_idx: int = 0
    active_close_end: int = -1
    ranges: list[tuple[int, int]] = field(default_factory=list)
    para_start: int = 0
    cached_para_start: int = -1
    para_spans: list[tuple[int, int]] = field(default_factory=list)
    para_span_idx: int = 0


def _consume_line_raw_html_opens(
    value: str,
    offset: int,
    trimmed_end: int,
    line_end: int,
    state: _RawHtmlScanState,
    *,
    activate: bool,
) -> None:
    """Advance raw-HTML open pointer past this line, activating opens outside fences and inline code."""
    matched_opens = state.matched_opens
    num_raw = len(matched_opens)
    while state.raw_idx < num_raw and matched_opens[state.raw_idx][0] < offset:
        state.raw_idx += 1
    if not activate:
        while state.raw_idx < num_raw and matched_opens[state.raw_idx][0] < line_end:
            state.raw_idx += 1
        return

    while state.raw_idx < num_raw and matched_opens[state.raw_idx][0] < trimmed_end:
        raw_open_start, raw_close_end = matched_opens[state.raw_idx]
        state.raw_idx += 1
        if raw_close_end <= line_end:
            continue
        if state.cached_para_start != state.para_start:
            blank_match = _BLANK_LINE_RE.search(value, offset)
            para_end = blank_match.start() if blank_match else len(value)
            state.para_spans = (
                find_inline_code_ranges_in_segment(value, state.para_start, para_end)
                if '`' in value[state.para_start : para_end]
                else []
            )
            state.cached_para_start = state.para_start
            state.para_span_idx = 0
        para_spans = state.para_spans
        while state.para_span_idx < len(para_spans) and para_spans[state.para_span_idx][1] <= raw_open_start:
            state.para_span_idx += 1
        if (
            state.para_span_idx < len(para_spans)
            and para_spans[state.para_span_idx][0] <= raw_open_start < para_spans[state.para_span_idx][1]
        ):
            continue
        if raw_close_end > state.active_close_end:
            if state.ranges and raw_open_start <= state.ranges[-1][1]:
                state.ranges[-1] = (state.ranges[-1][0], raw_close_end)
            else:
                state.ranges.append((raw_open_start, raw_close_end))
            state.active_close_end = raw_close_end


def find_fenced_code_and_raw_html_ranges(value: str) -> tuple[list[tuple[int, int]], list[tuple[int, int]]]:
    """Return (fenced_code_ranges, active_raw_html_ranges) in linear time."""
    if '```' not in value and '~~~' not in value:
        return [], []
    ranges: list[tuple[int, int]] = []
    raw_state = _RawHtmlScanState(matched_opens=find_matched_raw_html_opens(value))
    # (fence_char, fence_len, start_offset, container_steps)
    open_fence: tuple[str, int, int, tuple[tuple[str, int], ...]] | None = None
    offset = 0
    last_content_end = 0
    for line in value.splitlines(keepends=True):
        trimmed_line = line.rstrip('\r\n')
        trimmed_end = offset + len(trimmed_line)
        line_end = offset + len(line)
        if open_fence is not None:
            close_pos = consume_matching_container_prefix(trimmed_line, open_fence[3])
            if close_pos is None:
                # Container (blockquote or list item) ended before this line.
                ranges.append((open_fence[2], last_content_end))
                open_fence = None
                raw_state.para_start = offset
            else:
                match = _FENCE_CLOSE_RE.match(trimmed_line, close_pos)
                if match:
                    fence = match.group(1)
                    if fence[0] == open_fence[0] and len(fence) >= open_fence[1]:
                        ranges.append((open_fence[2], trimmed_end))
                        open_fence = None
                        last_content_end = trimmed_end
                        raw_state.para_start = line_end
                        if raw_state.matched_opens:
                            _consume_line_raw_html_opens(
                                value,
                                offset,
                                trimmed_end,
                                line_end,
                                raw_state,
                                activate=False,
                            )
                        offset = line_end
                        continue
        if open_fence is None and offset >= raw_state.active_close_end:
            content_pos, steps = parse_markdown_container_prefix(trimmed_line)
            match = _FENCE_OPEN_RE.match(trimmed_line, content_pos)
            if match:
                fence, info = match.groups()
                if not (fence[0] == '`' and '`' in info):
                    open_fence = (fence[0], len(fence), offset, steps)
        if raw_state.matched_opens:
            _consume_line_raw_html_opens(
                value,
                offset,
                trimmed_end,
                line_end,
                raw_state,
                activate=open_fence is None,
            )
        if trimmed_line == '':
            raw_state.para_start = line_end
        if trimmed_line.strip():
            last_content_end = trimmed_end
        offset = line_end
    if open_fence is not None:
        ranges.append((open_fence[2], len(value)))
    return ranges, raw_state.ranges


def find_tag_excluded_runs(value: str, seg_start: int, seg_end: int, runs: list[tuple[int, int]]) -> set[int]:
    """Return indices of backtick runs that lie inside HTML tags (e.g. attribute values)."""
    excluded: set[int] = set()
    run_idx = 0
    num_runs = len(runs)
    for tag_match in _ANY_RECOGNIZED_TAG_RE.finditer(value, seg_start, seg_end):
        t_start, t_end = tag_match.span()
        while run_idx < num_runs and runs[run_idx][1] <= t_start:
            run_idx += 1
        while run_idx < num_runs and runs[run_idx][0] < t_end:
            excluded.add(run_idx)
            run_idx += 1
        if run_idx == num_runs:
            break
    return excluded


def compute_run_para_and_block_limits(
    value: str,
    seg_start: int,
    seg_end: int,
    runs: list[tuple[int, int]],
) -> tuple[list[int], list[int]]:
    """Compute (para_id, enclosing_block_close_pos) per backtick run in O(n log k) time.

    A code span cannot cross a blank line (para_id change) or close past the end of a matched
    enclosing HTML block (e.g. ``<p>`one</p><p>two`</p>``), while still allowing both balanced
    block tags (``Use `<p>example</p>` ``) and unpaired block tags (``<p>Use `<div>` here</p>``)
    inside inline code spans.
    """
    para_ids: list[int] = []
    closed_blocks: list[tuple[int, int]] = []
    open_by_tag: dict[str, list[int]] = {}
    para_id = 0
    run_idx = 0
    num_runs = len(runs)

    for match in _SCOPE_BOUNDARY_RE.finditer(value, seg_start, seg_end):
        m_start, m_end = match.span()
        while run_idx < num_runs and runs[run_idx][0] < m_start:
            para_ids.append(para_id)
            run_idx += 1
        tag_name = match.group(2)
        if tag_name is None:
            para_id += 1
            continue
        if match.group(0).endswith('/>'):
            continue
        is_closing = bool(match.group(1))
        tag = tag_name.lower()
        if not is_closing:
            open_by_tag.setdefault(tag, []).append(m_end)
        elif open_by_tag.get(tag):
            block_inner_start = open_by_tag[tag].pop()
            closed_blocks.append((block_inner_start, m_start))

    while run_idx < num_runs:
        para_ids.append(para_id)
        run_idx += 1

    # Sweep runs against sorted closed block intervals to find each run's innermost enclosing block end.
    closed_blocks.sort()
    block_limits: list[int] = []
    active_ends: list[int] = []
    blk_idx = 0
    num_blocks = len(closed_blocks)
    for r_start, _ in runs:
        while blk_idx < num_blocks and closed_blocks[blk_idx][0] <= r_start:
            heapq.heappush(active_ends, closed_blocks[blk_idx][1])
            blk_idx += 1
        while active_ends and active_ends[0] <= r_start:
            heapq.heappop(active_ends)
        block_limits.append(active_ends[0] if active_ends else seg_end)

    return para_ids, block_limits


def find_inline_code_ranges_in_segment(value: str, seg_start: int, seg_end: int) -> list[tuple[int, int]]:
    """Return non-overlapping inline backtick code spans in a non-fenced segment."""
    if seg_start >= seg_end or '`' not in value[seg_start:seg_end]:
        return []
    runs = [(m.start(), m.end()) for m in _BACKTICK_RUN_RE.finditer(value, seg_start, seg_end)]
    if len(runs) < 2:
        return []
    excluded = find_tag_excluded_runs(value, seg_start, seg_end, runs)
    para_ids, block_limits = compute_run_para_and_block_limits(value, seg_start, seg_end, runs)

    by_key: dict[tuple[int, int], deque[int]] = {}
    for idx, (start, end) in enumerate(runs):
        if idx in excluded:
            continue
        by_key.setdefault((para_ids[idx], end - start), deque()).append(idx)

    ranges: list[tuple[int, int]] = []
    idx = 0
    while idx < len(runs):
        if idx in excluded:
            idx += 1
            continue
        start, end = runs[idx]
        if is_backslash_escaped(value, start):
            idx += 1
            continue
        key = (para_ids[idx], end - start)
        queue = by_key[key]
        while queue and queue[0] <= idx:
            queue.popleft()
        if queue and runs[queue[0]][0] < block_limits[idx]:
            close_idx = queue.popleft()
            ranges.append((start, runs[close_idx][1]))
            idx = close_idx + 1
        else:
            idx += 1
    return ranges


def protect_markdown_code(value: str) -> tuple[str, dict[str, str], re.Pattern[str] | None]:
    """Replace Markdown fenced and inline code spans with bounded collision-free placeholders."""
    if '`' not in value and '~~~' not in value:
        return value, {}, None

    fenced_ranges, raw_html_ranges = find_fenced_code_and_raw_html_ranges(value)
    all_ranges: list[tuple[int, int]] = []
    cursor = 0
    segments = sorted(
        [(start, end, True) for start, end in fenced_ranges]
        + [(start, end, False) for start, end in raw_html_ranges]
    )
    for seg_start, seg_end, is_fence in segments:
        if seg_start > cursor:
            all_ranges.extend(find_inline_code_ranges_in_segment(value, cursor, seg_start))
        if is_fence:
            all_ranges.append((seg_start, seg_end))
        cursor = max(cursor, seg_end)
    all_ranges.extend(find_inline_code_ranges_in_segment(value, cursor, len(value)))

    if not all_ranges:
        return value, {}, None

    decoded_value = html.unescape(value)
    while True:
        nonce = uuid.uuid4().hex
        start_marker = f'\ue010{nonce}_'
        end_marker = f'_{nonce}\ue011'
        if (
            start_marker not in value
            and end_marker not in value
            and start_marker not in decoded_value
            and end_marker not in decoded_value
        ):
            break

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


_BLOCK_TAG_NAMES = frozenset(
    {
        *BLOCK_TAGS,
        'ul',
        'ol',
        'li',
        'thead',
        'tbody',
        'tfoot',
        'tr',
        'td',
        'th',
    }
)


def detect_html_markup(value: str) -> tuple[bool, bool]:
    """Return (has_html, has_block_html) for valid void or paired HTML tags."""
    has_html = bool(_VOID_HTML_TAG_RE.search(value))
    has_block_html = False
    last_close: dict[str, int] = {}
    for close_match in _PAIRED_CLOSE_TAG_RE.finditer(value):
        last_close[close_match.group(1).lower()] = close_match.start()
    if last_close:
        for open_match in _PAIRED_OPEN_TAG_RE.finditer(value):
            tag = open_match.group(1).lower()
            if last_close.get(tag, -1) >= open_match.end():
                has_html = True
                if tag in _BLOCK_TAG_NAMES:
                    has_block_html = True
                    break
    return has_html, has_block_html


def rich_text_to_plain_text(value) -> str:
    """Convert rich-text HTML to plain text, keeping paragraphs, line breaks, lists and link targets.

    Used where HTML cannot be rendered, such as iCal descriptions and CSV exports. Values without
    rich-text markup (plain text or Markdown) are returned completely unchanged. When only inline
    HTML tags appear without block-level HTML tags, existing line and paragraph breaks are preserved.
    """
    if value is None:
        return ''
    value = str(value)
    protected, code_tokens, restore_re = protect_markdown_code(value)
    has_html, has_block_html = detect_html_markup(protected)
    if not has_html:
        return value
    parser = PlainTextHTMLParser(preserve_newlines=not has_block_html)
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
        result = restore_re.sub(
            lambda match: html.unescape(code_tokens[match.group(0)])
            if match.group(0) in code_tokens
            else match.group(0),
            result,
        )
    return result
