import re
from unittest import mock

import pytest
from django.db import DatabaseError
from django_scopes import scope, scopes_disabled

from eventyay.base.models import AnswerOption, SubmissionType, TalkQuestion, Team, Track, User
from eventyay.base.models.question import TalkQuestionTarget, TalkQuestionVariant


HANDLE = "class='dragsort-button dragsort-handle'"
DISABLED_HANDLE = "class='dragsort-handle disabled'"
OLD_CONTROL = 'fa-arrows'
TBODY_RE = re.compile(r'<tbody dragsort-url="([^"]*)">(.*?)</tbody>', re.S)
ROW_RE = re.compile(r'<tr dragsort-id="([^"]+)">(.*?)</tr>', re.S)


@pytest.fixture
def orga_client(client, event):
    user = User.objects.create_user(email='orga@example.com', password='orgapass123', fullname='Orga User')
    with scopes_disabled():
        team = Team.objects.create(
            organizer=event.organizer,
            name='Programme',
            all_events=True,
            can_change_event_settings=True,
            can_change_submissions=True,
        )
        team.members.add(user)
    client.force_login(user)
    return client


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


def _row_count(event, model):
    with scope(event=event):
        return model.objects.filter(event=event).count()


@pytest.mark.django_db
@pytest.mark.parametrize('model, fixture_name, url_name', SORTABLE_LISTS)
def test_sortable_list_uses_drag_handle(request, orga_client, event, model, fixture_name, url_name):
    request.getfixturevalue(fixture_name)
    url = getattr(event.cfp.urls, url_name)

    body = orga_client.get(url).content.decode()

    assert f'dragsort-url="{url}"' in body
    assert body.count(HANDLE) == _row_count(event, model)
    assert DISABLED_HANDLE not in body
    assert OLD_CONTROL not in body


@pytest.mark.django_db
@pytest.mark.parametrize('model, fixture_name, url_name', SORTABLE_LISTS)
def test_custom_sort_disables_drag_handle(request, orga_client, event, model, fixture_name, url_name):
    request.getfixturevalue(fixture_name)
    url = getattr(event.cfp.urls, url_name)

    body = orga_client.get(url, {'sort': 'name'}).content.decode()

    assert 'dragsort-url' not in body
    assert 'dragsort-button' not in body
    assert body.count(DISABLED_HANDLE) == _row_count(event, model)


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


def _track_positions(event):
    with scope(event=event):
        return {str(track.name): track.position for track in Track.objects.filter(event=event)}


@pytest.mark.django_db
def test_reordering_one_page_leaves_other_tracks_in_place(orga_client, event, tracks):
    with scope(event=event):
        gamma = Track.objects.create(event=event, name='Gamma', color='#111111', position=2)
    _, beta = tracks

    # As sent from a second page holding only Beta and Gamma.
    response = orga_client.post(event.cfp.urls.tracks, {'order': f'{gamma.pk},{beta.pk}'})

    assert response.status_code == 200
    assert _track_positions(event) == {'Alpha': 0, 'Gamma': 1, 'Beta': 2}


@pytest.mark.django_db
def test_reorder_with_a_deleted_track_changes_nothing(orga_client, event, tracks):
    alpha, beta = tracks

    response = orga_client.post(event.cfp.urls.tracks, {'order': f'{beta.pk},{alpha.pk},999999'})

    assert response.status_code == 404
    assert _track_positions(event) == {'Alpha': 0, 'Beta': 1}


@pytest.mark.django_db
def test_failed_reorder_is_rolled_back(orga_client, event, tracks):
    alpha, beta = tracks
    original_save = Track.save
    saves = []

    def fail_on_second_save(track, *args, **kwargs):
        saves.append(track.pk)
        if len(saves) == 2:
            raise DatabaseError('simulated failure')
        return original_save(track, *args, **kwargs)

    with mock.patch.object(Track, 'save', autospec=True, side_effect=fail_on_second_save):
        with pytest.raises(DatabaseError):
            orga_client.post(event.cfp.urls.tracks, {'order': f'{beta.pk},{alpha.pk}'})

    assert len(saves) == 2
    assert _track_positions(event) == {'Alpha': 0, 'Beta': 1}


@pytest.mark.django_db
def test_duplicate_ids_are_rejected(orga_client, event, tracks):
    alpha, beta = tracks

    response = orga_client.post(event.cfp.urls.tracks, {'order': f'{beta.pk},{beta.pk},{alpha.pk}'})

    assert response.status_code == 400
    assert _track_positions(event) == {'Alpha': 0, 'Beta': 1}


@pytest.mark.django_db
@pytest.mark.parametrize('model, fixture_name, url_name', SORTABLE_LISTS)
def test_reordering_requires_update_permission(request, orga_client, event, model, fixture_name, url_name):
    items = request.getfixturevalue(fixture_name)
    url = getattr(event.cfp.urls, url_name)
    with scopes_disabled():
        Team.objects.filter(organizer=event.organizer).update(can_change_event_settings=False)

    page = orga_client.get(url)
    body = page.content.decode()
    assert page.status_code == 200
    assert 'dragsort-url' not in body
    assert 'dragsort-handle' not in body

    response = orga_client.post(url, {'order': ','.join(str(item.pk) for item in reversed(items))})

    assert response.status_code == 403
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

    body = orga_client.get(event.cfp.urls.questions).content.decode()
    tables = TBODY_RE.findall(body)

    # Proposal, speaker and reviewer field order, all posting to the CfP forms view.
    assert [url for url, _ in tables] == [event.cfp.urls.questions] * 3
    rows = [dict(ROW_RE.findall(table)) for _, table in tables]
    proposal_rows, speaker_rows, reviewer_rows = rows
    assert {'title', 'abstract', 'session_videos', custom_ids[TalkQuestionTarget.SUBMISSION]} <= proposal_rows.keys()
    assert {'fullname', 'biography', custom_ids[TalkQuestionTarget.SPEAKER]} <= speaker_rows.keys()
    assert reviewer_rows.keys() == {custom_ids[TalkQuestionTarget.REVIEWER]}
    for table_rows in rows:
        for row_id, row in table_rows.items():
            assert HANDLE in row, f'row {row_id!r} has no drag handle'
    assert OLD_CONTROL not in body


@pytest.mark.django_db
def test_question_options_use_drag_handle_and_persist_order(orga_client, event, choice_question):
    with scope(event=event):
        small, medium = choice_question.options.order_by('position')

    body = orga_client.get(choice_question.urls.edit).content.decode()
    assert f'dragsort-url="{choice_question.urls.base}"' in body
    # One handle per existing option, plus one in the empty-form template.
    assert body.count(HANDLE) == 3
    assert OLD_CONTROL not in body

    response = orga_client.post(choice_question.urls.base, {'order': f'{medium.pk},{small.pk}'})

    assert response.status_code == 200
    with scope(event=event):
        small.refresh_from_db()
        medium.refresh_from_db()
    assert (medium.position, small.position) == (0, 1)
