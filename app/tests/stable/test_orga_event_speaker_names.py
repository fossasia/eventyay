import io
from datetime import timedelta

import pytest
from bs4 import BeautifulSoup
from django import forms
from django.core.cache import cache
from django.core.files.base import ContentFile
from django.test import Client, RequestFactory, override_settings
from django.utils import timezone
from django_scopes import scope
from PIL import Image
from rest_framework import exceptions
from rest_framework.request import Request
from rest_framework.test import APIRequestFactory

import eventyay.agenda.views.utils as agenda_utils
from eventyay.agenda.tasks import export_schedule_html
from eventyay.agenda.views.utils import (
    build_enriched_schedule_json,
    build_speaker_schedule_json,
    build_talk_schedule_json,
    clear_schedule_caches,
    enriched_schedule_cache_key,
    speaker_detail_cache_key,
    talk_detail_cache_key,
    warm_scoped_schedule_caches,
)
from eventyay.api.serializers.speaker import SpeakerUpdateSerializer
from eventyay.base.models import (
    Answer,
    CachedFile,
    Event,
    QueuedMail,
    Review,
    Room,
    SpeakerProfile,
    Submission,
    SubmissionStates,
    TalkQuestion,
    TalkQuestionTarget,
    TalkSlot,
    Track,
    User,
)
from eventyay.base.models.question import TalkQuestionRequired
from eventyay.base.services.stale_cache import bump_schedule_cache_version, get_schedule_cache_version
from eventyay.event.services import task_periodic_schedule_export
from eventyay.orga.forms.submission import AddSpeakerForm
from eventyay.orga.speaker_names import (
    event_speaker_sort_key,
    label_users_by_event_name,
    speaker_name_for_request,
)
from eventyay.orga.views.speaker import SpeakerToggleFeatured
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


def _login_organizer(client: Client, user: User, team) -> Client:
    team.can_change_submissions = True
    team.is_reviewer = False
    team.save()
    client.force_login(user)
    return client


@pytest.fixture
def orga_client(client: Client, user: User, team) -> Client:
    return _login_organizer(client, user, team)


@pytest.mark.django_db
def test_removed_speaker_search_and_sort_use_placeholder(orga_client, event):
    removed = _user('former@example.com', 'Aaron Confidential')
    active = _user('active@example.com', 'Beth Active')
    with scope(event=event):
        profile = SpeakerProfile.objects.create(event=event, user=removed, removed_at=timezone.now())
        other = SpeakerProfile.objects.create(event=event, user=active)

    def speaker_ids(**params):
        response = orga_client.get(event.orga_urls.speakers, params)
        assert response.status_code == 200
        return [speaker.pk for speaker in response.context['speakers']]

    assert speaker_ids(q='Confidential') == []
    assert speaker_ids(q='Removed speaker') == [profile.pk]
    assert speaker_ids(sort='speaker_name') == [other.pk, profile.pk]


@pytest.mark.django_db
def test_removed_speaker_cannot_be_featured(orga_client, event):
    speaker = _user('former@example.com', 'Former Speaker')
    with scope(event=event):
        profile = SpeakerProfile.objects.create(event=event, user=speaker, removed_at=timezone.now())
    response = orga_client.get(event.orga_urls.speakers)
    assert response.status_code == 200
    assert str(profile.orga_urls.base) in response.text
    assert str(profile.orga_urls.toggle_featured) not in response.text
    assert orga_client.post(profile.orga_urls.toggle_featured).status_code == 403
    with scope(event=event):
        profile.refresh_from_db()
        assert not profile.is_featured


