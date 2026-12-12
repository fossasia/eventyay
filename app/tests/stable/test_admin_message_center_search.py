"""Event and organiser search in the admin message center (issue #5915)."""

import pytest
from django.urls import reverse
from django.utils.timezone import now

from eventyay.base.models import Event, Organizer
from eventyay.base.models.auth import StaffSession
from eventyay.control.forms.admin.admin_messages import AdminComposeForm


@pytest.fixture
def admin_session_client(client, staff_user):
    """A client with an active admin session, as the message center requires."""
    client.force_login(staff_user)
    session = client.session
    session.save()
    StaffSession.objects.create(user=staff_user, session_key=session.session_key)
    return client


def _select2_ids(response):
    assert response.status_code == 200
    return {result['id'] for result in response.json()['results']}


def _make_organizer(name, slug):
    return Organizer.objects.create(name=name, slug=slug)


def _make_event(organizer, name, slug):
    return Event.objects.create(
        organizer=organizer,
        name=name,
        slug=slug,
        date_from=now(),
        currency='EUR',
        locale='en',
    )


@pytest.mark.django_db
def test_compose_form_selector_search_lengths():
    form = AdminComposeForm()
    for name in ('selected_users', 'selected_events', 'selected_organisers'):
        assert form.fields[name].widget.attrs['data-delay'] == 250
    assert form.fields['selected_users'].widget.attrs['data-minimum-input-length'] == 3
    for name in ('selected_events', 'selected_organisers'):
        attrs = form.fields[name].widget.attrs
        assert attrs['data-minimum-input-length'] == 1
        assert attrs['data-select2-url'].endswith('?exact_short=1')


@pytest.mark.django_db
def test_organizer_select2_short_query_matches_exact_name_or_slug(admin_session_client):
    short_name = _make_organizer('AB', 'first-org')
    short_slug = _make_organizer('Some Organiser', 'ab')
    _make_organizer('ABC Corp', 'abc-corp')

    response = admin_session_client.get(reverse('control:organizers.select2'), {'query': ' ab ', 'exact_short': '1'})
    assert _select2_ids(response) == {short_name.pk, short_slug.pk}


@pytest.mark.django_db
def test_organizer_select2_long_query_still_matches_partially(admin_session_client):
    corp = _make_organizer('ABC Corp', 'abc-corp')
    _make_organizer('AB', 'first-org')

    response = admin_session_client.get(reverse('control:organizers.select2'), {'query': 'corp', 'exact_short': '1'})
    assert _select2_ids(response) == {corp.pk}


@pytest.mark.django_db
def test_organizer_select2_short_query_without_flag_is_unchanged(admin_session_client):
    short_name = _make_organizer('AB', 'first-org')
    corp = _make_organizer('ABC Corp', 'abc-corp')

    response = admin_session_client.get(reverse('control:organizers.select2'), {'query': 'ab'})
    assert _select2_ids(response) == {short_name.pk, corp.pk}


@pytest.mark.django_db
@pytest.mark.parametrize('url_name', ['control:organizers.select2', 'control:events.typeahead'])
def test_exact_short_search_ignores_blank_queries(admin_session_client, url_name):
    organizer = _make_organizer('AB', 'first-org')
    _make_event(organizer, 'AI', 'ai')

    for query in ('', '   '):
        response = admin_session_client.get(reverse(url_name), {'query': query, 'exact_short': '1'})
        assert response.json() == {'results': [], 'pagination': {'more': False}}


@pytest.mark.django_db
def test_event_typeahead_short_query_matches_exact_name_in_any_language(admin_session_client):
    organizer = _make_organizer('Organiser', 'organiser')
    plain = _make_event(organizer, 'AI', 'first-event')
    translated = _make_event(organizer, {'en': 'Artificial Intelligence', 'de': 'KI'}, 'second-event')
    _make_event(organizer, 'AI Summit', 'third-event')

    response = admin_session_client.get(reverse('control:events.typeahead'), {'query': 'ai', 'exact_short': '1'})
    assert _select2_ids(response) == {plain.pk}

    response = admin_session_client.get(reverse('control:events.typeahead'), {'query': 'ki', 'exact_short': '1'})
    assert _select2_ids(response) == {translated.pk}


@pytest.mark.django_db
@pytest.mark.parametrize('query', ['ä', 'Ä', 'äö', 'ÄÖ', 'Äö'])
def test_event_typeahead_short_query_ignores_case_of_non_ascii_letters(admin_session_client, query):
    organizer = _make_organizer('Organiser', 'organiser')
    single = _make_event(organizer, {'en': 'Ä'}, 'single-letter')
    pair = _make_event(organizer, {'de': 'äÖ'}, 'two-letters')

    response = admin_session_client.get(reverse('control:events.typeahead'), {'query': query, 'exact_short': '1'})
    assert _select2_ids(response) == ({single.pk} if len(query) == 1 else {pair.pk})


@pytest.mark.django_db
def test_event_typeahead_short_query_does_not_match_language_codes(admin_session_client):
    organizer = _make_organizer('Organiser', 'organiser')
    _make_event(organizer, {'en': 'Conference', 'de': 'Konferenz'}, 'conference')

    for query in ('en', 'de'):
        response = admin_session_client.get(reverse('control:events.typeahead'), {'query': query, 'exact_short': '1'})
        assert _select2_ids(response) == set()


@pytest.mark.django_db
def test_event_typeahead_short_query_matches_slug_and_organiser(admin_session_client):
    by_slug = _make_event(_make_organizer('Organiser', 'organiser'), 'Hackathon', 'hk')
    by_organizer = _make_event(_make_organizer('HK', 'hong-kong'), 'Meetup', 'meetup')

    response = admin_session_client.get(reverse('control:events.typeahead'), {'query': 'HK', 'exact_short': '1'})
    assert _select2_ids(response) == {by_slug.pk, by_organizer.pk}


@pytest.mark.django_db
def test_event_typeahead_long_query_still_matches_partially(admin_session_client):
    organizer = _make_organizer('Organiser', 'organiser')
    summit = _make_event(organizer, 'AI Summit', 'summit')
    _make_event(organizer, 'AI', 'ai')

    response = admin_session_client.get(reverse('control:events.typeahead'), {'query': 'summ', 'exact_short': '1'})
    assert _select2_ids(response) == {summit.pk}
