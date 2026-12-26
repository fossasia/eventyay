import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django_scopes import scope
from rest_framework.test import APIClient

from eventyay.base.models import Event, Review, Submission, User


pytestmark = pytest.mark.django_db


@pytest.fixture
def review_client(user, team) -> APIClient:
    team.can_change_submissions = True
    team.is_reviewer = True
    team.save(update_fields=['can_change_submissions', 'is_reviewer'])
    client = APIClient()
    client.force_authenticate(user=user)
    return client


def create_reviews(event: Event, count: int) -> list[Review]:
    with scope(event=event):
        submission = Submission.objects.create(event=event, title='Proposal', submission_type=event.cfp.default_type)
        return [
            Review.objects.create(
                submission=submission,
                user=User.objects.create_user(email=f'{event.slug}-{i}@example.com', fullname=f'Reviewer {i}'),
            )
            for i in range(count)
        ]


def list_reviews(client: APIClient, event: Event, params: dict, expected_user_queries: int) -> list[dict]:
    url = f'/api/v1/organizers/{event.organizer.slug}/events/{event.slug}/reviews/'
    with CaptureQueriesContext(connection) as queries:
        response = client.get(url, params)
    assert response.status_code == 200
    # Count only standalone reviewer reads. Expanded users come from the review query itself.
    user_queries = [q['sql'] for q in queries if f'FROM "{User._meta.db_table}"' in q['sql']]
    assert len(user_queries) == expected_user_queries
    for query in user_queries:
        columns = query.split(' FROM ')[0]
        assert '"code"' in columns
        assert '"email"' not in columns
        assert '"fullname"' not in columns
    return response.json()['results']


@pytest.mark.parametrize('count', [1, 10])
@pytest.mark.parametrize('params', [{}, {'fields': 'id,user'}])
def test_review_list_batches_reviewer_codes(review_client, event, count, params):
    reviews = create_reviews(event, count)
    results = list_reviews(review_client, event, params, expected_user_queries=1)
    assert [(row['id'], row['user']) for row in results] == [(r.pk, r.user.code) for r in reviews]


@pytest.mark.parametrize('params', [{'fields': 'id'}, {'omit': 'user'}, {'fields[]': 'id'}, {'omit': ['user', 'text']}])
def test_review_list_skips_omitted_reviewers(review_client, event, params):
    (review,) = create_reviews(event, 1)
    (row,) = list_reviews(review_client, event, params, expected_user_queries=0)
    assert row['id'] == review.pk
    assert 'user' not in row


def test_review_list_expands_reviewers(review_client, event):
    (review,) = create_reviews(event, 1)
    (row,) = list_reviews(review_client, event, {'expand': 'user'}, expected_user_queries=0)
    reviewer = review.user
    assert row['user'] == {'code': reviewer.code, 'fullname': reviewer.fullname, 'email': reviewer.email}


def test_review_list_only_includes_visible_submissions(review_client, event, user):
    (visible,) = create_reviews(event, 1)
    with scope(event=event):
        own = Submission.objects.create(event=event, title='My proposal', submission_type=event.cfp.default_type)
        own.speakers.add(user)
        Review.objects.create(submission=own, user=visible.user)
    other = Event.objects.create(
        organizer=event.organizer, name='Other', slug='other', date_from=event.date_from, date_to=event.date_to
    )
    create_reviews(other, 1)

    results = list_reviews(review_client, event, {}, expected_user_queries=1)
    assert [row['id'] for row in results] == [visible.pk]
