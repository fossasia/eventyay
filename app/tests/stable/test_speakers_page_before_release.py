"""The "Publish speakers page before schedule release" setting."""

import json
from urllib.parse import urlparse

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.contrib.messages import get_messages
from django.core.cache import cache
from django.urls import reverse
from django.utils import timezone
from django_scopes import scope

from eventyay.agenda.views.utils import speaker_public_field_flags
from eventyay.base.models import SpeakerProfile, Submission, SubmissionStates, SubmissionType
from eventyay.base.models.submission import SpeakerRole
from eventyay.talk_rules.agenda import pre_release_speaker_profiles, public_speakers_nav_available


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
            'confirmed': _speaker(event, 'Cy Confirmed', state=SubmissionStates.CONFIRMED, biography='Loves compilers'),
            'accepted': _speaker(event, 'Ada Accepted', state=SubmissionStates.ACCEPTED),
            'submitted': _speaker(event, 'Sam Submitted', state=SubmissionStates.SUBMITTED),
            'rejected': _speaker(event, 'Rita Rejected', state=SubmissionStates.REJECTED),
            'withdrawn': _speaker(event, 'Wes Withdrawn', state=SubmissionStates.WITHDRAWN),
            'featured_second': _speaker(
                event, 'Zed Featured', state=SubmissionStates.CONFIRMED, featured=True, position=1
            ),
            'featured_first': _speaker(
                event, 'Yan Featured', state=SubmissionStates.CONFIRMED, featured=True, position=0
            ),
            'featured_accepted': _speaker(
                event, 'Xia Featured', state=SubmissionStates.ACCEPTED, featured=True, position=2
            ),
            'featured_no_session': _speaker(event, 'Fay Featured', featured=True, position=3),
        }
        # A second confirmed session must not list the speaker twice; an accepted one stays hidden.
        profile, first = speakers['confirmed']
        for title, state in (('Second talk', SubmissionStates.CONFIRMED), ('Accepted talk', SubmissionStates.ACCEPTED)):
            extra = Submission.objects.create(
                event=event, submission_type=first.submission_type, title=title, state=state
            )
            SpeakerRole.objects.create(submission=extra, user=profile.user)
    return speakers


def _submission(event, title):
    with scope(event=event):
        return Submission.objects.get(event=event, title=title)


@pytest.mark.django_db
def test_setting_off_keeps_speakers_page_closed_before_release(client, event, line_up):
    with scope(event=event):
        assert public_speakers_nav_available(AnonymousUser(), event) is False
    _assert_speakers_page_closed(client, event)


@pytest.mark.django_db
def test_pre_release_list_shows_confirmed_speakers_once(client, event, line_up):
    with scope(event=event):
        _set_flags(event, show_speakers_before_release=True)
        assert public_speakers_nav_available(AnonymousUser(), event) is True

    page = client.get(_url(event, 'speakers'))
    assert page.status_code == 200
    # Featured speakers with a confirmed session first, in the organizer's order; then everyone else.
    # Speakers whose sessions are only accepted, submitted, rejected or withdrawn are not listed.
    assert _listed_names(client, event) == ['Yan Featured', 'Zed Featured', 'Cy Confirmed']


@pytest.mark.django_db
def test_confirmed_speaker_with_two_active_profiles_is_listed_once(client, event, line_up):
    profile, _ = line_up['confirmed']
    with scope(event=event):
        _set_flags(event, show_speakers_before_release=True)
        # A second active profile for the same speaker and event, featured so a duplicate would sort first.
        duplicate = SpeakerProfile.objects.create(
            event=event, user=profile.user, display_name='Cy Duplicate', is_featured=True, position=0
        )
        assert duplicate.pk > profile.pk
        listed = list(pre_release_speaker_profiles(event))
        # One profile per speaker: the same one the public speaker page shows.
        assert [p.pk for p in listed if p.user_id == profile.user_id] == [profile.pk]
        assert SpeakerProfile.objects.filter(event=event, user__code__iexact=profile.user.code).first() == profile

    response = client.get(_url(event, 'speakers'), {'format': 'json'})
    assert [card['name'] for card in response.json()['results']] == ['Yan Featured', 'Zed Featured', 'Cy Confirmed']
    assert response.json()['count'] == 3
    # The single profile still gets a working speaker page.
    assert client.get(_url(event, 'speaker', code=profile.user.code)).status_code == 200


