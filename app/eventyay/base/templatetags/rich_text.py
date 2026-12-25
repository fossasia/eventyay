import html
import re
import urllib.parse
from copy import copy
from functools import partial
from string import Formatter

# TODO: Remove bleach import
import bleach
import markdown
# TODO: Remove bleach import
from bleach import DEFAULT_CALLBACKS
# TODO: Remove bleach import
from bleach.linkifier import build_email_re, build_url_re
from bs4 import BeautifulSoup
from django import template
from django.conf import settings
from django.template.defaultfilters import linebreaksbr
from django.utils.html import escape, format_html
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.safestring import SafeString, mark_safe
from markdownify import markdownify as html_to_markdown

try:
    from publicsuffixlist import PublicSuffixList

    TLD_SET = sorted({suffix.rsplit('.')[-1] for suffix in PublicSuffixList()._publicsuffix}, reverse=True)
except ImportError:
    from tlds import tld_set

    TLD_SET = sorted(tld_set, key=len, reverse=True)

from i18nfield.strings import LazyI18nString


from eventyay.common.sanitizers import sanitize_email_html
from eventyay.common.text.rich_text import rich_text_to_plain_text

from eventyay.common.views.redirect import safelink as sl
from eventyay.helpers.placeholders import escape_stray_braces


register = template.Library()

ALLOWED_TAGS = {
    'a',
    'abbr',
    'acronym',
    'b',
    'blockquote',
    'br',
    'code',
    'del',
    'div',
    'em',
    'hr',
    'i',
    'li',
    'ol',
    'strong',
    'u',
    'ul',
    'p',
    'pre',
    'span',
    'table',
    'tbody',
    'thead',
    'tr',
    'td',
    'th',
    'h1',
    'h2',
    'h3',
    'h4',
    'h5',
    'h6',
}

ALLOWED_ATTRIBUTES = {
    'a': ['href', 'title', 'class'],
    'abbr': ['title'],
    'acronym': ['title'],
    'table': ['width'],
    'td': ['width', 'align'],
    'div': ['class'],
    'p': ['class'],
    'span': ['class', 'title'],
}

ALLOWED_PROTOCOLS = {'http', 'https', 'mailto', 'tel'}

# TODO: Remove bleach library
URL_RE = build_url_re(tlds=TLD_SET)
EMAIL_RE = build_email_re(tlds=TLD_SET)


def link_callback(attrs, is_new, safelink=True):
    url = attrs.get((None, 'href'), '/')
    if url.startswith('mailto:') or url.startswith('tel:') or url_has_allowed_host_and_scheme(url, allowed_hosts=None):
        return attrs
    attrs[None, 'target'] = '_blank'
    attrs[None, 'rel'] = 'noopener'
    if safelink:
        url = html.unescape(url)
        attrs[None, 'href'] = sl(url)
    else:
        url = html.unescape(url)
        attrs[None, 'href'] = urllib.parse.urljoin(settings.SITE_URL, url)
    return attrs


safelink_callback = partial(link_callback, safelink=True)
abslink_callback = partial(link_callback, safelink=False)

# TODO: Implement nh3 equivalent
CLEANER = bleach.Cleaner(
    tags=ALLOWED_TAGS,
    attributes=ALLOWED_ATTRIBUTES,
    protocols=ALLOWED_PROTOCOLS,
    filters=[
        partial(
            bleach.linkifier.LinkifyFilter,
            url_re=URL_RE,
            parse_email=True,
            email_re=EMAIL_RE,
            skip_tags={'pre', 'code'},
            callbacks=DEFAULT_CALLBACKS + [safelink_callback],
        )
    ],
)

# TODO: Implement nh3 equivalent
ABSLINK_CLEANER = bleach.Cleaner(
    tags=ALLOWED_TAGS,
    attributes=ALLOWED_ATTRIBUTES,
    protocols=ALLOWED_PROTOCOLS,
    filters=[
        partial(
            bleach.linkifier.LinkifyFilter,
            url_re=URL_RE,
            parse_email=True,
            email_re=EMAIL_RE,
            skip_tags={'pre', 'code'},
            callbacks=DEFAULT_CALLBACKS + [abslink_callback],
        )
    ],
)

