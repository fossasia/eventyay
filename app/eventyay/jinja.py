import django.utils.translation
from django.conf import settings
from django.template.defaultfilters import date
from jinja2 import Environment

from eventyay.common.branding import get_platform_branding
from eventyay.helpers.i18n import get_html_locale, is_rtl
from eventyay.helpers.templatetags.thumb import thumb

from .helpers.jinja import flash_messages, static_url, turnstile_script, turnstile_widget, url_for


jj_globals = {
    'url_for': url_for,
    'settings': settings,
    'site_url': settings.SITE_URL,
    'INSTANCE_NAME': settings.INSTANCE_NAME,
    'get_platform_branding': get_platform_branding,
    'static_url': static_url,
    'html_locale': get_html_locale,
    'is_rtl': is_rtl,
    'turnstile_widget': turnstile_widget,
    'turnstile_script': turnstile_script,
    'flash_messages': flash_messages,
}

jj_filters = {
    'thumb': thumb,
    'format_date': date,
}


def environment(**options) -> Environment:
    env = Environment(**options)
    # This method is from `jinja2.ext.i18n`
    env.install_gettext_translations(django.utils.translation, newstyle=True)
    env.globals.update(jj_globals)
    env.filters.update(jj_filters)
    return env
