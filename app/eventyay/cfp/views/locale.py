import datetime as dt
from urllib.parse import parse_qs, urlencode, urlparse

from django.conf import settings
from django.contrib import messages
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext_lazy as _
from django.utils.translation import override
from django.views.generic import View

from eventyay.helpers.http import redirect_to_local_url


class LocaleSet(View):
    def get(self, request, *args, **kwargs):
        url = request.GET.get('next', request.headers.get('Referer', '/'))
        if not url_has_allowed_host_and_scheme(url, allowed_hosts=None):
            url = '/'
        parsed = urlparse(url)
        target = parsed.path or '/'
        query = parse_qs(parsed.query)
        query.pop('lang', None)
        if query:
            target = f'{target}?{urlencode(query, doseq=True)}'

        resp = redirect_to_local_url(target)
        requested_locale = request.GET.get('locale')
        locale = next((code for code, _label in settings.LANGUAGES if code == requested_locale), None)
        if locale is not None:
            if request.user.is_authenticated:
                request.user.locale = locale
                request.user.save()

            max_age = dt.timedelta(seconds=10 * 365 * 24 * 60 * 60)
            expires = dt.datetime.now(dt.UTC) + max_age
            resp.set_cookie(
                settings.LANGUAGE_COOKIE_NAME,
                locale,
                max_age=max_age,
                expires=expires.strftime('%a, %d-%b-%Y %H:%M:%S GMT'),
                domain=settings.SESSION_COOKIE_DOMAIN,
            )
            with override(locale):
                messages.success(
                    request,
                    str(_('Your locale preferences have been saved.')),
                )

        return resp
