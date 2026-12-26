import datetime as dt
import json
from types import SimpleNamespace

import pytest
from django.contrib.auth.models import AnonymousUser
from django.core.cache import cache
from django.test.utils import override_settings
from django.urls import reverse
from django.utils.timezone import now
from django_scopes import scope

from eventyay.base.models import (
    Answer,
    Feedback,
    FeedbackReaction,
    Resource,
    Room,
    SpeakerProfile,
    Submission,
    SubmissionStates,
    TalkQuestion,
    TalkQuestionTarget,
    TalkQuestionVariant,
    TalkSlot,
    Track,
    User,
)
from eventyay.base.services import stale_cache
from eventyay.orga.forms import EventForm


FLAG = 'show_speakers_before_release'

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def cache_bumps_run(monkeypatch):
    """Tests run inside a transaction, so cache bumps must run without a real commit."""
    cache.clear()
    monkeypatch.setattr(stale_cache, 'transaction', SimpleNamespace(on_commit=lambda func: func()))


@pytest.fixture
def early_event(event):
    with scope(event=event):
        event.feature_flags[FLAG] = True
        event.save()
        event.cfp.fields['biography']['visibility'] = 'optional'
        event.cfp.save()
    return event


def add_speaker(event, name, *, state=SubmissionStates.CONFIRMED, title=None, **profile):
    with scope(event=event):
        user = User.objects.create_user(email=f'{name.lower()}@example.com', password='x', fullname=name)
        SpeakerProfile.objects.create(event=event, user=user, **{'biography': f'{name} bio', **profile})
        submission = Submission.objects.create(
            event=event,
            title=title or f'{name} talk',
            submission_type=event.cfp.default_type,
            state=state,
            content_locale='en',
        )
        submission.speakers.add(user)
    return user, submission


def place_and_release(event, submission):
    """Release a schedule with a room and time for the session."""
    with scope(event=event):
        room = Room.objects.create(event=event, name='Secret Room', position=1)
        TalkSlot.objects.update_or_create(
            submission=submission,
            schedule=event.wip_schedule,
            defaults={
                'room': room,
                'start': event.datetime_from,
                'end': event.datetime_from + dt.timedelta(hours=1),
                'is_visible': True,
            },
        )
        event.release_schedule('v1')
    refresh(event)


def refresh(event):
    """Drop cached properties such as the current schedule."""
    event.refresh_from_db()
    for name in ('current_schedule', 'wip_schedule', 'talks', 'speakers'):
        event.__dict__.pop(name, None)


def url(event, name, **kwargs):
    return reverse(f'agenda:{name}', kwargs={'organizer': event.organizer.slug, 'event': event.slug, **kwargs})


def listed(client, event, **params):
    response = client.get(url(event, 'speakers'), {'format': 'json', **params})
    assert response.status_code == 200, response.headers.get('Location')
    return response.json()['results']


def names(client, event, **params):
    return [card['name'] for card in listed(client, event, **params)]


@pytest.mark.parametrize('talks_published', (True, False))
def test_setting_is_off_by_default_and_keeps_page_closed(client, event, talks_published):
    user, _submission = add_speaker(event, 'Ada')
    event.talks_published = talks_published
    event.save()
    assert event.get_feature_flag(FLAG) is False
    response = client.get(url(event, 'speakers'), follow=True)
    if talks_published:
        assert response.redirect_chain == [(event.urls.base, 302)]
        assert [str(message) for message in response.context['messages']] == ['No published schedule.']
    else:
        assert response.status_code == 404
        assert response.redirect_chain == []
    assert client.get(url(event, 'speaker', code=user.code)).status_code == 404
    assert url(event, 'speakers') not in client.get(event.urls.base).text


@pytest.mark.parametrize('params', ({}, {'format': 'json'}))
def test_setting_off_keeps_redirect_for_released_unpublished_schedule(client, event, params):
    _user, submission = add_speaker(event, 'Ada')
    place_and_release(event, submission)
    event.talks_published = False
    event.save()
    with scope(event=event):
        assert event.speakers.exists()
    response = client.get(url(event, 'speakers'), params)
    assert response.status_code == 302
    assert response.headers['Location'] == event.urls.base


