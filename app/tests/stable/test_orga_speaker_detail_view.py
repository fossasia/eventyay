import datetime as dt
from importlib import import_module
from io import BytesIO

import bs4
import pytest
from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from django.utils import timezone
from django_scopes import scope
from PIL import Image

from eventyay.base.models import (
    Answer,
    Event,
    Organizer,
    QueuedMail,
    SpeakerProfile,
    SpeakerSocialLink,
    Submission,
    SubmissionStates,
    SubmissionType,
    TalkQuestion,
    TalkQuestionTarget,
    TalkQuestionVariant,
    Team,
    Track,
    User,
)


@pytest.fixture
def organizer():
    return Organizer.objects.create(name='Test Organizer', slug='test-org-speaker-view')


@pytest.fixture
def event(organizer):
    now = timezone.now()
    return Event.objects.create(
        organizer=organizer,
        name='Test Event',
        slug='speaker-view-event',
        date_from=now + dt.timedelta(days=30),
        date_to=now + dt.timedelta(days=32),
        currency='USD',
        locale='en',
        email='orga@example.org',
    )


@pytest.fixture
def orga_client(organizer, event):
    user = User.objects.create_user(
        email='orga-speaker-view@example.org',
        fullname='Event Organiser',
        password='password',
    )
    team = Team.objects.create(
        organizer=organizer,
        name='Organisers',
        all_events=True,
        can_change_event_settings=True,
        can_change_submissions=True,
    )
    team.members.add(user)
    client = Client()
    client.force_login(user)
    return client


@pytest.fixture
def review_client(organizer, event):
    user = User.objects.create_user(
        email='reviewer-speaker-view@example.org',
        fullname='Event Reviewer',
        password='password',
    )
    team = Team.objects.create(
        organizer=organizer,
        name='Reviewers',
        all_events=True,
        is_reviewer=True,
    )
    team.members.add(user)
    client = Client()
    client.force_login(user)
    return client


@pytest.fixture
def speaker_profile(event):
    user = User.objects.create_user(
        email='alex@example.org',
        fullname='Alex Example',
        password='password',
    )
    with scope(event=event):
        profile = SpeakerProfile.objects.create(
            event=event,
            user=user,
            display_name='Alex Example',
            biography='Alex leads open source programs.',
            job_title='Head of Open Source',
            organization='Example Org',
        )
        SpeakerSocialLink.objects.create(
            profile=profile,
            network='linkedin',
            url='https://www.linkedin.com/in/example/',
        )
        sub_type = SubmissionType.objects.create(event=event, name='Talk', default_duration=30)
        submission = Submission.objects.create(
            event=event,
            title='Open Source Community Scaling',
            submission_type=sub_type,
            state=SubmissionStates.SUBMITTED,
            content_locale='en',
        )
        submission.speakers.add(user)
    return profile, submission


@pytest.mark.django_db
def test_speaker_page_opens_read_only_with_ordered_actions(orga_client, event, speaker_profile):
    profile, submission = speaker_profile
    with scope(event=event):
        event.cfp.fields['social_links'] = {'visibility': 'optional', 'public': True}
        event.cfp.save(update_fields=['fields'])
        view_url = profile.orga_urls.base
        edit_url = profile.orga_urls.edit
        reset_url = profile.orga_urls.password_reset

    response = orga_client.get(view_url)
    assert response.status_code == 200
    soup = bs4.BeautifulSoup(response.content, 'html.parser')

    content = soup.select_one('#page-content')
    assert content is not None
    assert content.select_one('#speaker-create-form') is None
    assert content.select_one('input[name="fullname"]') is None
    assert content.select_one('textarea[name="biography"]') is None
    assert content.select_one('button[type="submit"]') is None

    text = soup.get_text()
    assert 'Alex Example' in text
    assert 'Alex leads open source programs.' in text
    assert 'Head of Open Source' in text
    assert 'Example Org' in text
    assert 'alex@example.org' in text
    assert 'https://www.linkedin.com/in/example/' in text
    assert submission.title in text

    action_links = soup.select('.speaker-detail-card .justify-content-end a.btn')
    assert [link.get_text(strip=True) for link in action_links] == [
        'Reset password',
        'Send email',
        'Edit',
        'Remove speaker',
    ]
    assert action_links[0]['href'] == reset_url
    assert f'?speakers={profile.user.code}' in action_links[1]['href']
    assert action_links[2]['href'] == edit_url
    assert action_links[3]['href'] == profile.orga_urls.remove_details