@pytest.mark.django_db
def test_feature_toggle_does_not_restore_concurrently_deleted_profile(orga_client, event, monkeypatch):
    speaker = _user('gone@example.com', 'Gone Speaker')
    with scope(event=event):
        profile = SpeakerProfile.objects.create(event=event, user=speaker)
    post = SpeakerToggleFeatured.post

    def delete_after_permission_check(view, *args, **kwargs):
        with scope(event=event):
            SpeakerProfile.objects.filter(pk=profile.pk).delete()
        return post(view, *args, **kwargs)

    monkeypatch.setattr(SpeakerToggleFeatured, 'post', delete_after_permission_check)
    assert orga_client.post(profile.orga_urls.toggle_featured).status_code == 404
    with scope(event=event):
        assert not SpeakerProfile.objects.filter(event=event, user=speaker).exists()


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
    assert f'name="profile_id" value="{older_profile.pk}"' in confirm_response.text
    assert storage.exists(first_name)

    with django_capture_on_commit_callbacks(execute=True):
        assert orga_client.post(
            url, data={'action': 'remove_details', 'profile_id': older_profile.pk}
        ).status_code == 302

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

    assert orga_client.post(
        url, data={'action': 'remove_details', 'profile_id': older_profile.pk}
    ).status_code == 302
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
        response = orga_client.post(url, data={'action': 'delete_profile', 'profile_id': profile.pk})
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
def test_remove_details_clears_availability_hides_edit_and_repeat_delete_redirects(orga_client, event):
    speaker = _user('availability-removed@example.com', 'Account Name')
    with scope(event=event):
        profile = SpeakerProfile.objects.create(event=event, user=speaker, display_name='Available Speaker')
        profile.availabilities.create(
            event=event, start=timezone.now(), end=timezone.now() + timedelta(hours=2)
        )
    url = profile.orga_urls.remove_details

    response = orga_client.post(url, data={'action': 'remove_details', 'profile_id': profile.pk})
    assert response.status_code == 302
    with scope(event=event):
        assert not profile.availabilities.exists()
    detail_response = orga_client.get(profile.orga_urls.base)
    assert detail_response.status_code == 200
    assert profile.orga_urls.edit not in detail_response.text

    response = orga_client.post(url, data={'action': 'delete_profile', 'profile_id': profile.pk})
    assert response.status_code == 302
    with scope(event=event):
        assert not SpeakerProfile.objects.filter(event=event, user=speaker).exists()
    response = orga_client.post(url, data={'action': 'delete_profile', 'profile_id': profile.pk})
    assert response.status_code == 302
    assert response.url == str(event.orga_urls.speakers)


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
        Image.new('RGB', (600, 600), color='red').save(png_buffer, format='PNG')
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


