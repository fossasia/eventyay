import json
import shutil
import subprocess
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from django.urls import reverse

import eventyay
from eventyay.base.models import Organizer, Team


TYPEAHEAD_JS = Path(eventyay.__file__).parent / 'static' / 'orga' / 'js' / 'typeahead.js'
ORGA_TEMPLATES = Path(eventyay.__file__).parent / 'orga' / 'templates' / 'orga'


def _run_typeahead_js(organizer_attr, query, results=None):
    node = shutil.which('node')
    if not node:
        pytest.skip('node is not installed')
    js_source = TYPEAHEAD_JS.read_text(encoding='utf-8')
    mock_results = [] if results is None else results
    runner = f"""
const fetchedUrls = [];
const renderedItems = [];
const listeners = {{}};
const makeNode = (tag) => ({{
    tag,
    href: '',
    className: '',
    children: [],
    textContent: '',
    append(...nodes) {{
        for (const node of nodes) {{
            this.children.push(typeof node === 'string' ? {{ tag: '#text', textContent: node }} : node);
        }}
    }},
}});
const listEl = {{
    innerHTML: '',
    append(el) {{ renderedItems.push(el); }},
}};
const searchInput = {{
    value: {json.dumps(query)},
    classList: {{ remove() {{}}, add() {{}} }},
    addEventListener(type, fn) {{ listeners[type] = fn; }},
    focus() {{}},
}};
const searchWrapper = {{
    getAttribute(name) {{
        if (name === 'data-source') return '/orga/nav/typeahead/';
        if (name === 'data-organizer') return {json.dumps(organizer_attr)};
        return null;
    }},
    querySelector(selector) {{
        if (selector === 'ul') return listEl;
        return null;
    }},
    querySelectorAll() {{ return []; }},
}};
const wrapper = {{
    querySelector(selector) {{
        if (selector === '.summary-div') return {{ open: false, click() {{}} }};
        if (selector === 'input') return searchInput;
        if (selector === '#nav-search-input-wrapper') return searchWrapper;
        return null;
    }},
    addEventListener() {{}},
    getAttribute() {{ return null; }},
}};
const document = {{
    createElement(tag) {{ return makeNode(tag); }},
    createTextNode(text) {{ return {{ tag: '#text', textContent: text }}; }},
    querySelector(selector) {{
        if (selector === '#nav-search-wrapper') return wrapper;
        return null;
    }},
    addEventListener() {{}},
}};
const fetch = (url) => {{
    fetchedUrls.push(url);
    return Promise.resolve({{ json: () => Promise.resolve({{ results: {json.dumps(mock_results)} }}) }});
}};
const onReady = (fn) => fn();
const location = {{ href: '' }};
{js_source}
listeners.input();
setTimeout(() => console.log(JSON.stringify({{ urls: fetchedUrls, items: renderedItems }})), 10);
"""
    proc = subprocess.run(
        [node, '-e', runner],
        check=True,
        capture_output=True,
        text=True,
    )
    return json.loads(proc.stdout)


@pytest.mark.parametrize(
    ('organizer_attr', 'query', 'expected_organizer'),
    [
        ('42', 'alice', '42'),
        (' 42 ', 'alice & bob', '42'),
        ('', 'alice', None),
        ('   ', 'alice', None),
        (None, 'alice', None),
    ],
)
def test_typeahead_js_sends_organizer_param_only_when_present(organizer_attr, query, expected_organizer):
    urls = _run_typeahead_js(organizer_attr, query)['urls']
    assert len(urls) == 1
    parsed = urlsplit(urls[0])
    assert parsed.path == '/orga/nav/typeahead/'
    params = parse_qs(parsed.query, keep_blank_values=True)
    assert params['query'] == [query]
    assert 'organiser' not in params
    if expected_organizer is None:
        assert 'organizer' not in params
    else:
        assert params['organizer'] == [expected_organizer]


def test_typeahead_js_and_templates_use_consistent_data_organizer_attribute():
    js_source = TYPEAHEAD_JS.read_text(encoding='utf-8')
    assert 'data-organizer' in js_source
    assert 'data-organiser' not in js_source
    assert '&organiser=' not in js_source

    for template_name in ('base.html', 'user.html'):
        template_source = (ORGA_TEMPLATES / template_name).read_text(encoding='utf-8')
        assert 'data-organizer=' in template_source
        assert 'data-organiser=' not in template_source


def test_typeahead_js_renders_organizer_result_as_non_empty_link():
    mock_results = [
        {'type': 'user', 'name': 'Alice Example', 'url': '/orga/me'},
        {'type': 'organizer', 'name': 'Test Organizer', 'url': '/orga/organizer/testorg/'},
    ]
    items = _run_typeahead_js('1', 'alice@example.com', results=mock_results)['items']
    assert len(items) == 2

    organizer_li = items[1]
    assert organizer_li['tag'] == 'li'
    link = organizer_li['children'][0]
    assert link['tag'] == 'a'
    assert link['href'] == '/orga/organizer/testorg/'
    assert len(link['children']) == 1

    title_span = link['children'][0]
    assert title_span['tag'] == 'span'
    assert title_span['className'] == 'search-title'
    assert title_span['children'][0]['tag'] == 'i'
    assert title_span['children'][0]['className'] == 'fa fa-fw fa-users'
    assert any(child.get('textContent') == 'Test Organizer' for child in title_span['children'])


@pytest.mark.django_db
def test_nav_typeahead_pins_active_organizer_when_query_matches_user(authenticated_client, user, organizer, team):
    other_organizer = Organizer.objects.create(name='Other Org', slug='other-org')
    other_team = Team.objects.create(organizer=other_organizer, name='Other Team', all_events=True)
    other_team.members.add(user)

    url = reverse('orga:nav.typeahead')

    response = authenticated_client.get(url, {'organizer': str(organizer.pk), 'query': user.email})
    assert response.status_code == 200
    results = response.json()['results']
    assert len(results) >= 2
    assert results[0]['type'] == 'user'
    assert results[1]['type'] == 'organizer'
    assert results[1]['name'] == str(organizer.name)
    assert all(r['name'] != 'Other Org' for r in results)


@pytest.mark.django_db
@pytest.mark.parametrize('organizer_param', [None, ''])
def test_nav_typeahead_without_organizer_does_not_pin_unrelated_organizer(
    authenticated_client, user, organizer, team, organizer_param
):
    url = reverse('orga:nav.typeahead')
    params = {'query': user.email}
    if organizer_param is not None:
        params['organizer'] = organizer_param

    response = authenticated_client.get(url, params)
    assert response.status_code == 200
    results = response.json()['results']
    assert len(results) == 1
    assert results[0]['type'] == 'user'