@pytest.mark.django_db
def test_speaker_page_hides_social_links_when_cfp_field_disabled(orga_client, event, speaker_profile):
    profile, _submission = speaker_profile
    with scope(event=event):
        event.cfp.fields['social_links'] = {'visibility': 'do_not_ask', 'public': True}
        event.cfp.save(update_fields=['fields'])
        view_url = profile.orga_urls.base

    response = orga_client.get(view_url)
    assert response.status_code == 200
    text = bs4.BeautifulSoup(response.content, 'html.parser').get_text()
    assert 'https://www.linkedin.com/in/example/' not in text


@pytest.mark.django_db
def test_speaker_edit_form_saves_and_returns_to_read_only_view(orga_client, event, speaker_profile):
    profile, _submission = speaker_profile
    with scope(event=event):
        view_url = profile.orga_urls.base
        edit_url = profile.orga_urls.edit

    get_response = orga_client.get(edit_url)
    assert get_response.status_code == 200
    soup = bs4.BeautifulSoup(get_response.content, 'html.parser')
    assert soup.select_one('input[name="fullname"]')['value'] == 'Alex Example'
    cancel_link = soup.find('a', string=lambda s: s and s.strip() == 'Cancel')
    assert cancel_link is not None
    assert cancel_link['href'] == view_url

    post_response = orga_client.post(
        edit_url,
        data={
            'fullname': 'Alex Updated',
            'email': 'alex@example.org',
            'biography': 'Updated speaker biography.',
            'job_title': 'Principal Maintainer',
            'organization': 'Updated Org',
        },
    )
    assert post_response.status_code == 302
    assert post_response['Location'] == view_url

    after_response = orga_client.get(view_url)
    assert after_response.status_code == 200
    after_text = bs4.BeautifulSoup(after_response.content, 'html.parser').get_text()
    assert 'Alex Updated' in after_text
    assert 'Updated speaker biography.' in after_text
    assert 'Principal Maintainer' in after_text
    assert 'Updated Org' in after_text


@pytest.mark.django_db
def test_speaker_photo_crop_on_organizer_forms(orga_client, event, speaker_profile, settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path)
    profile, _ = speaker_profile
    with scope(event=event):
        edit_url = profile.orga_urls.edit
        for url in (edit_url, f'{event.orga_urls.speakers}new/'):
            response = orga_client.get(url)
            soup = bs4.BeautifulSoup(response.content, 'html.parser')
            assert soup.select_one('dialog.speaker-crop [data-apply]')
            assert soup.select_one('input[name="avatar_crop"]')

        image = BytesIO()
        landscape = Image.new('RGB', (2000, 700), 'red')
        landscape.paste('blue', (1250, 50, 1900, 700))
        landscape.save(image, 'PNG')
        response = orga_client.post(edit_url, {
            'fullname': 'Alex Example',
            'email': 'alex@example.org',
            'biography': 'Speaker bio',
            'avatar': SimpleUploadedFile('landscape.png', image.getvalue(), 'image/png'),
            'avatar_crop': '{"x":1250,"y":50,"width":650,"height":650}',
        })
        assert response.status_code == 302
        profile.refresh_from_db()
        with Image.open(profile.photo) as photo:
            assert photo.size == (650, 650)
            assert photo.getextrema() == ((0, 0), (0, 0), (255, 255))


