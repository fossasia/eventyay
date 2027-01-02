import datetime as dt
import json
from types import SimpleNamespace

import jwt
import pytest
from django.contrib.auth.models import AnonymousUser
from django.test import Client
from django.urls import reverse
from django_scopes import scope

from eventyay.agenda.feedback_access import TicketCheckResult
from eventyay.agenda.views import talk as talk_views
from eventyay.api.serializers.feedback import FeedbackSerializer
from eventyay.base.models import Feedback, Room, Submission, SubmissionFavourite, SubmissionType, TalkSlot, User
from eventyay.base.public_profile import VISIBILITY_ANONYMOUS, VISIBILITY_PUBLIC
from eventyay.base.services.user import save_account_public_profile


VIDEO_SECRET = 'a-test-secret-that-is-at-least-32-bytes'


def _account(email, fullname, display_name=None, visibility=None, show_publicly=False, avatar_url=None):
    profile = {}
    if display_name is not None:
        profile['display_name'] = display_name
    if visibility is not None:
        profile['video_public_visibility'] = visibility
    if avatar_url is not None:
        profile['avatar'] = {'url': avatar_url}
    user = User.objects.create_user(email=email, password='x', fullname=fullname)
    user.profile = profile
    user.show_publicly = show_publicly
    user.save(update_fields=['profile', 'show_publicly'])
    return user


@pytest.fixture
def published_talk(event):
    with scope(event=event):
        submission_type = SubmissionType.objects.create(event=event, name='Talk')
        submission = Submission.objects.create(
            title='Public profile talk', event=event, submission_type=submission_type, content_locale='en'
        )
        submission.accept()
        submission.confirm()
        room = Room.objects.create(event=event, name='Main hall')
        TalkSlot.objects.update_or_create(
            submission=submission,
            schedule=event.wip_schedule,
            defaults={
                'is_visible': True,
                'start': event.date_from + dt.timedelta(hours=10),
                'end': event.date_from + dt.timedelta(hours=11),
                'room': room,
            },
        )
        event.release_schedule('v1')
        event.feature_flags.update(
            {
                'show_schedule': True,
                'use_feedback': True,
                'feedback_show_public': True,
                'session_popularity_enabled': True,
            }
        )
        event.talks_published = True
        event.save(update_fields=['feature_flags', 'talks_published'])
    return submission


@pytest.fixture
def authors(db):
    return SimpleNamespace(
        public=_account(
            'public-author@example.com',
            'Real Public',
            display_name='Public Pen',
            visibility=VISIBILITY_PUBLIC,
            show_publicly=True,
            avatar_url='https://example.invalid/public-pen.png',
        ),
        anonymous=_account(
            'anon-author@example.com',
            'Real Secret',
            display_name='Secret Pen',
            visibility=VISIBILITY_ANONYMOUS,
            show_publicly=True,
            avatar_url='https://example.invalid/secret-pen.png',
        ),
        unnamed=_account('unnamed-author@example.com', ''),
    )


@pytest.fixture
def feedback(event, published_talk, authors):
    with scope(event=event):
        public = Feedback.objects.create(talk=published_talk, author=authors.public, review='Loved it')
        anonymous = Feedback.objects.create(talk=published_talk, author=authors.anonymous, review='Masked comment')
        Feedback.objects.create(talk=published_talk, author=authors.unnamed, review='Nameless comment')
        reply = Feedback.objects.create(
            talk=published_talk, parent=public, author=authors.anonymous, review='Masked reply'
        )
    return SimpleNamespace(public=public, anonymous=anonymous, reply=reply)


@pytest.mark.django_db
def test_talk_page_feedback_shows_public_names_and_masks_anonymous_authors(client, published_talk, feedback):
    response = client.get(published_talk.urls.public, follow=True)
    assert response.status_code == 200
    html = response.content.decode()
    assert 'Masked comment' in html and 'Masked reply' in html
    assert 'Public Pen' in html
    assert 'Real Public' not in html
    assert 'Anonymous attendee' in html
    assert 'Secret Pen' not in html and 'Real Secret' not in html
    assert 'unnamed-author@example.com' not in html


@pytest.mark.django_db
def test_talk_page_feedback_reveals_authors_to_organizers(organizer_client, team, published_talk, feedback):
    team.can_change_submissions = True
    team.save(update_fields=['can_change_submissions'])
    html = organizer_client.get(published_talk.urls.public, follow=True).content.decode()
    assert 'Secret Pen' in html


