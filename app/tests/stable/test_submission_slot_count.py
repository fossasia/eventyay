from datetime import timedelta

import pytest
from django.utils import timezone
from django_scopes import scope

from eventyay.base.models import Submission, SubmissionStates, SubmissionType


@pytest.mark.django_db
def test_lowering_slot_count_deletes_unscheduled_slot_first(event, room):
    with scope(event=event):
        submission_type = SubmissionType.objects.create(event=event, name='Talk', default_duration=30)
        submission = Submission.objects.create(
            title='Repeated talk',
            event=event,
            submission_type=submission_type,
            abstract='Abstract',
            content_locale='en',
            state=SubmissionStates.ACCEPTED,
            slot_count=2,
        )
        submission.update_talk_slots()
        slots = list(submission.slots.filter(schedule=event.wip_schedule))
        assert len(slots) == 2
        start = timezone.now() + timedelta(days=30)
        scheduled = slots[0]
        scheduled.room = room
        scheduled.start = start
        scheduled.end = start + timedelta(minutes=30)
        scheduled.save()

        submission.slot_count = 1
        submission.save()
        submission.update_talk_slots()

        remaining = list(submission.slots.filter(schedule=event.wip_schedule))
        assert [slot.pk for slot in remaining] == [scheduled.pk]
        assert remaining[0].start == start