@pytest.mark.django_db
def test_reviewer_without_edit_permission_sees_read_only_view_only(review_client, event, speaker_profile):
    profile, _submission = speaker_profile
    with scope(event=event):
        view_url = profile.orga_urls.base
        edit_url = profile.orga_urls.edit

    response = review_client.get(view_url)
    assert response.status_code == 200
    soup = bs4.BeautifulSoup(response.content, 'html.parser')
    content = soup.select_one('#page-content')
    assert content is not None
    assert 'Alex Example' in content.get_text()
    assert content.select_one(f'a[href="{edit_url}"]') is None
    assert content.select_one('button[type="submit"]') is None

    post_view = review_client.post(view_url, data={'fullname': 'Hacked'})
    assert post_view.status_code == 405

    get_edit = review_client.get(edit_url)
    assert get_edit.status_code in (403, 404)
    post_edit = review_client.post(edit_url, data={'fullname': 'Hacked'})
    assert post_edit.status_code in (403, 404)

    with scope(event=event):
        profile.refresh_from_db()
        assert profile.display_name == 'Alex Example'


@pytest.mark.django_db
def test_speaker_edit_rejects_event_access_delegation_without_update_permission(
    review_client, event, speaker_profile
):
    profile, _submission = speaker_profile
    with scope(event=event):
        edit_url = profile.orga_urls.edit

    session_store = import_module(settings.SESSION_ENGINE).SessionStore
    parent_session = session_store()
    parent_session['event_access'] = True
    parent_session.save()

    client_session = review_client.session
    client_session[f'eventyay_event_access_{event.pk}'] = parent_session.session_key
    client_session.save()

    get_edit = review_client.get(edit_url)
    assert get_edit.status_code in (403, 404)
    post_edit = review_client.post(edit_url, data={'fullname': 'Delegated Edit'})
    assert post_edit.status_code in (403, 404)

    with scope(event=event):
        profile.refresh_from_db()
        assert profile.display_name == 'Alex Example'


@pytest.mark.django_db
def test_speaker_links_open_read_only_view_and_submission_edit_opens_edit_form(
    orga_client, event, speaker_profile
):
    profile, submission = speaker_profile
    with scope(event=event):
        view_url = profile.orga_urls.base
        edit_url = profile.orga_urls.edit
        speakers_list_url = event.orga_urls.speakers
        submissions_list_url = event.orga_urls.submissions
        submission_speakers_url = submission.orga_urls.speakers

    speakers_soup = bs4.BeautifulSoup(orga_client.get(speakers_list_url).content, 'html.parser')
    assert speakers_soup.select_one(f'td.speaker-list-name-cell a[href="{view_url}"]') is not None

    submissions_soup = bs4.BeautifulSoup(orga_client.get(submissions_list_url).content, 'html.parser')
    assert submissions_soup.select_one(f'a[href="{view_url}"]') is not None

    tab_soup = bs4.BeautifulSoup(orga_client.get(submission_speakers_url).content, 'html.parser')
    assert tab_soup.select_one(f'h3.card-title a[href="{view_url}"]') is not None
    assert tab_soup.select_one(f'a.btn[href="{edit_url}"]') is not None