@pytest.mark.parametrize('talks_published', (True, False))
def test_lists_only_confirmed_speakers_once(client, early_event, talks_published):
    early_event.talks_published = talks_published
    early_event.save()
    ada, _submission = add_speaker(early_event, 'Ada')
    with scope(event=early_event):
        second = Submission.objects.create(
            event=early_event,
            title='Second talk',
            submission_type=early_event.cfp.default_type,
            state=SubmissionStates.CONFIRMED,
        )
        second.speakers.add(ada)
    for state in SubmissionStates.valid_next_states:
        if state != SubmissionStates.CONFIRMED:
            add_speaker(early_event, f'No{state}', state=state, is_featured=True)
    add_speaker(early_event, 'Removed', removed_at=early_event.datetime_from)

    assert names(client, early_event) == ['Ada']
    assert client.get(url(early_event, 'speakers')).status_code == 200
    assert url(early_event, 'speakers') in client.get(early_event.urls.base).text


def test_speaker_with_several_profiles_is_listed_once(client, early_event):
    add_speaker(early_event, 'Ada')
    bob, _submission = add_speaker(early_event, 'Bob', biography='Removed bio', removed_at=early_event.datetime_from)
    with scope(event=early_event):
        SpeakerProfile.objects.create(event=early_event, user=bob, biography='Older bio')
        SpeakerProfile.objects.create(event=early_event, user=bob, biography='Featured bio', is_featured=True)

    assert names(client, early_event) == ['Bob', 'Ada']
    response = client.get(url(early_event, 'speaker', code=bob.code))
    assert response.status_code == 200
    assert response.context['profile'].biography == 'Featured bio'


def test_page_and_tab_stay_closed_without_confirmed_speakers(client, early_event):
    add_speaker(early_event, 'Ada', state=SubmissionStates.ACCEPTED)
    assert client.get(url(early_event, 'speakers')).status_code == 302
    assert url(early_event, 'speakers') not in client.get(early_event.urls.base).text


@pytest.mark.parametrize('featured_setting', ('never', 'until_schedule', 'after_schedule', 'always'))
def test_featured_speakers_first_whatever_the_featured_setting(client, early_event, featured_setting):
    early_event.feature_flags['show_featured_speakers'] = featured_setting
    early_event.save()
    add_speaker(early_event, 'Ada')
    add_speaker(early_event, 'Bob', is_featured=True, position=2)
    add_speaker(early_event, 'Cleo', is_featured=True, position=1)
    assert names(client, early_event) == ['Cleo', 'Bob', 'Ada']
    assert names(client, early_event, sort='a-z') == ['Ada', 'Bob', 'Cleo']

    meta = json.loads(client.get(url(early_event, 'speakers')).context['speakers_meta_json'])
    assert meta['has_featured_speakers'] is True
    assert meta['feature_flags']['featured_speakers_enabled'] is True


def test_search_and_hidden_filters(client, early_event):
    add_speaker(early_event, 'Ada', biography='Works on compilers')
    _bob, submission = add_speaker(early_event, 'Bob', biography='Works on kernels')
    with scope(event=early_event):
        submission.track = Track.objects.create(event=early_event, name='Track', color='#ff0000')
        submission.save()
    place_and_release(early_event, submission)

    assert names(client, early_event, q='ada') == ['Ada']
    assert names(client, early_event, q='kernels') == ['Bob']
    assert names(client, early_event, track=submission.track_id) == ['Ada', 'Bob']
    meta = json.loads(client.get(url(early_event, 'speakers')).context['speakers_meta_json'])
    assert meta['tracks'] == []
    assert meta['content_locales'] == []


