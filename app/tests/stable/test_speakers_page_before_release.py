"""The "Publish speakers page before schedule release" setting."""

import json
from urllib.parse import urlparse

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.contrib.messages import get_messages
from django.core.cache import cache
from django.urls import reverse
from django_scopes import scope

from eventyay.agenda.views.utils import speaker_public_field_flags
from eventyay.base.models import SpeakerProfile, Submission, SubmissionStates, SubmissionType
from eventyay.base.models.submission import SpeakerRole
from eventyay.talk_rules.agenda import public_speakers_nav_available

User = get_user_model()


@pytest.fixture(autouse=True)
def clear_cache():
    cache.clear()
    yield
    cache.clear()


def _url(event, name, **kwargs):
    return reverse(f'agenda:{name}', kwargs={'event': event.slug, 'organizer': event.organizer.slug, **kwargs})


def _set_flags(event, **flags):
    event.feature_flags.update(flags)
    event.save(update_fields=['feature_flags'])


def _speaker(event, name, *, state=None, featured=False, position=None, biography=''):
    user = User.objects.create_user(email=f'{name.lower().replace(" ", ".")}@example.org', password='x', fullname=name)
    profile = SpeakerProfile.objects.create(
        event=event, user=user, is_featured=featured, position=position, biography=biography
    )
    submission = None
    if state:
        talk_type = SubmissionType.objects.filter(event=event).first() or SubmissionType.objects.create(
            event=event, name='Talk'
        )
        submission = Submission.objects.create(
            event=event, submission_type=talk_type, title=f'Talk by {name}', state=state
        )
        SpeakerRole.objects.create(submission=submission, user=user)
    return profile, submission


def _listed_names(client, event, **params):
    response = client.get(_url(event, 'speakers'), {'format': 'json', **params})
    assert response.status_code == 200, response.status_code
    return [card['name'] for card in response.json()['results']]


def _assert_speakers_page_closed(client, event):
    """Closed means a 404 (no released schedule) or a redirect to the info page with a message."""
    response = client.get(_url(event, 'speakers'), follow=True)
    if response.status_code == 404:
        return
    assert response.request['PATH_INFO'].rstrip('/') == urlparse(str(event.urls.base)).path.rstrip('/')
    assert [str(m) for m in get_messages(response.wsgi_request)]


@pytest.fixture
def line_up(event):
    """Speakers in every state, before any schedule release."""
    with scope(event=event):
        event.talks_published = False
        event.save(update_fields=['talks_published'])
        _set_flags(event, show_schedule=True, show_featured_speakers='never')
        speakers = {
            'accepted': _speaker(event, 'Ada Accepted', state=SubmissionStates.ACCEPTED, biography='Loves compilers'),
            'confirmed': _speaker(event, 'Cy Confirmed', state=SubmissionStates.CONFIRMED),
            'submitted': _speaker(event, 'Sam Submitted', state=SubmissionStates.SUBMITTED),
            'rejected': _speaker(event, 'Rita Rejected', state=SubmissionStates.REJECTED),
            'withdrawn': _speaker(event, 'Wes Withdrawn', state=SubmissionStates.WITHDRAWN),
            'featured_second': _speaker(
                event, 'Zed Featured', state=SubmissionStates.CONFIRMED, featured=True, position=1
            ),
            'featured_first': _speaker(
                event, 'Yan Featured', state=SubmissionStates.ACCEPTED, featured=True, position=0
            ),
            'featured_no_session': _speaker(event, 'Fay Featured', featured=True, position=2),
        }
        # A second accepted session must not list the speaker twice.
        _, first = speakers['accepted']
        second = Submission.objects.create(
            event=event, submission_type=first.submission_type, title='Second talk', state=SubmissionStates.ACCEPTED
        )
        SpeakerRole.objects.create(submission=second, user=first.speakers.first())
    return speakers


@pytest.mark.django_db
def test_setting_off_keeps_speakers_page_closed_before_release(client, event, line_up):
    with scope(event=event):
        assert public_speakers_nav_available(AnonymousUser(), event) is False
    _assert_speakers_page_closed(client, event)


@pytest.mark.django_db
def test_pre_release_list_shows_accepted_and_confirmed_speakers_once(client, event, line_up):
    with scope(event=event):
        _set_flags(event, show_speakers_before_release=True)
        assert public_speakers_nav_available(AnonymousUser(), event) is True

    page = client.get(_url(event, 'speakers'))
    assert page.status_code == 200
    names = _listed_names(client, event)
    # Featured speakers with an accepted session first, in the organizer's order; then everyone else.
    assert names[:2] == ['Yan Featured', 'Zed Featured']
    assert sorted(names[2:]) == ['Ada Accepted', 'Cy Confirmed']
    assert len(names) == 4


@pytest.mark.django_db
@pytest.mark.parametrize('show_featured_speakers', ['never', 'always', 'after_schedule'])
def test_pre_release_list_ignores_featured_speakers_setting(client, event, line_up, show_featured_speakers):
    with scope(event=event):
        _set_flags(event, show_speakers_before_release=True, show_featured_speakers=show_featured_speakers)
    assert len(_listed_names(client, event)) == 4


@pytest.mark.django_db
def test_withdrawing_last_accepted_session_removes_speaker_immediately(client, event, line_up):
    with scope(event=event):
        _set_flags(event, show_speakers_before_release=True)
    assert 'Cy Confirmed' in _listed_names(client, event)

    with scope(event=event):
        _, submission = line_up['confirmed']
        submission.state = SubmissionStates.WITHDRAWN
        submission.save(update_fields=['state'])
    assert 'Cy Confirmed' not in _listed_names(client, event)