# TODO: Implement nh3 equivalent
NO_LINKS_CLEANER = bleach.Cleaner(
    tags=copy(ALLOWED_TAGS) - {'a'},
    attributes=ALLOWED_ATTRIBUTES,
    protocols=ALLOWED_PROTOCOLS,
    strip=True,
)

STRIKETHROUGH_RE = '(~{2})(.+?)(~{2})'

# Email bodies may include trusted placeholder HTML such as QR ``<img>`` tags
# (data-URI PNGs) and CTA buttons. Keep these allowlists scoped to email
# compilation so public rich-text rendering stays stricter.
EMAIL_ALLOWED_TAGS = ALLOWED_TAGS | {'img'}
EMAIL_ALLOWED_ATTRIBUTES = {
    **ALLOWED_ATTRIBUTES,
    'img': ['src', 'alt', 'width', 'height'],
}
# ``data`` is allowed only so QR ``<img src="data:image/...">`` survives. Anchor
# ``href`` values that use ``data:`` are rejected in ``email_allowed_attributes``.
EMAIL_ALLOWED_PROTOCOLS = ALLOWED_PROTOCOLS | {'data'}

_TIPTAP_BLOCK_START_RE = re.compile(
    r'^\s*<(p|ul|ol|blockquote|h[1-6])(\s|>)',
    re.IGNORECASE | re.DOTALL,
)


def is_tiptap_email_html(source: str) -> bool:
    """Return True when *source* looks like HTML from the Tiptap email editor.

    ``nh3.is_html()`` is too broad: legacy Markdown bodies may contain inline
    tags such as ``<br>`` or ``<b>`` and must still be compiled.  Tiptap
    output is always block-structured (``<p>``, lists, blockquote) or contains
    placeholder chips with ``data-variable``.
    """
    if not source:
        return False
    source = str(source)
    if 'data-variable=' in source:
        return True
    return bool(_TIPTAP_BLOCK_START_RE.match(source))


# Placeholders whose values are Markdown (``{orders}`` is a bullet list of order
# links). Legacy bodies compile them as part of the body; editor (Tiptap) HTML
# bodies must compile the value itself before inserting it.
MARKDOWN_PLACEHOLDERS = frozenset({'orders', 'full_submission_content'})

_PREVIEW_PLACEHOLDER_CONTEXT: tuple[str, ...] = (
    'event',
    'order',
    'position',
    'position_or_address',
    'team',
    'invoice_address',
)


# Query value the bulk-voucher form adds to the shared preview URL.
VOUCHER_EMAIL_PREVIEW_CONTEXT = 'voucher'

_VOUCHER_PREVIEW_PARAMETERS: tuple[str, ...] = ('event', 'voucher_list', 'name')

# Query value the team composer adds to the shared preview URL. Team mails are sent with these
# parameters, so {name}, {email} and {all_submissions_url} preview as the receiving team member.
TEAM_EMAIL_PREVIEW_CONTEXT = 'team'

_TEAM_PREVIEW_PARAMETERS: tuple[str, ...] = ('event', 'user', 'team')


def _preview_placeholder_context(html_body: str) -> list[str]:
    """Base preview context, plus voucher placeholders when the body uses them.

    Voucher placeholders are added only for bodies that reference them so the
    voucher ``{url}`` sample does not replace the order status ``{url}``.
    A body that contains only ``{url}`` stays on the order context. Bulk-voucher
    previews pass ``preview_context`` instead of widening this check.
    """
    parameters = list(_PREVIEW_PLACEHOLDER_CONTEXT)
    if re.search(
        r'\{voucher_(?:list|url)\}|data-variable=["\']voucher_(?:list|url)["\']',
        html_body or '',
    ):
        parameters.extend(['voucher_list', 'name'])
    return parameters


def _preview_parameters(html_body: str, preview_context: str | None) -> list[str]:
    """Placeholder groups for one preview request.

    ``voucher`` is the bulk-voucher form. It always includes ``voucher_list``,
    so ``{url}`` samples the event shop the same way delivery does.
    ``team`` is the team composer, the only editor whose mails carry a ``user``.
    """
    if preview_context == VOUCHER_EMAIL_PREVIEW_CONTEXT:
        return list(_VOUCHER_PREVIEW_PARAMETERS)
    if preview_context == TEAM_EMAIL_PREVIEW_CONTEXT:
        return list(_TEAM_PREVIEW_PARAMETERS)
    return _preview_placeholder_context(html_body)