@override_settings(
    CACHES={'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache', 'LOCATION': 'speaker-names-clear'}}
)
@pytest.mark.django_db
def test_clear_schedule_caches_invalidates_speaker_v2_and_linked_talk_keys(event):
    cache.clear()
    speaker = _user('cache-clear@example.com', 'Cache Speaker')
    with scope(event=event):
        SpeakerProfile.objects.create(event=event, user=speaker, display_name='Cache Speaker')
        talk = _submission(event, speaker)
        schedule = event.wip_schedule
        cache_version = get_schedule_cache_version(event.pk)
        keys = [
            f'eagenda:speaker:{schedule.pk}:{speaker.code}:0',
            f'eagenda:speaker:v2:{schedule.pk}:{speaker.code}:0',
            f'eagenda:talk:{schedule.pk}:{talk.code}:0',
            speaker_detail_cache_key(event.pk, schedule.pk, speaker.code, False, cache_version=cache_version),
            talk_detail_cache_key(event.pk, schedule.pk, talk.code, False, cache_version=cache_version),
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

    refused = orga_client.post(url, data={'action': 'delete_profile', 'profile_id': profile.pk})
    assert refused.status_code == 302
    assert refused.url == url
    with scope(event=event):
        profile.refresh_from_db()
        assert profile.removed_at is None
        assert profile.display_name == 'Draft Speaker'

    confirmed = orga_client.post(url, data={'action': 'remove_details', 'profile_id': profile.pk})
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
    response = orga_client.post(url, data={'action': 'remove_details', 'profile_id': profile.pk})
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


@pytest.mark.django_db
def test_api_update_returns_not_found_when_profile_deleted_before_lock(event):
    speaker = _user('deleted-api@example.com', 'Deleted API Speaker')
    with scope(event=event):
        profile = SpeakerProfile.objects.create(event=event, user=speaker, display_name='Temp Name')
        request = Request(APIRequestFactory().patch('/'))
        request.event = event
        request.user = speaker
        serializer = SpeakerUpdateSerializer(
            instance=profile,
            data={'fullname': 'Updated Name'},
            partial=True,
            context={'request': request},
        )
        assert serializer.is_valid(), serializer.errors
        SpeakerProfile.objects.filter(pk=profile.pk).delete()
        with pytest.raises(exceptions.NotFound):
            serializer.save()


@pytest.mark.django_db
def test_orga_speaker_edit_returns_404_when_profile_deleted_before_lock(orga_client, event, monkeypatch):
    speaker = _user('deleted-orga-edit@example.com', 'Deleted Orga Speaker')
    with scope(event=event):
        profile = SpeakerProfile.objects.create(event=event, user=speaker, display_name='Temp Name')

    original_select = SpeakerProfile.objects.select_for_update

    def delete_then_select(*args, **kwargs):
        SpeakerProfile.objects.filter(pk=profile.pk).delete()
        return original_select(*args, **kwargs)

    monkeypatch.setattr(SpeakerProfile.objects, 'select_for_update', delete_then_select)
    response = orga_client.post(
        profile.orga_urls.edit,
        data={'fullname': 'New Name', 'email': speaker.email, 'biography': 'Updated biography'},
    )
    assert response.status_code == 404


@pytest.mark.django_db
def test_submission_create_skips_speaker_questions_for_removed_profile_and_rejects_stale_link(
    orga_client, event, monkeypatch,
):
    removed_speaker = _user('removed-q@example.com', '')
    active_speaker = _user('active-q@example.com', 'Active Q')
    stale_speaker = _user('stale-link@example.com', 'Stale Link')
    with scope(event=event):
        type_pk = event.submission_types.first().pk
        removed_profile = SpeakerProfile.objects.create(
            event=event,
            user=removed_speaker,
            display_name=None,
            removed_at=timezone.now(),
        )
        SpeakerProfile.objects.create(event=event, user=active_speaker, display_name='Active Q')
        stale_profile = SpeakerProfile.objects.create(event=event, user=stale_speaker, display_name='Stale')
        question = TalkQuestion.objects.create(
            event=event,
            target=TalkQuestionTarget.SPEAKER,
            question='Dietary notes?',
            variant='text',
        )

    # New submission linking a removed speaker skips saving speaker-question answers, while active speaker saves them.
    resp_removed = orga_client.post(
        event.orga_urls.new_submission,
        data={
            'title': 'Talk For Removed Speaker',
            'abstract': 'Abstract',
            'description': 'Description',
            'duration': '',
            'slot_count': 1,
            'notes': 'Notes',
            'internal_notes': 'Internal notes',
            'submission_type': type_pk,
            'state': 'submitted',
            'content_locale': 'en',
            'add_new_speaker': 'on',
            'speaker-email': removed_speaker.email,
            'speaker-name': 'Should Stay Cleared',
            'speaker-biography': 'Removed Bio Input',
            'speaker-locale': 'en',
            f'speaker-question_{question.pk}': 'Secret answer',
        },
    )
    assert resp_removed.status_code == 302, (
        resp_removed.context['form'].errors,
        resp_removed.context['new_speaker_form'].errors,
    )
    with scope(event=event):
        sub_removed = event.submissions.get(title='Talk For Removed Speaker')
        assert sub_removed.speakers.filter(pk=removed_speaker.pk).exists()
        removed_profile.refresh_from_db()
        assert removed_profile.display_name is None
        assert not Answer.objects.filter(question=question, person=removed_speaker).exists()

    resp_active = orga_client.post(
        event.orga_urls.new_submission,
        data={
            'title': 'Talk For Active Speaker',
            'abstract': 'Abstract',
            'description': 'Description',
            'duration': '',
            'slot_count': 1,
            'notes': 'Notes',
            'internal_notes': 'Internal notes',
            'submission_type': type_pk,
            'state': 'submitted',
            'content_locale': 'en',
            'add_new_speaker': 'on',
            'speaker-email': active_speaker.email,
            'speaker-name': 'Active Q',
            'speaker-biography': 'Active Bio',
            'speaker-locale': 'en',
            f'speaker-question_{question.pk}': 'Vegan',
        },
    )
    assert resp_active.status_code == 302, (
        resp_active.context['form'].errors,
        resp_active.context['new_speaker_form'].errors,
    )
    with scope(event=event):
        assert Answer.objects.get(question=question, person=active_speaker).answer == 'Vegan'

    # Concurrent profile deletion while linking existing_speaker_id rolls back cleanly.
    original_select = SpeakerProfile.objects.select_for_update

    def delete_stale_then_select(*args, **kwargs):
        SpeakerProfile.objects.filter(pk=stale_profile.pk).delete()
        return original_select(*args, **kwargs)

    monkeypatch.setattr(SpeakerProfile.objects, 'select_for_update', delete_stale_then_select)
    resp_stale = orga_client.post(
        event.orga_urls.new_submission,
        data={
            'title': 'Stale Speaker Proposal',
            'abstract': 'Abstract',
            'description': 'Description',
            'duration': '',
            'slot_count': 1,
            'notes': 'Notes',
            'internal_notes': 'Internal notes',
            'submission_type': type_pk,
            'state': 'submitted',
            'content_locale': 'en',
            'existing_speaker_id': [stale_profile.pk],
        },
    )
    assert resp_stale.status_code == 200
    with scope(event=event):
        assert not event.submissions.filter(title='Stale Speaker Proposal').exists()


@pytest.mark.django_db
def test_removed_profile_shows_delete_action_after_last_session_unlinked(orga_client, event):
    speaker = _user('removed-unlink@example.com', 'Unlink Account')
    with scope(event=event):
        profile = SpeakerProfile.objects.create(
            event=event,
            user=speaker,
            display_name=None,
            removed_at=timezone.now(),
        )
        talk = _submission(event, speaker)

    url = profile.orga_urls.remove_details
    assert url not in orga_client.get(event.orga_urls.speakers).text
    assert url not in orga_client.get(profile.orga_urls.base).text

    with scope(event=event):
        talk.speakers.remove(speaker)

    list_response = orga_client.get(event.orga_urls.speakers)
    detail_response = orga_client.get(profile.orga_urls.base)
    assert f'{url}?from=list' in list_response.text
    assert url in detail_response.text

    delete_response = orga_client.post(url, data={'action': 'delete_profile', 'profile_id': profile.pk})
    assert delete_response.status_code == 302
    with scope(event=event):
        assert not SpeakerProfile.objects.filter(pk=profile.pk).exists()


@pytest.mark.django_db
def test_remove_confirmation_rejects_stale_profile_id_when_replaced(orga_client, event):
    speaker = _user('replaced-confirm@example.com', 'Replaced Account')
    with scope(event=event):
        old_profile = SpeakerProfile.objects.create(event=event, user=speaker, display_name='Old Bio')
        old_pk = old_profile.pk
        old_profile.delete()
        new_profile = SpeakerProfile.objects.create(event=event, user=speaker, display_name='Replacement Bio')

    url = new_profile.orga_urls.remove_details
    response = orga_client.post(url, data={'action': 'delete_profile', 'profile_id': old_pk})
    assert response.status_code == 302
    assert response.url == url
    with scope(event=event):
        new_profile.refresh_from_db()
        assert new_profile.display_name == 'Replacement Bio'


@pytest.mark.django_db
def test_remove_details_post_rechecks_track_scope_after_concurrent_track_move(client, event, user, team, monkeypatch):
    with scope(event=event):
        track_a = Track.objects.create(event=event, name='Allowed Track')
        track_b = Track.objects.create(event=event, name='Restricted Track')
        team.can_change_submissions = True
        team.is_reviewer = False
        team.save()
        team.limit_tracks.add(track_a)
        client.force_login(user)

        speaker = _user('track-race@example.com', 'Track Race')
        profile = SpeakerProfile.objects.create(event=event, user=speaker, display_name='Track Race')
        sub = _submission(event, speaker)
        sub.track = track_a
        sub.save(update_fields=['track'])

    original_select = Submission.all_objects.select_for_update

    def move_track_then_select(*args, **kwargs):
        Submission.all_objects.filter(pk=sub.pk).update(track=track_b)
        return original_select(*args, **kwargs)

    monkeypatch.setattr(Submission.all_objects, 'select_for_update', move_track_then_select)
    response = client.post(
        profile.orga_urls.remove_details,
        data={'action': 'remove_details', 'profile_id': profile.pk},
    )
    assert response.status_code == 403
    with scope(event=event):
        profile.refresh_from_db()
        assert profile.removed_at is None
        assert profile.display_name == 'Track Race'


@override_settings(
    CACHES={'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache', 'LOCATION': 'speaker-names-race'}}
)
@pytest.mark.django_db
def test_in_flight_talk_and_speaker_detail_cache_builds_cannot_restore_removed_details(event, monkeypatch):
    cache.clear()
    speaker = _user('cache-race@example.com', 'Visible Before Removal')
    speaker2 = _user('cache-race-speaker@example.com', 'Visible Speaker 2')
    with scope(event=event):
        profile = SpeakerProfile.objects.create(
            event=event,
            user=speaker,
            display_name='Visible Before Removal',
            biography='Secret bio before removal',
        )
        profile2 = SpeakerProfile.objects.create(
            event=event,
            user=speaker2,
            display_name='Visible Speaker 2',
        )
        talk = _submission(event, speaker)
        talk.accept()
        talk.confirm()
        talk2 = _submission(event, speaker2)
        talk2.accept()
        talk2.confirm()
        room = Room.objects.create(event=event, name='Main Hall')
        slot_defaults = {
            'is_visible': True,
            'start': event.date_from + timedelta(hours=10),
            'end': event.date_from + timedelta(hours=11),
            'room': room,
        }
        TalkSlot.objects.update_or_create(submission=talk, schedule=event.wip_schedule, defaults=slot_defaults)
        TalkSlot.objects.update_or_create(submission=talk2, schedule=event.wip_schedule, defaults=slot_defaults)
        schedule, _ = event.release_schedule('v1')
        TalkSlot.objects.update_or_create(submission=talk, schedule=schedule, defaults=slot_defaults)
        TalkSlot.objects.update_or_create(submission=talk2, schedule=schedule, defaults=slot_defaults)
        event.talks_published = True
        event.save(update_fields=['talks_published'])
        cache_version = get_schedule_cache_version(event.pk)
        cache.delete_many([
            talk_detail_cache_key(event.pk, schedule.pk, talk.code, False, cache_version=cache_version),
            speaker_detail_cache_key(event.pk, schedule.pk, speaker.code, False, cache_version=cache_version),
            talk_detail_cache_key(event.pk, schedule.pk, talk2.code, False, cache_version=cache_version),
            speaker_detail_cache_key(event.pk, schedule.pk, speaker2.code, False, cache_version=cache_version),
        ])

    # Warm helper populates the current versioned detail keys.
    with scope(event=event):
        warm_scoped_schedule_caches(schedule, featured=False)
        assert cache.get(
            talk_detail_cache_key(event.pk, schedule.pk, talk.code, False, cache_version=cache_version)
        ) is not None
        assert cache.get(
            speaker_detail_cache_key(event.pk, schedule.pk, speaker.code, False, cache_version=cache_version)
        ) is not None
        clear_schedule_caches(event, speaker=speaker)
        assert cache.get(
            talk_detail_cache_key(event.pk, schedule.pk, talk.code, False, cache_version=cache_version)
        ) is None

    # Simulate concurrent removal completing and bumping the version before an in-flight build caches its stale result.
    real_serialize = agenda_utils._serialize_schedule_build_data
    real_speaker_builder = agenda_utils.build_speaker_schedule_json_for_schedule
    removed = False

    def racing_serialize(*args, **kwargs):
        nonlocal removed
        payload = real_serialize(*args, **kwargs)
        if not removed:
            removed = True
            profile.remove_event_details(actor=speaker)
            clear_schedule_caches(event, speaker=speaker)
            bump_schedule_cache_version(event.pk)
        return payload

    monkeypatch.setattr(agenda_utils, '_serialize_schedule_build_data', racing_serialize)
    req = _request(event)
    req.user = speaker
    with scope(event=event):
        stale_talk_json = build_talk_schedule_json(req, talk.code)
        assert 'Visible Before Removal' in stale_talk_json

    # A subsequent request sees the bumped version and rebuilds without the removed details.
    monkeypatch.undo()
    with scope(event=event):
        fresh_talk_json = build_talk_schedule_json(req, talk.code)
        assert 'Visible Before Removal' not in fresh_talk_json
        assert 'Removed speaker' in fresh_talk_json

    # Repeat the in-flight race for build_speaker_schedule_json.
    speaker_removed = False

    def racing_speaker_build(*args, **kwargs):
        nonlocal speaker_removed
        payload = real_speaker_builder(*args, **kwargs)
        if not speaker_removed:
            speaker_removed = True
            profile2.remove_event_details(actor=speaker2)
            clear_schedule_caches(event, speaker=speaker2)
            bump_schedule_cache_version(event.pk)
        return payload

    monkeypatch.setattr(agenda_utils, 'build_speaker_schedule_json_for_schedule', racing_speaker_build)
    with scope(event=event):
        stale_speaker_json = build_speaker_schedule_json(req, speaker2.code)
        assert 'Visible Speaker 2' in stale_speaker_json

    monkeypatch.undo()
    with scope(event=event):
        fresh_speaker_json = build_speaker_schedule_json(req, speaker2.code)
        assert 'Visible Speaker 2' not in fresh_speaker_json
        assert 'Removed speaker' in fresh_speaker_json


