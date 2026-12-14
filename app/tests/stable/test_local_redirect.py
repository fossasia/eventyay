import pytest
from django.urls import resolve, reverse

from eventyay.helpers.http import redirect_to_local_url


@pytest.mark.parametrize(('permanent', 'status'), [(False, 302), (True, 301)])
def test_local_redirect_preserves_path_query_and_fragment(permanent, status):
    response = redirect_to_local_url('/common/events/?tab=active#results', permanent=permanent)

    assert response.status_code == status
    assert response.url == '/common/events/?tab=active#results'


@pytest.mark.parametrize('target', ['//example.org/path', 'https://example.org/path', 'relative-path'])
def test_local_redirect_falls_back_to_root_for_nonlocal_targets(target):
    response = redirect_to_local_url(target, permanent=True)

    assert response.status_code == 302
    assert response.url == '/'


def test_legacy_talk_api_redirect_preserves_subpath_and_query(rf):
    url = reverse('api-v1:event_talks_redirect', kwargs={'event': 'conference', 'subpath': 'ABC123/speakers/'})

    match = resolve(url)
    request = rf.get(f'{url}?expand=speakers&language=de')
    response = match.func(request, **match.kwargs)

    assert response.status_code == 301
    assert response.url == '/api/v1/events/conference/submissions/ABC123/speakers/?expand=speakers&language=de'
