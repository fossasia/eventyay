import importlib
from html.parser import HTMLParser

from django import template
from django.utils.safestring import mark_safe

from eventyay.base.models import Event
from eventyay.common.signals import user_dashboard_links
from eventyay.control.navigation import global_nav_label_key


register = template.Library()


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


@register.simple_tag
def sorted_signal(signame: str, request, **kwargs):
    """
    Like ``signal``, but orders the responses by their visible text.

    Plugin entries in the global sidebar are sorted by label, so menus that
    list the same entries as HTML use this to show them in the same order.

    Usage::

        {% sorted_signal "path.to.signal" request argument="value" ... %}
    """
    sigstr = signame.rsplit('.', 1)
    sigmod = importlib.import_module(sigstr[0])
    signal = getattr(sigmod, sigstr[1])
    responses = [response for receiver, response in signal.send(request, **kwargs) if response]
    responses.sort(key=lambda response: global_nav_label_key(visible_text(response)))
    return mark_safe(''.join(responses))


class _DropdownAnchorParser(HTMLParser):
    """Reads every anchor in a profile-dropdown plugin fragment."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.anchors = []
        self._anchor = None
        self.hidden_stack = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == 'a' and self._anchor is None:
            self._anchor = {'href': (attrs.get('href') or '').strip(), 'icon': '', 'parts': []}
        if tag == 'i' and self._anchor is not None and not self._anchor['icon']:
            for cls in (attrs.get('class') or '').split():
                if cls.startswith('fa-'):
                    self._anchor['icon'] = cls
                    break
        if tag in _VisibleTextParser.VOID_TAGS:
            if tag == 'br' and self._anchor is not None and not any(self.hidden_stack):
                self._anchor['parts'].append(' ')
            return
        classes = set((attrs.get('class') or '').split())
        self.hidden_stack.append(
            'hidden' in attrs
            or attrs.get('aria-hidden') == 'true'
            or bool(classes & _VisibleTextParser.HIDDEN_CLASSES)
        )

    def handle_endtag(self, tag):
        if tag == 'a' and self._anchor is not None:
            self.anchors.append(self._anchor)
            self._anchor = None
        if tag not in _VisibleTextParser.VOID_TAGS and self.hidden_stack:
            self.hidden_stack.pop()

    def handle_data(self, data):
        if self._anchor is not None and not any(self.hidden_stack):
            self._anchor['parts'].append(data)


def safe_profile_menu_href(href):
    """Allow site-relative and http(s) menu links. Reject scripts and bare fragments."""
    href = (href or '').strip()
    if not href:
        return ''
    lowered = href.lower()
    if lowered.startswith(('javascript:', 'data:', 'vbscript:')):
        return ''
    if href.startswith(('#', '/')) or lowered.startswith(('http://', 'https://')):
        if href.startswith('#') and not href.startswith('#/'):
            return ''
        return href
    return ''


def profile_dropdown_plugin_links(request):
    """Plugin entries for the user menu, in the same order as Tickets and Talks."""
    responses = [response for _receiver, response in user_dashboard_links.send(request) if response]
    responses.sort(key=lambda response: global_nav_label_key(visible_text(response)))
    links = []
    for response in responses:
        parser = _DropdownAnchorParser()
        parser.feed(str(response))
        parser.close()
        for anchor in parser.anchors:
            href = safe_profile_menu_href(anchor['href'])
            label = ' '.join(''.join(anchor['parts']).split())
            if not href or not label:
                continue
            links.append({'href': href, 'label': label, 'icon': anchor['icon'] or 'fa-link'})
    return links
