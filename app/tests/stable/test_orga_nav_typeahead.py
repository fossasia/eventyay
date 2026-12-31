import json
import shutil
import subprocess
from html.parser import HTMLParser
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import pytest
from django.contrib.auth import get_user_model
from django.contrib.sessions.backends.db import SessionStore
from django.db import connection
from django.template.loader import render_to_string
from django.test import RequestFactory
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django_scopes import scope

import eventyay
from eventyay.base.models import Event, Organizer, SpeakerProfile, Submission, SubmissionType, Team, Track
from eventyay.talk_rules.orga import enforces_hide_speaker_names


TYPEAHEAD_JS = Path(eventyay.__file__).parent / 'static' / 'orga' / 'js' / 'typeahead.js'


class _DataOrganizerParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.wrapper_attrs = None
        self.other_data_organizer_elements = []
        self.data_organiser_elements = []

    def handle_starttag(self, tag, attrs):
        attr_map = dict(attrs)
        elem_id = attr_map.get('id')
        if elem_id == 'nav-search-input-wrapper':
            self.wrapper_attrs = attr_map
        elif 'data-organizer' in attr_map:
            self.other_data_organizer_elements.append((tag, elem_id, attr_map.get('data-organizer')))
        if 'data-organiser' in attr_map:
            self.data_organiser_elements.append((tag, elem_id))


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


def test_typeahead_js_uses_consistent_data_organizer_attribute():
    js_source = TYPEAHEAD_JS.read_text(encoding='utf-8')
    assert 'data-organizer' in js_source
    assert 'data-organiser' not in js_source
    assert '&organiser=' not in js_source


def test_typeahead_js_ignores_stale_json_response():
    node = shutil.which('node')
    if not node:
        pytest.skip('node is not installed')
    js_source = TYPEAHEAD_JS.read_text(encoding='utf-8')
    runner = f"""
const pending = [];
let renderedItems = [];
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
    value: '',
    classList: {{ remove() {{}}, add() {{}} }},
    addEventListener(type, fn) {{ listeners[type] = fn; }},
    focus() {{}},
}};
const searchWrapper = {{
    getAttribute(name) {{
        if (name === 'data-source') return '/orga/nav/typeahead/';
        if (name === 'data-organizer') return '1';
        return null;
    }},
    querySelector(selector) {{
        if (selector === 'ul') return listEl;
        return null;
    }},
    querySelectorAll() {{
        return renderedItems.length ? [{{ remove() {{ renderedItems = []; }} }}] : [];
    }},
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
const fetch = () => new Promise((resolve) => pending.push(resolve));
const onReady = (fn) => fn();
const location = {{ href: '' }};
{js_source}
;(async () => {{
    // Trigger query 1 ("a"), resolve fetch headers while lastQuery is still "a",
    // but defer its JSON parsing until after query 2 ("ab") has rendered.
    searchInput.value = 'a';
    listeners.input();

    let resolveStaleJson;
    pending[0]({{
        json: () => new Promise((resolve) => {{ resolveStaleJson = resolve; }}),
    }});
    await Promise.resolve();

    // Now trigger query 2 ("ab") and finish rendering its results.
    searchInput.value = 'ab';
    listeners.input();
    pending[1]({{
        json: () => Promise.resolve({{
            results: [{{ type: 'organizer', name: 'Fresh Result', url: '/orga/organizer/fresh/' }}],
        }}),
    }});
    await new Promise((resolve) => setTimeout(resolve, 10));

    // Finally resolve the stale query 1 JSON body.
    resolveStaleJson({{
        results: [{{ type: 'organizer', name: 'Stale Result', url: '/orga/organizer/stale/' }}],
    }});
    await new Promise((resolve) => setTimeout(resolve, 10));

    console.log(JSON.stringify(renderedItems));
}})();
"""
    proc = subprocess.run(
        [node, '-e', runner],
        check=True,
        capture_output=True,
        text=True,
    )
    items = json.loads(proc.stdout)
    assert len(items) == 1
    link = items[0]['children'][0]
    assert link['href'] == '/orga/organizer/fresh/'
    assert any(child.get('textContent') == 'Fresh Result' for child in link['children'][0]['children'])


