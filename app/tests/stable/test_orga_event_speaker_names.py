import io
from datetime import timedelta

import pytest
from bs4 import BeautifulSoup
from django import forms
from django.core.cache import cache
from django.core.files.base import ContentFile
from django.test import Client, RequestFactory
from django.utils import timezone
from django_scopes import scope
from PIL import Image
from rest_framework import exceptions
from rest_framework.request import Request
from rest_framework.test import APIRequestFactory

from eventyay.agenda.views.utils import clear_schedule_caches
from eventyay.api.serializers.speaker import SpeakerUpdateSerializer
from eventyay.base.models import (
    Answer,
    CachedFile,
    Event,
    QueuedMail,
    Review,
    SpeakerProfile,
    Submission,
    SubmissionStates,
    TalkQuestion,
    TalkQuestionTarget,
    Track,
    User,
)
from eventyay.orga.forms.submission import AddSpeakerForm
from eventyay.orga.speaker_names import (
    event_speaker_sort_key,
    label_users_by_event_name,
    speaker_name_for_request,
)
from eventyay.submission.forms import SubmissionFilterForm
from eventyay.talk_rules.submission import get_reviewable_submissions


def _request(event):
    request = RequestFactory().get('/')
    request.event = event
    return request


def _name_for_event(user, event, display_name):
    user.fullname = 'Ana Account'
    user.save(update_fields=['fullname'])
    profile, _created = user.profiles.get_or_create(event=event)
    profile.display_name = display_name
    profile.save(update_fields=['display_name'])
    return profile


@pytest.mark.django_db
def test_organiser_pages_use_the_event_speaker_name(event, user):
    with scope(event=event):
        _name_for_event(user, event, 'Ana at A')
        assert speaker_name_for_request(_request(event), user) == 'Ana at A'


@pytest.mark.django_db
def test_organiser_pages_without_an_event_name_use_the_account_name(event, user):
    with scope(event=event):
        user.fullname = 'Ana Account'
        user.save(update_fields=['fullname'])
        assert speaker_name_for_request(_request(event), user) == 'Ana Account'


@pytest.mark.django_db
def test_choice_labels_use_the_event_speaker_name(event, user):
    with scope(event=event):
        _name_for_event(user, event, 'Ana at A')
        field = forms.ModelChoiceField(queryset=User.objects.filter(pk=user.pk))
        label_users_by_event_name(field, event)
        assert field.label_from_instance(user) == 'Ana at A'


@pytest.mark.django_db
def test_speaker_sort_uses_the_event_speaker_name(event, user):
    with scope(event=event):
        _name_for_event(user, event, 'Ana at A')
        ordered = User.objects.filter(pk=user.pk).annotate(event_speaker_sort=event_speaker_sort_key(event))
        assert ordered.get().event_speaker_sort == 'ana at a'


def _submission(event, user):
    submission = Submission.objects.create(
        title='A talk',
        event=event,
        submission_type=event.cfp.default_type,
        abstract='Abstract',
        content_locale='en',
    )
    submission.speakers.add(user)
    return submission


@pytest.mark.django_db
def test_session_search_finds_the_event_speaker_name(event, user):
    with scope(event=event):
        _name_for_event(user, event, 'Ana at A')
        submission = _submission(event, user)
        form = SubmissionFilterForm(event=event, data={'q': 'Ana at A'})
        assert form.is_valid()
        assert submission in form.filter_queryset(event.submissions.all())


@pytest.mark.django_db
def test_session_search_ignores_an_older_event_speaker_name(event, user):
    with scope(event=event):
        user.fullname = 'Ana Account'
        user.save(update_fields=['fullname'])
        submission = _submission(event, user)
        SpeakerProfile.objects.create(event=event, user=user, display_name='Old Stage Name')
        SpeakerProfile.objects.create(event=event, user=user, display_name='Ana at A')
        hidden = SubmissionFilterForm(event=event, data={'q': 'Old Stage Name'})
        visible = SubmissionFilterForm(event=event, data={'q': 'Ana at A'})
        assert hidden.is_valid() and visible.is_valid()
        sessions = event.submissions.all()
        assert submission not in hidden.filter_queryset(sessions)
        assert submission in visible.filter_queryset(sessions)


