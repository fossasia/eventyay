import pytest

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
