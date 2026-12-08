import re
from html import unescape
from urllib.parse import parse_qs

from django.core.paginator import Paginator
from django.template.loader import render_to_string
from django.test import RequestFactory


def test_previous_and_next_pagination_links_keep_session_page_size():
    request = RequestFactory().get('/?tab=upcoming')
    page_obj = Paginator(range(200), 50).page(2)

    html = render_to_string(
        'pretixcontrol/pagination.html',
        {
            'request': request,
            'is_paginated': True,
            'page_obj': page_obj,
            'page_size': 50,
            'pagination_hash': '',
        },
    )

    page_links = [
        parse_qs(unescape(href))
        for href in re.findall(r'href="\?([^\"]+)"', html)
        if 'page=' in unescape(href) and 'page_size=50' in unescape(href)
    ]

    assert {query['page'][0] for query in page_links} >= {'1', '3'}
    assert all(query['page_size'] == ['50'] for query in page_links)
    assert all(query['tab'] == ['upcoming'] for query in page_links)