@pytest.mark.parametrize('released', (False, True))
@pytest.mark.parametrize('featured', (False, True))
def test_speaker_and_session_pages_hide_date_and_room(client, early_event, released, featured):
    """A schedule that is released but not published counts as not published."""
    user, submission = add_speaker(early_event, 'Ada', is_featured=featured)
    early_event.talks_published = True
    early_event.feature_flags['show_schedule'] = False
    early_event.save()
    if released:
        place_and_release(early_event, submission)

    [card] = listed(client, early_event)
    [session] = card['sessions']
    assert (session['id'], session['start'], session['end'], session['room']) == (submission.code, None, None, None)

    for page in (url(early_event, 'speaker', code=user.code), url(early_event, 'talk.detail', slug=submission.code)):
        response = client.get(page)
        assert response.status_code == 200, page
        assert 'Secret Room' not in response.text
        data = json.loads(response.context['schedule_json'])
        [talk] = data['talks']
        assert talk['schedule_pending'] is True
        assert (talk['start'], talk['end'], talk['room']) == (None, None, None)
        assert [speaker['name'] for speaker in data['speakers']] == ['Ada']
        assert data['speakers'][0]['biography'] == 'Ada bio'

    ical = client.get(url(early_event, 'speaker.talks.ical', code=user.code))
    assert ical.status_code == 404


def test_released_unpublished_slot_is_not_public(early_event):
    _user, submission = add_speaker(early_event, 'Ada')
    early_event.talks_published = True
    early_event.feature_flags['show_schedule'] = False
    early_event.save()
    place_and_release(early_event, submission)
    with scope(event=early_event):
        slot = early_event.current_schedule.talks.get(submission=submission)
        assert AnonymousUser().has_perm('base.view_public_submission', submission)
        assert not AnonymousUser().has_perm('base.view_talkslot', slot)


def test_unconfirmed_speaker_page_stays_closed(client, early_event):
    user, submission = add_speaker(early_event, 'Ada', state=SubmissionStates.ACCEPTED)
    assert client.get(url(early_event, 'speaker', code=user.code)).status_code == 404
    assert client.get(url(early_event, 'talk.detail', slug=submission.code)).status_code == 404


def test_view_all_link_follows_page(client, early_event):
    early_event.feature_flags['show_featured_speakers'] = 'always'
    early_event.save()
    _user, submission = add_speaker(early_event, 'Ada', is_featured=True)
    assert client.get(early_event.urls.base).context['featured_speakers_list_public'] is True
    with scope(event=early_event):
        submission.state = SubmissionStates.ACCEPTED
        submission.save()
    assert client.get(early_event.urls.base).context['featured_speakers_list_public'] is False


def test_private_test_mode_keeps_page_closed(client, early_event):
    user, _submission = add_speaker(early_event, 'Ada')
    early_event.private_testmode = True
    early_event.settings.private_testmode_talks = True
    early_event.save()
    assert client.get(url(early_event, 'speakers')).status_code in (302, 404)
    assert client.get(url(early_event, 'speaker', code=user.code)).status_code == 404
    assert url(early_event, 'speakers') not in client.get(early_event.urls.base).text


def test_changes_show_immediately(client, early_event):
    _ada, _submission = add_speaker(early_event, 'Ada')
    assert names(client, early_event) == ['Ada']

    bob, submission = add_speaker(early_event, 'Bob', state=SubmissionStates.ACCEPTED)
    assert names(client, early_event) == ['Ada']
    with scope(event=early_event):
        submission.confirm()
    assert names(client, early_event) == ['Ada', 'Bob']
    with scope(event=early_event):
        submission.withdraw(force=True)
    assert names(client, early_event) == ['Ada']

    with scope(event=early_event):
        _submission.speakers.add(bob)
    assert names(client, early_event) == ['Ada', 'Bob']
    with scope(event=early_event):
        _submission.remove_speaker(bob)
    assert names(client, early_event) == ['Ada']

    early_event.feature_flags[FLAG] = False
    early_event.save()
    assert client.get(url(early_event, 'speakers'), {'format': 'json'}).status_code in (302, 404)


