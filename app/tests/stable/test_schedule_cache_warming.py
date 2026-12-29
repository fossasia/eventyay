from datetime import timedelta

import pytest
from django.core.cache import cache
from django.test import override_settings
from django.utils import timezone
from django.utils.translation import override
from django_scopes import scope

from eventyay.agenda.tasks import warm_schedule_caches
from eventyay.agenda.views.utils import enriched_schedule_cache_key, speaker_detail_cache_key, talk_detail_cache_key
from eventyay.base.models import Schedule, Submission, SubmissionStates, TalkSlot


@pytest.mark.django_db
@override_settings(
    CACHES={'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache', 'LOCATION': 'schedule-warming'}},
    LANGUAGES=[('en', 'English')],
)
def test_release_warms_only_enriched_and_scoped_schedule_payloads(event, room, user, mocker):
    with scope(event=event):
        schedule = Schedule.objects.create(event=event, version='v1', published=timezone.now())
        talk = Submission.objects.create(
            event=event, title='Keynote', submission_type=event.cfp.default_type, state=SubmissionStates.CONFIRMED
        )
        talk.speakers.add(user)
        TalkSlot.objects.create(
            schedule=schedule,
            submission=talk,
            room=room,
            start=event.date_from,
            end=event.date_from + timedelta(hours=1),
            is_visible=True,
        )

    build_data = mocker.spy(Schedule, 'build_data')
    with override('en'):
        warm_schedule_caches(schedule_pk=schedule.pk)

    for call in build_data.call_args_list:
        assert call.kwargs.get('enrich') or call.kwargs.get('submission_codes') is not None
    for featured in (True, False):
        assert cache.get(f'eagenda:schedule:{schedule.pk}:{int(featured)}') is None
        assert cache.get(enriched_schedule_cache_key(event.pk, schedule.pk, featured))
        assert cache.get(talk_detail_cache_key(event.pk, schedule.pk, talk.code, featured))
        assert cache.get(speaker_detail_cache_key(event.pk, schedule.pk, user.code, featured))
