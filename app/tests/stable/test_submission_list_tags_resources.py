import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from django_scopes import scope

from eventyay.base.models import Resource, ResourceKind, Schedule, Submission, SubmissionStates, Tag, TalkSlot


@pytest.fixture
def published_submissions(event):
    with scope(event=event):
        event.talks_published = True
        event.feature_flags['show_schedule'] = True
        event.save(update_fields=['talks_published', 'feature_flags'])
        event.cfp.fields['slides']['public'] = False
        event.cfp.save(update_fields=['fields'])
        schedule = Schedule.objects.create(event=event, version='v1', published=timezone.now())
        submissions = {}
        for code in ('TALK3', 'TALK1', 'TALK2'):
            submission = Submission.objects.create(
                event=event,
                code=code,
                title=code,
                submission_type=event.cfp.default_type,
                state=SubmissionStates.CONFIRMED,
            )
            TalkSlot.objects.create(schedule=schedule, submission=submission, is_visible=True)
            tag = submission.tags.create(event=event, tag=code, color='#123456', is_public=True)
            first = submission.resources.create(link=f'https://example.org/{code}/first')
            slides = submission.resources.create(kind=ResourceKind.SLIDES, link=f'https://example.org/{code}/slides')
            last = submission.resources.create(link=f'https://example.org/{code}/last')
            submissions[code] = (tag, first, slides, last)
        return submissions


def list_submissions(client, event, params, headers=None):
    with CaptureQueriesContext(connection) as queries:
        response = client.get(event.api_urls.submissions, params, headers=headers, follow=True)
    assert response.status_code == 200, response.text
    counts = {
        model: sum(f'FROM "{model._meta.db_table}"' in query['sql'] for query in queries) for model in (Tag, Resource)
    }
    return response.json()['results'], counts


@pytest.mark.parametrize('is_orga', [False, True], ids=['public', 'organizer'])
@pytest.mark.parametrize('expanded', [False, True], ids=['ids', 'expanded'])
def test_submission_list_batches_tags_and_resources(client, event, published_submissions, is_orga, expanded):
    headers = {}
    if is_orga:
        with scope(event=event):
            team = event.organizer.teams.create(name='Proposals', can_change_submissions=True, all_events=True)
            token = team.tokens.create(name='Proposals')
        headers['Authorization'] = f'Token {token.token}'

    params = {'expand': 'tags,resources'} if expanded else {}
    results, counts = list_submissions(client, event, params, headers)
    assert [row['code'] for row in results] == sorted(published_submissions)
    for row in results:
        tag, first, slides, last = published_submissions[row['code']]
        visible = [first, slides, last] if is_orga else [first, last]
        if expanded:
            assert [item['tag'] for item in row['tags']] == [tag.tag]
            assert [item['resource'] for item in row['resources']] == [resource.link for resource in visible]
        else:
            assert row['tags'] == [tag.pk]
            assert row['resources'] == [resource.pk for resource in visible]
    assert counts == {Tag: 1, Resource: 1}


@pytest.mark.parametrize(
    'params, tags, resources',
    [
        ({'fields': 'code,tags'}, 1, 0),
        ({'omit': 'tags'}, 0, 1),
        ({'fields': 'code', 'expand': 'tags,resources'}, 0, 0),
        ({'omit': 'tags,resources'}, 0, 0),
        ({'fields': ['code', 'tags', 'resources']}, 1, 1),
        ({'fields[]': ['code', 'resources']}, 0, 1),
        ({'fields': '*', 'omit': 'tags.color,resources'}, 1, 0),
    ],
)
def test_submission_list_only_loads_included_relations(client, event, published_submissions, params, tags, resources):
    results, counts = list_submissions(client, event, params)
    assert len(results) == len(published_submissions)
    for row in results:
        assert ('tags' in row) == bool(tags)
        assert ('resources' in row) == bool(resources)
    assert counts == {Tag: tags, Resource: resources}
