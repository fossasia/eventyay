import io

import bs4
import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone
from django_scopes import scope
from PIL import Image

from eventyay.base.models import (
    Answer,
    QueuedMail,
    SpeakerProfile,
    SpeakerSocialLink,
    Submission,
    TalkQuestion,
    TalkQuestionRequired,
    TalkQuestionTarget,
    TalkQuestionVariant,
    Team,
    User,
)


def _png_bytes():
    buffer = io.BytesIO()
    Image.new('RGB', (16, 16), color='teal').save(buffer, format='PNG')
    return buffer.getvalue()


@pytest.fixture
def media_root(settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path)
    return tmp_path


@pytest.fixture
def orga_client(client, user, organizer):
    team = Team.objects.create(
        organizer=organizer,
        name='Programme Team',
        all_events=True,
        can_change_event_settings=True,
        can_change_submissions=True,
    )
    team.members.add(user)
    client.force_login(user)
    return client


@pytest.fixture
def review_client(client, organizer):
    reviewer = User.objects.create_user(
        email='reviewer@example.org',
        password='reviewerpwd1!',
        fullname='Reviewer User',
    )
    team = Team.objects.create(
        organizer=organizer,
        name='Reviewers',
        all_events=True,
        is_reviewer=True,
    )
    team.members.add(reviewer)
    client.force_login(reviewer)
    return client


@pytest.fixture
def speaker(event, media_root):
    user = User.objects.create_user(
        email='alex@example.org',
        password='speakerpwd1!',
        fullname='Alex Example',
    )
    with scope(event=event):
        profile = SpeakerProfile.objects.create(
            user=user,
            event=event,
            display_name='Alex Example',
            biography='Alex leads open source programs.',
            job_title='Head of Open Source',
            organization='Example Org',
            photo=SimpleUploadedFile('alex.png', _png_bytes(), content_type='image/png'),
            photo_source='Photo by Example',
            photo_license='CC BY 4.0',
        )
        SpeakerSocialLink.objects.create(
            profile=profile,
            network='linkedin',
            url='https://www.linkedin.com/in/example/',
        )
    return user


@pytest.fixture
def submission(event, speaker):
    with scope(event=event):
        sub = Submission.objects.create(
            title='Example talk title',
            event=event,
            submission_type=event.cfp.default_type,
            content_locale='en',
        )
        sub.speakers.add(speaker)
        return sub


@pytest.mark.django_db
def test_speaker_page_opens_as_read_only_view(orga_client, event, speaker, submission):
    with scope(event=event):
        profile = speaker.event_profile(event)
        question = TalkQuestion.all_objects.create(
            event=event,
            question='Dietary preference',
            variant=TalkQuestionVariant.STRING,
            target=TalkQuestionTarget.SPEAKER,
            question_required=TalkQuestionRequired.OPTIONAL,
            active=True,
        )
        Answer.objects.create(question=question, person=speaker, answer='Vegan')
        base_url = profile.orga_urls.base
        edit_url = profile.orga_urls.edit
        reset_url = profile.orga_urls.password_reset

    response = orga_client.get(base_url)
    assert response.status_code == 200
    doc = bs4.BeautifulSoup(response.content, 'lxml')

    # Read-only text fields and details are displayed without form inputs or Save button.
    content = doc.select_one('#page-content')
    assert content is not None
    assert not content.select('input:not([type="hidden"]), textarea, select')
    assert not content.select('form#speaker-create-form')
    assert not any(btn.get_text(strip=True) == 'Save' for btn in content.select('button[type="submit"]'))

    body = response.content.decode()
    assert 'Alex Example' in body
    assert 'Alex leads open source programs.' in body
    assert 'Head of Open Source' in body
    assert 'Example Org' in body
    assert 'alex@example.org' in body
    assert 'https://www.linkedin.com/in/example/' in body
    assert 'Example talk title' in body
    assert 'Dietary preference' in body
    assert 'Vegan' in body
    assert content.select_one('img.speaker-avatar-preview') is not None

    # Bottom-right actions appear together in order: Reset password, Send email, Edit.
    submit_group = content.select_one('.submit-group')
    assert submit_group is not None
    action_links = submit_group.select('a.btn')
    assert [link.get_text(strip=True) for link in action_links] == [
        'Reset password',
        'Send email',
        'Edit',
    ]
    assert action_links[0]['href'] == reset_url
    assert action_links[1]['href'] == f'{event.orga_urls.compose_mails_sessions}?speakers={speaker.code}'
    assert action_links[2]['href'] == edit_url

    # Direct POST to the read-only URL is rejected.
    post_response = orga_client.post(base_url, data={'fullname': 'Overwritten'})
    assert post_response.status_code == 405
    with scope(event=event):
        profile.refresh_from_db()
        assert profile.display_name == 'Alex Example'


