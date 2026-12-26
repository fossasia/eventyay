import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django_scopes import scope
from rest_framework.test import APIClient

from eventyay.base.models import ProductMetaProperty, ProductMetaValue


@pytest.mark.django_db
@pytest.mark.parametrize(('product_count', 'with_values'), [(1, True), (10, True), (10, False)])
def test_product_list_loads_metadata_in_one_query(
    organizer, event, team, allow_all_entitlements, product_count: int, with_values: bool
) -> None:
    client = APIClient()
    token = team.tokens.create(name='Product metadata tests')
    client.credentials(HTTP_AUTHORIZATION=f'Token {token.token}')
    url = f'/api/v1/organizers/{organizer.slug}/events/{event.slug}/products/'

    expected = {}
    with scope(organizer=organizer, event=event):
        day = event.product_meta_properties.create(name='day', default='Monday')
        for index in range(product_count):
            product = event.products.create(name=f'Ticket {index}', default_price=10)
            if with_values:
                product.meta_values.create(property=day, value=f'Day {index}')
            expected[product.pk] = {'day': f'Day {index}'} if with_values else {}

    with CaptureQueriesContext(connection) as queries:
        response = client.get(url)

    assert response.status_code == 200
    assert {row['id']: row['meta_data'] for row in response.data['results']} == expected
    metadata_queries = [
        query['sql']
        for query in queries
        if ProductMetaValue._meta.db_table in query['sql'] or ProductMetaProperty._meta.db_table in query['sql']
    ]
    assert len(metadata_queries) == 1