def _user(email, fullname):
    return User.objects.create_user(email=email, password='testpass123', fullname=fullname, locale='en')


@pytest.mark.django_db
def test_event_name_search_returns_a_two_speaker_session_once(event, user):
    with scope(event=event):
        _name_for_event(user, event, 'Ana at A')
        other = _user('bea@example.com', 'Bea Account')
        profile, _created = other.profiles.get_or_create(event=event)
        profile.display_name = 'Bea at A'
        profile.save(update_fields=['display_name'])
        submission = _submission(event, user)
        submission.speakers.add(other)
        form = SubmissionFilterForm(event=event, data={'q': 'Ana at A'})
        assert form.is_valid()
        found = list(form.filter_queryset(event.submissions.all()))
        assert [row.pk for row in found] == [submission.pk]


@pytest.mark.django_db
def test_review_count_is_not_multiplied_by_speaker_joins(event, user):
    with scope(event=event):
        left = _user('left@example.com', 'Left Speaker')
        right = _user('right@example.com', 'Right Speaker')
        one = Submission.objects.create(
            title='One review',
            event=event,
            submission_type=event.cfp.default_type,
            state=SubmissionStates.SUBMITTED,
        )
        one.speakers.add(left, right)
        two = Submission.objects.create(
            title='Two reviews',
            event=event,
            submission_type=event.cfp.default_type,
            state=SubmissionStates.SUBMITTED,
        )
        two.speakers.add(left)
        Review.objects.create(submission=one, user=user, text='Good')
        Review.objects.create(submission=two, user=user, text='Good')
        Review.objects.create(submission=two, user=left, text='Also good')
        joined = event.submissions.filter(speakers__isnull=False)
        ordered = list(get_reviewable_submissions(event, user, queryset=joined))
        counts = {}
        order = []
        for row in ordered:
            counts[row.pk] = row.review_count
            if row.pk not in order:
                order.append(row.pk)
        assert counts[one.pk] == 1
        assert counts[two.pk] == 2
        assert order.index(one.pk) < order.index(two.pk)


@pytest.fixture
def orga_client(client: Client, user: User, team) -> Client:
    team.can_change_submissions = True
    team.is_reviewer = False
    team.save()
    client.force_login(user)
    return client


@pytest.mark.django_db
def test_password_reset_confirmation_uses_the_event_speaker_name(orga_client, event):
    with scope(event=event):
        speaker = _user('ana@example.com', 'Ana Account')
        profile = _name_for_event(speaker, event, 'Ana at A')
        url = profile.orga_urls.password_reset
    response = orga_client.get(url)
    assert response.status_code == 200
    doc = BeautifulSoup(response.content, 'html.parser')
    labels = [el.get_text(strip=True) for el in doc.select('p > strong')]
    assert 'Ana at A (ana@example.com)' in labels
    assert 'Ana Account' not in response.content.decode()


@pytest.mark.django_db
def test_password_reset_confirmation_falls_back_to_the_account_name(orga_client, event):
    with scope(event=event):
        speaker = _user('bea@example.com', 'Bea Account')
        profile, _created = speaker.profiles.get_or_create(event=event)
        profile.display_name = ''
        profile.save(update_fields=['display_name'])
        url = profile.orga_urls.password_reset
    response = orga_client.get(url)
    assert response.status_code == 200
    doc = BeautifulSoup(response.content, 'html.parser')
    labels = [el.get_text(strip=True) for el in doc.select('p > strong')]
    assert 'Bea Account (bea@example.com)' in labels