@pytest.mark.django_db
@pytest.mark.parametrize('template_name', ['orga/base.html', 'orga/user.html'])
@pytest.mark.parametrize('context_kind', ['event', 'organizer', 'none'])
def test_templates_render_data_organizer_on_search_wrapper_only(user, organizer, event, template_name, context_kind):
    rf = RequestFactory()
    request = rf.get('/orga/')
    request.user = user
    request.LANGUAGE_CODE = 'en'
    request.session = SessionStore()
    request.session.save()
    expected = ''
    if context_kind == 'event':
        request.event = event
        request.organizer = event.organizer
        expected = str(event.organizer.pk)
    elif context_kind == 'organizer':
        request.organizer = organizer
        expected = str(organizer.pk)

    html = render_to_string(
        template_name,
        {'request': request, 'user': user, 'url_name': '', 'html_locale': 'en', 'site_name': 'eventyay'},
        request=request,
    )
    parser = _DataOrganizerParser()
    parser.feed(html)

    assert parser.wrapper_attrs is not None
    assert parser.wrapper_attrs.get('data-organizer') == expected
    assert parser.other_data_organizer_elements == []
    assert parser.data_organiser_elements == []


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


@pytest.mark.django_db
def test_nav_typeahead_filters_events_by_organizer_param(authenticated_client, user, organizer, event, team):
    other_organizer = Organizer.objects.create(name='Other Org', slug='other-org')
    other_team = Team.objects.create(
        organizer=other_organizer,
        name='Other Team',
        all_events=True,
        can_change_event_settings=True,
    )
    other_team.members.add(user)
    other_event = Event.objects.create(
        organizer=other_organizer,
        name='Test Event Two',
        slug='test-event-two',
        date_from=event.date_from,
        date_to=event.date_to,
        currency='USD',
        locale='en',
        is_public=True,
        live=True,
        email='other@example.com',
    )

    url = reverse('orga:nav.typeahead')
    response = authenticated_client.get(url, {'organizer': str(organizer.pk), 'query': 'Test Event'})
    assert response.status_code == 200
    event_results = [r for r in response.json()['results'] if r['type'] == 'event']
    assert [r['name'] for r in event_results] == [str(event.name)]
    assert all(r['name'] != str(other_event.name) for r in event_results)

    invalid_response = authenticated_client.get(url, {'organizer': 'not-a-number', 'query': 'Test Event'})
    assert invalid_response.status_code == 200
    assert [r for r in invalid_response.json()['results'] if r['type'] == 'event'] == []


@pytest.mark.django_db
def test_nav_typeahead_enforces_track_limits_for_submissions_and_speakers(authenticated_client, user, organizer, event):
    User = get_user_model()
    with scope(event=event):
        submission_type = SubmissionType.objects.create(event=event, name='Talk', default_duration=30)
        allowed_track = Track.objects.create(event=event, name='Allowed Track')
        restricted_track = Track.objects.create(event=event, name='Restricted Track')
        allowed_speaker_user = User.objects.create_user(
            email='allowed-speaker@example.com',
            password='pw',
            fullname='Searchable Allowed Speaker',
        )
        restricted_speaker_user = User.objects.create_user(
            email='restricted-speaker@example.com',
            password='pw',
            fullname='Searchable Restricted Speaker',
        )
        SpeakerProfile.objects.create(event=event, user=allowed_speaker_user)
        SpeakerProfile.objects.create(event=event, user=restricted_speaker_user)
        allowed_submission = Submission.objects.create(
            event=event,
            submission_type=submission_type,
            title='Searchable Allowed Talk',
            track=allowed_track,
        )
        allowed_submission.speakers.add(allowed_speaker_user)
        restricted_submission = Submission.objects.create(
            event=event,
            submission_type=submission_type,
            title='Searchable Restricted Talk',
            track=restricted_track,
        )
        restricted_submission.speakers.add(restricted_speaker_user)

    limited_team = Team.objects.create(
        organizer=organizer,
        name='Track Limited Team',
        all_events=True,
        can_change_submissions=True,
    )
    limited_team.members.add(user)
    with scope(event=event):
        limited_team.limit_tracks.add(allowed_track)

    response = authenticated_client.get(reverse('orga:nav.typeahead'), {'query': 'Searchable'})
    assert response.status_code == 200
    results = response.json()['results']
    submission_names = [r['name'] for r in results if r['type'] == 'submission']
    speaker_names = [r['name'] for r in results if r['type'] == 'speaker']

    assert any('Searchable Allowed Talk' in name for name in submission_names)
    assert not any('Searchable Restricted Talk' in name for name in submission_names)
    assert any('Searchable Allowed Speaker' in name for name in speaker_names)
    assert not any('Searchable Restricted Speaker' in name for name in speaker_names)


