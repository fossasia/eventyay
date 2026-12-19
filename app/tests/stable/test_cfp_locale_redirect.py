import pytest

from eventyay.cfp.views.locale import LocaleSet


@pytest.mark.parametrize(
    'target', ['https://example.org/path', '//example.org/path', 'relative/path', r'/\example.org']
)
@pytest.mark.parametrize('source', ['next', 'referer'])
def test_locale_rejects_nonlocal_return_urls(rf, target, source):
    request = rf.get('/', {'next': target}) if source == 'next' else rf.get('/', HTTP_REFERER=target)

    response = LocaleSet.as_view()(request)

    assert response.status_code == 302
    assert response.url == '/'


def test_locale_preserves_local_filters_and_removes_language(rf):
    request = rf.get('/', {'next': '/cfp/?tag=a&lang=en&tag=b'}, HTTP_REFERER='/other/')

    assert LocaleSet.as_view()(request).url == '/cfp/?tag=a&tag=b'
