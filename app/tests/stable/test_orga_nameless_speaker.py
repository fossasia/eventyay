"""A speaker who has not entered a name must not be shown as an email address."""

import pytest
from bs4 import BeautifulSoup
from django.contrib.auth import get_user_model
from django.test import Client
from django.utils.timezone import now
from django_scopes import scope, scopes_disabled

from eventyay.base.models import SpeakerProfile, Submission, Team


User = get_user_model()

SPEAKER_EMAIL = 'nameless@example.org'
NO_NAME = 'Speaker name not provided'
INCOMPLETE_NOTE = 'This speaker has not completed their profile yet.'


@pytest.fixture
def speaker(db):
    """An account as signup creates it: an email address and no name."""
    return User.objects.create_user(email=SPEAKER_EMAIL, password='speakerpass123')


@pytest.fixture
def submission(event, speaker):
    with scope(event=event):
        submission = Submission.objects.create(
            title='A talk',
            event=event,
            submission_type=event.cfp.default_type,
            content_locale='en',
        )
        SpeakerProfile.objects.create(event=event, user=speaker)
        submission.speakers.add(speaker)
    return submission


def client_in_team(event, **permissions):
    member = User.objects.create_user(email='member@example.org', password='memberpass123', fullname='Team Member')
    with scopes_disabled():
        team = Team.objects.create(organizer=event.organizer, name='Team', all_events=True, **permissions)
        team.members.add(member)
    client = Client()
    client.force_login(member)
    return client


def get_page(client, url):
    response = client.get(url)
    assert response.status_code == 200
    return BeautifulSoup(response.content, 'html.parser')


def heading_speaker(page):
    return page.select_one('#event-nav h2 .speaker-name-list').get_text(' ', strip=True)


@pytest.mark.django_db
@pytest.mark.parametrize('tab', ['base', 'speakers', 'reviews'])
def test_hidden_email_does_not_appear_as_the_name(event, submission, tab):
    client = client_in_team(event, is_reviewer=True, force_hide_speaker_emails=True)

    page = get_page(client, getattr(submission.orga_urls, tab))

    assert SPEAKER_EMAIL not in str(page)
    assert heading_speaker(page) == NO_NAME


@pytest.mark.django_db
def test_speakers_tab_explains_a_missing_name(event, submission):
    client = client_in_team(event, is_reviewer=True, force_hide_speaker_emails=True)

    card = get_page(client, submission.orga_urls.speakers).select_one('.speaker-detail-card')

    assert card.select_one('.card-title').get_text(strip=True) == NO_NAME
    assert INCOMPLETE_NOTE in card.get_text()


@pytest.mark.django_db
@pytest.mark.parametrize(('account_name', 'event_name'), [('   ', ''), ('', '   ')])
def test_name_with_only_spaces_counts_as_missing(event, speaker, submission, account_name, event_name):
    speaker.fullname = account_name
    speaker.save(update_fields=['fullname'])
    with scope(event=event):
        SpeakerProfile.objects.filter(event=event, user=speaker).update(display_name=event_name)
    client = client_in_team(event, is_reviewer=True, force_hide_speaker_emails=True)

    page = get_page(client, submission.orga_urls.speakers)
    card = page.select_one('.speaker-detail-card')

    assert heading_speaker(page) == NO_NAME
    assert card.select_one('.card-title').get_text(strip=True) == NO_NAME
    assert INCOMPLETE_NOTE in card.get_text()


@pytest.mark.django_db
@pytest.mark.parametrize(
    ('account_name', 'event_name'),
    [
        (SPEAKER_EMAIL, ''),
        ('', SPEAKER_EMAIL),
        ('Nameless@Example.org', f' {SPEAKER_EMAIL} '),
    ],
)
def test_email_saved_as_the_name_counts_as_missing(event, speaker, submission, account_name, event_name):
    speaker.fullname = account_name
    speaker.save(update_fields=['fullname'])
    with scope(event=event):
        SpeakerProfile.objects.filter(event=event, user=speaker).update(display_name=event_name)
    client = client_in_team(event, is_reviewer=True, force_hide_speaker_emails=True)

    page = get_page(client, submission.orga_urls.speakers)
    card = page.select_one('.speaker-detail-card')

    assert SPEAKER_EMAIL not in str(page).lower()
    assert heading_speaker(page) == NO_NAME
    assert card.select_one('.card-title').get_text(strip=True) == NO_NAME
    assert INCOMPLETE_NOTE in card.get_text()


@pytest.mark.django_db
@pytest.mark.parametrize(
    ('tab', 'emails_hidden', 'email_fields'),
    [
        ('base', True, []),
        ('base', False, []),
        ('speakers', True, []),
        ('speakers', False, [SPEAKER_EMAIL]),
        ('reviews', True, []),
        ('reviews', False, [SPEAKER_EMAIL]),
    ],
)
def test_email_saved_as_the_name_only_shows_as_a_permitted_field(
    event, speaker, submission, tab, emails_hidden, email_fields
):
    speaker.fullname = SPEAKER_EMAIL
    speaker.save(update_fields=['fullname'])
    with scope(event=event):
        SpeakerProfile.objects.filter(event=event, user=speaker).update(display_name=SPEAKER_EMAIL)
    client = client_in_team(event, is_reviewer=True, force_hide_speaker_emails=emails_hidden)

    page = get_page(client, getattr(submission.orga_urls, tab))

    assert heading_speaker(page) == NO_NAME
    values = [value.get_text(strip=True) for value in page.select('.submission-detail-value')]
    assert [value for value in values if value == SPEAKER_EMAIL] == email_fields
    assert str(page).count(SPEAKER_EMAIL) == len(email_fields)