@pytest.mark.django_db
@pytest.mark.parametrize('hide_speaker_names', [True, False])
def test_nav_typeahead_respects_enforced_speaker_anonymity(
    authenticated_client, user, organizer, event, hide_speaker_names
):
    User = get_user_model()
    with scope(event=event):
        submission_type = SubmissionType.objects.create(event=event, name='Talk', default_duration=30)
        speaker_user = User.objects.create_user(
            email='anon-speaker@example.com',
            password='pw',
            fullname='Anonymous Target Speaker',
        )
        SpeakerProfile.objects.create(event=event, user=speaker_user)
        submission = Submission.objects.create(
            event=event,
            submission_type=submission_type,
            title='Anonymous Target Talk',
        )
        submission.speakers.add(speaker_user)

    team = Team.objects.create(
        organizer=organizer,
        name='Submission Team',
        all_events=True,
        can_change_submissions=True,
        force_hide_speaker_names=hide_speaker_names,
    )
    team.members.add(user)

    response = authenticated_client.get(reverse('orga:nav.typeahead'), {'query': 'Anonymous Target'})
    assert response.status_code == 200
    results = response.json()['results']
    submission_names = [r['name'] for r in results if r['type'] == 'submission']
    speaker_names = [r['name'] for r in results if r['type'] == 'speaker']

    assert any('Anonymous Target Talk' in name for name in submission_names)
    if hide_speaker_names:
        assert speaker_names == []
    else:
        assert any('Anonymous Target Speaker' in name for name in speaker_names)


@pytest.mark.django_db
@pytest.mark.parametrize('hide_speaker_names', [True, False])
def test_nav_typeahead_staff_session_respects_enforced_speaker_anonymity(
    client, staff_user, organizer, event, hide_speaker_names
):
    User = get_user_model()
    with scope(event=event):
        submission_type = SubmissionType.objects.create(event=event, name='Talk', default_duration=30)
        speaker_user = User.objects.create_user(
            email='staff-anon-speaker@example.com',
            password='pw',
            fullname='Staff Anon Target Speaker',
        )
        SpeakerProfile.objects.create(event=event, user=speaker_user)
        submission = Submission.objects.create(
            event=event,
            submission_type=submission_type,
            title='Staff Anon Target Talk',
        )
        submission.speakers.add(speaker_user)

    team = Team.objects.create(
        organizer=organizer,
        name='Staff Submission Team',
        all_events=True,
        can_change_submissions=True,
        force_hide_speaker_names=hide_speaker_names,
    )
    team.members.add(staff_user)

    client.force_login(staff_user)
    with patch.object(User, 'has_active_staff_session', return_value=True):
        response = client.get(reverse('orga:nav.typeahead'), {'query': 'Staff Anon Target'})

    assert response.status_code == 200
    results = response.json()['results']
    submission_names = [r['name'] for r in results if r['type'] == 'submission']
    speaker_names = [r['name'] for r in results if r['type'] == 'speaker']

    assert any('Staff Anon Target Talk' in name for name in submission_names)
    if hide_speaker_names:
        assert speaker_names == []
    else:
        assert any('Staff Anon Target Speaker' in name for name in speaker_names)


