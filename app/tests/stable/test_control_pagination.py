from html import unescape
from re import findall
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
from django.core.paginator import Paginator
from django.template.loader import render_to_string
from django.test import RequestFactory

from eventyay.common.views.mixins import PaginationMixin
from eventyay.control.views import PaginationMixin as ControlPaginationMixin


@pytest.mark.parametrize(
    ('query_page_size', 'effective_page_size', 'expected_page_size'),
    [
        ('', 20, ['20']),
        ('&page_size=50', 50, ['50']),
        ('&page_size=1000', 250, ['250']),
        ('&page_size=50', None, ['50']),
        ('', None, None),
    ],
    ids=['session-size', 'explicit-size', 'clamped-size', 'query-only-size', 'no-size'],
)
def test_pagination_navigation_preserves_page_size(
    query_page_size: str, effective_page_size: int | None, expected_page_size: list[str] | None
) -> None:
    request = RequestFactory().get(f'/orders/?page=2&status=paid&status=pending&search=a%26b{query_page_size}')
    context = {
        'request': request,
        'page_obj': Paginator(range(1000), effective_page_size or 25).page(2),
        'is_paginated': True,
        'pagination_hash': 'orders',
    }
    if effective_page_size is not None:
        context['page_size'] = effective_page_size

    rendered = render_to_string('pretixcontrol/pagination.html', context)
    links = findall('href="([^"]+)"', rendered)
    for link, page in zip(links[:2], ['1', '3'], strict=True):
        url = urlsplit(unescape(link))
        query = parse_qs(url.query)
        assert url.fragment == 'orders'
        assert query.pop('page_size', None) == expected_page_size
        assert query.pop('page_size_source', None) == (['navigation'] if effective_page_size else None)
        assert query == {'page': [page], 'status': ['paid', 'pending'], 'search': ['a&b']}


@pytest.mark.parametrize('mixin_class', [PaginationMixin, ControlPaginationMixin], ids=['common', 'control'])
def test_older_navigation_link_does_not_change_saved_page_size(
    mixin_class: type[PaginationMixin] | type[ControlPaginationMixin],
) -> None:
    factory = RequestFactory()
    session_key = 'stored_page_size_orders'
    session = {session_key: 20}
    mixin = mixin_class()

    def request_size(path: str) -> int:
        mixin.request = factory.get(path)
        mixin.request.session = session
        mixin.request.resolver_match = SimpleNamespace(url_name='orders')
        return mixin.get_paginate_by(None)

    def render(size: int) -> list[str]:
        return [
            unescape(link)
            for link in findall(
                'href="([^"]+)"',
                render_to_string(
                    'pretixcontrol/pagination.html',
                    {
                        'request': mixin.request,
                        'page_obj': Paginator(range(80), size).page(int(mixin.request.GET.get('page', 1))),
                        'is_paginated': True,
                        'page_size': size,
                    },
                ),
            )
        ]

    old_next = render(request_size('/orders/?page=2'))[1]
    assert request_size('/orders/?page_size=100&page=1') == 100
    assert request_size(f'/orders/{old_next}') == 20
    assert session[session_key] == 100

    size_links = render(20)[2:]
    assert all('page_size_source' not in parse_qs(urlsplit(link).query) for link in size_links)
    assert request_size(f'/orders/{size_links[1]}') == 50
    assert session[session_key] == 50
