import re

import pytest
from django.urls import reverse


@pytest.mark.django_db
@pytest.mark.parametrize('style', ['list', 'week', 'calendar'])
def test_organizer_tabs_have_a_hidden_more_menu(client, event, style):
    """nav-overflow.js moves tabs that don't fit into this menu, so it must follow the tabs in the bar."""
    url = reverse('presale:organizer.index', kwargs={'organizer': event.organizer.slug})
    response = client.get(url, {'style': style})

    assert response.status_code == 200
    content = response.content.decode()
    tab_bar = content.split('presale-tabs-scroll')[1]
    menu = re.search(r"<details class='dropdown nav-overflow-menu' hidden>(.*?)</details>", tab_bar, re.DOTALL)
    assert menu is not None
    assert 'nav-overflow-trigger' in menu[1]
    assert 'nav-overflow-items' in menu[1]
    assert tab_bar.index('header-tab') < menu.start()
    # The moved tabs stay plain links in a disclosure, so the menu ARIA pattern would promise keys it lacks.
    assert 'aria-haspopup' not in menu[1]
    assert "role='menu'" not in menu[1]
