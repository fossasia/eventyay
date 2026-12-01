import importlib
import logging
from html.parser import HTMLParser
from typing import TypedDict
from urllib.parse import urlparse

from django import template
from django.utils.safestring import mark_safe

from eventyay.base.models import Event
from eventyay.control.navigation import global_nav_label_key


logger = logging.getLogger(__name__)
register = template.Library()


class DropdownLink(TypedDict):
    href: str
    icon: str
    label: str


@register.simple_tag
def eventsignal(event: Event, signame: str, **kwargs):
    """
    Send a signal and return the concatenated return values of all responses.

    Usage::

        {% eventsignal event "path.to.signal" argument="value" ... %}
    """
    sigstr = signame.rsplit('.', 1)
    sigmod = importlib.import_module(sigstr[0])
    signal = getattr(sigmod, sigstr[1])
    _html = []
    for receiver, response in signal.send(event, **kwargs):
        if response:
            _html.append(response)
    return mark_safe(''.join(_html))


@register.simple_tag
def signal(signame: str, request, **kwargs):
    """
    Send a signal and return the concatenated return values of all responses.

    Usage::

        {% signal request "path.to.signal" argument="value" ... %}
    """
    sigstr = signame.rsplit('.', 1)
    sigmod = importlib.import_module(sigstr[0])
    signal = getattr(sigmod, sigstr[1])
    _html = []
    for receiver, response in signal.send(request, **kwargs):
        if response:
            _html.append(response)
    return mark_safe(''.join(_html))


class _VisibleTextParser(HTMLParser):
    """Collects the text of an HTML fragment that is shown on screen."""

    VOID_TAGS = {'area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input', 'link', 'meta', 'source', 'track', 'wbr'}
    HIDDEN_CLASSES = {'sr-only', 'visually-hidden'}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.hidden_stack = []
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag in self.VOID_TAGS:
            if tag == 'br' and not any(self.hidden_stack):
                self.parts.append(' ')
            return
        attrs = dict(attrs)
        classes = set((attrs.get('class') or '').split())
        self.hidden_stack.append(
            'hidden' in attrs or attrs.get('aria-hidden') == 'true' or bool(classes & self.HIDDEN_CLASSES)
        )

    def handle_endtag(self, tag):
        if tag not in self.VOID_TAGS and self.hidden_stack:
            self.hidden_stack.pop()

    def handle_data(self, data):
        if not any(self.hidden_stack):
            self.parts.append(data)


def visible_text(html) -> str:
    """Return the on-screen text of ``html``, with entities decoded and hidden elements left out."""
    parser = _VisibleTextParser()
    parser.feed(str(html))
    parser.close()
    return ' '.join(''.join(parser.parts).split())


def sorted_signal_responses(signame: str, request, **kwargs) -> list[str]:
    """Send ``signame`` with ``request`` and return non-empty HTML responses sorted by visible label."""
    sigstr = signame.rsplit('.', 1)
    sigmod = importlib.import_module(sigstr[0])
    signal = getattr(sigmod, sigstr[1])
    responses: list[str] = []
    for receiver, response in signal.send_robust(request, **kwargs):
        if isinstance(response, Exception):
            logger.exception('Error invoking signal receiver %r for %s', receiver, signame, exc_info=response)
            continue
        if response:
            responses.append(str(response))
    responses.sort(key=lambda response: global_nav_label_key(visible_text(response)))
    return responses


class _DropdownLinkParser(HTMLParser):
    """Extract href, icon classes, and visible text from a signal-rendered anchor."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.href = ''
        self.icon = ''
        self.in_anchor = False
        self._tag_stack: list[tuple[str, bool]] = []
        self.parts: list[str] = []

    @staticmethod
    def _is_hidden_attrs(attr_map: dict[str, str | None]) -> bool:
        classes = set((attr_map.get('class') or '').split())
        return (
            'hidden' in attr_map
            or attr_map.get('aria-hidden') == 'true'
            or bool(classes & _VisibleTextParser.HIDDEN_CLASSES)
        )

    def handle_starttag(self, tag, attrs):
        attr_map = dict(attrs)
        if tag == 'a' and not self.in_anchor and not self.href:
            self.href = (attr_map.get('href') or '').strip()
            self.in_anchor = True
            self._tag_stack = [('a', self._is_hidden_attrs(attr_map))]
            return
        if not self.in_anchor:
            return
        if tag == 'i' and not self.icon:
            self.icon = (attr_map.get('class') or '').strip()
        if tag in _VisibleTextParser.VOID_TAGS:
            if tag == 'br' and not any(is_hidden for _, is_hidden in self._tag_stack):
                self.parts.append(' ')
            return
        self._tag_stack.append((tag, self._is_hidden_attrs(attr_map)))

    def handle_endtag(self, tag):
        if tag == 'a' and self.in_anchor:
            self.in_anchor = False
            self._tag_stack.clear()
            return
        if not self.in_anchor or tag in _VisibleTextParser.VOID_TAGS:
            return
        for idx in range(len(self._tag_stack) - 1, 0, -1):
            if self._tag_stack[idx][0] == tag:
                del self._tag_stack[idx:]
                break

    def handle_data(self, data):
        if self.in_anchor and not any(is_hidden for _, is_hidden in self._tag_stack):
            self.parts.append(data)


def parse_dropdown_link(html: str) -> DropdownLink | None:
    """Parse a single ``<a class="dropdown-item" ...>`` snippet into structured link data."""
    parser = _DropdownLinkParser()
    parser.feed(str(html))
    parser.close()
    label = ' '.join(''.join(parser.parts).split())
    if not parser.href or not label:
        return None
    try:
        parsed_url = urlparse(parser.href)
    except ValueError:
        return None
    if parsed_url.scheme not in ('', 'http', 'https'):
        return None
    return {
        'href': parser.href,
        'icon': parser.icon,
        'label': label,
    }


def get_sorted_dropdown_links(signame: str, request, **kwargs) -> list[DropdownLink]:
    """Return structured, sorted dropdown link dicts from ``signame`` for JS components."""
    links: list[DropdownLink] = []
    for response in sorted_signal_responses(signame, request, **kwargs):
        parsed = parse_dropdown_link(response)
        if parsed:
            links.append(parsed)
    return links


@register.simple_tag
def sorted_signal(signame: str, request, **kwargs):
    """
    Like ``signal``, but orders the responses by their visible text.

    Plugin entries in the global sidebar are sorted by label, so menus that
    list the same entries as HTML use this to show them in the same order.

    Usage::

        {% sorted_signal "path.to.signal" request argument="value" ... %}
    """
    return mark_safe(''.join(sorted_signal_responses(signame, request, **kwargs)))
