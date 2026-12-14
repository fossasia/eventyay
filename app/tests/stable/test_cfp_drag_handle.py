import pytest
from bs4 import BeautifulSoup
from django.urls import reverse
from django_scopes import scope

from eventyay.base.models import AnswerOption, SubmissionType, TalkQuestion, Track
from eventyay.base.models.question import TalkQuestionTarget, TalkQuestionVariant
from eventyay.base.services.stale_cache import invalidate_catalog_cache


@pytest.fixture
def orga_client(organizer_client, team):
    team.can_change_submissions = True
    team.save()
    return organizer_client


@pytest.fixture
def tracks(event):
    with scope(event=event):
        return [
            Track.objects.create(event=event, name='Alpha', color='#000000', position=0),
            Track.objects.create(event=event, name='Beta', color='#ffffff', position=1),
        ]


@pytest.fixture
def session_types(event):
    with scope(event=event):
        return [
            SubmissionType.objects.create(event=event, name='Talk', default_duration=30, position=0),
            SubmissionType.objects.create(event=event, name='Workshop', default_duration=90, position=1),
        ]


@pytest.fixture
def choice_question(event):
    with scope(event=event):
        question = TalkQuestion.objects.create(
            event=event,
            question='Shirt size',
            variant=TalkQuestionVariant.CHOICES,
            target=TalkQuestionTarget.SUBMISSION,
        )
        AnswerOption.objects.create(question=question, answer='S', position=0)
        AnswerOption.objects.create(question=question, answer='M', position=1)
        return question


SORTABLE_LISTS = [(Track, 'tracks', 'tracks'), (SubmissionType, 'session_types', 'types')]


@pytest.mark.django_db
@pytest.mark.parametrize('model, fixture_name, url_name', SORTABLE_LISTS)
def test_list_handles_follow_sort_order(request, orga_client, event, model, fixture_name, url_name):
    request.getfixturevalue(fixture_name)
    url = getattr(event.cfp.urls, url_name)
    with scope(event=event):
        count = model.objects.filter(event=event).count()

    page = BeautifulSoup(orga_client.get(url).content, 'lxml')
    assert page.select_one('tbody[dragsort-url]')['dragsort-url'] == url
    assert len(page.select('tr[dragsort-id] > td:first-child > button.dragsort-handle')) == count
    assert not page.select('.fa-arrows')

    sorted_page = BeautifulSoup(orga_client.get(url, {'sort': 'name'}).content, 'lxml')
    assert not sorted_page.select('[dragsort-url], .dragsort-button')
    assert len(sorted_page.select('tr[dragsort-id] > td:first-child > .dragsort-handle.disabled')) == count


@pytest.mark.django_db
@pytest.mark.parametrize('model, fixture_name, url_name', SORTABLE_LISTS)
def test_list_order_still_persists(request, orga_client, event, model, fixture_name, url_name):
    request.getfixturevalue(fixture_name)
    url = getattr(event.cfp.urls, url_name)
    with scope(event=event):
        original = list(model.objects.filter(event=event).order_by('position', 'pk').values_list('pk', flat=True))

    response = orga_client.post(url, {'order': ','.join(str(pk) for pk in reversed(original))})

    assert response.status_code == 200
    with scope(event=event):
        saved = list(model.objects.filter(event=event).order_by('position').values_list('pk', flat=True))
    assert saved == original[::-1]


