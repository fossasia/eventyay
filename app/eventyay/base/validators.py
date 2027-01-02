from django.core.exceptions import ValidationError
from django.utils.deconstruct import deconstructible
from django.utils.translation import gettext_lazy as _

from eventyay import consts


class BanlistValidator:
    banlist = []

    def __call__(self, value):
        # Validation logic
        if value in self.banlist:
            raise ValidationError(
                _('This field has an invalid value: %(value)s.'),
                code='invalid',
                params={'value': value},
            )


@deconstructible
class EventSlugBanlistValidator(BanlistValidator):
    banlist = [
        'download',
        'healthcheck',
        'locale',
        'control',
        'redirect',
        'jsi18n',
        'metrics',
        '_global',
        '__debug__',
        'api',
        'events',
        'csp_report',
        'widget',
    ]


@deconstructible
class OrganizerSlugBanlistValidator(BanlistValidator):
    banlist = [
        'invite',
        'download',
        'healthcheck',
        'locale',
        'control',
        'pretixdroid',
        'redirect',
        'jsi18n',
        'metrics',
        '_global',
        '__debug__',
        'about',
        'api',
        'csp_report',
        'widget',
        'accounts',
        'admin',
        'all-events',
        'common',
        'exhibitor-invitation',
        'exhibitors',
        'followed-events',
        'interpretation',
        'login',
        'media',
        'my-shifts',
        'orga',
        'page',
        'past',
        'pricing',
        'privacy',
        'social',
        'static',
        'storage',
        'support',
        'teamshifts',
        'terms',
        'tickets',
        'upcoming',
        'video',
        'zoom',
        # Answered by the web server before Django, see deployment/nginx/enext-direct.
        'e',
        'phpmyadmin',
        'wp-admin',
        'ws',
    ]

    def __call__(self, value):
        # Organizer pages are found case-insensitively, and the web server blocks scanner paths
        # such as /WP-Admin/ in any case.
        if value.lower() in self.banlist:
            raise ValidationError(
                _('This field has an invalid value: %(value)s.'),
                code='invalid',
                params={'value': value},
            )


@deconstructible
class EmailBanlistValidator(BanlistValidator):
    banlist = [
        consts.EVENTYAY_EMAIL_NONE_VALUE,
    ]