@pytest.mark.django_db
@pytest.mark.parametrize('tab', ['base', 'speakers', 'reviews'])
def test_old_email_saved_as_the_name_counts_as_missing(event, speaker, submission, tab):
    speaker.fullname = SPEAKER_EMAIL
    speaker.email = 'changed@example.org'
    speaker.save(update_fields=['fullname', 'email'])
    with scope(event=event):
        SpeakerProfile.objects.filter(event=event, user=speaker).update(display_name=SPEAKER_EMAIL)
    client = client_in_team(event, is_reviewer=True, force_hide_speaker_emails=True)

    page = get_page(client, getattr(submission.orga_urls, tab))

    assert SPEAKER_EMAIL not in str(page)
    assert heading_speaker(page) == NO_NAME


@pytest.mark.django_db
def test_speaker_added_with_the_email_as_the_name_shows_the_placeholder(event, submission):
    invited_email = 'invited@example.org'
    client = client_in_team(event, can_change_submissions=True, force_hide_speaker_emails=True)

    response = client.post(submission.orga_urls.speakers, {'email': invited_email, 'name': invited_email})

    assert response.status_code == 302
    with scope(event=event):
        assert submission.speakers.filter(email=invited_email, fullname=invited_email).exists()
    page = get_page(client, submission.orga_urls.speakers)
    assert invited_email not in str(page)
    names = [link.get_text(strip=True) for link in page.select('.speaker-detail-card .card-title a')]
    assert names == [NO_NAME, NO_NAME]


@pytest.mark.django_db
def test_reviews_tab_explains_a_missing_name(event, submission):
    client = client_in_team(event, is_reviewer=True, force_hide_speaker_emails=True)

    text = get_page(client, submission.orga_urls.reviews).select_one('#page-content').get_text()

    assert INCOMPLETE_NOTE in text


@pytest.mark.django_db
def test_organiser_sees_the_email_as_a_labelled_field(event, submission):
    client = client_in_team(event, can_change_submissions=True)

    card = get_page(client, submission.orga_urls.speakers).select_one('.speaker-detail-card')

    assert card.select_one('.card-title').get_text(strip=True) == NO_NAME
    fields = {
        field.select_one('.submission-detail-label').get_text(strip=True): field.select_one(
            '.submission-detail-value'
        ).get_text(strip=True)
        for field in card.select('.submission-detail')
    }
    assert fields['E-Mail'] == SPEAKER_EMAIL


@pytest.mark.django_db
@pytest.mark.parametrize(
    ('account_name', 'event_name', 'shown'),
    [
        ('Ana Account', '', 'Ana Account'),
        ('', 'Ana at A', 'Ana at A'),
        ('Ana Account', 'Ana at A', 'Ana at A'),
        ('Ana Account', '   ', 'Ana Account'),
        ('Ana Account', SPEAKER_EMAIL, 'Ana Account'),
        ('Ana Account', 'old@example.org', 'Ana Account'),
        ('', 'Ana @ FOSSASIA', 'Ana @ FOSSASIA'),
    ],
)
def test_speaker_with_a_name_is_shown_without_the_note(event, speaker, submission, account_name, event_name, shown):
    speaker.fullname = account_name
    speaker.save(update_fields=['fullname'])
    with scope(event=event):
        SpeakerProfile.objects.filter(event=event, user=speaker).update(display_name=event_name)
    client = client_in_team(event, is_reviewer=True)

    page = get_page(client, submission.orga_urls.speakers)
    card = page.select_one('.speaker-detail-card')

    assert heading_speaker(page) == shown
    assert card.select_one('.card-title').get_text(strip=True) == shown
    assert INCOMPLETE_NOTE not in card.get_text()


@pytest.mark.django_db
def test_reading_an_event_name_does_not_load_the_account(event, speaker, django_assert_num_queries):
    with scope(event=event):
        SpeakerProfile.objects.create(event=event, user=speaker, display_name='Ana at A')
        profile = SpeakerProfile.objects.get(event=event, user=speaker)

    with django_assert_num_queries(0):
        assert profile.public_name == 'Ana at A'


@pytest.mark.django_db
def test_removed_speaker_keeps_the_removed_label(event, speaker, submission):
    with scope(event=event):
        SpeakerProfile.objects.filter(event=event, user=speaker).update(removed_at=now())
    client = client_in_team(event, is_reviewer=True)

    page = get_page(client, submission.orga_urls.speakers)
    card = page.select_one('.speaker-detail-card')

    assert heading_speaker(page) == 'Removed speaker'
    assert card.select_one('.card-title').get_text(strip=True) == 'Removed speaker'
    assert INCOMPLETE_NOTE not in card.get_text()
