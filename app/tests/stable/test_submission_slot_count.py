"""Regression tests for ``Submission.update_talk_slots`` (fossasia/eventyay#8416)."""
from datetime import timedelta

from django.utils import timezone
from django_scopes import scope

from eventyay.base.models import Submission, SubmissionStates, SubmissionType, TalkSlot


def _make_confirmed_submission(event, slot_count):
    stype = SubmissionType.objects.create(event=event, name='Workshop', default_duration=60)
    return Submission.objects.create(
        event=event,
        title='Repeated session',
        submission_type=stype,
        state=SubmissionStates.CONFIRMED,
        content_locale='en',
        slot_count=slot_count,
    )


def test_lowering_slot_count_deletes_unscheduled_slot_first(event, room):
    with scope(event=event):
        submission = _make_confirmed_submission(event, slot_count=2)
        submission.update_talk_slots()
        slots = list(TalkSlot.objects.filter(submission=submission, schedule=event.wip_schedule))
        assert len(slots) == 2

        start = timezone.now() + timedelta(days=30)
        scheduled = slots[0]
        scheduled.room = room
        scheduled.start = start
        scheduled.end = start + timedelta(hours=1)
        scheduled.save()

        submission.slot_count = 1
        submission.save()
        submission.update_talk_slots()

        remaining = TalkSlot.objects.filter(submission=submission, schedule=event.wip_schedule)
        assert [s.pk for s in remaining] == [scheduled.pk]
        assert remaining[0].start is not None


def test_lowering_slot_count_below_scheduled_count_deletes_scheduled_slot(event, room):
    with scope(event=event):
        submission = _make_confirmed_submission(event, slot_count=2)
        submission.update_talk_slots()
        start = timezone.now() + timedelta(days=30)
        for index, slot in enumerate(TalkSlot.objects.filter(submission=submission, schedule=event.wip_schedule)):
            slot.room = room
            slot.start = start + timedelta(hours=index * 2)
            slot.end = slot.start + timedelta(hours=1)
            slot.save()

        submission.slot_count = 1
        submission.save()
        submission.update_talk_slots()

        assert TalkSlot.objects.filter(submission=submission, schedule=event.wip_schedule).count() == 1
