import pytest
from bs4 import BeautifulSoup
from django.template import RequestContext
from django.template.loader import get_template
from django.template.loader_tags import BlockNode
from django.test import RequestFactory
from django.utils import translation


@pytest.mark.parametrize(
    ('template', 'columns'),
    [
        ('orga/schedule/room/list.html', [('Name', 'name'), ('Capacity', 'capacity')]),
        ('orga/cfp/track/list.html', [('Track', 'name'), ('Color', 'color'), ('Proposals', 'proposals')]),
        (
            'orga/cfp/submissiontype/list.html',
            [('Session type', 'name'), ('Proposals', 'proposals'), ('Default duration', 'default_duration')],
        ),
    ],
)
@pytest.mark.parametrize('sort', ['', 'name', '-name'])
@translation.override('en')
def test_settings_headings_keep_separate_sort_controls(template, columns, sort):
    request = RequestFactory().get('/', {'sort': sort} if sort else {})
    django_template = get_template(template).template
    nodes = django_template.nodelist.get_nodes_by_type(BlockNode)
    content = next(node for node in nodes if node.name == 'list_content')
    context = RequestContext(request, {'can_reorder': True, 'request': request})
    context.template = django_template
    html = content.render(context)

    headers = BeautifulSoup(html, 'html.parser').select('table thead th')
    assert len(headers) == len(columns) + 1
    for header, (label, key) in zip(headers[:-1], columns, strict=True):
        assert label in [text.strip() for text in header.find_all(string=True, recursive=False)]
        links = header.select('a')
        assert len(links) == 2
        assert {link['href'].split('sort=')[1].split('&')[0] for link in links} == {key, f'-{key}'}
