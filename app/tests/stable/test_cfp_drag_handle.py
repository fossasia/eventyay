import pytest
from django_scopes import scope, scopes_disabled

from eventyay.base.models import AnswerOption, SubmissionType, TalkQuestion, Team, Track, User
from eventyay.base.models.question import TalkQuestionTarget, TalkQuestionVariant


HANDLE = 'class="dragsort-handle dragsort-button"'
DISABLED_HANDLE = 'class="dragsort-handle disabled"'
OLD_CONTROL = 'fa-arrows'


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
def test_track_order_still_persists(orga_client, event, tracks):
    alpha, beta = tracks

    response = orga_client.post(event.cfp.urls.tracks, {'order': f'{beta.pk},{alpha.pk}'})

    assert response.status_code == 200
    with scope(event=event):
        alpha.refresh_from_db()
        beta.refresh_from_db()
    assert (beta.position, alpha.position) == (0, 1)


@pytest.mark.django_db
def test_cfp_forms_page_uses_drag_handle(orga_client, event):
    body = orga_client.get(event.cfp.urls.questions).content.decode()

    assert 'dragsort-url' in body
    assert HANDLE in body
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