def test_published_schedule_lists_only_scheduled_speakers(client, early_event):
    _ada, submission = add_speaker(early_event, 'Ada')
    bob, _other = add_speaker(early_event, 'Bob')
    assert names(client, early_event) == ['Ada', 'Bob']
    early_event.talks_published = True
    early_event.save()
    place_and_release(early_event, submission)

    [card] = listed(client, early_event)
    assert card['name'] == 'Ada'
    assert card['sessions'][0]['start'] is not None
    assert client.get(url(early_event, 'speaker', code=bob.code)).status_code == 404


def test_early_sessions_stay_closed_for_feedback(client, early_event):
    _ada, submission = add_speaker(early_event, 'Ada')
    early_event.talks_published = True
    early_event.feature_flags['show_schedule'] = False
    early_event.feature_flags['use_feedback'] = True
    early_event.feature_flags['feedback_enable_time'] = 'published'
    early_event.save()
    place_and_release(early_event, submission)

    assert client.get(url(early_event, 'talk.detail', slug=submission.code)).status_code == 200
    with scope(event=early_event):
        submission.refresh_from_db()
        assert not AnonymousUser().has_perm('base.view_feedback_page_submission', submission)
        assert not AnonymousUser().has_perm('base.give_feedback_submission', submission)
    assert client.get(url(early_event, 'feedback', slug=submission.code)).status_code != 200


def test_early_sessions_reject_feedback_writes_after_their_unpublished_slot(client, early_event):
    ada, submission = add_speaker(early_event, 'Ada')
    early_event.talks_published = True
    early_event.feature_flags['show_schedule'] = False
    early_event.feature_flags['use_feedback'] = True
    early_event.feature_flags['feedback_enable_time'] = 'finished'
    early_event.feature_flags['feedback_who_can_comment'] = 'registered'
    early_event.save()
    place_and_release(early_event, submission)
    with scope(event=early_event):
        early_event.current_schedule.talks.filter(submission=submission).update(
            start=now() - dt.timedelta(hours=2), end=now() - dt.timedelta(hours=1)
        )
        existing = Feedback.objects.create(talk=submission, review='Earlier note', is_public=True, status='published')
    visitor = User.objects.create_user(email='visitor@example.com', password='x', fullname='Visitor')
    client.force_login(visitor)
    talk_url = url(early_event, 'talk.detail', slug=submission.code)
    payload = {'review': 'Great talk', 'is_public': 'on', 'speaker': ada.pk}

    assert client.get(talk_url).status_code == 200
    client.post(talk_url, payload)
    react = client.post(url(early_event, 'feedback.react', slug=submission.code, feedback_id=existing.pk), {'action': 'upvote'})
    report = client.post(
        url(early_event, 'feedback.public_action', slug=submission.code, feedback_id=existing.pk), {'action': 'report'}
    )
    assert react.status_code == 403
    assert report.status_code == 403
    with scope(event=early_event):
        assert list(Feedback.objects.filter(talk=submission).values_list('review', flat=True)) == ['Earlier note']
        assert not FeedbackReaction.objects.filter(feedback=existing).exists()
        existing.refresh_from_db()
        assert not existing.is_reported

    early_event.feature_flags['show_schedule'] = True
    early_event.save()
    refresh(early_event)
    client.post(talk_url, payload)
    with scope(event=early_event):
        assert Feedback.objects.filter(talk=submission, review__contains='Great talk').exists()


def test_profile_edit_shows_on_early_speakers_page(client, early_event):
    ada, _submission = add_speaker(early_event, 'Ada')
    assert listed(client, early_event)[0]['biography'] == 'Ada bio'

    with scope(event=early_event):
        profile = SpeakerProfile.objects.get(event=early_event, user=ada)
        profile.biography = 'Updated bio'
        profile.save(update_fields=['biography'])

    assert listed(client, early_event)[0]['biography'] == 'Updated bio'