@pytest.mark.django_db
def test_feedback_api_masks_anonymous_authors(rf, event, feedback, authors):
    request = rf.get('/')
    request.user = AnonymousUser()
    request.event = event
    with scope(event=event):
        data = FeedbackSerializer(feedback.anonymous, context={'request': request}).data
        parent = FeedbackSerializer(feedback.public, context={'request': request}).data
    assert data['author'] == {'code': None, 'name': 'Anonymous attendee', 'avatar': ''}
    assert parent['author'] == {
        'code': authors.public.code,
        'name': 'Public Pen',
        'avatar': 'https://example.invalid/public-pen.png',
    }
    assert parent['replies'][0]['author']['name'] == 'Anonymous attendee'


@pytest.mark.django_db
def test_feedback_api_reveals_authors_to_organizers(rf, event, user, team, feedback, authors):
    team.can_change_submissions = True
    team.save(update_fields=['can_change_submissions'])
    request = rf.get('/')
    request.user = user
    request.event = event
    with scope(event=event):
        data = FeedbackSerializer(feedback.anonymous, context={'request': request}).data
    assert data['author']['code'] == authors.anonymous.code
    assert data['author']['name'] == 'Secret Pen'


@pytest.mark.django_db
def test_favorites_list_uses_public_names_and_hides_anonymous_accounts(client, event, published_talk, authors):
    with scope(event=event):
        SubmissionFavourite.objects.create(user=authors.public, submission=published_talk)
        anonymous_star = SubmissionFavourite.objects.create(user=authors.anonymous, submission=published_talk)
    url = reverse(
        'agenda:talk.starrers',
        kwargs={'organizer': event.organizer.slug, 'event': event.slug, 'slug': published_talk.code},
    )
    data = client.get(url).json()
    assert data['total'] == 2
    assert data['public_total'] == 1
    by_code = {item['code']: item for item in data['items']}
    assert by_code[authors.public.code]['name'] == 'Public Pen'
    assert by_code[authors.public.code]['avatar_thumbnail_tiny'] == 'https://example.invalid/public-pen.png'
    assert by_code[f'anon-{anonymous_star.id}'] == {
        'code': f'anon-{anonymous_star.id}',
        'name': '',
        'avatar_thumbnail_tiny': '',
        'avatar_thumbnail_default': '',
        'url': '',
    }
    assert 'Secret Pen' not in str(data) and 'Real Secret' not in str(data)


@pytest.mark.django_db
def test_public_starred_page_uses_the_public_name(client, event, published_talk, authors):
    def starred_name(account):
        url = reverse(
            'agenda:public-stars-json',
            kwargs={'organizer': event.organizer.slug, 'event': event.slug, 'code': account.code},
        )
        response = client.get(url)
        assert response.status_code == 200
        return response.json()['name']

    assert starred_name(authors.public) == 'Public Pen'
    assert starred_name(authors.anonymous) is None


@pytest.mark.django_db
def test_disabling_starred_sharing_revokes_anonymous_links(client, event, published_talk, authors):
    account = authors.anonymous
    with scope(event=event):
        SubmissionFavourite.objects.create(user=account, submission=published_talk)
    event_kwargs = {'organizer': event.organizer.slug, 'event': event.slug}
    sharing_url = reverse('agenda:starred-sharing', kwargs=event_kwargs)
    page_url = reverse('agenda:public-stars', kwargs={**event_kwargs, 'code': account.code})
    json_url = reverse('agenda:public-stars-json', kwargs={**event_kwargs, 'code': account.code})
    owner = Client()
    owner.force_login(account)

    def set_sharing(enabled):
        response = owner.post(sharing_url, data=json.dumps({'show_publicly': enabled}), content_type='application/json')
        assert response.status_code == 200
        assert response.json()['show_publicly'] is enabled

    def assert_shared_anonymously():
        page = client.get(page_url)
        assert page.status_code == 200
        html = page.content.decode()
        assert 'Anonymous (name not shared)' in html
        assert 'Secret Pen' not in html and 'Real Secret' not in html
        data = client.get(json_url)
        assert data.status_code == 200
        assert data.json() == {'name': None, 'favs': [published_talk.code]}

    def assert_revoked():
        assert client.get(page_url).status_code == 404
        assert client.get(json_url).status_code == 404
        account.refresh_from_db()
        assert account.profile['video_public_visibility'] == VISIBILITY_ANONYMOUS

    assert_shared_anonymously()
    set_sharing(False)
    assert_revoked()

    save_account_public_profile(account, display_name='Secret Pen', visibility=VISIBILITY_ANONYMOUS)
    assert_revoked()

    set_sharing(True)
    assert_shared_anonymously()


