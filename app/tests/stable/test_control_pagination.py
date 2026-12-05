from html import unescape
from re import findall
from urllib.parse import parse_qs, urlsplit

import pytest
from django.core.paginator import Paginator
from django.template.loader import render_to_string
from django.test import RequestFactory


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
        assert query == {'page': [page], 'status': ['paid', 'pending'], 'search': ['a&b']}