@override_settings(
    CACHES={'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache', 'LOCATION': 'enriched-race'}}
)
@pytest.mark.django_db
def test_in_flight_enriched_schedule_cache_build_cannot_restore_removed_details(event, monkeypatch):
    cache.clear()
    speaker = _user('enriched-race@example.com', 'Enriched Before Removal')
    with scope(event=event):
        profile = SpeakerProfile.objects.create(
            event=event,
            user=speaker,
            display_name='Enriched Before Removal',
        )
        talk = _submission(event, speaker)
        talk.accept()
        talk.confirm()
        room = Room.objects.create(event=event, name='Enriched Hall')
        slot_defaults = {
            'is_visible': True,
            'start': event.date_from + timedelta(hours=10),
            'end': event.date_from + timedelta(hours=11),
            'room': room,
        }
        TalkSlot.objects.update_or_create(submission=talk, schedule=event.wip_schedule, defaults=slot_defaults)
        schedule, _ = event.release_schedule('v1')
        TalkSlot.objects.update_or_create(submission=talk, schedule=schedule, defaults=slot_defaults)
        event.talks_published = True
        event.save(update_fields=['talks_published'])
        cache_version = get_schedule_cache_version(event.pk)
        old_key = enriched_schedule_cache_key(event.pk, schedule.pk, False, cache_version=cache_version)
        cache.set(old_key, '{"stale": true}')
        clear_schedule_caches(event, speaker=speaker)
        assert cache.get(old_key) is None

    real_serialize = agenda_utils._serialize_schedule_build_data
    removed = False

    def racing_serialize(*args, **kwargs):
        nonlocal removed
        payload = real_serialize(*args, **kwargs)
        if not removed:
            removed = True
            profile.remove_event_details(actor=speaker)
            clear_schedule_caches(event, speaker=speaker)
            bump_schedule_cache_version(event.pk)
        return payload

    monkeypatch.setattr(agenda_utils, '_serialize_schedule_build_data', racing_serialize)
    req = _request(event)
    req.user = speaker
    with scope(event=event):
        stale_json = build_enriched_schedule_json(req)
        assert 'Enriched Before Removal' in stale_json

    monkeypatch.undo()
    with scope(event=event):
        fresh_json = build_enriched_schedule_json(req)
        assert 'Enriched Before Removal' not in fresh_json
        assert 'Removed speaker' in fresh_json