@pytest.mark.django_db
def test_video_join_seeds_the_public_name_and_photo(authenticated_client, event, published_talk, user, monkeypatch):
    monkeypatch.setattr(talk_views, 'user_has_event_ticket', lambda user, event: TicketCheckResult.HAS_TICKET)
    event.settings.set('venueless_url', 'https://video.example.com/')
    event.settings.set('venueless_issuer', 'issuer')
    event.settings.set('venueless_audience', 'audience')
    event.settings.set('venueless_secret', VIDEO_SECRET)
    user.fullname = 'Real Organizer'
    user.profile = {'display_name': 'Stage Organizer', 'avatar': {'url': 'https://example.invalid/organizer.png'}}
    user.save(update_fields=['fullname', 'profile'])
    response = authenticated_client.get(
        reverse('agenda:event.onlinevideo.join', kwargs={'organizer': event.organizer.slug, 'event': event.slug})
    )
    assert response.status_code == 302, response.content
    token = response['Location'].split('#token=', 1)[1]
    claims = jwt.decode(token, VIDEO_SECRET, algorithms=['HS256'], audience='audience')
    assert claims['profile']['display_name'] == 'Stage Organizer'
    assert claims['profile']['profile_picture'] == 'https://example.invalid/organizer.png'


@pytest.mark.django_db
def test_private_visibility_syncs_account_show_publicly_and_hides_stars(client, event, published_talk):
    from eventyay.base.public_profile import VISIBILITY_PRIVATE
    from eventyay.base.services.user import save_account_public_profile

    account = _account(
        'stale-public@example.com',
        'Stale Public',
        display_name='Stale Public',
        visibility=VISIBILITY_PUBLIC,
        show_publicly=True,
    )
    with scope(event=event):
        SubmissionFavourite.objects.create(user=account, submission=published_talk)

    save_account_public_profile(account, display_name='Stale Public', visibility=VISIBILITY_PRIVATE)
    account.refresh_from_db()
    assert account.show_publicly is False

    starrers_url = reverse(
        'agenda:talk.starrers',
        kwargs={'organizer': event.organizer.slug, 'event': event.slug, 'slug': published_talk.code},
    )
    data = client.get(starrers_url).json()
    assert data['total'] == 1
    assert data['public_total'] == 0
    assert 'Stale Public' not in str(data)

    stars_url = reverse(
        'agenda:public-stars-json',
        kwargs={'organizer': event.organizer.slug, 'event': event.slug, 'code': account.code},
    )
    assert client.get(stars_url).status_code == 404

    save_account_public_profile(account, display_name='Stale Public', visibility=VISIBILITY_PUBLIC)
    account.refresh_from_db()
    assert account.show_publicly is True
    assert client.get(stars_url).status_code == 200
    assert client.get(starrers_url).json()['public_total'] == 1


@pytest.mark.django_db
def test_generated_avatar_does_not_restore_legacy_avatar(event):
    from django.core.files.uploadedfile import SimpleUploadedFile
    from eventyay.base.public_profile import public_avatar_url, public_avatar_urls

    account = _account('gen-avatar@example.com', 'Gen Avatar', display_name='Gen Avatar', visibility=VISIBILITY_PUBLIC)
    account.avatar.save('legacy.png', SimpleUploadedFile('legacy.png', b'fake'))
    account.profile = {
        'display_name': 'Gen Avatar',
        'video_public_visibility': VISIBILITY_PUBLIC,
        'avatar': {'identicon': 'abc123'},
    }
    account.save(update_fields=['profile'])
    urls = public_avatar_urls(account, event)
    assert not urls['avatar']
    assert not urls['avatar_thumbnail_default']
    assert not urls['avatar_thumbnail_tiny']
    assert public_avatar_url(account, event) == ''