@pytest.mark.django_db
def test_nav_typeahead_staff_visible_speakers_match_enforces_hide_speaker_names(client, staff_user, organizer, event):
    """Verify correlated Exists query matches enforces_hide_speaker_names across all team cases."""
    User = get_user_model()
    other_organizer = Organizer.objects.create(name='Other Anon Org', slug='other-anon-org')

    def make_event(org, slug, name):
        return Event.objects.create(
            organizer=org,
            name=name,
            slug=slug,
            date_from=event.date_from,
            date_to=event.date_to,
            currency='USD',
            locale='en',
            is_public=True,
            live=True,
            email=f'{slug}@example.com',
        )

    event_no_team = make_event(other_organizer, 'evt-no-team', 'No Team Event')
    event_all_hiding = make_event(organizer, 'evt-all-hiding', 'All Hiding Event')
    event_mixed = make_event(other_organizer, 'evt-mixed', 'Mixed Team Event')
    event_unrelated_team = make_event(other_organizer, 'evt-unrelated', 'Unrelated Team Event')
    event_limited_target = make_event(other_organizer, 'evt-limited-target', 'Limited Target Event')
    event_limited_other = make_event(other_organizer, 'evt-limited-other', 'Limited Other Event')

    # All applicable teams hide names (organizer).
    hiding_team = Team.objects.create(
        organizer=organizer,
        name='All Hiding Team',
        all_events=True,
        can_change_submissions=True,
        force_hide_speaker_names=True,
    )
    hiding_team.members.add(staff_user)

    # Event-limited hiding team on other_organizer targeting only event_limited_target.
    limited_hiding_team = Team.objects.create(
        organizer=other_organizer,
        name='Limited Hiding Team',
        all_events=False,
        is_reviewer=True,
        force_hide_speaker_names=True,
    )
    limited_hiding_team.members.add(staff_user)
    limited_hiding_team.limit_events.add(event_limited_target)

    # Mixed hiding and non-hiding teams on event_mixed.
    mixed_hiding = Team.objects.create(
        organizer=other_organizer,
        name='Mixed Hiding Team',
        all_events=False,
        can_change_submissions=True,
        force_hide_speaker_names=True,
    )
    mixed_hiding.members.add(staff_user)
    mixed_hiding.limit_events.add(event_mixed)

    mixed_visible = Team.objects.create(
        organizer=other_organizer,
        name='Mixed Visible Team',
        all_events=False,
        is_reviewer=True,
        force_hide_speaker_names=False,
    )
    mixed_visible.members.add(staff_user)
    mixed_visible.limit_events.add(event_mixed)

    # Unrelated team (neither reviewer nor can_change_submissions) with hiding flag set.
    unrelated_team = Team.objects.create(
        organizer=other_organizer,
        name='Unrelated Hiding Team',
        all_events=False,
        can_view_orders=True,
        force_hide_speaker_names=True,
    )
    unrelated_team.members.add(staff_user)
    unrelated_team.limit_events.add(event_unrelated_team)

    # event_no_team and event_limited_other have no applicable teams for staff_user.
    all_events = [
        event_no_team,
        event_all_hiding,
        event_mixed,
        event_unrelated_team,
        event_limited_target,
        event_limited_other,
    ]
    for ev in all_events:
        with scope(event=ev):
            stype = SubmissionType.objects.create(event=ev, name='Talk', default_duration=30)
            speaker = User.objects.create_user(
                email=f'spk-{ev.slug}@example.com',
                password='pw',
                fullname=f'MatrixSpeaker {ev.slug}',
            )
            SpeakerProfile.objects.create(event=ev, user=speaker)
            sub = Submission.objects.create(event=ev, submission_type=stype, title=f'Talk {ev.slug}')
            sub.speakers.add(speaker)

    client.force_login(staff_user)
    with patch.object(User, 'has_active_staff_session', return_value=True):
        response = client.get(reverse('orga:nav.typeahead'), {'query': 'MatrixSpeaker'})

    assert response.status_code == 200
    returned_speaker_names = {r['name'] for r in response.json()['results'] if r['type'] == 'speaker'}

    for ev in all_events:
        expected_visible = not enforces_hide_speaker_names(staff_user, ev)
        is_returned = any(ev.slug in name for name in returned_speaker_names)
        assert is_returned is expected_visible, f'Mismatch for {ev.slug}: expected visible={expected_visible}'