@pytest.mark.django_db
def test_multiple_profiles_and_renaming_refresh_across_orga_screens(orga_client, event, team):
    team.is_reviewer = True
    team.save(update_fields=['is_reviewer'])
    with scope(event=event):
        speaker = _user('ana@example.com', 'Ana Account')
        _submission(event, speaker)
        SpeakerProfile.objects.create(event=event, user=speaker, display_name='First Stage Name')
        latest = SpeakerProfile.objects.create(event=event, user=speaker, display_name='Second Stage Name')
        outbox_mail = QueuedMail.objects.create(event=event, subject='Outbox subject', text='Body')
        outbox_mail.to_users.add(speaker)
        sent_mail = QueuedMail.objects.create(event=event, subject='Sent subject', text='Body', sent=timezone.now())
        sent_mail.to_users.add(speaker)
        urls = (
            event.orga_urls.submissions,
            event.orga_urls.reviews,
            f'{event.orga_urls.reviews}bulk/',
            event.orga_urls.outbox,
            event.orga_urls.sent_mails,
            outbox_mail.urls.base,
            sent_mail.urls.base,
            event.orga_urls.compose_mails_sessions,
        )

    for url in urls:
        response = orga_client.get(url)
        assert response.status_code == 200
        body = response.content.decode()
        assert 'Second Stage Name' in body
        assert 'First Stage Name' not in body
        assert 'Ana Account' not in body

    with scope(event=event):
        latest.display_name = 'Renamed Stage Name'
        latest.save(update_fields=['display_name'])

    for url in urls:
        response = orga_client.get(url)
        assert response.status_code == 200
        body = response.content.decode()
        assert 'Renamed Stage Name' in body
        assert 'Second Stage Name' not in body

@pytest.mark.django_db
def test_remove_speaker_details_is_event_only_and_idempotent(
    orga_client, event, organizer, django_capture_on_commit_callbacks,
):
    other_event = Event.objects.create(
        organizer=organizer, name='Other event', slug='other-speaker-event',
        date_from=timezone.now() + timedelta(days=10),
        date_to=timezone.now() + timedelta(days=11),
        currency='USD', locale='en', email='other@example.com',
    )
    speaker = _user('removal@example.com', 'Account Name')
    with scope(event=event):
        profile = SpeakerProfile.objects.create(event=event, user=speaker, display_name='First Event Name')
        older_profile = SpeakerProfile.objects.create(event=event, user=speaker, display_name='Another profile')
        talk = _submission(event, speaker)
        profile.biography = 'Private biography'
        profile.is_featured = True
        profile.photo.save('first.png', ContentFile(b'first'))
        profile.social_links.create(network='website', url='https://example.com')
        question = TalkQuestion.objects.create(event=event, target=TalkQuestionTarget.SPEAKER, question='Bio?')
        answer = Answer.objects.create(question=question, person=speaker, answer='Private answer')
        talk_question = TalkQuestion.objects.create(event=event, target=TalkQuestionTarget.SUBMISSION, question='Why?')
        talk_answer = Answer.objects.create(question=talk_question, submission=talk, answer='Talk answer')
        storage, first_name = profile.photo.storage, profile.photo.name

    with scope(event=other_event):
        other = SpeakerProfile.objects.create(event=other_event, user=speaker, display_name='Other Event Name')
        other.photo.save('other.png', ContentFile(b'other'))
        other_question = TalkQuestion.objects.create(
            event=other_event, target=TalkQuestionTarget.SPEAKER, question='Other bio?',
        )
        other_answer = Answer.objects.create(question=other_question, person=speaker, answer='Keep me')
    url = profile.orga_urls.remove_details
    list_response = orga_client.get(event.orga_urls.speakers)
    assert list_response.status_code == 200
    assert f'{url}?from=list' in list_response.text

    confirm_response = orga_client.get(url)
    assert confirm_response.status_code == 200
    assert talk.code in confirm_response.text
    assert 'Remove speaker details' in confirm_response.text
    assert storage.exists(first_name)

    with django_capture_on_commit_callbacks(execute=True):
        assert orga_client.post(url, data={'action': 'remove_details'}).status_code == 302

    with scope(event=event):
        profile.refresh_from_db()
        older_profile.refresh_from_db()
        assert profile.removed_at and older_profile.removed_at
        assert profile.get_display_name() == 'Removed speaker'
        assert not profile.photo and not profile.biography and not profile.is_featured
        assert not profile.social_links.exists()
        assert not Answer.objects.filter(pk=answer.pk).exists()
        assert Answer.objects.filter(pk=talk_answer.pk).exists()
        assert talk.speakers.filter(pk=speaker.pk).exists()
        assert not storage.exists(first_name)
    with scope(event=other_event):
        other.refresh_from_db()
        assert other.display_name == 'Other Event Name'
        assert other.photo.storage.exists(other.photo.name)
        assert Answer.objects.filter(pk=other_answer.pk).exists()
    speaker.refresh_from_db()
    assert speaker.fullname == 'Account Name'

    assert orga_client.post(url, data={'action': 'remove_details'}).status_code == 302
    with scope(event=event):
        assert SpeakerProfile.objects.get(pk=profile.pk).removed_at == profile.removed_at