@pytest.mark.django_db
def test_speaker_create_rejects_removed_profile_email(orga_client, event, monkeypatch):
    speaker = _user('removed-create@example.com', 'Original Account')
    with scope(event=event):
        profile = SpeakerProfile.objects.create(
            event=event,
            user=speaker,
            display_name=None,
            biography='',
            removed_at=timezone.now(),
        )
        question = TalkQuestion.objects.create(
            event=event,
            question='Bio note',
            variant='string',
            target=TalkQuestionTarget.SPEAKER,
        )

    post_data = {
        'email': speaker.email,
        'fullname': 'Restored Name',
        'biography': 'Restored Bio',
        f'question_{question.pk}': 'Restored Answer',
        'social_links-TOTAL_FORMS': '1',
        'social_links-INITIAL_FORMS': '0',
        'social_links-MIN_NUM_FORMS': '0',
        'social_links-MAX_NUM_FORMS': '1000',
        'social_links-0-network': 'website',
        'social_links-0-url': 'https://example.com',
    }

    # Normal POST is rejected without mutating the removed profile.
    normal_response = orga_client.post(f'{event.orga_urls.speakers}new/', data=post_data)
    assert normal_response.status_code == 200

    # Even if email uniqueness validation passes concurrently before save, form_valid still guards removed profiles.
    monkeypatch.setattr(
        'eventyay.person.forms.profile.SpeakerProfileForm.clean_email',
        lambda self: speaker.email,
    )
    response = orga_client.post(f'{event.orga_urls.speakers}new/', data=post_data)
    assert response.status_code == 200
    assert 'This speaker profile was removed and can no longer be edited.' in response.text
    with scope(event=event):
        profile.refresh_from_db()
        assert profile.removed_at is not None
        assert not profile.display_name
        assert not profile.biography
        assert not profile.social_links.exists()
        assert not Answer.objects.filter(person=speaker, question=question).exists()


