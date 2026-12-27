import re

import pytest
from django.contrib.auth.models import AnonymousUser
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from django_scopes import scope
from rest_framework.request import Request
from rest_framework.test import APIRequestFactory

from eventyay.api.versions import CURRENT_VERSION, LEGACY
from eventyay.api.views.submission import SubmissionViewSet
from eventyay.base.models import Review, Schedule, Submission, TalkSlot, TeamAPIToken, User


@pytest.fixture
def organizer_token(event):
    with scope(event=event):
        team = event.organizer.teams.create(name='Organizers', can_change_submissions=True)
        team.limit_events.add(event)
        return TeamAPIToken.objects.create(team=team, name='Submissions')


@pytest.fixture
def organizer_headers(organizer_token):
    return {'Authorization': f'Token {organizer_token.token}'}


@pytest.fixture
def submission(event):
    with scope(event=event):
        return Submission.objects.create(event=event, submission_type=event.cfp.default_type, title='Proposal')


def review_reads(queries: CaptureQueriesContext) -> tuple[list[str], list[str]]:
    reviews = [q['sql'] for q in queries if 'FROM "base_review"' in q['sql']]
    assignments = [q['sql'] for q in queries if 'JOIN "base_submission_assigned_reviewers"' in q['sql']]
    return reviews, assignments


@pytest.mark.parametrize('count', [1, 8])
def test_organizer_list_batches_reviews(client, event, organizer_headers, submission, count):
    with scope(event=event):
        reviewers = [User.objects.create_user(email=f'reviewer{i}@example.org') for i in range(4)]
        submission.assigned_reviewers.add(reviewers[1], reviewers[0])
        reviews = [
            Review.objects.create(submission=submission, user=user, score=score)
            for user, score in zip(reviewers, (0, 2, 5, None), strict=True)
        ]
        other_reviews = {}
        for i in range(1, count):
            other = Submission.objects.create(event=event, submission_type=event.cfp.default_type, title=f'Other {i}')
            if i == 1:
                other_reviews[other.code] = [Review.objects.create(submission=other, user=reviewers[0]).pk]

    with CaptureQueriesContext(connection) as queries:
        response = client.get(event.api_urls.submissions, headers=organizer_headers, follow=True)
    assert response.status_code == 200
    results = {item['code']: item for item in response.json()['results']}
    assert len(results) == count
    item = results.pop(submission.code)
    assert sorted(item['reviews']) == sorted(review.pk for review in reviews)
    assert item['assigned_reviewers'] == [reviewers[0].code, reviewers[1].code]
    assert item['median_score'] == 2
    assert item['mean_score'] == 2.3
    for code, item in results.items():
        assert item['reviews'] == other_reviews.get(code, [])
        assert item['assigned_reviewers'] == []
        assert item['median_score'] is None
        assert item['mean_score'] is None

    review_sql, assignment_sql = review_reads(queries)
    assert len(review_sql) == len(assignment_sql) == 1
    assert set(re.findall(r'"base_review"\."(\w+)"', review_sql[0].partition(' FROM ')[0])) == {
        'id',
        'submission_id',
        'score',
    }
    assert set(re.findall(r'"base_user"\."(\w+)"', assignment_sql[0].partition(' FROM ')[0])) == {'id', 'code'}


@pytest.mark.parametrize(
    ('params', 'expected_reads'),
    [
        ({'fields': 'code'}, (0, 0)),
        ({'fields': 'mean_score'}, (1, 0)),
        ({'fields': 'median_score'}, (1, 0)),
        ({'fields': 'reviews'}, (1, 0)),
        ({'fields': 'assigned_reviewers'}, (0, 1)),
        ({'omit': 'reviews,mean_score,median_score,assigned_reviewers'}, (0, 0)),
        ({'fields[]': ['code', 'title']}, (0, 0)),
        ({'fields': ['mean_score', 'assigned_reviewers'], 'omit': 'assigned_reviewers'}, (1, 0)),
        ({'fields': '*', 'omit': ['reviews', 'mean_score', 'median_score']}, (0, 1)),
        ({'fields': 'speakers.reviews'}, (0, 0)),
    ],
)
def test_organizer_list_reads_only_requested_relations(
    client, event, organizer_headers, submission, params, expected_reads
):
    with scope(event=event):
        Submission.objects.create(event=event, submission_type=event.cfp.default_type, title='Another')
    with CaptureQueriesContext(connection) as queries:
        response = client.get(event.api_urls.submissions, params, headers=organizer_headers, follow=True)
    assert response.status_code == 200
    assert response.json()['count'] == 2
    reviews, assignments = review_reads(queries)
    assert (len(reviews), len(assignments)) == expected_reads


def test_public_list_does_not_read_reviews(client, event, submission):
    with scope(event=event):
        event.talks_published = True
        event.save()
        schedule = Schedule.objects.create(event=event, version='1', published=timezone.now())
        TalkSlot.objects.create(schedule=schedule, submission=submission, is_visible=True)
    with CaptureQueriesContext(connection) as queries:
        response = client.get(event.api_urls.submissions, follow=True)
    assert response.status_code == 200
    (item,) = response.json()['results']
    assert item['code'] == submission.code
    assert not {'reviews', 'mean_score', 'median_score', 'assigned_reviewers'}.intersection(item)
    assert review_reads(queries) == ([], [])


@pytest.mark.parametrize(
    ('action', 'version'), [('retrieve', CURRENT_VERSION), ('partial_update', CURRENT_VERSION), ('list', LEGACY)]
)
def test_other_organizer_querysets_skip_review_prefetch(event, submission, organizer_token, action, version):
    method = 'PATCH' if action == 'partial_update' else 'GET'
    request = Request(APIRequestFactory().generic(method, event.api_urls.submissions))
    request.user = AnonymousUser()
    request.auth = organizer_token
    request.eventpermset = {'can_change_submissions'}
    view = SubmissionViewSet(request=request, event=event, action=action, api_version=version)
    with scope(event=event), CaptureQueriesContext(connection) as queries:
        assert list(view.get_queryset()) == [submission]
    assert review_reads(queries) == ([], [])
