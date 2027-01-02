from channels.db import database_sync_to_async
from django.db.models import Exists, OuterRef, Q

from eventyay.base.models.roomquestion import QuestionVote, RoomQuestion


MAX_QUESTION_LENGTH = 1000


class QuestionValidationError(ValueError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


def validate_question_content(content):
    if not isinstance(content, str):
        raise QuestionValidationError('question.empty', 'Question cannot be empty.')
    cleaned = content.strip()
    if not cleaned:
        raise QuestionValidationError('question.empty', 'Question cannot be empty.')
    if len(cleaned) > MAX_QUESTION_LENGTH:
        raise QuestionValidationError(
            'question.too_long',
            f'Question must be at most {MAX_QUESTION_LENGTH} characters.',
        )
    return cleaned


@database_sync_to_async
def create_question(**kwargs):
    kwargs['content'] = validate_question_content(kwargs.get('content'))
    new = RoomQuestion.objects.create(**kwargs)
    return new.serialize_public()


@database_sync_to_async
def get_question(pk, room):
    question = RoomQuestion.objects.with_score().get(pk=pk, room=room)
    return question.serialize_public()


@database_sync_to_async
def unpin_question(room):
    room.questions.all().update(is_pinned=False)


@database_sync_to_async
def pin_question(pk, room):
    room.questions.all().update(is_pinned=False)
    room.questions.filter(pk=pk).update(is_pinned=True)


@database_sync_to_async
def get_questions(room, add_by_user=None, for_user=None, **kwargs):
    questions = RoomQuestion.objects.filter(room=room)
    if add_by_user:
        questions = questions.filter(Q(**kwargs) | Q(sender=add_by_user))
    elif kwargs:
        questions = questions.filter(**kwargs)
    if for_user:
        subquery = QuestionVote.objects.filter(question_id=OuterRef('pk'), sender=for_user)
        questions = questions.annotate(_voted=Exists(subquery))
    return [question.serialize_public(voted_state=bool(for_user)) for question in questions]


@database_sync_to_async
def update_question(**kwargs):
    if 'content' in kwargs:
        kwargs['content'] = validate_question_content(kwargs['content'])
    question = RoomQuestion.objects.get(pk=kwargs['id'], room=kwargs['room'])
    for key, value in kwargs.items():
        setattr(question, key, value)
    question.save()
    return question.serialize_public()


@database_sync_to_async
def delete_question(**kwargs):
    RoomQuestion.objects.all().filter(pk=kwargs['id'], room=kwargs['room']).delete()
    return True


@database_sync_to_async
def vote_on_question(pk, room, user, vote):
    question = RoomQuestion.objects.get(pk=pk, room=room)
    if vote is True:  # upvote
        QuestionVote.objects.update_or_create(question=question, sender_id=user.id)
    else:
        QuestionVote.objects.filter(question=question, sender_id=user.id).delete()

    question = RoomQuestion.objects.with_score().get(pk=question.pk, room=room)
    return question.serialize_public()
