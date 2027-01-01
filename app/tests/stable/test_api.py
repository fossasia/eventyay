"""
Tests for API endpoints.
"""

import pytest
from django.contrib.auth.models import AnonymousUser
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django_scopes import scope
from rest_framework.test import APIClient

from eventyay.api.serializers.event import EventSerializer
from eventyay.api.serializers.feedback import FeedbackSerializer
from eventyay.base.models import Event, Feedback, Organizer, Submission, SubmissionType, User


@pytest.mark.django_db
class TestAPIEndpoints:
    """Test API v1 endpoints."""

    @pytest.mark.parametrize('path', ['', 'organizers/', 'organizers/{slug}/webhooks/'])
    def test_api_requires_authentication(self, client, organizer, path):
        response = client.get('/api/v1/' + path.format(slug=organizer.slug))
        assert response.status_code == 401
        assert 'detail' in response.json()

    def test_organizers_list_is_scoped_to_team_membership(self, organizer_client, organizer):
        Organizer.objects.create(name='Other organizer', slug='other')
        response = organizer_client.get('/api/v1/organizers/')
        assert response.status_code == 200
        assert [item['slug'] for item in response.json()['results']] == [organizer.slug]

    def test_api_docs_accessible(self, client):
        """Test that API documentation is accessible."""
        schema_response = client.get('/api/v1/schema/', HTTP_ACCEPT='application/json')
        swagger_response = client.get('/api/v1/docs/')
        swagger_script_response = client.get('/api/v1/docs/?script=')
        redoc_response = client.get('/api/v1/redoc/')

        assert schema_response.status_code == 200
        assert schema_response.json()['openapi'] == '3.0.3'
        assert swagger_response.status_code == 200
        assert swagger_script_response.status_code == 200
        assert swagger_script_response['Content-Type'].startswith('application/javascript')
        assert redoc_response.status_code == 200


@pytest.mark.django_db
@pytest.mark.parametrize('event_timezone', [None, 'Asia/Tokyo'])
def test_cached_event_timezone_skips_organizer_lookup(event, settings, django_assert_num_queries, event_timezone):
    settings.CACHES = {
        'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache', 'LOCATION': 'api-event-timezone'}
    }
    field = EventSerializer().fields['timezone']
    with scope(event=event):
        event.organizer.settings.timezone = 'Europe/Paris'
        if event_timezone:
            event.settings.timezone = event_timezone
        expected = event_timezone or 'Europe/Paris'
        assert field.get_attribute(Event.objects.get(pk=event.pk)) == expected

        fresh_event = Event.objects.get(pk=event.pk)
        assert fresh_event.cache.get('timezone_name') == expected
        with django_assert_num_queries(0):
            assert field.get_attribute(fresh_event) == expected


@pytest.fixture
def feedback_thread(event):
    """Create public and private replies alongside unpublished replies."""
    author = User.objects.create_user(email='feedback-author@example.com')
    with scope(event=event):
        submission_type = SubmissionType.objects.create(event=event, name='Talk')
        submission = Submission.objects.create(event=event, title='Feedback privacy', submission_type=submission_type)
        parent = Feedback.objects.create(talk=submission, author=author, review='Public comment')
        public_reply = Feedback.objects.create(talk=submission, parent=parent, author=author, review='Public reply')
        private_reply = Feedback.objects.create(
            talk=submission, parent=parent, author=author, review='Private reply', is_public=False
        )
        for status in ('pending', 'hidden', 'deleted'):
            Feedback.objects.create(talk=submission, parent=parent, author=author, review=status, status=status)
    return parent, public_reply, private_reply


@pytest.mark.django_db
@pytest.mark.parametrize('endpoint', ['list', 'detail'])
@pytest.mark.parametrize('role', ['unrelated', 'author', 'speaker', 'organizer'])
def test_nested_replies_respect_feedback_permissions(
    authenticated_client, event, user, team, feedback_thread, endpoint, role
):
    """Preserve recipient access while hiding private replies from other users."""
    parent, public_reply, private_reply = feedback_thread
    with scope(event=event):
        if role == 'author':
            private_reply.author = user
            private_reply.save(update_fields=['author'])
        elif role == 'speaker':
            parent.talk.speakers.add(user)
        elif role == 'organizer':
            team.can_change_submissions = True
            team.save(update_fields=['can_change_submissions'])

    url = f'/api/v1/organizers/{event.organizer.slug}/events/{event.slug}/feedback/'
    response = authenticated_client.get(url if endpoint == 'list' else f'{url}{parent.pk}/')
    assert response.status_code == 200
    feedback = response.json()['results'][0] if endpoint == 'list' else response.json()
    expected_ids = [public_reply.pk, private_reply.pk] if role in ('speaker', 'organizer') else [public_reply.pk]
    assert [reply['id'] for reply in feedback['replies']] == expected_ids
    if role in ('speaker', 'organizer'):
        assert feedback['replies'][1]['review'] == private_reply.review
        assert feedback['replies'][1]['author'] is None
    else:
        assert authenticated_client.get(f'{url}{private_reply.pk}/').status_code == 404
        assert private_reply.review not in response.content.decode()