@pytest.mark.django_db
def test_remove_speaker_details_requires_change_submissions_permission(client, event, user, team):
    team.can_change_submissions = False
    team.is_reviewer = True
    team.save()
    client.force_login(user)
    speaker = _user('denied-removal@example.com', 'Speaker')
    with scope(event=event):
        profile = SpeakerProfile.objects.create(event=event, user=speaker)
        _submission(event, speaker)

    assert client.get(profile.orga_urls.remove_details).status_code == 403
    assert client.post(profile.orga_urls.remove_details).status_code == 403
    assert profile.orga_urls.remove_details not in client.get(event.orga_urls.speakers).text
    with scope(event=event):
        assert not SpeakerProfile.objects.get(pk=profile.pk).removed_at


@pytest.mark.django_db
def test_remove_speaker_without_sessions_deletes_profile_and_keeps_account(
    orga_client, event, organizer, django_capture_on_commit_callbacks
):
    other_event = Event.objects.create(
        organizer=organizer,
        name='Other Event Delete',
        slug='other-event-delete',
        date_from=timezone.now() + timedelta(days=10),
        date_to=timezone.now() + timedelta(days=11),
        currency='USD',
        locale='en',
        email='other-delete@example.com',
    )
    speaker = _user('delete-nosession@example.com', 'Account Name')
    with scope(event=event):
        profile = SpeakerProfile.objects.create(
            event=event,
            user=speaker,
            display_name='No Session Speaker',
            biography='Bio',
            is_featured=True,
            has_arrived=True,
        )
        profile.photo.save('nosession.png', ContentFile(b'nosession'))
        profile.social_links.create(network='website', url='https://example.com')
        question = TalkQuestion.objects.create(event=event, target=TalkQuestionTarget.SPEAKER, question='Bio?')
        answer = Answer.objects.create(question=question, person=speaker, answer='Answer')
        storage, photo_name = profile.photo.storage, profile.photo.name

    with scope(event=other_event):
        other_profile = SpeakerProfile.objects.create(
            event=other_event, user=speaker, display_name='Other Event Speaker'
        )

    url = profile.orga_urls.remove_details
    list_response = orga_client.get(event.orga_urls.speakers)
    assert list_response.status_code == 200
    assert f'{url}?from=list' in list_response.text
    detail_response = orga_client.get(profile.orga_urls.base)
    assert detail_response.status_code == 200
    assert url in detail_response.text

    confirm_response = orga_client.get(f'{url}?from=list')
    assert confirm_response.status_code == 200
    assert 'Delete speaker' in confirm_response.text
    assert f'href="{event.orga_urls.speakers}"' in confirm_response.text

    with django_capture_on_commit_callbacks(execute=True):
        response = orga_client.post(url, data={'action': 'delete_profile'})
    assert response.status_code == 302
    assert response.url == str(event.orga_urls.speakers)

    with scope(event=event):
        assert not SpeakerProfile.objects.filter(event=event, user=speaker).exists()
        assert not Answer.objects.filter(pk=answer.pk).exists()
        assert not storage.exists(photo_name)
    with scope(event=other_event):
        other_profile.refresh_from_db()
        assert other_profile.display_name == 'Other Event Speaker'
    speaker.refresh_from_db()
    assert speaker.fullname == 'Account Name'