def test_settings_form_saves_flag(event):
    with scope(event=event):
        data = {'show_featured': 'never', 'show_featured_speakers': 'never', FLAG: 'on'}
        form = EventForm(data=data, instance=event)
        assert form.is_valid(), form.errors
        form.save()
        event.refresh_from_db()
        assert event.feature_flags[FLAG] is True
        assert 'confirmed session' in str(form.fields[FLAG].help_text)


def test_talk_page_uses_the_same_profile_as_the_speakers_list(client, early_event):
    bob, submission = add_speaker(early_event, 'Bob', biography='Removed bio', removed_at=early_event.datetime_from)
    with scope(event=early_event):
        SpeakerProfile.objects.create(event=early_event, user=bob, biography='Featured bio', is_featured=True)
        SpeakerProfile.objects.create(event=early_event, user=bob, biography='Older bio')

    [card] = listed(client, early_event)
    assert card['biography'] == 'Featured bio'
    response = client.get(url(early_event, 'talk.detail', slug=submission.code))
    assert response.status_code == 200
    data = json.loads(response.context['schedule_json'])
    assert data['speakers'][0]['biography'] == 'Featured bio'


@override_settings(
    CACHES={
        'default': {
            'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
            'LOCATION': 'early-speakers-reenable',
        }
    }
)
def test_reenabling_the_setting_lists_speakers_confirmed_while_it_was_off(client, early_event):
    cache.clear()
    add_speaker(early_event, 'Ada')
    assert names(client, early_event) == ['Ada']

    _bob, submission = add_speaker(early_event, 'Bob', state=SubmissionStates.ACCEPTED)
    assert names(client, early_event) == ['Ada']

    early_event.feature_flags[FLAG] = False
    early_event.save()
    with scope(event=early_event):
        submission.confirm()
    early_event.feature_flags[FLAG] = True
    early_event.save()
    assert names(client, early_event) == ['Ada', 'Bob']


def open_early(event, submission, *, released):
    event.talks_published = True
    event.feature_flags['show_schedule'] = False
    event.save()
    if released:
        place_and_release(event, submission)


def api_get(client, event, path, **params):
    return client.get(f'/api/v1/organizers/{event.organizer.slug}/events/{event.slug}/{path}/', params)


def add_answers(event, target, **owner):
    for is_public in (True, False):
        label = 'public' if is_public else 'private'
        question = TalkQuestion.objects.create(
            event=event,
            question=f'{label} question',
            variant=TalkQuestionVariant.STRING,
            target=target,
            is_public=is_public,
        )
        Answer.objects.create(question=question, answer=f'{label} answer', **owner)


@pytest.mark.parametrize('released', (False, True))
@pytest.mark.parametrize('is_public', (False, True))
def test_early_pages_follow_the_public_language_setting(client, early_event, released, is_public):
    user, submission = add_speaker(early_event, 'Ada')
    with scope(event=early_event):
        early_event.cfp.fields['content_locale'] = {'visibility': 'optional', 'public': is_public}
        early_event.cfp.save()
    open_early(early_event, submission, released=released)

    for page in (url(early_event, 'speaker', code=user.code), url(early_event, 'talk.detail', slug=submission.code)):
        data = json.loads(client.get(page).context['schedule_json'])
        [talk] = data['talks']
        assert talk['content_locale'] == ('en' if is_public else ''), page
        assert bool(data['content_locales']) is is_public, page