@pytest.mark.django_db
def test_reviewer_with_extra_permission_uses_non_reviewer_list_but_hides_private_answers(
    organizer, orga_client, review_client, event, speaker_profile
):
    profile, submission = speaker_profile
    reviewer_user = User.objects.create_user(
        email='reviewer-orders@example.org',
        fullname='Reviewer With Orders',
        password='password',
    )
    team = Team.objects.create(
        organizer=organizer,
        name='Reviewers With Orders',
        all_events=True,
        is_reviewer=True,
        can_view_orders=True,
    )
    team.members.add(reviewer_user)
    reviewer_client = Client()
    reviewer_client.force_login(reviewer_user)

    with scope(event=event):
        private_q = TalkQuestion.objects.create(
            event=event,
            question='Private dietary note',
            target=TalkQuestionTarget.SPEAKER,
            variant=TalkQuestionVariant.STRING,
            is_visible_to_reviewers=False,
        )
        public_q = TalkQuestion.objects.create(
            event=event,
            question='Reviewer visible note',
            target=TalkQuestionTarget.SPEAKER,
            variant=TalkQuestionVariant.STRING,
            is_visible_to_reviewers=True,
        )
        Answer.objects.create(question=private_q, person=profile.user, answer='Secret private answer')
        Answer.objects.create(question=public_q, person=profile.user, answer='Public reviewer answer')
        view_url = profile.orga_urls.base
        edit_url = profile.orga_urls.edit
        review_sub_url = submission.orga_urls.reviews
        orga_sub_url = submission.orga_urls.base

    only_reviewer_response = review_client.get(view_url)
    assert only_reviewer_response.status_code == 200
    only_reviewer_soup = bs4.BeautifulSoup(only_reviewer_response.content, 'html.parser')
    only_reviewer_text = only_reviewer_soup.get_text()
    assert 'Public reviewer answer' in only_reviewer_text
    assert 'Secret private answer' not in only_reviewer_text
    assert only_reviewer_soup.select_one(f'a[href="{review_sub_url}"]') is not None

    extra_perm_response = reviewer_client.get(view_url)
    assert extra_perm_response.status_code == 200
    extra_perm_soup = bs4.BeautifulSoup(extra_perm_response.content, 'html.parser')
    extra_perm_text = extra_perm_soup.get_text()
    assert 'Public reviewer answer' in extra_perm_text
    assert 'Secret private answer' not in extra_perm_text
    assert extra_perm_soup.select_one(f'a[href="{orga_sub_url}"]') is not None
    assert extra_perm_soup.select_one(f'a[href="{edit_url}"]') is None

    orga_response = orga_client.get(view_url)
    assert orga_response.status_code == 200
    orga_text = bs4.BeautifulSoup(orga_response.content, 'html.parser').get_text()
    assert 'Public reviewer answer' in orga_text
    assert 'Secret private answer' in orga_text


@pytest.mark.django_db
def test_sent_mail_history_requires_mail_view_permission(orga_client, review_client, event, speaker_profile):
    profile, _submission = speaker_profile
    with scope(event=event):
        mail = QueuedMail.objects.create(
            event=event,
            subject='Confidential speaker logistics',
            text='Private backstage instructions.',
            sent=timezone.now(),
        )
        mail.to_users.add(profile.user)
        view_url = profile.orga_urls.base

    reviewer_response = review_client.get(view_url)
    assert reviewer_response.status_code == 200
    reviewer_text = bs4.BeautifulSoup(reviewer_response.content, 'html.parser').get_text()
    assert 'Confidential speaker logistics' not in reviewer_text
    assert 'Private backstage instructions.' not in reviewer_text

    orga_response = orga_client.get(view_url)
    assert orga_response.status_code == 200
    orga_text = bs4.BeautifulSoup(orga_response.content, 'html.parser').get_text()
    assert 'Confidential speaker logistics' in orga_text
    assert 'Private backstage instructions.' in orga_text


@pytest.mark.django_db
def test_track_limited_organiser_only_sees_allowed_track_proposals(organizer, event, speaker_profile):
    profile, submission = speaker_profile
    user = User.objects.create_user(
        email='track-orga@example.org',
        fullname='Track Organiser',
        password='password',
    )
    team = Team.objects.create(
        organizer=organizer,
        name='Track Organisers',
        all_events=True,
        can_change_submissions=True,
    )
    team.members.add(user)

    with scope(event=event):
        allowed_track = Track.objects.create(event=event, name='Allowed Track', color='#00aa00')
        hidden_track = Track.objects.create(event=event, name='Hidden Track', color='#aa0000')
        submission.track = allowed_track
        submission.save(update_fields=['track'])
        hidden_sub = Submission.objects.create(
            event=event,
            title='Out of Scope Proposal',
            submission_type=submission.submission_type,
            track=hidden_track,
            state=SubmissionStates.SUBMITTED,
            content_locale='en',
        )
        hidden_sub.speakers.add(profile.user)
        team.limit_tracks.add(allowed_track)
        view_url = profile.orga_urls.base

    client = Client()
    client.force_login(user)
    response = client.get(view_url)
    assert response.status_code == 200
    text = bs4.BeautifulSoup(response.content, 'html.parser').get_text()
    assert '(1 proposal)' in text
    assert submission.title in text
    assert 'Out of Scope Proposal' not in text