@pytest.mark.django_db
def test_api_update_rejects_removed_speaker_profile(event):
    speaker = _user('removed-api@example.com', 'Account Name')
    with scope(event=event):
        profile = SpeakerProfile.objects.create(
            event=event,
            user=speaker,
            display_name=None,
            biography=None,
            removed_at=timezone.now(),
        )
        request = Request(APIRequestFactory().patch('/'))
        request.event = event
        request.user = speaker
        upload = CachedFile.objects.create(
            expires=timezone.now() + timedelta(days=1),
            filename='avatar.png',
            type='image/png',
            session_key=f'api-upload-{type(speaker)}-{speaker.pk}',
        )
        png_buffer = io.BytesIO()
        Image.new('RGB', (8, 8), color='red').save(png_buffer, format='PNG')
        upload.file.save('avatar.png', ContentFile(png_buffer.getvalue()))
        serializer = SpeakerUpdateSerializer(
            instance=profile,
            data={
                'fullname': 'Restored Name',
                'biography': 'Restored Bio',
                'avatar': f'file:{upload.pk}',
            },
            partial=True,
            context={'request': request},
        )
        assert serializer.is_valid(), serializer.errors
        with pytest.raises(exceptions.PermissionDenied):
            serializer.save()
        profile.refresh_from_db()
        assert profile.display_name is None
        assert profile.biography is None
        assert not profile.photo


@pytest.mark.django_db
def test_add_speaker_form_excludes_removed_profile_from_name_prefill(event):
    speaker = _user('removed-prefill@example.com', '')
    with scope(event=event):
        SpeakerProfile.objects.create(event=event, user=speaker, removed_at=timezone.now())
        form = AddSpeakerForm(
            data={'email': speaker.email, 'name': ''},
            event=event,
            require_name=True,
        )
        assert not form.data.get('name')
        assert not form.is_valid()
    speaker.refresh_from_db()
    assert speaker.fullname == ''


@pytest.mark.django_db
def test_track_limited_organizer_does_not_see_remove_details_link_when_forbidden(client, event, user, team):
    with scope(event=event):
        track_a = Track.objects.create(event=event, name='Track A')
        track_b = Track.objects.create(event=event, name='Track B')
        team.can_change_submissions = True
        team.is_reviewer = False
        team.save()
        team.limit_tracks.add(track_a)
        client.force_login(user)

        speaker = _user('multi-track@example.com', 'Multi Track Speaker')
        profile = SpeakerProfile.objects.create(event=event, user=speaker, display_name='Multi Track Speaker')
        sub_a = _submission(event, speaker)
        sub_a.track = track_a
        sub_a.save(update_fields=['track'])
        sub_b = _submission(event, speaker)
        sub_b.track = track_b
        sub_b.save(update_fields=['track'])

    response = client.get(profile.orga_urls.base)
    assert response.status_code == 200
    assert profile.orga_urls.remove_details not in response.text
    assert client.get(profile.orga_urls.remove_details).status_code == 403


@pytest.mark.django_db
def test_clear_schedule_caches_invalidates_speaker_v2_and_linked_talk_keys(event):
    speaker = _user('cache-clear@example.com', 'Cache Speaker')
    with scope(event=event):
        SpeakerProfile.objects.create(event=event, user=speaker, display_name='Cache Speaker')
        talk = _submission(event, speaker)
        schedule = event.wip_schedule
        keys = [
            f'eagenda:speaker:{schedule.pk}:{speaker.code}:0',
            f'eagenda:speaker:v2:{schedule.pk}:{speaker.code}:0',
            f'eagenda:talk:{schedule.pk}:{talk.code}:0',
        ]
        for key in keys:
            cache.set(key, 'cached', 600)

    clear_schedule_caches(event, speaker=speaker)
    for key in keys:
        assert cache.get(key) is None