def expand_email_preview_placeholders(
    html_body: str,
    event,
    *,
    locale: str | None = None,
    preview_context: str | None = None,
    base_parameters: list[str] | None = None,
    role: str | None = None,
) -> str:
    """Replace ``{placeholder}`` tokens / Tiptap chips with sample values for editor preview.

    ``base_parameters`` selects which placeholders get sample values (e.g. a system
    template's context such as ``payment`` or ``comment``); without it the context
    is derived from ``html_body`` and ``preview_context``.
    """
    from eventyay.base.i18n import language

    resolved_locale = locale or event.settings.locale
    if resolved_locale not in event.settings.locales:
        resolved_locale = event.settings.locale

    if base_parameters is None:
        base_parameters = _preview_parameters(html_body, preview_context)
    with language(resolved_locale, event.settings.region):
        context_dict = build_email_preview_context(event, list(base_parameters), role=role)
        return format_email_preview(html_body, context_dict)


def compile_email_body(source: str, *, preserve_legacy_structure: bool = False) -> str:
    """Render an email body fragment as HTML.

    Plain-text and legacy Markdown bodies are compiled with
    ``markdown_compile_email``.  Content that is already HTML (for example from
    the Tiptap email editor) is sanitized and returned.
    """
    if not source:
        return source
    source = str(source)
    if is_tiptap_email_html(source):
        return linkify_email_html(sanitize_email_html(source, preserve_legacy_structure=preserve_legacy_structure))
    return markdown_compile_email(source)


def email_body_to_editor_html(source: str) -> str:
    """Convert a stored email body to HTML the Tiptap email editor can load.

    Unlike ``compile_email_body``, single newlines in legacy plain-text/Markdown
    bodies become ``<br>``: the editor collapses bare newlines to spaces, so
    opening and saving a legacy template would otherwise join its lines.
    """
    if not source:
        return source
    source = str(source)
    if is_tiptap_email_html(source):
        return sanitize_email_html(source)
    return markdown_compile_email(source, preserve_line_breaks=True)


def unwrap_resolved_email_chips(html_body: str) -> str:
    """Unwrap Tiptap placeholder chips whose variable has already been resolved."""
    if not html_body or 'data-variable' not in html_body:
        return html_body
    soup = BeautifulSoup(html_body, 'html.parser')
    for span in soup.find_all('span', attrs={'data-variable': True}):
        variable = span.get('data-variable')
        if span.get_text().strip() != f'{{{variable}}}':
            span.unwrap()
    return str(soup)


def email_html_to_plain_text(html_body: str, *, preserve_legacy_structure: bool = False) -> str:
    """Render the text/plain part for an editor (Tiptap) HTML email body.

    Produces Markdown, like legacy plain-text bodies. Images (QR codes) are
    dropped because their data URIs are useless in plain text.
    """
    return html_to_markdown(
        sanitize_email_html(html_body, preserve_legacy_structure=preserve_legacy_structure),
        strip=['img'],
        bullets='*',
        escape_underscores=False,
        escape_asterisks=False,
        escape_misc=False,
    ).strip()


def email_allowed_attributes(tag: str, name: str, value: str) -> bool:
    """Allowlist email HTML attributes; forbid ``data:`` links on anchors."""
    allowed_for_tag = EMAIL_ALLOWED_ATTRIBUTES.get(tag)
    if not allowed_for_tag or name not in allowed_for_tag:
        return False
    if tag == 'a' and name == 'href' and value.lstrip().lower().startswith('data:'):
        return False
    if tag == 'img' and name == 'src':
        normalized = value.lstrip().lower()
        return normalized.startswith(('data:image/', 'http://', 'https://', '/'))
    return True


def is_placeholder_html_sample(sample) -> bool:
    """Return True only when a sample is explicitly marked as trusted HTML.

    Trust is determined by an explicit ``SafeString`` marker (used for the QR
    and button samples), not by the sample's content — otherwise a user-set
    value such as an event name beginning with ``<`` could bypass escaping.
    """
    return isinstance(sample, SafeString)


class _RawMarkdownPreviewSample(str):
    """Retain raw Markdown for callers which still use str.format_map directly."""

    def __format__(self, format_spec: str) -> str:
        return markdown_compile_email(format(str.__str__(self), format_spec))


