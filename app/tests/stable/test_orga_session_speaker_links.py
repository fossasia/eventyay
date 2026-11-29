import bs4
import pytest
from django_scopes import scope

from eventyay.base.cache import ObjectRelatedCache
from eventyay.base.models import SpeakerProfile, Submission, SubmissionType, Team, Track, User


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
        SpeakerProfile.objects.create(user=user, event=event)
    return user


@pytest.fixture
def tracks(event):
    with scope(event=event):
        event.feature_flags['use_tracks'] = True
        event.save()
        return (
            Track.objects.create(event=event, name='Allowed track', color='00ff00'),
            Track.objects.create(event=event, name='Other track', color='ff0000'),
        )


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
def test_unnamed_speaker_email_is_hidden_on_session_page(orga_client, event, talk_team, session):
    unnamed = User.objects.create_user(email='hidden@speaker.org', password='speakerpwd1!', fullname='')
    with scope(event=event):
        SpeakerProfile.objects.create(user=unnamed, event=event)
        session.speakers.add(unnamed)
    talk_team.force_hide_speaker_emails = True
    talk_team.save()

    response = orga_client.get(session.orga_urls.edit)

    assert response.status_code == 200
    section = bs4.BeautifulSoup(response.text, 'html.parser').select_one('[data-session-speakers]')
    assert section is not None
    assert 'hidden@speaker.org' not in str(section)
    assert 'Unnamed speaker' in section.text


@pytest.mark.django_db
def test_unnamed_speaker_shows_email_when_allowed(orga_client, event, session):
    unnamed = User.objects.create_user(email='visible@speaker.org', password='speakerpwd1!', fullname='')
    with scope(event=event):
        SpeakerProfile.objects.create(user=unnamed, event=event)
        session.speakers.add(unnamed)

    response = orga_client.get(session.orga_urls.edit)

    section = bs4.BeautifulSoup(response.text, 'html.parser').select_one('[data-session-speakers]')
    assert 'visible@speaker.org' in section.text
    assert 'Unnamed speaker' not in section.text


@pytest.mark.django_db
def test_adding_speaker_from_session_page_refreshes_schedule(mocker, orga_client, event, speaker, session):
    clear_caches = mocker.patch('eventyay.orga.views.submission.clear_schedule_caches')
    cache_set = mocker.spy(ObjectRelatedCache, 'set')

    response = orga_client.post(
        f'{session.orga_urls.speakers}?next={session.orga_urls.edit}',
        data={'email': speaker.email, 'name': speaker.fullname},
    )

    assert response.status_code == 302
    with scope(event=event):
        assert session.speakers.filter(pk=speaker.pk).exists()
    clear_caches.assert_called_once_with(event, submission=session)
    assert any(call.args[1:3] == ('rebuild_schedule_export', True) for call in cache_set.call_args_list)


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