@pytest.mark.django_db
def test_speaker_edit_save_and_cancel_flow(orga_client, event, speaker, submission):
    with scope(event=event):
        profile = speaker.event_profile(event)
        base_url = profile.orga_urls.base
        edit_url = profile.orga_urls.edit

    edit_response = orga_client.get(edit_url)
    assert edit_response.status_code == 200
    edit_doc = bs4.BeautifulSoup(edit_response.content, 'lxml')
    form = edit_doc.select_one('form#speaker-create-form')
    assert form is not None
    assert form.select_one('input[name="fullname"]')['value'] == 'Alex Example'
    assert form.select_one('input[name="job_title"]')['value'] == 'Head of Open Source'
    assert form.select_one('input[name="organization"]')['value'] == 'Example Org'
    assert form.select_one('input[name="email"]')['value'] == 'alex@example.org'
    assert 'Alex leads open source programs.' in form.select_one('textarea[name="biography"]').get_text()

    cancel_link = form.select_one('.submit-group a.btn')
    assert cancel_link is not None
    assert cancel_link.get_text(strip=True) == 'Cancel'
    assert cancel_link['href'] == base_url
    save_button = form.select_one('.submit-group button[type="submit"]')
    assert save_button is not None
    assert 'Save' in save_button.get_text(strip=True)

    # Leaving via Cancel returns to the read-only view and changes nothing.
    cancel_response = orga_client.get(cancel_link['href'])
    assert cancel_response.status_code == 200
    with scope(event=event):
        profile.refresh_from_db()
        assert profile.display_name == 'Alex Example'

    # Saving updates stores changes and redirects back to the read-only view.
    save_response = orga_client.post(
        edit_url,
        data={
            'fullname': 'Alex Updated',
            'biography': 'Updated biography text.',
            'job_title': 'VP of Open Source',
            'organization': 'Updated Org',
            'email': 'alex@example.org',
        },
        follow=False,
    )
    assert save_response.status_code == 302
    assert save_response.url == base_url

    updated_view = orga_client.get(base_url)
    assert updated_view.status_code == 200
    updated_doc = bs4.BeautifulSoup(updated_view.content, 'lxml')
    assert not updated_doc.select('#page-content form#speaker-create-form')
    updated_body = updated_view.content.decode()
    assert 'Alex Updated' in updated_body
    assert 'Updated biography text.' in updated_body
    assert 'VP of Open Source' in updated_body
    assert 'Updated Org' in updated_body


@pytest.mark.django_db
def test_speaker_reset_password_and_send_email_work_from_read_only_view(orga_client, event, speaker, submission):
    with scope(event=event):
        profile = speaker.event_profile(event)
        base_url = profile.orga_urls.base
        reset_url = profile.orga_urls.password_reset

    reset_confirm = orga_client.get(reset_url)
    assert reset_confirm.status_code == 200

    reset_post = orga_client.post(reset_url, follow=False)
    assert reset_post.status_code == 302
    assert reset_post.url == base_url
    with scope(event=event):
        speaker.refresh_from_db()
        assert speaker.pw_reset_token

    compose_url = f'{event.orga_urls.compose_mails_sessions}?speakers={speaker.code}'
    compose_response = orga_client.get(compose_url)
    assert compose_response.status_code == 200