@pytest.mark.django_db
def test_speaker_with_older_removed_profile_opens_the_listed_active_profile(client, event, line_up):
    old_profile, _ = line_up['confirmed']
    with scope(event=event):
        _set_flags(event, show_speakers_before_release=True)
        old_profile.removed_at = timezone.now()
        old_profile.save(update_fields=['removed_at'])
        active = SpeakerProfile.objects.create(event=event, user=old_profile.user, biography='Still loves compilers')
        assert active.pk > old_profile.pk
        assert [p.pk for p in pre_release_speaker_profiles(event) if p.user_id == active.user_id] == [active.pk]

    assert 'Cy Confirmed' in _listed_names(client, event)
    # The speaker page resolves the same active profile the list shows, not the older removed one.
    response = client.get(_url(event, 'speaker', code=active.user.code))
    assert response.status_code == 200
    assert response.context['profile'] == active
    assert 'Still loves compilers' in response.content.decode()


@pytest.mark.django_db
@pytest.mark.parametrize('show_featured_speakers', ['never', 'always', 'after_schedule'])
def test_pre_release_list_ignores_featured_speakers_setting(client, event, line_up, show_featured_speakers):
    with scope(event=event):
        _set_flags(event, show_speakers_before_release=True, show_featured_speakers=show_featured_speakers)
    assert len(_listed_names(client, event)) == 3


@pytest.mark.django_db
def test_withdrawing_last_confirmed_session_removes_speaker_immediately(
    client, event, line_up, django_capture_on_commit_callbacks
):
    with scope(event=event):
        _set_flags(event, show_speakers_before_release=True)
    assert 'Cy Confirmed' in _listed_names(client, event)

    # The public cache version is bumped on commit, as a real request does.
    with scope(event=event), django_capture_on_commit_callbacks(execute=True):
        _, first = line_up['confirmed']
        first.state = SubmissionStates.WITHDRAWN
        first.save(update_fields=['state'])
    # One confirmed session is left.
    assert 'Cy Confirmed' in _listed_names(client, event)

    second = _submission(event, 'Second talk')
    with scope(event=event), django_capture_on_commit_callbacks(execute=True):
        second.state = SubmissionStates.WITHDRAWN
        second.save(update_fields=['state'])
    assert 'Cy Confirmed' not in _listed_names(client, event)


@pytest.mark.django_db
def test_session_going_back_to_accepted_removes_speaker_immediately(
    client, event, line_up, django_capture_on_commit_callbacks
):
    with scope(event=event):
        _set_flags(event, show_speakers_before_release=True)
    assert 'Zed Featured' in _listed_names(client, event)

    # The public cache version is bumped on commit, as a real request does.
    with scope(event=event), django_capture_on_commit_callbacks(execute=True):
        _, submission = line_up['featured_second']
        submission.state = SubmissionStates.ACCEPTED
        submission.save(update_fields=['state'])
    assert 'Zed Featured' not in _listed_names(client, event)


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
    assert _listed_names(client, event, q='compilers') == ['Cy Confirmed']
    assert _listed_names(client, event, featured='true') == ['Yan Featured', 'Zed Featured']
    # The track filter is ignored before release.
    assert len(_listed_names(client, event, track='1')) == 3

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
    sessions = cards['Cy Confirmed']['sessions']
    # Only confirmed sessions; the accepted one stays hidden.
    assert sorted(session['title'] for session in sessions) == ['Second talk', 'Talk by Cy Confirmed']
    for session in sessions:
        assert session['schedule_pending'] is True
        assert session['start'] is None
        assert session['room'] is None


@pytest.mark.django_db
def test_speaker_and_talk_pages_open_for_listed_speakers(client, event, line_up):
    with scope(event=event):
        _set_flags(event, show_speakers_before_release=True)
        profile, submission = line_up['confirmed']
    second = _submission(event, 'Second talk')
    accepted_talk = _submission(event, 'Accepted talk')

    response = client.get(_url(event, 'speaker', code=profile.user.code))
    assert response.status_code == 200
    assert 'Cy Confirmed' in response.content.decode()
    schedule = json.loads(response.context['schedule_json'])
    talks = {talk['code']: talk for talk in schedule['talks']}
    # Only confirmed sessions, as to be announced.
    assert set(talks) == {submission.code, second.code}
    for talk in talks.values():
        assert talk['schedule_pending'] is True
        assert talk['start'] is None and talk['room'] is None

    assert client.get(_url(event, 'talk.detail', slug=submission.code)).status_code == 200
    assert client.get(_url(event, 'talk.detail', slug=accepted_talk.code)).status_code in (302, 404)

    for key in ('accepted', 'submitted', 'featured_accepted'):
        unlisted, _ = line_up[key]
        assert client.get(_url(event, 'speaker', code=unlisted.user.code)).status_code in (302, 404), key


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
    assert len(_listed_names(client, event)) == 3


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
