import pytest
from django_scopes import scope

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