@pytest.mark.django_db
def test_cfp_questions_post_blocks_removed_profile(client, event):
    speaker = _user('removed-cfp-q@example.com', 'Removed CFP Speaker')
    with scope(event=event):
        SpeakerProfile.objects.create(
            event=event,
            user=speaker,
            display_name=None,
            removed_at=timezone.now(),
        )
        _submission(event, speaker)
        question = TalkQuestion.objects.create(
            event=event,
            question='Dietary note',
            variant='string',
            target=TalkQuestionTarget.SPEAKER,
        )

    client.force_login(speaker)
    response = client.post(
        event.urls.user,
        data={
            'form': 'questions',
            f'question_{question.pk}': 'Vegan',
        },
    )
    assert response.status_code == 302
    with scope(event=event):
        assert not Answer.objects.filter(person=speaker, question=question).exists()


@pytest.mark.django_db
def test_invitation_accept_locks_user_before_submission(client, event, monkeypatch):
    owner = _user('invite-owner@example.com', 'Invite Owner')
    invitee = _user('invite-accept@example.com', 'Invitee')
    with scope(event=event):
        sub = _submission(event, owner)
        url = sub.urls.accept_invitation

    lock_order = []
    real_user_sfu = User.objects.select_for_update
    real_sub_sfu = Submission.all_objects.select_for_update

    def track_user_sfu(*args, **kwargs):
        lock_order.append('user')
        return real_user_sfu(*args, **kwargs)

    def track_sub_sfu(*args, **kwargs):
        lock_order.append('submission')
        return real_sub_sfu(*args, **kwargs)

    monkeypatch.setattr(User.objects, 'select_for_update', track_user_sfu)
    monkeypatch.setattr(Submission.all_objects, 'select_for_update', track_sub_sfu)

    client.force_login(invitee)
    response = client.post(url)
    assert response.status_code == 302
    assert lock_order[:2] == ['user', 'submission']
    with scope(event=event):
        assert sub.speakers.filter(pk=invitee.pk).exists()


