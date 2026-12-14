import bs4
import pytest
from django_scopes import scope

from eventyay.base.cache import ObjectRelatedCache
from eventyay.base.models import (
    SpeakerProfile,
    Submission,
    SubmissionStates,
    SubmissionType,
    Team,
    Track,
    User,
)


SPEAKER_DATA = {
    'fullname': 'Jane Speaker',
    'email': 'jane@speaker.org',
    'biography': 'Speaker biography',
}


@pytest.fixture
def talk_team(organizer, user):
    team = Team.objects.create(
        organizer=organizer,
        name='Programme',
        all_events=True,
        can_change_event_settings=True,
        can_change_submissions=True,
    )
    team.members.add(user)
    return team


@pytest.fixture
def orga_client(client, user, talk_team):
    client.force_login(user)
    return client


@pytest.fixture
def submission_type(event):
    with scope(event=event):
        return SubmissionType.objects.create(event=event, name='Talk')


@pytest.fixture
def session(event, submission_type):
    with scope(event=event):
        return Submission.objects.create(
            title='Linked session',
            event=event,
            submission_type=submission_type,
            abstract='Abstract',
            content_locale='en',
        )


@pytest.fixture
def speaker(event):
    user = User.objects.create_user(email='jane@speaker.org', password='speakerpwd1!', fullname='Jane Speaker')
    with scope(event=event):
        SpeakerProfile.objects.create(user=user, event=event, biography='Best speaker in the world.')
    return user


@pytest.fixture
def other_speaker(event):
    user = User.objects.create_user(email='speaker2@example.com', password='speakerpwd1!', fullname='Second Speaker')
    with scope(event=event):
        SpeakerProfile.objects.create(user=user, event=event)
    return user


def create_session(event, submission_type, title, speaker, state=SubmissionStates.SUBMITTED):
    with scope(event=event):
        session = Submission.objects.create(
            title=title,
            event=event,
            submission_type=submission_type,
            abstract='Abstract',
            content_locale='en',
            state=state,
        )
        session.speakers.add(speaker)
        return session


@pytest.fixture
def submission(event, submission_type, speaker):
    return create_session(event, submission_type, 'Speaker session', speaker)


@pytest.fixture
def other_submission(event, submission_type, other_speaker):
    return create_session(event, submission_type, 'Other speaker session', other_speaker)


@pytest.fixture
def rejected_submission(event, submission_type, other_speaker):
    return create_session(event, submission_type, 'Rejected session', other_speaker, state=SubmissionStates.REJECTED)


@pytest.fixture
def review_client(client, organizer):
    reviewer = User.objects.create_user(email='reviewer@orga.org', password='reviewerpwd1!', fullname='Reviewer')
    team = Team.objects.create(organizer=organizer, name='Reviewers', all_events=True, is_reviewer=True)
    team.members.add(reviewer)
    client.force_login(reviewer)
    return client


@pytest.fixture
def tracks(event):
    with scope(event=event):
        event.feature_flags['use_tracks'] = True
        event.save()
        return (
            Track.objects.create(event=event, name='Allowed track', color='00ff00'),
            Track.objects.create(event=event, name='Other track', color='ff0000'),
        )


@pytest.fixture
def track(tracks):
    return tracks[0]


@pytest.fixture
def other_track(tracks):
    return tracks[1]


def speaker_url(speaker, event):
    with scope(event=event):
        return speaker.event_profile(event).orga_urls.base


def put_speaker_in_track(event, speaker, session, track):
    with scope(event=event):
        session.track = track
        session.save()
        session.speakers.add(speaker)


def new_session_data(speaker, submission_type, track=''):
    return {
        'fullname': speaker.fullname,
        'email': speaker.email,
        'biography': 'Speaker biography',
        'add_session': 'on',
        'session-title': 'Session without a track',
        'session-state': 'submitted',
        'session-abstract': 'Abstract',
        'session-submission_type': submission_type.pk,
        'session-content_locale': 'en',
        'session-track': track,
    }


@pytest.mark.django_db
def test_track_limited_organiser_must_pick_an_allowed_track(
    orga_client, event, talk_team, speaker, session, submission_type, tracks
):
    allowed, _other = tracks
    put_speaker_in_track(event, speaker, session, allowed)
    talk_team.limit_tracks.add(allowed)

    response = orga_client.post(speaker_url(speaker, event), data=new_session_data(speaker, submission_type))

    assert response.status_code == 200
    assert 'track' in response.context['session_form'].errors
    with scope(event=event):
        assert not event.submissions.filter(title='Session without a track').exists()