@pytest.mark.django_db
def test_nav_typeahead_staff_query_count_constant_across_event_count(client, staff_user, organizer, event):
    """Query count must not grow linearly with total event count when matches are fixed."""
    User = get_user_model()
    with scope(event=event):
        stype = SubmissionType.objects.create(event=event, name='Talk', default_duration=30)
        speaker = User.objects.create_user(
            email='qcount-speaker@example.com',
            password='pw',
            fullname='QueryCountUniqueSpeaker',
        )
        SpeakerProfile.objects.create(event=event, user=speaker)
        sub = Submission.objects.create(event=event, submission_type=stype, title='QueryCountUniqueTalk')
        sub.speakers.add(speaker)

    client.force_login(staff_user)
    url = reverse('orga:nav.typeahead')

    with (
        patch.object(User, 'has_active_staff_session', return_value=True),
        CaptureQueriesContext(connection) as small_ctx,
    ):
        resp_small = client.get(url, {'query': 'QueryCountUnique'})
    assert resp_small.status_code == 200

    for idx in range(10):
        Event.objects.create(
            organizer=organizer,
            name=f'Extra Filler Event {idx}',
            slug=f'extra-filler-event-{idx}',
            date_from=event.date_from,
            date_to=event.date_to,
            currency='USD',
            locale='en',
            is_public=True,
            live=True,
            email=f'filler-{idx}@example.com',
        )

    with (
        patch.object(User, 'has_active_staff_session', return_value=True),
        CaptureQueriesContext(connection) as large_ctx,
    ):
        resp_large = client.get(url, {'query': 'QueryCountUnique'})
    assert resp_large.status_code == 200

    assert len(large_ctx) == len(small_ctx)


@pytest.mark.django_db
def test_nav_typeahead_non_staff_query_count_constant_across_event_count(authenticated_client, user, organizer, event):
    """Non-staff query count must stay constant as permitted event count grows."""
    User = get_user_model()
    assert not user.has_active_staff_session(authenticated_client.session.session_key)

    with scope(event=event):
        stype = SubmissionType.objects.create(event=event, name='Talk', default_duration=30)
        allowed_track = Track.objects.create(event=event, name='NonStaff Allowed Track')
        speaker = User.objects.create_user(
            email='nonstaff-qcount-speaker@example.com',
            password='pw',
            fullname='NonStaffQCountSpeaker',
        )
        SpeakerProfile.objects.create(event=event, user=speaker)
        sub = Submission.objects.create(
            event=event,
            submission_type=stype,
            title='NonStaffQCountTalk',
            track=allowed_track,
        )
        sub.speakers.add(speaker)

    team = Team.objects.create(
        organizer=organizer,
        name='NonStaff QueryCount Team',
        all_events=True,
        can_change_submissions=True,
    )
    team.members.add(user)

    url = reverse('orga:nav.typeahead')

    with CaptureQueriesContext(connection) as small_ctx:
        resp_small = authenticated_client.get(url, {'query': 'NonStaffQCount'})
    assert resp_small.status_code == 200
    small_results = resp_small.json()['results']
    assert any('NonStaffQCountTalk' in r['name'] for r in small_results if r['type'] == 'submission')
    assert any('NonStaffQCountSpeaker' in r['name'] for r in small_results if r['type'] == 'speaker')

    for idx in range(10):
        Event.objects.create(
            organizer=organizer,
            name=f'NonStaff Filler Event {idx}',
            slug=f'nonstaff-filler-event-{idx}',
            date_from=event.date_from,
            date_to=event.date_to,
            currency='USD',
            locale='en',
            is_public=True,
            live=True,
            email=f'nonstaff-filler-{idx}@example.com',
        )

    with CaptureQueriesContext(connection) as large_ctx:
        resp_large = authenticated_client.get(url, {'query': 'NonStaffQCount'})
    assert resp_large.status_code == 200
    large_results = resp_large.json()['results']
    assert any('NonStaffQCountTalk' in r['name'] for r in large_results if r['type'] == 'submission')
    assert any('NonStaffQCountSpeaker' in r['name'] for r in large_results if r['type'] == 'speaker')

    assert len(large_ctx) == len(small_ctx)