@pytest.mark.django_db
def test_remove_details_export_rebuild_survives_cache_clear_failure(
    settings,
    client,
    user,
    team,
    event,
    django_capture_on_commit_callbacks,
    monkeypatch,
):
    settings.CACHES = {
        **settings.CACHES,
        'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache', 'LOCATION': 'rebuild-fail'},
    }
    # Cache-backed sessions must be created after the cache override takes effect.
    orga_client = _login_organizer(client, user, team)
    speaker = _user('rebuild-fail@example.com', 'Rebuild Speaker')
    with scope(event=event):
        profile = SpeakerProfile.objects.create(event=event, user=speaker, display_name='Rebuild Speaker')
        _submission(event, speaker)
        flags = dict(event.feature_flags)
        flags['export_html_on_release'] = True
        event.feature_flags = flags
        event.save(update_fields=['feature_flags'])

    def failing_clear(*args, **kwargs):
        raise RuntimeError('cache unavailable')

    monkeypatch.setattr('eventyay.orga.views.speaker.clear_schedule_caches', failing_clear)
    event.cache.delete('rebuild_schedule_export')

    with django_capture_on_commit_callbacks(execute=True):
        response = orga_client.post(
            profile.orga_urls.remove_details,
            data={'action': 'remove_details', 'profile_id': profile.pk},
        )
    assert response.status_code == 302
    assert response['Location'] == str(event.orga_urls.speakers)
    with scope(event=event):
        profile.refresh_from_db()
        assert profile.removed_at is not None
    # The request may have invalidated the pre-request event cache namespace.
    fresh_event = Event.objects.get(pk=event.pk)
    assert fresh_event.cache.get('rebuild_schedule_export') is True
    pending_key = 'schedule_export_rebuild_pending'
    token = fresh_event.settings.get(pending_key)
    assert token

    # Even if the cache marker write also failed, the DB-backed pending flag triggers rebuild.
    fresh_event.cache.delete('rebuild_schedule_export')
    fresh_event.cache.delete('last_schedule_rebuild')
    queued = []
    monkeypatch.setattr(
        'eventyay.event.services.export_schedule_html.apply_async',
        lambda **kwargs: queued.append(kwargs),
    )
    task_periodic_schedule_export(event.slug)
    assert queued == [{'kwargs': {'event_id': event.id}, 'ignore_result': True}]
    assert Event.objects.get(pk=event.pk).settings.get(pending_key) == token


@pytest.mark.django_db
def test_export_only_acknowledges_successful_zip_for_same_removal(event, monkeypatch, tmp_path, settings):
    settings.HTMLEXPORT_ROOT = tmp_path
    key = 'schedule_export_rebuild_pending'
    with scope(event=event):
        schedule = event.wip_schedule
        schedule.published = timezone.now()
        schedule.version = '1'
        schedule.save()
        event.settings.set(key, 'first')

    def fail_export(event, directory):
        raise OSError('Export failed')

    target = 'eventyay.agenda.management.commands.export_schedule_html.export_event'
    monkeypatch.setattr(target, fail_export)
    with pytest.raises(OSError, match='Export failed'):
        export_schedule_html(event_id=event.pk)
    assert Event.objects.get(pk=event.pk).settings.get(key) == 'first'

    def export_during_removal(event, directory):
        event.settings.set(key, 'second')

    monkeypatch.setattr(target, export_during_removal)
    export_schedule_html(event_id=event.pk)
    assert Event.objects.get(pk=event.pk).settings.get(key) == 'second'
    monkeypatch.setattr(target, lambda event, directory: None)
    export_schedule_html(event_id=event.pk, make_zip=False)
    assert Event.objects.get(pk=event.pk).settings.get(key) == 'second'
    export_schedule_html(event_id=event.pk)
    assert (tmp_path / f'{event.slug}.zip').exists()
    assert Event.objects.get(pk=event.pk).settings.get(key) is None


