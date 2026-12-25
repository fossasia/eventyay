import pytest
from django.contrib.messages.storage.cookie import CookieStorage

from eventyay.orga.views.speaker import SpeakerRemoveDetails


@pytest.mark.parametrize(
    ('path', 'expected'),
    [
        ('/orga/speakers/remove/?from=list', '/orga/speakers/remove/?from=list'),
        ('//example.org/remove/', '/'),
    ],
)
def test_invalid_speaker_removal_returns_to_local_confirmation(rf, path, expected):
    request = rf.post('/')
    request.path = path.partition('?')[0]
    request.META['QUERY_STRING'] = path.partition('?')[2]
    request._messages = CookieStorage(request)

    response = SpeakerRemoveDetails().post(request)

    assert response.status_code == 302
    assert response.url == expected
