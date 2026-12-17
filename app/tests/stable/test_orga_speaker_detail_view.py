import datetime as dt
from unittest.mock import patch

import bs4
import pytest
from django.test import Client
from django.utils import timezone
from django_scopes import scope, scopes_disabled

from eventyay.base.models import (
    Answer,
    Availability,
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
    User,
)
from eventyay.base.models.auth import StaffSession
from eventyay.orga.forms.submission import SubmissionForm
from eventyay.person.forms import SpeakerProfileForm
from eventyay.submission.forms import TalkQuestionsForm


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
def orga_client(user, talk_team):
    client = Client()
    client.force_login(user)
    return client


@pytest.fixture
def reviewer_user():
    with scopes_disabled():
        return User.objects.create_user(
            email='reviewer@orga.org',
            password='reviewerpwd1!',
            fullname='Reviewer User',
        )


@pytest.fixture
def reviewer_team(organizer, reviewer_user):
    team = Team.objects.create(
        organizer=organizer,
        name='Reviewers',
        all_events=True,
        is_reviewer=True,
        force_hide_speaker_emails=True,
    )
    team.members.add(reviewer_user)
    return team


@pytest.fixture
def review_client(reviewer_user, reviewer_team):
    client = Client()
    client.force_login(reviewer_user)
    return client


@pytest.fixture
def admin_mode_user(staff_user):
    staff_user.is_administrator = False
    staff_user.save(update_fields=['is_administrator'])
    return staff_user


@pytest.fixture
def admin_mode_client(admin_mode_user):
    client = Client()
    client.force_login(admin_mode_user)
    session = client.session
    session.save()
    StaffSession.objects.create(user=admin_mode_user, session_key=session.session_key)
    return client


@pytest.fixture
def submission_type(event):
    with scope(event=event):
        return SubmissionType.objects.create(event=event, name='Talk')


@pytest.fixture
def speaker(event):
    user = User.objects.create_user(
        email='jane@speaker.org',
        password='speakerpwd1!',
        fullname='Jane Account',
    )
    with scope(event=event):
        SpeakerProfile.objects.create(
            user=user,
            event=event,
            display_name='Jane Speaker',
            biography='Speaker **biography** details.',
            job_title='Principal Engineer',
            organization='FOSSASIA',
            photo_source='Photo by Alice',
            photo_license='CC BY-SA 4.0',
        )
    return user


@pytest.fixture
def submission(event, submission_type, speaker):
    with scope(event=event):
        sub = Submission.objects.create(
            title='Opening Keynote',
            event=event,
            submission_type=submission_type,
            abstract='Abstract',
            content_locale='en',
            state=SubmissionStates.SUBMITTED,
        )
        sub.speakers.add(speaker)
        return sub


@pytest.mark.django_db
def test_speaker_view_is_readonly_and_never_builds_forms(
    orga_client, admin_mode_client, event, speaker, submission
):
    with scope(event=event):
        event.cfp.fields['social_links'] = {'visibility': 'optional', 'public': True}
        event.cfp.save(update_fields=['fields'])
        view_url = speaker.event_profile(event).orga_urls.base

    for active_client in (orga_client, admin_mode_client):
        with (
            patch('eventyay.orga.views.speaker.SpeakerProfileForm', wraps=SpeakerProfileForm) as mock_profile_form,
            patch('eventyay.orga.views.speaker.SubmissionForm', wraps=SubmissionForm) as mock_session_form,
            patch('eventyay.orga.views.speaker.TalkQuestionsForm', wraps=TalkQuestionsForm) as mock_q_form,
            patch('eventyay.person.social_link_mixin.build_speaker_social_links_formset') as mock_social_formset,
        ):
            response = active_client.get(view_url)

        assert response.status_code == 200
        assert mock_profile_form.call_count == 0
        assert mock_session_form.call_count == 0
        assert mock_q_form.call_count == 0
        assert mock_social_formset.call_count == 0

        doc = bs4.BeautifulSoup(response.content, 'html.parser')
        assert doc.select_one('#speaker-create-form') is None
        card = doc.select_one('.speaker-detail-card')
        assert card is not None
        assert card.select('input, textarea, select') == []
        assert doc.select_one('#page-content button[type="submit"]') is None