class _MarkdownPreviewSample(str):
    """A compiled sample which still retains the raw Markdown for formatting."""

    def __new__(cls, raw: str):
        sample = super().__new__(cls, markdown_compile_email(raw))
        sample.raw = raw
        return sample

    def __str__(self) -> str:
        return _RawMarkdownPreviewSample(self.raw)

    def __format__(self, format_spec: str) -> str:
        return markdown_compile_email(format(self.raw, format_spec))


class _EscapedPreviewSample(str):
    """A representation of trusted HTML is ordinary text, not trusted markup."""

    def __format__(self, format_spec: str) -> str:
        return linebreaksbr(escape(format(str(self), format_spec)))


class _EmailPreviewFormatter(Formatter):
    """Keep preview styling but convert and format Markdown before compiling it."""

    def convert_field(self, value, conversion):
        if isinstance(value, _MarkdownPreviewSample):
            if conversion is None:
                return value
            return _MarkdownPreviewSample(super().convert_field(value.raw, conversion))
        if is_placeholder_html_sample(value):
            if conversion in (None, 's'):
                return value
            return _EscapedPreviewSample(super().convert_field(value, conversion))
        return super().convert_field(value, conversion)

    def format_field(self, value, format_spec):
        if is_placeholder_html_sample(value):
            return str(value)
        return super().format_field(value, format_spec)


def format_email_preview(html_body, context_dict):
    """Expand preview placeholders and chips without losing preview-specific spans."""
    from eventyay.base.services.mail import expand_email_variable_chips

    expanded = _EmailPreviewFormatter().vformat(escape_stray_braces(html_body), (), context_dict)
    return expand_email_variable_chips(expanded, dict(context_dict))


def build_email_preview_context(event, base_parameters: list[str], *, role: str | None = None):
    """Build sendmail preview context, keeping HTML placeholder samples intact."""
    from django.utils.translation import gettext

    from eventyay.base.email import get_available_placeholders as get_base_placeholders
    from eventyay.mail.context import get_available_placeholders as get_talk_placeholders
    from eventyay.base.services.mail import TolerantDict

    context_dict = TolerantDict()
    title = html.escape(str(gettext('This value will be replaced based on dynamic parameters.')))
    
    # Get placeholders from base module
    base_placeholders = get_base_placeholders(event, list(base_parameters))
    
    # Get placeholders from talk module
    talk_placeholders = get_talk_placeholders(event, list(base_parameters))
        
    all_placeholders = {**base_placeholders, **talk_placeholders}
    if role:
        from eventyay.base.models.mail import get_role_placeholders

        all_placeholders.update(get_role_placeholders(role))

    for key, placeholder in all_placeholders.items():
        sample = placeholder.render_sample(event)
        if is_placeholder_html_sample(sample):
            context_dict[key] = sample
        elif key in MARKDOWN_PLACEHOLDERS:
            context_dict[key] = _MarkdownPreviewSample(str(sample))
        else:
            context_dict[key] = f'<span class="placeholder" title="{title}">{html.escape(str(sample))}</span>'
    return context_dict


def linkify_email_html(html_body):
    """Link bare URLs in editor HTML, e.g. {url} values, as markdown_compile_email does."""
    return bleach.Linker(
        url_re=URL_RE,
        email_re=EMAIL_RE,
        callbacks=DEFAULT_CALLBACKS + [abslink_callback],
        parse_email=True,
    ).linkify(html_body)


# TODO: Implement nh3 equivalent
def markdown_compile_email(source, *, preserve_line_breaks=False):
    linker = bleach.Linker(
        url_re=URL_RE,
        email_re=EMAIL_RE,
        callbacks=DEFAULT_CALLBACKS + [abslink_callback],
        parse_email=True,
    )
    extensions = ['markdown.extensions.sane_lists']
    if preserve_line_breaks:
        # nl2br stays off by default for backwards-compatibility of sent emails.
        extensions.append('markdown.extensions.nl2br')
    return linker.linkify(
        bleach.clean(
            markdown.markdown(source, extensions=extensions),
            tags=EMAIL_ALLOWED_TAGS,
            attributes=email_allowed_attributes,
            protocols=EMAIL_ALLOWED_PROTOCOLS,
        )
    )


