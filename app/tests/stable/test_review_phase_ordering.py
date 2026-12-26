from datetime import timedelta

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from django_scopes import scope

from eventyay.base.models import Event


@pytest.mark.parametrize(
    ('positions', 'expected_updates'),
    [((0, 1, 2, 3), 0), ((0, 2, 1, 3), 2)],
    ids=['ordered', 'mixed'],
)
def test_reorder_review_phases_only_writes_changed_positions(event, positions, expected_updates):
    start = timezone.now()
    end = start + timedelta(days=2)
    with scope(event=event):
        phases = event.review_phases
        phases.all().delete()
        phases.create(name='First', end=start, position=positions[0])
        phases.create(name='Short', start=start, end=start + timedelta(days=1), position=positions[1])
        phases.create(name='Long', start=start, end=end, position=positions[2])
        phases.create(name='Last', start=end, position=positions[3])

        with CaptureQueriesContext(connection) as queries:
            event.reorder_review_phases()

        assert list(phases.values_list('name', 'position')) == [('First', 0), ('Short', 1), ('Long', 2), ('Last', 3)]
        updates = [query['sql'] for query in queries if query['sql'].startswith('UPDATE ')]
        assert len(updates) == expected_updates


def test_update_review_phase_activates_due_phase_after_reordering(event):
    yesterday = timezone.now() - timedelta(days=1)
    tomorrow = yesterday + timedelta(days=2)
    with scope(event=event):
        phases = event.review_phases
        phases.all().delete()
        phases.create(name='Expired', end=yesterday, position=0, is_active=True)
        phases.create(name='Future', start=tomorrow, position=1)
        due = phases.create(name='Due', start=yesterday, end=tomorrow, position=2, can_review=False)

        prefetched = Event.objects.prefetch_related('review_phases').get(pk=event.pk)
        assert prefetched.update_review_phase() == due
        active = phases.get(is_active=True)
        assert active == due
        assert active.position == 1
        assert not active.can_review