@pytest.mark.django_db
def test_speaker_view_field_parity_and_reviewer_filtering(
    orga_client, review_client, event, speaker, submission
):
    with scope(event=event):
        event.cfp.fields['social_links'] = {'visibility': 'optional', 'public': True}
        event.cfp.fields['availabilities'] = {'visibility': 'optional', 'public': False}
        event.cfp.save(update_fields=['fields'])
        profile = speaker.event_profile(event)
        SpeakerSocialLink.objects.create(
            profile=profile,
            network='github',
            url='https://github.com/janespeaker',
        )
        Availability.objects.create(
            event=event,
            person=profile,
            start=event.date_from,
            end=event.date_from + dt.timedelta(hours=2),
        )
        visible_q = TalkQuestion.objects.create(
            event=event,
            question='Dietary requirements',
            variant=TalkQuestionVariant.STRING,
            target=TalkQuestionTarget.SPEAKER,
            is_visible_to_reviewers=True,
        )
        hidden_q = TalkQuestion.objects.create(
            event=event,
            question='Private phone number',
            variant=TalkQuestionVariant.STRING,
            target=TalkQuestionTarget.SPEAKER,
            is_visible_to_reviewers=False,
        )
        Answer.objects.create(question=visible_q, person=speaker, answer='Vegan')
        Answer.objects.create(question=hidden_q, person=speaker, answer='+1-555-0199')
        mail = QueuedMail.objects.create(
            event=event,
            subject='Welcome speaker',
            text='See you soon',
            sent=timezone.now(),
        )
        mail.to_users.add(speaker)
        view_url = profile.orga_urls.base

    orga_response = orga_client.get(view_url)
    assert orga_response.status_code == 200
    orga_body = orga_response.content.decode()
    for expected in (
        'Jane Speaker',
        'jane@speaker.org',
        'Principal Engineer',
        'FOSSASIA',
        'Photo by Alice',
        'CC BY-SA 4.0',
        'https://github.com/janespeaker',
        'Vegan',
        '+1-555-0199',
        'Opening Keynote',
        'Welcome speaker',
    ):
        assert expected in orga_body

    review_response = review_client.get(view_url)
    assert review_response.status_code == 200
    review_body = review_response.content.decode()
    assert 'Jane Speaker' in review_body
    assert 'Vegan' in review_body
    assert 'jane@speaker.org' not in review_body
    assert '+1-555-0199' not in review_body


@pytest.mark.django_db
def test_speaker_view_bottom_right_buttons_order_and_permissions(
    orga_client, review_client, admin_mode_client, event, speaker, submission
):
    with scope(event=event):
        profile = speaker.event_profile(event)
        view_url = profile.orga_urls.base
        reset_url = profile.orga_urls.password_reset
        edit_url = profile.orga_urls.edit
        mail_url = f'{event.orga_urls.compose_mails_sessions}?speakers={speaker.code}'

    for active_client in (orga_client, admin_mode_client):
        response = active_client.get(view_url)
        assert response.status_code == 200
        doc = bs4.BeautifulSoup(response.content, 'html.parser')
        panel = doc.select_one('.submit-group.panel')
        assert panel is not None
        links = panel.select('a.btn')
        assert [a.get('href') for a in links] == [reset_url, mail_url, edit_url]
        assert [a.get_text(strip=True) for a in links] == ['Reset password', 'Send email', 'Edit']

    review_response = review_client.get(view_url)
    assert review_response.status_code == 200
    review_doc = bs4.BeautifulSoup(review_response.content, 'html.parser')
    assert review_doc.select_one(f'a[href="{reset_url}"]') is None
    assert review_doc.select_one(f'a[href="{edit_url}"]') is None
    assert review_doc.select_one('.submit-group.panel') is None


