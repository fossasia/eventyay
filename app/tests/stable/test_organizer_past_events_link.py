import re

import pytest
from django.urls import reverse


@pytest.mark.django_db
@pytest.mark.parametrize('style', ['list', 'week', 'calendar'])
@pytest.mark.parametrize(
    ('params', 'label', 'target'),
    [
        ({}, 'Show past events', '&old=1'),
        ({'old': '1'}, 'Show upcoming', ''),
    ],
)
def test_past_events_link_is_next_to_the_heading(client, event, style, params, label, target):
    """Phones hide the link in the tab bar, so every view needs a labelled copy by the heading."""
    url = reverse('presale:organizer.index', kwargs={'organizer': event.organizer.slug})
    response = client.get(url, {'style': style, **params})

    assert response.status_code == 200
    header = response.content.decode().split('<div class="organizer-list-header">')[1].split('</div>')[0]
    link = re.search(r'<a href="([^"]*)" class=\'[^\']*organizer-toggle-past-inline\'>(.*?)</a>', header, re.DOTALL)
    assert link is not None
    assert link[1].replace('&amp;', '&') == f'?style={style}{target}'
    assert link[2].split('</span>')[1].strip() == label
