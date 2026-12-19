from dataclasses import dataclass
from typing import TypedDict

from django import template
from django.http import HttpRequest
from django.utils.translation import gettext as _


register = template.Library()

_DIRECTION_LABELS = {
    'text': (
        lambda name: _('Sort by %(column)s (a-z)') % {'column': name},
        lambda name: _('Sort by %(column)s (z-a)') % {'column': name},
    ),
    'number': (
        lambda name: _('Sort by %(column)s (low to high)') % {'column': name},
        lambda name: _('Sort by %(column)s (high to low)') % {'column': name},
    ),
    'date': (
        lambda name: _('Sort by %(column)s (oldest first)') % {'column': name},
        lambda name: _('Sort by %(column)s (latest first)') % {'column': name},
    ),
    'boolean': (
        lambda name: _('Sort by %(column)s (no first)') % {'column': name},
        lambda name: _('Sort by %(column)s (yes first)') % {'column': name},
    ),
}


@dataclass(frozen=True)
class SortOption:
    """Render context for one directional sort caret link."""

    key: str
    icon: str
    href: str
    label: str
    is_active: bool


class SortLinksContext(TypedDict):
    """Template context returned by the sort_links inclusion tag."""

    sort_options: list[SortOption]


def _build_sort_href(request: HttpRequest, sort_key: str | None) -> str:
    params = request.GET.copy()
    params.pop('page', None)
    if sort_key is None:
        params.pop('sort', None)
    else:
        params['sort'] = sort_key
    encoded = params.urlencode()
    return f'?{encoded}' if encoded else '?'


@register.inclusion_tag('orga/includes/sort_links.html', takes_context=True)
def sort_links(
    context: template.Context,
    field: str,
    name: str,
    kind: str = 'text',
    up_key: str | None = None,
    down_key: str | None = None,
    up_label: str | None = None,
    down_label: str | None = None,
) -> SortLinksContext:
    """Render paired up/down sort links with consistent direction, labels, and toggle-off."""
    if kind not in _DIRECTION_LABELS:
        raise ValueError(f'Unknown sort kind: {kind!r}')

    request: HttpRequest = context['request']
    current_sort: str = context.get('current_sort') or ''
    resolved_up_key = up_key or field
    resolved_down_key = down_key or f'-{field}'
    default_up_label, default_down_label = _DIRECTION_LABELS[kind]

    options = []
    for key, icon, base_label in (
        (resolved_up_key, 'up', up_label or default_up_label(str(name))),
        (resolved_down_key, 'down', down_label or default_down_label(str(name))),
    ):
        is_active = current_sort == key
        label = _('%s — click to remove sorting') % base_label if is_active else str(base_label)
        href = _build_sort_href(request, None if is_active else key)
        options.append(SortOption(key=key, icon=icon, href=href, label=label, is_active=is_active))

    return {'sort_options': options}


@register.simple_tag(takes_context=True)
def clear_sort_url(context: template.Context) -> str:
    """Link to the current list without column sorting, keeping search terms and filters."""
    return _build_sort_href(context['request'], None)