@pytest.mark.django_db
def test_track_limited_organiser_can_create_session_in_allowed_track(
    orga_client, event, talk_team, speaker, session, submission_type, tracks
):
    allowed, _other = tracks
    put_speaker_in_track(event, speaker, session, allowed)
    talk_team.limit_tracks.add(allowed)

    response = orga_client.post(
        speaker_url(speaker, event), data=new_session_data(speaker, submission_type, track=allowed.pk)
    )

    assert response.status_code == 302
    with scope(event=event):
        created = event.submissions.get(title='Session without a track')
        assert created.track == allowed
        assert created.speakers.filter(pk=speaker.pk).exists()


@pytest.mark.django_db
def test_track_stays_optional_without_track_limits(orga_client, event, speaker, submission_type, tracks):
    response = orga_client.post(speaker_url(speaker, event), data=new_session_data(speaker, submission_type))

    assert response.status_code == 302
    with scope(event=event):
        assert event.submissions.filter(title='Session without a track', track__isnull=True).exists()


@pytest.mark.django_db
def test_session_form_is_not_validated_when_no_session_is_added(orga_client, event, speaker):
    response = orga_client.post(
        speaker_url(speaker, event), data={'fullname': speaker.fullname, 'email': 'not-an-email'}
    )

    assert response.status_code == 200
    assert not response.context['session_form'].is_bound
    assert not response.context['session_questions_form'].is_bound


@pytest.mark.django_db
def test_existing_speaker_page_offers_session_options(orga_client, event, speaker, submission, other_submission):
    response = orga_client.get(speaker_url(speaker, event))
    assert response.status_code == 200
    page = bs4.BeautifulSoup(response.text, 'html.parser')
    assert page.select_one('#id_add_session') is not None
    assert page.select_one('#existing_session_section') is not None
    options = page.select('#id_existing_session_id option')
    values = {option['value'] for option in options}
    assert str(other_submission.pk) in values
    assert str(submission.pk) not in values


@pytest.mark.django_db
def test_existing_speaker_can_be_linked_to_existing_session(orga_client, event, speaker, submission, other_submission):
    response = orga_client.post(
        speaker_url(speaker, event),
        data={**SPEAKER_DATA, 'existing_session_id': other_submission.pk},
        follow=True,
    )
    assert response.status_code == 200
    with scope(event=event):
        assert other_submission.speakers.filter(pk=speaker.pk).exists()
        assert other_submission.logged_actions().filter(action_type='eventyay.submission.speakers.add').exists()


@pytest.mark.django_db
def test_existing_sessions_respect_team_track_limits(
    orga_client, talk_team, event, speaker, submission, other_submission, rejected_submission, track, other_track
):
    with scope(event=event):
        for session, session_track in (
            (submission, other_track),
            (other_submission, track),
            (rejected_submission, other_track),
        ):
            session.track = session_track
            session.save()
    talk_team.limit_tracks.add(other_track)
    response = orga_client.get(speaker_url(speaker, event))
    assert response.status_code == 200
    options = bs4.BeautifulSoup(response.text, 'html.parser').select('#id_existing_session_id option')
    values = {option['value'] for option in options}
    assert str(rejected_submission.pk) in values
    assert str(other_submission.pk) not in values


@pytest.mark.django_db
def test_new_session_tracks_respect_team_track_limits(
    orga_client, talk_team, event, speaker, submission, track, other_track
):
    with scope(event=event):
        submission.track = track
        submission.save()
    talk_team.limit_tracks.add(track)
    response = orga_client.get(speaker_url(speaker, event))
    assert response.status_code == 200
    page = bs4.BeautifulSoup(response.text, 'html.parser')
    options = page.select('#session_section select[name=session-track] option')
    values = {option['value'] for option in options}
    assert str(track.pk) in values
    assert str(other_track.pk) not in values