@pytest.mark.django_db
def test_remove_speaker_with_draft_session_blocks_profile_deletion_and_allows_details_removal(orga_client, event):
    speaker = _user('draft-only@example.com', 'Draft Account')
    with scope(event=event):
        profile = SpeakerProfile.objects.create(event=event, user=speaker, display_name='Draft Speaker')
        draft = Submission.objects.create(
            event=event,
            submission_type=event.cfp.default_type,
            title='Draft Talk',
            state=SubmissionStates.DRAFT,
            content_locale='en',
        )
        draft.speakers.add(speaker)

    url = profile.orga_urls.remove_details
    get_response = orga_client.get(url)
    assert get_response.status_code == 200
    assert 'name="action" value="remove_details"' in get_response.text
    assert 'name="action" value="delete_profile"' not in get_response.text

    refused = orga_client.post(url, data={'action': 'delete_profile'})
    assert refused.status_code == 302
    assert refused.url == url
    with scope(event=event):
        profile.refresh_from_db()
        assert profile.removed_at is None
        assert profile.display_name == 'Draft Speaker'

    confirmed = orga_client.post(url, data={'action': 'remove_details'})
    assert confirmed.status_code == 302
    with scope(event=event):
        profile.refresh_from_db()
        assert profile.removed_at is not None
        assert profile.display_name is None
        assert Submission.all_objects.get(pk=draft.pk).speakers.filter(pk=speaker.pk).exists()


@pytest.mark.django_db
def test_remove_details_action_preserves_explicit_action_even_with_zero_sessions(orga_client, event):
    speaker = _user('explicit-action@example.com', 'Account Name')
    with scope(event=event):
        profile = SpeakerProfile.objects.create(event=event, user=speaker, display_name='Explicit Event Name')

    url = profile.orga_urls.remove_details
    # Invalid/missing action does not mutate the profile.
    invalid = orga_client.post(url)
    assert invalid.status_code == 302
    assert invalid.url == url
    with scope(event=event):
        profile.refresh_from_db()
        assert profile.removed_at is None
        assert profile.display_name == 'Explicit Event Name'

    # Explicit remove_details stays details removal rather than deleting the row.
    response = orga_client.post(url, data={'action': 'remove_details'})
    assert response.status_code == 302
    with scope(event=event):
        profile.refresh_from_db()
        assert profile.removed_at is not None
        assert profile.display_name is None


@pytest.mark.django_db
def test_add_speaker_after_delete_recreates_profile_before_linking_submission(event):
    speaker = _user('readd-after-delete@example.com', 'Readd Account')
    with scope(event=event):
        profile = SpeakerProfile.objects.create(event=event, user=speaker, display_name='Initial')
        talk = _submission(event, _user('other@example.com', 'Other'))
        assert profile.delete_event_profile(actor=speaker)
        assert not SpeakerProfile.objects.filter(event=event, user=speaker).exists()

        talk.add_speaker(email=speaker.email, name='Re-added Speaker', send_immediately=False)
        assert talk.speakers.filter(pk=speaker.pk).exists()
        recreated = SpeakerProfile.objects.get(event=event, user=speaker)
        assert recreated.display_name == 'Re-added Speaker'
        assert not profile.delete_event_profile(actor=speaker)


@pytest.mark.django_db
def test_add_speaker_keeps_removed_profile_cleared(event):
    speaker = _user('removed-add-speaker@example.com', '')
    with scope(event=event):
        profile = SpeakerProfile.objects.create(
            event=event,
            user=speaker,
            display_name=None,
            biography=None,
            removed_at=timezone.now(),
        )
        talk = _submission(event, _user('co-speaker@example.com', 'Co Speaker'))

        talk.add_speaker(
            email=speaker.email,
            name='Explicit Added Name',
            biography='Explicit Added Bio',
            send_immediately=False,
        )

        assert talk.speakers.filter(pk=speaker.pk).exists()
        profile.refresh_from_db()
        assert profile.removed_at is not None
        assert profile.display_name is None
        assert profile.biography is None
    speaker.refresh_from_db()
    assert speaker.fullname == ''