@pytest.mark.django_db
def test_user_without_edit_permission_sees_read_only_view_without_edit_button(
    review_client, event, speaker, submission
):
    with scope(event=event):
        profile = speaker.event_profile(event)
        hidden_question = TalkQuestion.all_objects.create(
            event=event,
            question='Organizer internal speaker note',
            variant=TalkQuestionVariant.STRING,
            target=TalkQuestionTarget.SPEAKER,
            question_required=TalkQuestionRequired.OPTIONAL,
            active=True,
            is_visible_to_reviewers=False,
        )
        Answer.objects.create(question=hidden_question, person=speaker, answer='Secret note')
        base_url = profile.orga_urls.base
        edit_url = profile.orga_urls.edit
        reset_url = profile.orga_urls.password_reset

    response = review_client.get(base_url)
    assert response.status_code == 200
    body = response.content.decode()
    assert 'Alex Example' in body
    assert 'Alex leads open source programs.' in body
    assert 'Organizer internal speaker note' not in body
    assert 'Secret note' not in body
    assert edit_url not in body

    doc = bs4.BeautifulSoup(response.content, 'lxml')
    assert not doc.select('.submit-group')
    assert reset_url not in body
    assert not doc.select('#page-content input:not([type="hidden"]), #page-content textarea, #page-content select')
    assert not any(btn.get_text(strip=True) == 'Save' for btn in doc.select('#page-content button[type="submit"]'))

    # Proposal link for reviewers points to the reviews page.
    proposal_link = doc.select_one('.speaker-other-submissions a')
    assert proposal_link is not None
    assert proposal_link['href'] == submission.orga_urls.reviews

    # When speaker emails are hidden from the team, email is omitted from the read-only view.
    team = Team.objects.get(organizer=event.organizer, is_reviewer=True)
    team.force_hide_speaker_emails = True
    team.save(update_fields=['force_hide_speaker_emails'])
    hidden_email_response = review_client.get(base_url)
    assert hidden_email_response.status_code == 200
    assert 'alex@example.org' not in hidden_email_response.content.decode()

    # Direct access to /edit is denied.
    assert review_client.get(edit_url).status_code == 404
    assert review_client.post(edit_url, data={'fullname': 'Hacked'}).status_code == 404
    with scope(event=event):
        profile.refresh_from_db()
        assert profile.display_name == 'Alex Example'


@pytest.mark.django_db
def test_speaker_links_across_orga_pages_open_read_only_view(orga_client, event, speaker, submission):
    with scope(event=event):
        profile = speaker.event_profile(event)
        base_url = profile.orga_urls.base
        edit_url = profile.orga_urls.edit
        sent_mail = QueuedMail.objects.create(
            event=event,
            subject='Sent to speaker',
            text='Hello',
            sent=timezone.now(),
        )
        sent_mail.to_users.add(speaker)
        outbox_mail = QueuedMail.objects.create(
            event=event,
            subject='Queued for speaker',
            text='Hello',
        )
        outbox_mail.to_users.add(speaker)

    # All Speakers list, All Sessions list, Sent mails, Outbox, and Sent mail detail.
    for list_url in (
        event.orga_urls.speakers,
        event.orga_urls.submissions,
        event.orga_urls.sent_mails,
        event.orga_urls.outbox,
        sent_mail.urls.base,
    ):
        response = orga_client.get(list_url)
        assert response.status_code == 200
        doc = bs4.BeautifulSoup(response.content, 'lxml')
        speaker_links = [link for link in doc.select('a[href]') if 'Alex Example' in link.get_text(strip=True)]
        assert speaker_links, f'Expected speaker link on {list_url}'
        assert all(link['href'] == base_url for link in speaker_links)

    # Submission -> Speakers tab: speaker name links to read-only view, Edit button links to /edit.
    sub_speakers_response = orga_client.get(submission.orga_urls.speakers)
    assert sub_speakers_response.status_code == 200
    sub_doc = bs4.BeautifulSoup(sub_speakers_response.content, 'lxml')
    title_link = sub_doc.select_one('.speaker-detail-card .card-title a')
    assert title_link is not None
    assert title_link['href'] == base_url
    card_edit_link = sub_doc.select_one(f'.speaker-detail-card a[href="{edit_url}"]')
    assert card_edit_link is not None


@pytest.mark.django_db
def test_speaker_page_shows_pending_proposal_state(orga_client, event, speaker, submission):
    with scope(event=event):
        submission.pending_state = 'accepted'
        submission.save(update_fields=['pending_state'])
        base_url = speaker.event_profile(event).orga_urls.base

    response = orga_client.get(base_url)
    assert response.status_code == 200
    doc = bs4.BeautifulSoup(response.content, 'lxml')
    proposal_item = doc.select_one('.speaker-other-submissions li')
    assert proposal_item is not None
    item_text = proposal_item.get_text(' ', strip=True)
    assert 'submitted' in item_text
    assert 'pending' in item_text
    assert 'accepted' in item_text


@pytest.mark.django_db
def test_force_hide_speaker_names_blocks_speaker_read_only_and_edit_views(
    orga_client, event, organizer, speaker, submission
):
    with scope(event=event):
        team = Team.objects.get(organizer=organizer, name='Programme Team')
        team.force_hide_speaker_names = True
        team.save(update_fields=['force_hide_speaker_names'])
        profile = speaker.event_profile(event)
        base_url = profile.orga_urls.base
        edit_url = profile.orga_urls.edit

    assert orga_client.get(base_url).status_code == 404
    assert orga_client.get(edit_url).status_code == 404
    assert orga_client.post(edit_url, data={'fullname': 'Hidden Bypass'}).status_code == 404
    with scope(event=event):
        profile.refresh_from_db()
        assert profile.display_name == 'Alex Example'