@pytest.mark.django_db
def test_speaker_view_rejects_post_and_edit_requires_permission(
    orga_client, review_client, organizer, event, submission_type
):
    with scopes_disabled():
        other_speaker = User.objects.create_user(
            email='hidden@speaker.org',
            password='speakerpwd1!',
            fullname='Hidden Speaker',
        )
    with scope(event=event):
        deleted_sub = Submission.objects.create(
            title='Deleted Talk',
            event=event,
            submission_type=submission_type,
            abstract='Abstract',
            content_locale='en',
            state=SubmissionStates.DELETED,
        )
        deleted_sub.speakers.add(other_speaker)
        deleted_sub.deleted = True
        deleted_sub.save()
        visible_speaker = User.objects.create_user(
            email='visible@speaker.org',
            password='speakerpwd1!',
            fullname='Visible Speaker',
        )
        visible_sub = Submission.objects.create(
            title='Visible Talk',
            event=event,
            submission_type=submission_type,
            abstract='Abstract',
            content_locale='en',
            state=SubmissionStates.SUBMITTED,
        )
        visible_sub.speakers.add(visible_speaker)
        visible_profile = SpeakerProfile.objects.create(
            user=visible_speaker, event=event, display_name='Visible Speaker'
        )
        hidden_profile = SpeakerProfile.objects.create(
            user=other_speaker, event=event, display_name='Hidden Speaker'
        )

    assert orga_client.post(visible_profile.orga_urls.base, data={'fullname': 'Changed'}).status_code == 405
    assert review_client.post(visible_profile.orga_urls.base, data={'fullname': 'Changed'}).status_code == 405
    assert review_client.post(hidden_profile.orga_urls.base, data={'fullname': 'Changed'}).status_code == 404
    assert review_client.get(visible_profile.orga_urls.edit).status_code == 404
    assert review_client.post(visible_profile.orga_urls.edit, data={'fullname': 'Changed'}).status_code == 404


@pytest.mark.django_db
def test_speaker_edit_cancel_and_save_flow(orga_client, event, speaker, submission):
    with scope(event=event):
        profile = speaker.event_profile(event)
        view_url = profile.orga_urls.base
        edit_url = profile.orga_urls.edit

    edit_response = orga_client.get(edit_url)
    assert edit_response.status_code == 200
    doc = bs4.BeautifulSoup(edit_response.content, 'html.parser')
    assert doc.select_one('#speaker-create-form') is not None
    cancel_link = doc.select_one(f'.submit-group.panel a[href="{view_url}"]')
    assert cancel_link is not None
    assert cancel_link.get_text(strip=True) == 'Cancel'

    cancel_response = orga_client.get(cancel_link['href'])
    assert cancel_response.status_code == 200
    with scope(event=event):
        profile.refresh_from_db()
        assert profile.display_name == 'Jane Speaker'

    save_response = orga_client.post(
        edit_url,
        data={
            'fullname': 'Jane Updated',
            'email': speaker.email,
            'biography': 'Updated biography text',
        },
        follow=False,
    )
    assert save_response.status_code == 302
    assert save_response.url == view_url

    updated_view = orga_client.get(view_url)
    assert updated_view.status_code == 200
    body = updated_view.content.decode()
    assert 'Jane Updated' in body
    assert 'Updated biography text' in body


@pytest.mark.django_db
def test_speaker_links_across_orga_views(orga_client, review_client, event, speaker, submission):
    with scope(event=event):
        profile = speaker.event_profile(event)
        view_url = profile.orga_urls.base
        edit_url = profile.orga_urls.edit
        sub_speakers_url = submission.orga_urls.speakers

    speakers_list_doc = bs4.BeautifulSoup(orga_client.get(event.orga_urls.speakers).content, 'html.parser')
    assert speakers_list_doc.select_one(f'td.speaker-list-name-cell a[href="{view_url}"]') is not None

    submissions_list_doc = bs4.BeautifulSoup(orga_client.get(event.orga_urls.submissions).content, 'html.parser')
    assert submissions_list_doc.select_one(f'a[href="{view_url}"]') is not None

    sub_speakers_doc = bs4.BeautifulSoup(orga_client.get(sub_speakers_url).content, 'html.parser')
    assert sub_speakers_doc.select_one(f'.speaker-detail-card h3 a[href="{view_url}"]') is not None
    assert sub_speakers_doc.select_one(f'.speaker-detail-card a[href="{edit_url}"]') is not None

    review_sub_doc = bs4.BeautifulSoup(review_client.get(sub_speakers_url).content, 'html.parser')
    assert review_sub_doc.select_one(f'.speaker-detail-card h3 a[href="{view_url}"]') is not None
    assert review_sub_doc.select_one(f'.speaker-detail-card a[href="{edit_url}"]') is None
