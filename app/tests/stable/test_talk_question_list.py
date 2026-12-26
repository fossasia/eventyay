import pytest
from django_scopes import scope
from rest_framework.request import Request

from eventyay.api.views.question import QuestionViewSet
from eventyay.base.models import TalkQuestion, TalkQuestionVariant


@pytest.mark.django_db
@pytest.mark.parametrize('count', [1, 10])
@pytest.mark.parametrize('can_edit', [False, True])
def test_talk_question_list_relations(event, team, user, rf, django_assert_num_queries, count, can_edit):
    team.can_change_event_settings = can_edit
    team.can_change_submissions = True
    team.save(update_fields=['can_change_event_settings', 'can_change_submissions'])

    def serialize(query_count, **params):
        request = Request(rf.get('/', params))
        request.user = user
        request.auth = None
        request.event = event
        view = QuestionViewSet(request=request, action='list', format_kwarg=None)
        serializer = view.get_serializer(view.get_queryset(), many=True)
        with django_assert_num_queries(query_count):
            return serializer.data

    with scope(event=event):
        track = event.tracks.create(name='Backend', color='#112233')
        submission_type = event.submission_types.first()
        TalkQuestion.objects.create(event=event, question='Imported', is_imported=True)
        expected = {}
        for position in reversed(range(count)):
            question = TalkQuestion.objects.create(
                event=event, question=f'Question {position}', variant=TalkQuestionVariant.CHOICES, position=position
            )
            question.tracks.add(track)
            question.submission_types.add(submission_type)
            second = question.options.create(answer='Second', position=2)
            first = question.options.create(answer='First', position=1)
            expected[question.pk] = [
                {'id': first.pk, 'answer': {'en': 'First'}, 'position': 1},
                {'id': second.pk, 'answer': {'en': 'Second'}, 'position': 2},
            ]

        rows = serialize(4)
        assert [row['id'] for row in rows] == list(reversed(expected))
        for row in rows:
            options = expected[row['id']]
            assert row['tracks'] == [track.pk]
            assert row['submission_types'] == [submission_type.pk]
            assert row['options'] == (options if can_edit else [option['id'] for option in options])
            assert ('active' in row) == can_edit

        expanded = serialize(4, expand='tracks,submission_types,options')
        assert [row['id'] for row in expanded] == list(reversed(expected))
        for row in expanded:
            assert row['tracks'][0]['id'] == track.pk
            assert row['submission_types'][0]['id'] == submission_type.pk
            assert row['options'] == expected[row['id']]

        assert serialize(1, fields='id') == [{'id': row['id']} for row in rows]
        assert serialize(2, fields='id,options,tracks', omit='tracks') == [
            {'id': row['id'], 'options': row['options']} for row in rows
        ]
        nested = serialize(2, fields='*', expand='options', omit='tracks,submission_types,options.answer')
        for row in nested:
            assert 'tracks' not in row and 'submission_types' not in row
            assert row['options'] == [
                {'id': option['id'], 'position': option['position']} for option in expected[row['id']]
            ]
