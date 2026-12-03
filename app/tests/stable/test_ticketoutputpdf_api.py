import pytest
from django.db import connection
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from django_scopes import scope

from eventyay.api.schema import EventyaySchemaGenerator
from eventyay.base.models import Event, Product, TeamAPIToken
from eventyay.plugins.ticketoutputpdf.models import TicketLayoutProduct


@pytest.fixture
def layout_env(event, team):
    with scope(event=event):
        product = Product.objects.create(event=event, name='Ticket', default_price=23)
        layout = event.ticket_layouts.create(name='Foo', default=True, layout='[{"a": 2}]')
        assignment = TicketLayoutProduct.objects.create(layout=layout, product=product)
    token = TeamAPIToken.objects.create(team=team, name='Token')
    return {
        'event': event,
        'product': product,
        'layout': layout,
        'assignment': assignment,
        'auth': f'Token {token.token}',
    }


def api_url(event, path):
    return f'/api/v1/organizers/{event.organizer.slug}/events/{event.slug}/{path}'


@pytest.mark.django_db
def test_ticket_layout_list_includes_product_assignments(client, layout_env):
    response = client.get(
        api_url(layout_env['event'], 'ticketlayouts/'),
        HTTP_AUTHORIZATION=layout_env['auth'],
    )

    assert response.status_code == 200
    results = {r['id']: r for r in response.data['results']}
    layout = results[layout_env['layout'].pk]
    assert layout['name'] == 'Foo'
    assert layout['default'] is True
    assert layout['layout'] == [{'a': 2}]
    assert layout['product_assignments'] == [{'product': layout_env['product'].pk, 'sales_channel': 'web'}]


@pytest.mark.django_db
def test_ticket_layout_detail_includes_product_assignments(client, layout_env):
    response = client.get(
        api_url(layout_env['event'], f'ticketlayouts/{layout_env["layout"].pk}/'),
        HTTP_AUTHORIZATION=layout_env['auth'],
    )

    assert response.status_code == 200
    assert response.data['id'] == layout_env['layout'].pk
    assert response.data['product_assignments'] == [{'product': layout_env['product'].pk, 'sales_channel': 'web'}]


@pytest.mark.django_db
def test_ticket_layout_products_list(client, layout_env):
    response = client.get(
        api_url(layout_env['event'], 'ticketlayoutproducts/'),
        HTTP_AUTHORIZATION=layout_env['auth'],
    )

    assert response.status_code == 200
    assert response.data['results'] == [
        {
            'id': layout_env['assignment'].pk,
            'layout': layout_env['layout'].pk,
            'product': layout_env['product'].pk,
            'sales_channel': 'web',
        }
    ]


@pytest.mark.django_db
def test_ticket_layout_products_list_excludes_other_events(client, layout_env, organizer):
    other_event = Event.objects.create(
        organizer=organizer,
        name='Other Event',
        slug='otherevent',
        date_from=layout_env['event'].date_from,
    )
    with scope(event=other_event):
        other_product = Product.objects.create(event=other_event, name='Other Ticket', default_price=10)
        other_layout = other_event.ticket_layouts.create(name='Bar', default=True, layout='[]')
        TicketLayoutProduct.objects.create(layout=other_layout, product=other_product)

    response = client.get(
        api_url(layout_env['event'], 'ticketlayoutproducts/'),
        HTTP_AUTHORIZATION=layout_env['auth'],
    )

    assert response.status_code == 200
    assert [r['id'] for r in response.data['results']] == [layout_env['assignment'].pk]


@pytest.mark.django_db
def test_ticket_layout_list_prefetches_product_assignments(client, layout_env):
    with scope(event=layout_env['event']):
        for i in range(3):
            layout = layout_env['event'].ticket_layouts.create(name=f'Extra {i}', layout='[]')
            TicketLayoutProduct.objects.create(layout=layout, product=layout_env['product'], sales_channel=f'c{i}')

    url = api_url(layout_env['event'], 'ticketlayouts/')
    client.get(url, HTTP_AUTHORIZATION=layout_env['auth'])  # warm up auth and settings caches
    with CaptureQueriesContext(connection) as captured:
        response = client.get(url, HTTP_AUTHORIZATION=layout_env['auth'])

    assert response.status_code == 200
    assert len(response.data['results']) == 4
    assignment_table = 'FROM "ticketoutputpdf_ticketlayoutproduct"'
    assignment_queries = [q for q in captured.captured_queries if assignment_table in q['sql']]
    assert len(assignment_queries) == 1


def test_openapi_schema_documents_ticket_layout_endpoints():
    with override_settings(DEBUG=False):
        schema = EventyaySchemaGenerator().get_schema(request=None, public=True)

    paths = schema['paths']
    assert any(path.endswith('/ticketlayouts/') for path in paths)
    assert any(path.endswith('/ticketlayoutproducts/') for path in paths)
    assert 'product_assignments' in schema['components']['schemas']['TicketLayout']['properties']
