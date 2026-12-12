from corsheaders.middleware import CorsMiddleware
from django.conf import settings
from django.contrib.auth.models import AnonymousUser
from django.http import HttpResponse
from django.test import RequestFactory, override_settings

from eventyay.common.middleware.domains import WidgetCartCookieMiddleware
from eventyay.common.middleware.event import EventPermissionMiddleware
from eventyay.control.checkin_app import CHECKIN_APP_PRODUCTION_URL
from eventyay.helpers.cookies import set_cookie_without_samesite

CHROME = (
    'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
    '(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36'
)
CHECKIN_PREVIEW = 'https://deploy-preview-84--eventyay-checkin.netlify.app'


def cors_response(path, origin, method='OPTIONS'):
    middleware = CorsMiddleware(lambda request: HttpResponse('ok'))
    extra = {}
    if method == 'OPTIONS':
        extra['HTTP_ACCESS_CONTROL_REQUEST_METHOD'] = 'GET'
        extra['HTTP_ACCESS_CONTROL_REQUEST_HEADERS'] = 'authorization,exhibitor'
    request = RequestFactory().generic(method, path, HTTP_ORIGIN=origin, **extra)
    return middleware(request)


def cookies_after_earlier_writer(path, *, secure):
    def view(request):
        response = HttpResponse('ok')
        set_cookie_without_samesite(request, response, settings.SESSION_COOKIE_NAME, 'session', secure=False)
        set_cookie_without_samesite(request, response, settings.CSRF_COOKIE_NAME, 'token', secure=False)
        set_cookie_without_samesite(request, response, settings.LANGUAGE_COOKIE_NAME, 'en', secure=False)
        return response

    request = RequestFactory().get(path, secure=secure, HTTP_USER_AGENT=CHROME)
    return WidgetCartCookieMiddleware(view)(request)


def test_api_cors_is_an_allowlist_without_credentials():
    assert settings.CORS_ALLOW_ALL_ORIGINS is False
    assert settings.CORS_ALLOW_CREDENTIALS is False
    assert settings.CORS_URLS_REGEX == r'^/api/v1/'
    assert settings.SESSION_COOKIE_SECURE is False
    assert settings.CORS_ALLOWED_ORIGINS[0] == CHECKIN_APP_PRODUCTION_URL.rstrip('/')
    assert '*' not in settings.CORS_ALLOWED_ORIGINS
    response = cors_response('/api/v1/organizers/', 'https://access.eventyay.com')
    assert response['Access-Control-Allow-Origin'] == 'https://access.eventyay.com'
    assert 'authorization' in response['Access-Control-Allow-Headers']
    assert 'exhibitor' in response['Access-Control-Allow-Headers']
    assert 'Access-Control-Allow-Credentials' not in response


def test_checkin_netlify_deploys_can_call_the_api():
    for origin in (
        CHECKIN_PREVIEW,
        'https://eventyay-checkin.netlify.app',
        'https://development--eventyay-checkin.netlify.app',
    ):
        response = cors_response('/api/v1/organizers/', origin, method='GET')
        assert response['Access-Control-Allow-Origin'] == origin
        assert 'Access-Control-Allow-Credentials' not in response


def test_unrelated_origins_and_pages_stay_closed():
    for origin in (
        'https://evil.example',
        'https://evil.netlify.app',
        'https://deploy-preview-84--other.netlify.app',
        'https://app.netlify.com',
    ):
        response = cors_response('/api/v1/organizers/', origin)
        assert 'Access-Control-Allow-Origin' not in response
    page = cors_response('/login/', CHECKIN_PREVIEW)
    assert 'Access-Control-Allow-Origin' not in page
    middleware = EventPermissionMiddleware(lambda request: HttpResponse('ok'))
    request = RequestFactory().get('/api/v1/organizers/')
    request.user = AnonymousUser()
    assert 'Access-Control-Allow-Origin' not in middleware(request)


@override_settings(SITE_URL='https://example.com')
def test_plain_http_cookies_stay_lax_and_are_stored():
    response = cookies_after_earlier_writer('/login/', secure=False)
    session_cookie = response.cookies[settings.SESSION_COOKIE_NAME]
    csrf_cookie = response.cookies[settings.CSRF_COOKIE_NAME]
    assert session_cookie['samesite'] == 'Lax'
    assert not session_cookie['secure']
    assert csrf_cookie['samesite'] == 'Lax'
    assert not csrf_cookie['secure']
    language_cookie = response.cookies[settings.LANGUAGE_COOKIE_NAME]
    assert language_cookie['samesite'] == 'Lax'
    assert not language_cookie['secure']


@override_settings(SITE_URL='https://example.com')
def test_https_page_keeps_lax_cookies():
    response = cookies_after_earlier_writer('/login/', secure=True)
    session_cookie = response.cookies[settings.SESSION_COOKIE_NAME]
    assert session_cookie['samesite'] == 'Lax'
    assert session_cookie['secure']
    assert response.cookies[settings.LANGUAGE_COOKIE_NAME]['samesite'] == 'Lax'


@override_settings(SITE_URL='https://example.com')
def test_https_widget_cart_is_cross_site_and_schedule_json_is_not():
    cart = cookies_after_earlier_writer('/org/event/widget/' + ('a' * 16) + '/', secure=True)
    session_cookie = cart.cookies[settings.SESSION_COOKIE_NAME]
    csrf_cookie = cart.cookies[settings.CSRF_COOKIE_NAME]
    assert session_cookie['samesite'] == 'None'
    assert session_cookie['secure']
    assert csrf_cookie['samesite'] == 'None'
    assert csrf_cookie['secure']
    assert cart.cookies[settings.LANGUAGE_COOKIE_NAME]['samesite'] == 'None'
    schedule = cookies_after_earlier_writer('/org/event/widgets/schedule.json', secure=True)
    assert schedule.cookies[settings.SESSION_COOKIE_NAME]['samesite'] == 'Lax'
    assert schedule.cookies[settings.LANGUAGE_COOKIE_NAME]['samesite'] == 'Lax'