@pytest.mark.django_db
def test_nav_typeahead_non_staff_scoping_tracks_and_anonymity_matrix(authenticated_client, user, organizer, event):
    """Verify batched non-staff queries preserve event scoping, track limits, and speaker anonymity."""
    User = get_user_model()
    other_organizer = Organizer.objects.create(name='Unpermitted Org', slug='unpermitted-org')

    def make_event(org, slug, name):
        return Event.objects.create(
            organizer=org,
            name=name,
            slug=slug,
            date_from=event.date_from,
            date_to=event.date_to,
            currency='USD',
            locale='en',
            is_public=True,
            live=True,
            email=f'{slug}@example.com',
        )

    event_other_no_tracks = make_event(organizer, 'ns-other-no-tracks', 'NS Other No Tracks')
    event_hidden_speakers = make_event(organizer, 'ns-hidden-speakers', 'NS Hidden Speakers')
    event_unpermitted = make_event(other_organizer, 'ns-unpermitted', 'NS Unpermitted Event')

    # Event with allowed track, restricted track, and untracked submission.
    with scope(event=event):
        stype = SubmissionType.objects.create(event=event, name='Talk', default_duration=30)
        allowed_track = Track.objects.create(event=event, name='Allowed')
        restricted_track = Track.objects.create(event=event, name='Restricted')

        spk_allowed = User.objects.create_user(
            email='ns-spk-allowed@example.com', password='pw', fullname='NSMatrix Allowed Speaker'
        )
        spk_restricted = User.objects.create_user(
            email='ns-spk-restricted@example.com', password='pw', fullname='NSMatrix Restricted Speaker'
        )
        spk_untracked = User.objects.create_user(
            email='ns-spk-untracked@example.com', password='pw', fullname='NSMatrix Untracked Speaker'
        )
        SpeakerProfile.objects.create(event=event, user=spk_allowed)
        SpeakerProfile.objects.create(event=event, user=spk_restricted)
        SpeakerProfile.objects.create(event=event, user=spk_untracked)

        sub_allowed = Submission.objects.create(
            event=event, submission_type=stype, title='NSMatrix Allowed Talk', track=allowed_track
        )
        sub_allowed.speakers.add(spk_allowed)
        sub_restricted = Submission.objects.create(
            event=event, submission_type=stype, title='NSMatrix Restricted Talk', track=restricted_track
        )
        sub_restricted.speakers.add(spk_restricted)
        sub_untracked = Submission.objects.create(
            event=event, submission_type=stype, title='NSMatrix Untracked Talk', track=None
        )
        sub_untracked.speakers.add(spk_untracked)

    # Team limited to allowed_track on `event` (also applies to event_other_no_tracks via all_events=True,
    # where limit_tracks is non-empty and matches no tracks in that event).
    track_limited_team = Team.objects.create(
        organizer=organizer,
        name='NS Track Limited Team',
        all_events=True,
        can_change_submissions=True,
    )
    track_limited_team.members.add(user)
    with scope(event=event):
        track_limited_team.limit_tracks.add(allowed_track)

    # Second event with no matching tracks for track_limited_team.
    with scope(event=event_other_no_tracks):
        stype_other = SubmissionType.objects.create(event=event_other_no_tracks, name='Talk', default_duration=30)
        spk_other = User.objects.create_user(
            email='ns-spk-other@example.com', password='pw', fullname='NSMatrix OtherEvent Speaker'
        )
        SpeakerProfile.objects.create(event=event_other_no_tracks, user=spk_other)
        sub_other = Submission.objects.create(
            event=event_other_no_tracks, submission_type=stype_other, title='NSMatrix OtherEvent Talk'
        )
        sub_other.speakers.add(spk_other)

    # Third event where the user's ONLY applicable team enforces speaker anonymity.
    hidden_org = Organizer.objects.create(name='Hidden Speaker Org', slug='hidden-speaker-org')
    event_hidden_speakers.organizer = hidden_org
    event_hidden_speakers.save(update_fields=['organizer'])
    with scope(event=event_hidden_speakers):
        stype_hidden = SubmissionType.objects.create(event=event_hidden_speakers, name='Talk', default_duration=30)
        spk_hidden = User.objects.create_user(
            email='ns-spk-hidden@example.com', password='pw', fullname='NSMatrix Hidden Speaker'
        )
        SpeakerProfile.objects.create(event=event_hidden_speakers, user=spk_hidden)
        sub_hidden = Submission.objects.create(
            event=event_hidden_speakers, submission_type=stype_hidden, title='NSMatrix Hidden Talk'
        )
        sub_hidden.speakers.add(spk_hidden)
    hidden_team = Team.objects.create(
        organizer=hidden_org,
        name='NS Hidden Team',
        all_events=True,
        can_change_submissions=True,
        force_hide_speaker_names=True,
    )
    hidden_team.members.add(user)

    # Fourth event under an organizer where the user has NO team access.
    with scope(event=event_unpermitted):
        stype_unperm = SubmissionType.objects.create(event=event_unpermitted, name='Talk', default_duration=30)
        spk_unperm = User.objects.create_user(
            email='ns-spk-unperm@example.com', password='pw', fullname='NSMatrix Unpermitted Speaker'
        )
        SpeakerProfile.objects.create(event=event_unpermitted, user=spk_unperm)
        sub_unperm = Submission.objects.create(
            event=event_unpermitted, submission_type=stype_unperm, title='NSMatrix Unpermitted Talk'
        )
        sub_unperm.speakers.add(spk_unperm)

    response = authenticated_client.get(reverse('orga:nav.typeahead'), {'query': 'NSMatrix'})
    assert response.status_code == 200
    results = response.json()['results']
    submission_names = [r['name'] for r in results if r['type'] == 'submission']
    speaker_names = [r['name'] for r in results if r['type'] == 'speaker']

    assert any('NSMatrix Allowed Talk' in name for name in submission_names)
    assert any('NSMatrix Hidden Talk' in name for name in submission_names)
    assert not any('NSMatrix Restricted Talk' in name for name in submission_names)
    assert not any('NSMatrix Untracked Talk' in name for name in submission_names)
    assert not any('NSMatrix OtherEvent Talk' in name for name in submission_names)
    assert not any('NSMatrix Unpermitted Talk' in name for name in submission_names)

    assert any('NSMatrix Allowed Speaker' in name for name in speaker_names)
    assert not any('NSMatrix Restricted Speaker' in name for name in speaker_names)
    assert not any('NSMatrix Untracked Speaker' in name for name in speaker_names)
    assert not any('NSMatrix OtherEvent Speaker' in name for name in speaker_names)
    assert not any('NSMatrix Hidden Speaker' in name for name in speaker_names)
    assert not any('NSMatrix Unpermitted Speaker' in name for name in speaker_names)


