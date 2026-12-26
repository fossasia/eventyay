from pathlib import Path


def test_vote_on_question_loads_question_in_room_first():
    src = Path('eventyay/base/services/question.py').read_text(encoding='utf-8')
    idx = src.index('def vote_on_question(')
    body = src[idx:]
    assert body.index('RoomQuestion.objects.get(pk=pk, room=room)') < body.index('QuestionVote.objects.')