@pytest.mark.django_db
def test_existing_speaker_can_get_a_new_session(orga_client, event, speaker, submission, submission_type, track):
    response = orga_client.post(
        speaker_url(speaker, event),
        data={
            **SPEAKER_DATA,
            'add_session': 'on',
            'session-title': 'Brand New Session',
            'session-state': 'submitted',
            'session-abstract': 'Session abstract',
            'session-track': track.pk,
            'session-submission_type': submission_type.pk,
        },
        follow=True,
    )
    assert response.status_code == 200
    with scope(event=event):
        assert event.submissions.filter(title='Brand New Session', speakers=speaker).exists()


@pytest.mark.django_db
def test_existing_speaker_cannot_link_a_session_twice(orga_client, event, speaker, submission):
    response = orga_client.post(
        speaker_url(speaker, event),
        data={**SPEAKER_DATA, 'existing_session_id': submission.pk},
    )
    assert response.status_code == 200
    assert 'The selected session does not exist.' in response.text


@pytest.mark.django_db
def test_new_session_replaces_linking_existing_session(
    orga_client, event, speaker, submission, other_submission, submission_type, track
):
    response = orga_client.post(
        speaker_url(speaker, event),
        data={
            **SPEAKER_DATA,
            'add_session': 'on',
            'existing_session_id': other_submission.pk,
            'session-title': 'Brand New Session',
            'session-state': 'submitted',
            'session-abstract': 'Session abstract',
            'session-track': track.pk,
            'session-submission_type': submission_type.pk,
        },
        follow=True,
    )
    assert response.status_code == 200
    with scope(event=event):
        assert event.submissions.filter(title='Brand New Session', speakers=speaker).exists()
        assert not other_submission.speakers.filter(pk=speaker.pk).exists()


@pytest.mark.django_db
def test_speaker_page_session_option_labels(orga_client, event, speaker, submission, other_submission):
    for url in (speaker_url(speaker, event), event.orga_urls.new_speaker):
        response = orga_client.get(url)
        page = bs4.BeautifulSoup(response.text, 'html.parser')
        assert page.select_one('label[for=id_add_session]').get_text(strip=True) == (
            'Create a new session for this speaker'
        )
        assert page.select_one('label[for=id_existing_session_id]').get_text(strip=True) == (
            'Link an existing session instead'
        )


@pytest.mark.django_db
def test_linking_session_from_speaker_page_rebuilds_schedule_export(
    mocker, orga_client, event, speaker, submission, other_submission
):
    with scope(event=event):
        profile = speaker.event_profile(event)
        unchanged = {'fullname': speaker.fullname, 'email': speaker.email, 'biography': profile.biography}
    cache_set = mocker.spy(ObjectRelatedCache, 'set')
    response = orga_client.post(
        speaker_url(speaker, event),
        data={**unchanged, 'existing_session_id': other_submission.pk},
    )
    assert response.status_code == 302
    assert any(call.args[1:3] == ('rebuild_schedule_export', True) for call in cache_set.call_args_list)


@pytest.mark.django_db
def test_linking_several_sessions_uses_plural_message(
    orga_client, event, speaker, submission, other_submission, rejected_submission
):
    response = orga_client.post(
        speaker_url(speaker, event),
        data={**SPEAKER_DATA, 'existing_session_id': [other_submission.pk, rejected_submission.pk]},
        follow=True,
    )
    assert response.status_code == 200
    assert 'The speaker has been added to the 2 selected sessions.' in response.text


@pytest.mark.django_db
def test_invalid_speaker_form_keeps_label_on_selected_session(
    orga_client, event, speaker, submission, other_submission
):
    response = orga_client.post(
        speaker_url(speaker, event),
        data={**SPEAKER_DATA, 'fullname': '', 'existing_session_id': other_submission.pk},
    )
    assert response.status_code == 200
    page = bs4.BeautifulSoup(response.text, 'html.parser')
    label = page.select_one('label[for=id_existing_session_id]')
    select = page.select_one(f'#{label["for"]}')
    assert select is not None
    assert select['name'] == 'existing_session_id'
    assert select.select_one('option[selected]')['value'] == str(other_submission.pk)


@pytest.mark.django_db
def test_user_without_session_permission_cannot_link_sessions(
    review_client, event, speaker, submission, other_submission
):
    response = review_client.post(
        speaker_url(speaker, event),
        data={**SPEAKER_DATA, 'existing_session_id': other_submission.pk},
    )
    assert response.status_code in (200, 302, 403, 404)
    with scope(event=event):
        assert not other_submission.speakers.filter(pk=speaker.pk).exists()