@pytest.mark.django_db
@pytest.mark.parametrize('hide_speaker_emails', [True, False])
def test_nav_typeahead_hides_email_match_when_speaker_emails_hidden(
    authenticated_client, user, organizer, event, hide_speaker_emails
):
    User = get_user_model()
    speaker_email = 'hidden-email-target@example.com'
    with scope(event=event):
        submission_type = SubmissionType.objects.create(event=event, name='Talk', default_duration=30)
        speaker_user = User.objects.create_user(
            email=speaker_email,
            password='pw',
            fullname='Email Guarded Speaker',
        )
        SpeakerProfile.objects.create(event=event, user=speaker_user)
        submission = Submission.objects.create(
            event=event,
            submission_type=submission_type,
            title='Email Guarded Talk',
        )
        submission.speakers.add(speaker_user)

    team = Team.objects.create(
        organizer=organizer,
        name='Reviewer Email Visibility Team',
        all_events=True,
        can_change_submissions=True,
        is_reviewer=True,
        force_hide_speaker_names=False,
        force_hide_speaker_emails=hide_speaker_emails,
    )
    team.members.add(user)

    url = reverse('orga:nav.typeahead')

    name_resp = authenticated_client.get(url, {'query': 'Email Guarded Speaker'})
    assert name_resp.status_code == 200
    name_speakers = [r['name'] for r in name_resp.json()['results'] if r['type'] == 'speaker']
    assert any('Email Guarded Speaker' in name for name in name_speakers)

    email_resp = authenticated_client.get(url, {'query': speaker_email})
    assert email_resp.status_code == 200
    email_speakers = [r['name'] for r in email_resp.json()['results'] if r['type'] == 'speaker']
    if hide_speaker_emails:
        assert email_speakers == []
    else:
        assert any('Email Guarded Speaker' in name for name in email_speakers)