@pytest.mark.django_db
def test_switching_setting_off_closes_page_immediately(client, event, line_up):
    with scope(event=event):
        _set_flags(event, show_speakers_before_release=True)
    assert _listed_names(client, event)
    with scope(event=event):
        _set_flags(event, show_speakers_before_release=False)
    _assert_speakers_page_closed(client, event)


@pytest.mark.django_db
def test_search_and_featured_sort_work_and_schedule_filters_are_hidden(client, event, line_up):
    with scope(event=event):
        _set_flags(event, show_speakers_before_release=True)
        # Biographies are public by default, so the biography search applies.
        assert speaker_public_field_flags(event)[1] is True

    assert _listed_names(client, event, q='Cy Conf') == ['Cy Confirmed']
    assert _listed_names(client, event, q='compilers') == ['Ada Accepted']
    assert _listed_names(client, event, featured='true') == ['Yan Featured', 'Zed Featured']
    # The track filter is ignored before release.
    assert len(_listed_names(client, event, track='1')) == 4

    meta = json.loads(client.get(_url(event, 'speakers')).context['speakers_meta_json'])
    assert meta['tracks'] == []
    assert meta['content_locales'] == []
    assert meta['has_featured_speakers'] is True


@pytest.mark.django_db
def test_list_cards_show_sessions_as_to_be_announced(client, event, line_up):
    with scope(event=event):
        _set_flags(event, show_speakers_before_release=True)
    response = client.get(_url(event, 'speakers'), {'format': 'json'})
    cards = {card['name']: card for card in response.json()['results']}
    sessions = cards['Ada Accepted']['sessions']
    assert sorted(session['title'] for session in sessions) == ['Second talk', 'Talk by Ada Accepted']
    for session in sessions:
        assert session['schedule_pending'] is True
        assert session['start'] is None
        assert session['room'] is None


@pytest.mark.django_db
def test_speaker_and_talk_pages_open_for_listed_speakers(client, event, line_up):
    with scope(event=event):
        _set_flags(event, show_speakers_before_release=True)
        profile, submission = line_up['confirmed']
        unlisted, _ = line_up['submitted']

    response = client.get(_url(event, 'speaker', code=profile.user.code))
    assert response.status_code == 200
    assert 'Cy Confirmed' in response.content.decode()
    schedule = json.loads(response.context['schedule_json'])
    talks = [talk for talk in schedule['talks'] if talk['code'] == submission.code]
    assert talks and talks[0]['schedule_pending'] is True
    assert talks[0]['start'] is None and talks[0]['room'] is None

    talk = client.get(_url(event, 'talk.detail', slug=submission.code))
    assert talk.status_code == 200

    hidden = client.get(_url(event, 'speaker', code=unlisted.user.code))
    assert hidden.status_code in (302, 404)


@pytest.mark.django_db
def test_view_all_speakers_link_follows_page_availability(client, event, line_up):
    with scope(event=event):
        _set_flags(event, show_featured_speakers='always')
    assert client.get(event.urls.base).context['featured_speakers_list_public'] is False

    with scope(event=event):
        _set_flags(event, show_speakers_before_release=True)
    assert client.get(event.urls.base).context['featured_speakers_list_public'] is True


@pytest.mark.django_db
def test_private_talk_test_mode_keeps_page_closed(client, event, line_up):
    with scope(event=event):
        _set_flags(event, show_speakers_before_release=True)
        event.private_testmode = True
        event.save(update_fields=['private_testmode'])
        event.settings.set('private_testmode_talks', True)
        assert public_speakers_nav_available(AnonymousUser(), event) is False


@pytest.mark.django_db
def test_released_but_unpublished_schedule_shows_pre_release_list(client, event, line_up):
    with scope(event=event):
        _set_flags(event, show_speakers_before_release=True)
        event.release_schedule('v1')
        event.talks_published = False
        event.save(update_fields=['talks_published'])
    assert len(_listed_names(client, event)) == 4


@pytest.mark.django_db
def test_after_published_release_page_lists_only_scheduled_speakers(client, event, line_up):
    with scope(event=event):
        _set_flags(event, show_speakers_before_release=True)
        event.release_schedule('v1')
        event.talks_published = True
        event.save(update_fields=['talks_published'])
    # None of the sessions has a slot on the released schedule, so the released page has nobody to list.
    _assert_speakers_page_closed(client, event)


@pytest.mark.django_db
def test_settings_form_saves_the_setting(event):
    from eventyay.orga.forms import EventForm

    with scope(event=event):
        assert event.get_feature_flag('show_speakers_before_release') is False
        data = {'show_featured': 'never', 'show_featured_speakers': 'never', 'show_speakers_before_release': 'on'}
        form = EventForm(data=data, instance=event)
        assert 'show_speakers_before_release' in form.fields
        assert form.is_valid(), form.errors
        form.save()
        event.refresh_from_db()
        assert event.get_feature_flag('show_speakers_before_release') is True

        form = EventForm(data={'show_featured': 'never', 'show_featured_speakers': 'never'}, instance=event)
        assert form.is_valid(), form.errors
        form.save()
        event.refresh_from_db()
        assert event.get_feature_flag('show_speakers_before_release') is False