@pytest.mark.django_db
@pytest.mark.parametrize('delete_before_save', [False, True])
def test_new_session_allows_removed_speaker_without_required_question(
    orga_client, event, monkeypatch, delete_before_save
):
    speaker = _user('removed-req-q@example.com', 'Removed Required')
    with scope(event=event):
        SpeakerProfile.objects.create(
            event=event,
            user=speaker,
            display_name=None,
            removed_at=timezone.now(),
        )
        sub_type = event.submission_types.first()
        question = TalkQuestion.objects.create(
            event=event,
            question='Required speaker note',
            variant='string',
            target=TalkQuestionTarget.SPEAKER,
            question_required=TalkQuestionRequired.REQUIRED,
        )

    if delete_before_save:
        validate = AddSpeakerForm.is_valid

        def delete_after_validation(form):
            valid = validate(form)
            with scope(event=event):
                SpeakerProfile.objects.filter(event=event, user=speaker).delete()
            return valid

        monkeypatch.setattr(AddSpeakerForm, 'is_valid', delete_after_validation)

    response = orga_client.post(
        event.orga_urls.new_submission,
        data={
            'title': 'Proposal With Removed Speaker',
            'abstract': 'Abstract',
            'description': 'Description',
            'duration': '',
            'slot_count': 1,
            'notes': 'Notes',
            'internal_notes': 'Internal notes',
            'submission_type': sub_type.pk,
            'state': SubmissionStates.SUBMITTED,
            'content_locale': event.locale,
            'add_new_speaker': 'on',
            'speaker-email': f'  {speaker.email}  ',
            'speaker-name': 'Attempted Restore',
            'speaker-biography': 'Removed Bio Input',
            'speaker-locale': event.locale,
        },
    )
    if delete_before_save:
        assert response.status_code == 200
        assert 'The speaker profile changed' in response.content.decode()
        with scope(event=event):
            assert not event.submissions.filter(title='Proposal With Removed Speaker').exists()
            assert not SpeakerProfile.objects.filter(event=event, user=speaker).exists()
        return
    assert response.status_code == 302
    with scope(event=event):
        created = event.submissions.get(title='Proposal With Removed Speaker')
        assert created.speakers.filter(pk=speaker.pk).exists()
        assert not Answer.objects.filter(person=speaker, question=question).exists()


@pytest.mark.django_db
@pytest.mark.parametrize('deleted', [False, True])
def test_new_session_requires_existing_speaker_id_before_lock(orga_client, event, deleted):
    speaker = _user('already-gone@example.com', 'Gone Speaker')
    with scope(event=event):
        profile = SpeakerProfile.objects.create(event=event, user=speaker, display_name='Gone Speaker')
        profile_id = profile.pk
        if deleted:
            profile.delete()
        sub_type = event.submission_types.first()

    response = orga_client.post(
        event.orga_urls.new_submission,
        data={
            'title': 'Proposal With Selected Speaker',
            'abstract': 'Abstract',
            'description': 'Description',
            'slot_count': 1,
            'submission_type': sub_type.pk,
            'state': SubmissionStates.SUBMITTED,
            'content_locale': event.locale,
            'existing_speaker_id': str(profile_id),
        },
    )
    with scope(event=event):
        proposals = event.submissions.filter(title='Proposal With Selected Speaker')
        if deleted:
            assert response.status_code == 200
            assert not proposals.exists()
        else:
            assert response.status_code == 302
            assert proposals.get().speakers.filter(pk=speaker.pk).exists()


@pytest.mark.django_db
def test_remove_details_linked_sessions_uses_prefetched_slots_and_removed_label(orga_client, event):
    speaker = _user('linked-bulk@example.com', 'Bulk Speaker')
    removed_co = _user('linked-removed@example.com', 'Secret CoSpeaker')
    with scope(event=event):
        profile = SpeakerProfile.objects.create(event=event, user=speaker, display_name='Bulk Speaker')
        SpeakerProfile.objects.create(
            event=event,
            user=removed_co,
            display_name=None,
            removed_at=timezone.now(),
        )
        room = Room.objects.create(event=event, name='Room Bulk')
        sub_a = _submission(event, speaker)
        sub_a.speakers.add(removed_co)
        sub_a.accept()
        sub_a.confirm()
        sub_b = _submission(event, speaker)
        sub_b.accept()
        sub_b.confirm()
        early_start = event.date_from + timedelta(hours=9)
        late_start = event.date_from + timedelta(hours=14)
        TalkSlot.objects.create(
            submission=sub_a,
            schedule=event.wip_schedule,
            is_visible=True,
            start=late_start,
            end=late_start + timedelta(hours=1),
            room=room,
        )
        TalkSlot.objects.create(
            submission=sub_a,
            schedule=event.wip_schedule,
            is_visible=True,
            start=early_start,
            end=early_start + timedelta(hours=1),
            room=room,
        )
        schedule, _ = event.release_schedule('v1')
        TalkSlot.objects.filter(schedule=schedule, submission=sub_a).delete()
        TalkSlot.objects.create(
            submission=sub_a,
            schedule=schedule,
            is_visible=True,
            start=late_start,
            end=late_start + timedelta(hours=1),
            room=room,
        )
        TalkSlot.objects.create(
            submission=sub_a,
            schedule=schedule,
            is_visible=True,
            start=early_start,
            end=early_start + timedelta(hours=1),
            room=room,
        )
        TalkSlot.objects.create(
            submission=sub_a,
            schedule=schedule,
            is_visible=True,
            start=None,
            end=None,
            room=room,
        )

    response = orga_client.get(profile.orga_urls.remove_details)
    assert response.status_code == 200
    assert 'Removed speaker' in response.text
    assert 'Secret CoSpeaker' not in response.text
    assert f'{early_start.astimezone(event.tz):%H:%M}' in response.text
