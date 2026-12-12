import pytest
from bs4 import BeautifulSoup
from django_scopes import scopes_disabled

from eventyay.base.models import SubmitterAccessCode, Team


@pytest.mark.django_db
def test_access_code_copy_link_is_a_keyboard_reachable_button(client, organizer, event, user):
    with scopes_disabled():
        event.build_initial_data()
        team = Team.objects.create(
            organizer=organizer,
            name='Program',
            all_events=True,
            can_change_submissions=True,
            can_change_event_settings=True,
        )
        team.members.add(user)
        SubmitterAccessCode.objects.create(event=event, code='KEYBOARD01')
    client.force_login(user)

    response = client.get(f'/orga/event/{organizer.slug}/{event.slug}/cfp/access-codes/')

    assert response.status_code == 200
    copy_link = BeautifulSoup(response.content, 'html.parser').find(title='Copy access code link')
    assert copy_link.name == 'button'
    assert copy_link['type'] == 'button'
    assert copy_link['data-destination'].endswith('access_code=KEYBOARD01')
