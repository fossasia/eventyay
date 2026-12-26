import json
from urllib.parse import parse_qs, urlsplit

import pytest
from django.http import HttpResponseRedirect, JsonResponse
from django.urls import resolve, reverse

from eventyay.common.views.helpers import login_redirect_with_next, redirect_or_json_redirect


@pytest.mark.parametrize(
    'headers,ajax',
    [
        ({'Accept': 'text/html'}, False),
        ({'X-Requested-With': 'XMLHttpRequest', 'Accept': 'text/html'}, True),
        ({'Accept': 'application/json'}, True),
    ],
)
def test_video_join_redirects_preserve_destination_for_browser_and_ajax(rf, headers, ajax):
    path = '/wm/event/online-video/join/?room=2&invite=a%2Bb'
    request = rf.get(path, headers=headers)
    response = login_redirect_with_next(request)
    if ajax:
        assert isinstance(response, JsonResponse)
        assert response.status_code == 401
        login = json.loads(response.content)['login_url']
    else:
        assert isinstance(response, HttpResponseRedirect)
        assert response.status_code == 302
        login = response.url
    url = urlsplit(login)
    assert url.path == reverse('auth.login') == '/login/'
    assert not url.netloc
    assert parse_qs(url.query) == {'next': [path]}

    destination = 'https://video.example/#token=abc'
    response = redirect_or_json_redirect(request, destination)
    if ajax:
        assert isinstance(response, JsonResponse)
        assert response.status_code == 200
        assert json.loads(response.content) == {'redirect_url': destination}
    else:
        assert isinstance(response, HttpResponseRedirect)
        assert response.status_code == 302
        assert response.url == destination


@pytest.mark.parametrize('path', ['/login/', '/login/2fa/'])
def test_legacy_login_redirect_preserves_next(rf, path):
    legacy = f'/common{path}'
    request = rf.get(f'{legacy}?next=/wm/event/control/')
    match = resolve(legacy)
    response = match.func(request, *match.args, **match.kwargs)
    assert response.status_code == 301
    assert response.url == f'{path}?next=/wm/event/control/'


@pytest.mark.parametrize('url_name', ['eventyay_common:auth.forgot', 'eventyay_common:auth.forgot.recover'])
@pytest.mark.parametrize(
    'query,expected',
    [
        ({}, '/common/'),
        ({'next': 'https://example.org/fake-login'}, '/common/'),
        ({'next': '//example.org/x'}, '/common/'),
        ({'next': '/common/organizers/'}, '/common/organizers/'),
    ],
)
def test_authenticated_recovery_redirect_only_accepts_local_destinations(
    authenticated_client, url_name, query, expected
):
    response = authenticated_client.get(reverse(url_name), query)
    assert response.status_code == 302
    assert response.url == expected


@pytest.mark.django_db
def test_anonymous_external_next_still_offers_password_recovery(client):
    response = client.get(reverse('eventyay_common:auth.forgot'), {'next': 'https://example.org/x'})
    assert response.status_code == 200
    assert 'email' in response.context['form'].fields
