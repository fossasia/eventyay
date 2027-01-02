from channels.db import database_sync_to_async
from django.db.models import Exists, OuterRef, Q

from eventyay.base.models.roomquestion import RoomQuestion, QuestionVote


@database_sync_to_async
def create_question(**kwargs):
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
        subquery = QuestionVote.objects.filter(
            question_id=OuterRef("pk"), sender=for_user
        )
        questions = questions.annotate(_voted=Exists(subquery))
    return [
        question.serialize_public(voted_state=bool(for_user)) for question in questions
    ]


ALLOWED_QUESTION_UPDATE_FIELDS = frozenset(
    {"content", "state", "answered", "is_pinned"}
)


@database_sync_to_async
def update_question(moderator=None, **kwargs):
    question = RoomQuestion.objects.get(pk=kwargs["id"], room=kwargs["room"])
    for key, value in kwargs.items():
        if key in ALLOWED_QUESTION_UPDATE_FIELDS:
            setattr(question, key, value)
    if moderator is not None:
        question.moderator = moderator
    question.save()
    return question.serialize_public()


@database_sync_to_async
def delete_question(**kwargs):
    RoomQuestion.objects.all().filter(pk=kwargs["id"], room=kwargs["room"]).delete()
    return True


@database_sync_to_async
def vote_on_question(pk, room, user, vote):
    question = RoomQuestion.objects.get(pk=pk, room=room)
    if vote is True:  # upvote
        QuestionVote.objects.update_or_create(question=question, sender_id=user.id)
    else:
        QuestionVote.objects.filter(question=question, sender_id=user.id).delete()

    question = RoomQuestion.objects.with_score().get(pk=pk, room=room)
    return question.serialize_public()