class StrikeThroughExtension(markdown.Extension):
    def extendMarkdown(self, md):
        md.inlinePatterns.register(
            markdown.inlinepatterns.SimpleTagPattern(STRIKETHROUGH_RE, 'del'),
            'strikethrough',
            200,
        )


md = markdown.Markdown(
    extensions=[
        'markdown.extensions.nl2br',
        'markdown.extensions.sane_lists',
        'markdown.extensions.tables',
        'markdown.extensions.fenced_code',
        'markdown.extensions.codehilite',
        'markdown.extensions.md_in_html',
        StrikeThroughExtension(),
    ]
)


def compile_markdown(text: str) -> str:
    if not text:
        return ''
    return md.reset().convert(str(text))


def render_markdown(text: str, cleaner=CLEANER) -> str:
    if not text:
        return ''
    body_md = cleaner.clean(compile_markdown(text))
    return mark_safe(body_md)


def render_markdown_abslinks(text: str) -> str:
    return render_markdown(text, cleaner=ABSLINK_CLEANER)


def _unwrap_single_paragraph(html: str) -> str:
    """Return inline HTML for snippet contexts by removing one outer <p> wrapper."""
    match = re.fullmatch(r'<p>(.*)</p>\s*', html, flags=re.DOTALL | re.IGNORECASE)
    if match:
        return match.group(1)
    return html


@register.filter
def rich_text(text: str):
    return render_markdown(text, cleaner=CLEANER)


@register.filter
def rich_text_without_links(text: str):
    return render_markdown(text, cleaner=NO_LINKS_CLEANER)


@register.filter
def rich_text_snippet(text: str):
    rendered = render_markdown(text, cleaner=ABSLINK_CLEANER)
    if not rendered:
        return rendered
    return mark_safe(_unwrap_single_paragraph(str(rendered)))


@register.simple_tag
def rich_text_with_plain_suffix(rich_value: str, plain_suffix: str):
    plain_html = linebreaksbr(plain_suffix or '', autoescape=True)
    if not rich_value:
        return plain_html
    rendered = str(render_markdown(rich_value, cleaner=CLEANER))
    if not rendered.strip():
        return plain_html
    if not plain_suffix:
        return mark_safe(rendered)
    unwrapped = _unwrap_single_paragraph(rendered)
    if unwrapped != rendered:
        return format_html('<p>{}, {}</p>', mark_safe(unwrapped), plain_html)
    return format_html('{}<p>{}</p>', mark_safe(rendered), plain_html)


def _link_remote_images(html_body: str) -> str:
    """Replace images that are not embedded in the email with links, so viewing it loads nothing."""
    soup = BeautifulSoup(html_body, 'html.parser')
    for img in soup.find_all('img'):
        src = img.get('src', '').strip()
        # Browsers ignore whitespace and control characters in URLs, so check the source without them.
        if re.sub(r'[\x00-\x20]', '', src).lower().startswith('data:image/'):
            continue
        if src:
            link = soup.new_tag('a', href=src, target='_blank', rel='noopener noreferrer')
            link.string = img.get('alt') or src
            img.replace_with(link)
        else:
            img.replace_with(img.get('alt', ''))
    return str(soup)


@register.filter
def rich_text_email(text: str):
    """Render a stored email body the way the HTML email shows it to the recipient.

    Images that are not embedded in the email are shown as links instead, so opening
    the email history does not contact the image host.
    """
    if not text:
        return ''
    return mark_safe(_link_remote_images(compile_email_body(text, preserve_legacy_structure=True)))


@register.filter
def html_to_markdown_filter(html_text: str) -> str:
    """Convert HTML to markdown format."""
    return html_text if not html_text else html_to_markdown(html_text)


@register.filter
def rich_text_to_plain(text: str) -> str:
    """Convert HTML/rich-text/Markdown to clean, single-line plain text for meta tags and previews."""
    if not text:
        return ''
    rendered = rich_text_without_links(str(text))
    plain = rich_text_to_plain_text(rendered)
    return ' '.join(plain.split())


@register.filter
def append_colon(text: LazyI18nString) -> str:
    text = str(text).strip()
    if not text:
        return ''
    return text if text[-1] in ['.', '!', '?', ':', ';'] else f'{text}:'
