import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django_scopes import scope
from rest_framework.test import APIClient

from eventyay.base.models import Quota


@pytest.mark.django_db
def test_quota_list_batches_product_and_variation_ids(event, organizer, team, allow_all_entitlements):
    client = APIClient()
    token = team.tokens.create(name='Quota list')
    client.credentials(HTTP_AUTHORIZATION=f'Token {token.token}')
    url = f'/api/v1/organizers/{organizer.slug}/events/{event.slug}/quotas/'

    with scope(organizer=organizer, event=event):
        event.has_subevents = True
        event.save(update_fields=['has_subevents'])
        first = event.subevents.create(name='First date', date_from=event.date_from)
        second = event.subevents.create(name='Second date', date_from=event.date_to)
        shirt = event.products.create(name='Shirt', default_price=10, position=2)
        ticket = event.products.create(name='Ticket', default_price=20, position=1)
        large = shirt.variations.create(value='Large', position=2)
        small = shirt.variations.create(value='Small', position=1)
        empty = event.quotas.create(name='Unassigned', subevent=first)
        assigned = event.quotas.create(name='Assigned', subevent=second)
        assigned.products.add(shirt, ticket)
        assigned.variations.add(large, small)

    with CaptureQueriesContext(connection) as queries:
        response = client.get(url)

    assert response.status_code == 200
    rows = response.data['results']
    assert [(row['id'], row['products'], row['variations'], row['subevent']) for row in rows] == [
        (empty.pk, [], [], first.pk),
        (assigned.pk, [ticket.pk, shirt.pk], [small.pk, large.pk], second.pk),
    ]
    for relation in (Quota.products, Quota.variations):
        assert sum(relation.through._meta.db_table in query['sql'] for query in queries) == 1

    filtered = client.get(url, {'subevent': second.pk})
    assert filtered.status_code == 200
    assert filtered.data['results'] == [rows[1]]