@pytest.mark.parametrize('released', (False, True))
@pytest.mark.parametrize('is_public', (False, True))
def test_early_session_api_serves_only_public_fields(client, early_event, released, is_public):
    ada, submission = add_speaker(early_event, 'Ada')
    with scope(event=early_event):
        for field in ('description', 'content_locale', 'slides'):
            early_event.cfp.fields[field] = {'visibility': 'optional', 'public': is_public}
        early_event.cfp.save()
        submission.description = 'Long text'
        submission.internal_notes = 'Organizer note'
        submission.save()
        SpeakerProfile.objects.create(
            event=early_event, user=ada, biography='Removed bio', removed_at=early_event.datetime_from
        )
        Resource.objects.create(submission=submission, link='https://example.com/handout.pdf', description='Handout')
        Resource.objects.create(
            submission=submission, link='https://example.com/slides.pdf', description='Slides', kind='slides'
        )
        add_answers(early_event, TalkQuestionTarget.SUBMISSION, submission=submission)
    open_early(early_event, submission, released=released)

    response = api_get(
        client,
        early_event,
        f'submissions/{submission.code}',
        expand='answers.question,resources,speakers,slots,slots.room',
    )
    assert response.status_code == 200
    data = response.json()
    assert [answer['answer'] for answer in data['answers']] == ['public answer']
    assert {resource['description'] for resource in data['resources']} == (
        {'Handout', 'Slides'} if is_public else {'Handout'}
    )
    assert data['slots'] == []
    assert [speaker['biography'] for speaker in data['speakers']] == ['Ada bio']
    assert ('description' in data) is is_public
    assert ('content_locale' in data) is is_public
    for hidden in ('Secret Room', 'Organizer note', 'private answer', 'Removed bio', '@example.com'):
        assert hidden not in response.text

    page = client.get(url(early_event, 'talk.detail', slug=submission.code))
    [talk] = json.loads(page.context['schedule_json'])['talks']
    assert talk['description'] == ('Long text' if is_public else '')


@pytest.mark.parametrize('released', (False, True))
def test_early_speaker_api_serves_only_public_fields(client, early_event, released):
    ada, submission = add_speaker(early_event, 'Ada')
    with scope(event=early_event):
        pending = Submission.objects.create(
            event=early_event,
            title='Unconfirmed talk',
            submission_type=early_event.cfp.default_type,
            state=SubmissionStates.ACCEPTED,
        )
        pending.speakers.add(ada)
        SpeakerProfile.objects.create(
            event=early_event, user=ada, biography='Removed bio', removed_at=early_event.datetime_from
        )
        add_answers(early_event, TalkQuestionTarget.SPEAKER, person=ada)
    open_early(early_event, submission, released=released)

    response = api_get(
        client, early_event, f'speakers/{ada.code}', expand='answers.question,submissions,submissions.slots'
    )
    assert response.status_code == 200
    data = response.json()
    assert data['biography'] == 'Ada bio'
    assert [answer['answer'] for answer in data['answers']] == ['public answer']
    assert [(session['code'], session['slots']) for session in data['submissions']] == [(submission.code, [])]
    nested = api_get(client, early_event, f'submissions/{submission.code}', expand='speakers.submissions')
    [speaker] = nested.json()['speakers']
    assert [session['code'] for session in speaker['submissions']] == [submission.code]
    for hidden in ('Secret Room', 'private answer', 'Unconfirmed talk', 'ada@example.com'):
        assert hidden not in response.text
        assert hidden not in nested.text


def test_early_api_stays_closed_outside_the_early_pages(client, early_event):
    ada, confirmed = add_speaker(early_event, 'Ada')
    bob, accepted = add_speaker(early_event, 'Bob', state=SubmissionStates.ACCEPTED)
    eve, removed = add_speaker(early_event, 'Eve', removed_at=early_event.datetime_from)
    open_early(early_event, confirmed, released=True)

    def status(path):
        return api_get(client, early_event, path).status_code

    for submission, speaker in ((accepted, bob), (removed, eve)):
        assert status(f'submissions/{submission.code}') == 404
        assert status(f'speakers/{speaker.code}') == 404
    # Lists keep following the public schedule.
    assert api_get(client, early_event, 'submissions').json()['results'] == []
    assert api_get(client, early_event, 'speakers').json()['results'] == []

    assert status(f'submissions/{confirmed.code}') == 200
    early_event.private_testmode = True
    early_event.settings.private_testmode_talks = True
    early_event.save()
    assert status(f'submissions/{confirmed.code}') == 404
    early_event.settings.private_testmode_talks = False
    early_event.feature_flags[FLAG] = False
    early_event.save()
    assert status(f'submissions/{confirmed.code}') == 404
    assert status(f'speakers/{ada.code}') == 404