@pytest.mark.django_db
@pytest.mark.parametrize('anonymous_request', [False, True])
def test_feedback_serializer_without_authenticated_request_excludes_private_replies(
    event, feedback_thread, rf, anonymous_request
):
    """Missing or anonymous request context must never disclose private replies."""
    parent, public_reply, _ = feedback_thread
    context = {}
    if anonymous_request:
        request = rf.get('/')
        request.user = AnonymousUser()
        request.event = event
        context['request'] = request
    with scope(event=event):
        data = FeedbackSerializer(parent, context=context).data
    assert [reply['id'] for reply in data['replies']] == [public_reply.pk]


@pytest.mark.django_db
@pytest.mark.parametrize('author_count', [1, 10])
def test_feedback_list_loads_authors_with_parents(event, user, feedback_thread, author_count: int) -> None:
    parent, _, _ = feedback_thread
    with scope(event=event):
        expected_codes = {parent.pk: parent.author.code}
        for index in range(author_count - 1):
            author = User.objects.create_user(email=f'author-{index}@example.com', fullname=f'Author {index}')
            feedback = Feedback.objects.create(talk=parent.talk, author=author, review=f'Comment {index}')
            expected_codes[feedback.pk] = author.code

    client = APIClient()
    client.force_authenticate(user=user)
    url = f'/api/v1/organizers/{event.organizer.slug}/events/{event.slug}/feedback/'
    with CaptureQueriesContext(connection) as queries:
        response = client.get(url)

    assert response.status_code == 200
    assert {row['id']: row['author']['code'] for row in response.json()['results']} == expected_codes
    # Permission checks join users to teams. Count only standalone user lookups.
    author_reads = [q for q in queries if f'FROM "{User._meta.db_table}" WHERE' in q['sql']]
    assert not author_reads


@pytest.mark.django_db
@pytest.mark.parametrize('is_organizer', [False, True])
def test_feedback_list_missing_and_private_authors(
    authenticated_client, event, feedback_thread, team, is_organizer: bool
) -> None:
    parent, _, _ = feedback_thread
    with scope(event=event):
        anonymous = Feedback.objects.create(talk=parent.talk, review='No author')
        private = Feedback.objects.create(talk=parent.talk, author=parent.author, review='Private', is_public=False)
        if is_organizer:
            team.can_change_submissions = True
            team.save(update_fields=['can_change_submissions'])

    url = f'/api/v1/organizers/{event.organizer.slug}/events/{event.slug}/feedback/'
    response = authenticated_client.get(url)
    assert response.status_code == 200
    authors = {row['id']: row['author'] for row in response.json()['results']}
    assert authors[anonymous.pk] is None
    if is_organizer:
        assert authors[private.pk] is None
    else:
        assert private.pk not in authors


@pytest.mark.django_db
@pytest.mark.parametrize('reply_count', [1, 5])
def test_feedback_reply_authors_are_loaded_in_one_query(event, feedback_thread, django_assert_num_queries, reply_count):
    """Serializing more public replies must not add an author query per reply."""
    parent, public_reply, _ = feedback_thread
    with scope(event=event):
        for index in range(reply_count - 1):
            author = User.objects.create_user(email=f'reply-author-{index}@example.com', fullname=f'Author {index}')
            Feedback.objects.create(talk=parent.talk, parent=parent, author=author, review=f'Reply {index}')
        with django_assert_num_queries(1):
            replies = FeedbackSerializer().get_replies(parent)
        assert len(replies) == reply_count
        assert replies[0]['author']['code'] == public_reply.author.code
        assert all(reply['author'] is not None for reply in replies)


@pytest.mark.django_db
@pytest.mark.parametrize('endpoint', ['list', 'detail'])
@pytest.mark.parametrize('target', ['self', 'other', 'all'])
@pytest.mark.parametrize('session_speaker', [False, True])
def test_nested_private_replies_require_matching_session_and_speaker(
    authenticated_client, event, user, feedback_thread, endpoint, target, session_speaker
):
    """A recipient must speak on the reply's session; other targets stay private."""
    parent, public_reply, private_reply = feedback_thread
    with scope(event=event):
        other_speaker = User.objects.create_user(email='other-speaker@example.com')
        parent.talk.speakers.add(other_speaker)
        if session_speaker:
            parent.talk.speakers.add(user)
        else:
            other_talk = Submission.objects.create(
                event=event, title='Other session', submission_type=parent.talk.submission_type
            )
            other_talk.speakers.add(user)
        private_reply.speaker = {'self': user, 'other': other_speaker, 'all': None}[target]
        private_reply.save(update_fields=['speaker'])
        for status in ('pending', 'hidden', 'deleted'):
            Feedback.objects.create(
                talk=parent.talk, parent=parent, speaker=user, review=status, is_public=False, status=status
            )

    url = f'/api/v1/organizers/{event.organizer.slug}/events/{event.slug}/feedback/'
    response = authenticated_client.get(url if endpoint == 'list' else f'{url}{parent.pk}/')
    assert response.status_code == 200
    feedback = response.json()['results'][0] if endpoint == 'list' else response.json()
    can_read = session_speaker and target in ('self', 'all')
    expected_ids = [public_reply.pk, private_reply.pk] if can_read else [public_reply.pk]
    assert [reply['id'] for reply in feedback['replies']] == expected_ids
    if can_read:
        assert feedback['replies'][1]['review'] == private_reply.review
        assert feedback['replies'][1]['author'] is None
    else:
        assert private_reply.review not in response.content.decode()