@pytest.mark.django_db
@pytest.mark.parametrize(
    'model, fixture_name, url_name, api_url_name, catalog_name',
    [
        (Track, 'tracks', 'tracks', 'api-v1:track-list', 'tracks'),
        (SubmissionType, 'session_types', 'types', 'api-v1:submission_type-list', 'submission-types'),
    ],
)
def test_bulk_reorder_invalidates_api_catalog_cache(
    request,
    settings,
    orga_client,
    user,
    event,
    django_capture_on_commit_callbacks,
    model,
    fixture_name,
    url_name,
    api_url_name,
    catalog_name,
):
    settings.CACHES = {'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache'}}
    orga_client.force_login(user)
    request.getfixturevalue(fixture_name)
    api_url = reverse(api_url_name, kwargs={'event': event.slug})
    with scope(event=event):
        original = list(model.objects.filter(event=event).order_by('position', 'pk').values_list('pk', flat=True))
    invalidate_catalog_cache(event.pk, catalog_name)
    try:
        # Prime the catalog cache with the initial order and confirm a repeat GET hits it.
        initial = orga_client.get(api_url)
        assert initial.status_code == 200
        assert [item['id'] for item in initial.json()] == original
        primed = orga_client.get(api_url)
        assert primed.status_code == 200
        assert [item['id'] for item in primed.json()] == original

        # Reorder via the CfP list endpoint and run on_commit hooks as in production.
        with django_capture_on_commit_callbacks(execute=True):
            response = orga_client.post(
                getattr(event.cfp.urls, url_name),
                {'order': ','.join(str(pk) for pk in reversed(original))},
            )
        assert response.status_code == 200

        refreshed = orga_client.get(api_url)
        assert refreshed.status_code == 200
        assert [item['id'] for item in refreshed.json()] == original[::-1]
    finally:
        invalidate_catalog_cache(event.pk, catalog_name)


@pytest.mark.django_db
def test_reordering_one_page_leaves_other_tracks_in_place(orga_client, event, tracks):
    with scope(event=event):
        gamma = Track.objects.create(event=event, name='Gamma', color='#111111', position=2)
    _, beta = tracks

    # As sent from a second page holding only Beta and Gamma.
    response = orga_client.post(event.cfp.urls.tracks, {'order': f'{gamma.pk},{beta.pk}'})

    assert response.status_code == 200
    with scope(event=event):
        assert list(event.tracks.order_by('position')) == [tracks[0], gamma, beta]


@pytest.mark.django_db
@pytest.mark.parametrize('model, fixture_name, url_name', SORTABLE_LISTS)
def test_reordering_requires_update_permission(request, orga_client, team, event, model, fixture_name, url_name):
    items = request.getfixturevalue(fixture_name)
    url = getattr(event.cfp.urls, url_name)
    team.can_change_event_settings = False
    team.save()

    page = orga_client.get(url)
    body = page.content.decode()
    assert page.status_code == 200
    assert 'dragsort-url' not in body
    assert 'dragsort-button' not in body

    response = orga_client.post(url, {'order': ','.join(str(item.pk) for item in reversed(items))})

    assert response.status_code == 404
    with scope(event=event):
        assert [model.objects.get(pk=item.pk).position for item in items] == [item.position for item in items]


@pytest.mark.django_db
def test_cfp_forms_page_every_field_row_has_drag_handle(orga_client, event):
    with scope(event=event):
        custom_ids = {
            target: str(
                TalkQuestion.objects.create(
                    event=event, question=f'{target} field', variant=TalkQuestionVariant.STRING, target=target
                ).pk
            )
            for target in (TalkQuestionTarget.SUBMISSION, TalkQuestionTarget.SPEAKER, TalkQuestionTarget.REVIEWER)
        }

    page = BeautifulSoup(orga_client.get(event.cfp.urls.questions).content, 'lxml')
    tables = page.select('tbody[dragsort-url]')
    assert [table['dragsort-url'] for table in tables] == [event.cfp.urls.questions] * 3
    for table, custom_id in zip(tables, custom_ids.values(), strict=True):
        rows = table.select('tr[dragsort-id]')
        assert custom_id in {row['dragsort-id'] for row in rows}
        for row in rows:
            assert row.find(['th', 'td']).select_one('button.dragsort-handle')
    assert not page.select('.fa-arrows')


@pytest.mark.django_db
def test_question_options_use_drag_handle_and_persist_order(orga_client, event, choice_question):
    with scope(event=event):
        small, medium = choice_question.options.order_by('position')

    body = orga_client.get(choice_question.urls.edit).content.decode()
    assert f'dragsort-url="{choice_question.urls.base}"' in body
    # One handle per existing option, plus one in the empty-form template.
    assert body.count("class='dragsort-button dragsort-handle'") == 3
    assert len(BeautifulSoup(body, 'lxml').select('.question-option-row > .dragsort-handle:first-child')) == 2
    assert 'fa-arrows' not in body

    response = orga_client.post(choice_question.urls.base, {'order': f'{medium.pk},{small.pk}'})

    assert response.status_code == 200
    with scope(event=event):
        small.refresh_from_db()
        medium.refresh_from_db()
    assert (medium.position, small.position) == (0, 1)
