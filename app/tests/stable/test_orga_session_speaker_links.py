import bs4
import pytest
from django_scopes import scope

from eventyay.base.cache import ObjectRelatedCache
from eventyay.base.models import (
    SpeakerInvitation,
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
def test_session_edit_page_lists_speakers_with_add_and_remove(orga_client, event, speaker, submission):
    response = orga_client.get(submission.orga_urls.edit)
    assert response.status_code == 200
    page = bs4.BeautifulSoup(response.text, 'html.parser')
    section = page.select_one('[data-session-speakers]')
    assert section is not None
    assert speaker.get_display_name() in section.text
    actions = {form['action'].split('?')[0] for form in section.select('form')}
    assert submission.orga_urls.speakers in actions
    assert submission.orga_urls.delete_speaker in actions
    assert section.select_one('[name=email]') is not None
    assert section.select_one('[name=name]') is not None


@pytest.mark.django_db
def test_speaker_linked_from_speaker_page_shows_on_session_page(
    orga_client, event, speaker, submission, other_submission
):
    orga_client.post(
        speaker_url(speaker, event),
        data={**SPEAKER_DATA, 'existing_session_id': other_submission.pk},
    )
    response = orga_client.get(other_submission.orga_urls.edit)
    section = bs4.BeautifulSoup(response.text, 'html.parser').select_one('[data-session-speakers]')
    assert 'Jane Speaker' in section.text


@pytest.mark.django_db
def test_session_page_adds_existing_speaker(orga_client, event, speaker, other_submission):
    response = orga_client.post(
        other_submission.orga_urls.speakers,
        data={'email': speaker.email, 'name': speaker.fullname},
    )
    assert response.status_code == 302
    with scope(event=event):
        assert other_submission.speakers.filter(pk=speaker.pk).exists()
    response = orga_client.get(speaker_url(speaker, event))
    assert other_submission.title in response.text


@pytest.mark.django_db
def test_session_page_removes_speaker(orga_client, event, speaker, submission):
    response = orga_client.post(submission.orga_urls.delete_speaker, data={'id': speaker.pk})
    assert response.status_code == 302
    with scope(event=event):
        assert not submission.speakers.filter(pk=speaker.pk).exists()


@pytest.mark.django_db
def test_session_page_speaker_changes_return_to_next_url(orga_client, event, speaker, submission, other_submission):
    next_url = other_submission.orga_urls.edit
    response = orga_client.post(
        f'{other_submission.orga_urls.speakers}?next={next_url}',
        data={'email': speaker.email, 'name': speaker.fullname},
    )
    assert response.status_code == 302
    assert response.url == next_url
    response = orga_client.post(f'{submission.orga_urls.delete_speaker}?next={next_url}', data={'id': speaker.pk})
    assert response.status_code == 302
    assert response.url == next_url


@pytest.mark.django_db
def test_session_page_ignores_external_next_url(orga_client, event, speaker, submission):
    response = orga_client.post(
        f'{submission.orga_urls.delete_speaker}?next=https://example.com/',
        data={'id': speaker.pk},
    )
    assert response.status_code == 302
    assert response.url == submission.orga_urls.speakers


@pytest.mark.django_db
def test_session_page_invites_new_speaker_and_lists_invitation(orga_client, event, submission):
    edit_url = submission.orga_urls.edit
    response = orga_client.post(
        f'{submission.orga_urls.speakers}?next={edit_url}',
        data={'email': 'new.speaker@example.org', 'name': 'New Speaker'},
    )
    assert response.status_code == 302
    assert response.url == edit_url
    response = orga_client.get(edit_url)
    section = bs4.BeautifulSoup(response.text, 'html.parser').select_one('[data-session-speakers]')
    assert 'New Speaker' in section.text
    assert 'Pending' in section.text


@pytest.mark.django_db
def test_session_page_revokes_pending_invitation(orga_client, event, submission):
    with scope(event=event):
        invitation = SpeakerInvitation.objects.create(
            submission=submission, email='cospeaker@example.org', name='Co Speaker'
        )
    edit_url = submission.orga_urls.edit
    revoke_url = bs4.BeautifulSoup(orga_client.get(edit_url).text, 'html.parser').select_one(
        "[data-session-speakers] form[action*='revoke']"
    )['action']
    response = orga_client.post(revoke_url)
    assert response.status_code == 302
    assert response.url.startswith(edit_url)
    with scope(event=event):
        assert not submission.speaker_invitations.filter(pk=invitation.pk, status='pending').exists()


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
def test_session_page_add_speaker_form_has_no_biography(orga_client, event, submission):
    response = orga_client.get(submission.orga_urls.edit)
    section = bs4.BeautifulSoup(response.text, 'html.parser').select_one('[data-session-speakers]')
    assert section.select_one('[name=email]') is not None
    assert section.select_one('[name=biography]') is None


@pytest.mark.django_db
def test_session_page_invalid_speaker_stays_on_edit_page(orga_client, event, submission):
    edit_url = submission.orga_urls.edit
    response = orga_client.post(
        f'{submission.orga_urls.speakers}?next={edit_url}',
        data={'email': 'not-an-email', 'name': ''},
    )
    assert response.status_code == 302
    assert response.url == edit_url
    response = orga_client.get(edit_url)
    assert 'Enter a valid email address.' in response.text
    assert 'Speaker name: This field is required.' in response.text
    with scope(event=event):
        assert not submission.speaker_invitations.filter(email='not-an-email').exists()


@pytest.mark.django_db
def test_session_page_hides_speakers_when_team_hides_speaker_names(orga_client, talk_team, event, submission):
    talk_team.force_hide_speaker_names = True
    talk_team.save()
    response = orga_client.get(submission.orga_urls.edit)
    assert response.status_code == 200
    page = bs4.BeautifulSoup(response.text, 'html.parser')
    assert page.select_one('[data-session-speakers]') is None


@pytest.mark.django_db
def test_session_page_hides_speakers_from_reviewers(review_client, event, submission):
    response = review_client.get(submission.orga_urls.edit, follow=True)
    page = bs4.BeautifulSoup(response.text, 'html.parser')
    assert page.select_one('[data-session-speakers]') is None
    assert page.select_one(f"form[action^='{submission.orga_urls.speakers}']") is None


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


@pytest.mark.django_db
def test_removing_speaker_clears_schedule_caches(mocker, orga_client, event, speaker, submission):
    clear_caches = mocker.patch('eventyay.agenda.views.utils.clear_schedule_caches')
    response = orga_client.post(submission.orga_urls.delete_speaker, data={'id': speaker.pk})
    assert response.status_code == 302
    clear_caches.assert_called_once_with(event, speaker=speaker)
