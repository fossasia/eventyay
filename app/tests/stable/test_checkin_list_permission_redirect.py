import pytest
from django.contrib.messages import get_messages
from django.urls import reverse
from django_scopes import scope

from eventyay.base.models import Team


pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures('allow_all_entitlements')]


def test_checkin_list_post_without_change_orders_redirects_back_to_list(client, user, organizer, event):
    team = Team.objects.create(
        organizer=organizer,
        name='Read-only orders',
        all_events=True,
        can_view_orders=True,
    )
    team.limit_events.add(event)
    team.members.add(user)
    client.force_login(user)

    with scope(event=event):
        checkin_list = event.checkin_lists.create(name='Entrance', all_products=True)

    url = reverse(
        'control:event.orders.checkinlists.show',
        kwargs={'event': event.slug, 'organizer': organizer.slug, 'list': checkin_list.pk},
    )
    response = client.post(f'{url}?source=checkin')

    assert response.status_code == 302
    assert response.url == f'{url}?source=checkin'
    assert [message.message for message in get_messages(response.wsgi_request)] == [
        'You do not have permission to perform this action.'
    ]
