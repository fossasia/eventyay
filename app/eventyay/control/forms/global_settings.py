import json
import logging
import os
from collections import OrderedDict
from typing import List, Union

from django import forms
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.files.storage import default_storage
from django.core.files.uploadedfile import UploadedFile
from django.db import transaction
from django.utils.translation import gettext_lazy as _
from i18nfield.forms import I18nFormField, I18nTextInput
from i18nfield.strings import LazyI18nString

from eventyay.base.forms import SECRET_REDACTED, SecretKeySettingsField, SecretKeySettingsWidget, SettingsForm
from eventyay.base.models.privacy import ConsentProvider
from eventyay.base.settings import EVENT_SERIES_CREATION_ENABLED, MEETUP_CREATION_ENABLED, GlobalSettingsObject
from eventyay.base.signals import register_global_settings
from eventyay.common.branding import (
    PLATFORM_ICON_EXTENSIONS,
    PLATFORM_ICON_SETTING,
    PLATFORM_NAME_SETTING,
    get_default_platform_name,
    validate_platform_icon,
)
from eventyay.common.urls import get_file_url_path
from eventyay.consts import SizeKey
from eventyay.control.forms import ExtFileField
from eventyay.helpers.image_optimize import optimize_uploaded_image


logger = logging.getLogger(__name__)

PLATFORM_NAME_LOCALES_SETTING = 'platform_name_locales'
DEFAULT_PLATFORM_LOCALE = 'en'


def get_platform_name_locales(global_settings) -> list[str]:
    """Return active locale codes for the Platform info language switcher."""
    valid = {code for code, _name in settings.LANGUAGES}
    default_locale = settings.LANGUAGE_CODE if settings.LANGUAGE_CODE in valid else DEFAULT_PLATFORM_LOCALE
    if default_locale not in valid and settings.LANGUAGES:
        default_locale = settings.LANGUAGES[0][0]

    raw = global_settings.get(PLATFORM_NAME_LOCALES_SETTING)
    if isinstance(raw, str):
        try:
            locales = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            locales = [default_locale]
    elif isinstance(raw, (list, tuple)):
        locales = list(raw)
    else:
        locales = [default_locale]

    locales = [code for code in locales if code in valid] or [default_locale]

    existing_name = global_settings.get(PLATFORM_NAME_SETTING)
    if isinstance(existing_name, LazyI18nString):
        existing_data = existing_name.data
    elif isinstance(existing_name, str):
        try:
            existing_data = json.loads(existing_name)
        except (json.JSONDecodeError, TypeError):
            existing_data = {}
    else:
        existing_data = existing_name
    if isinstance(existing_data, dict):
        for lang, text in existing_data.items():
            if text and lang in valid and lang not in locales:
                locales.append(lang)
    return locales


class GlobalSettingsForm(SettingsForm):
    auto_fields = [
        'region',
        'mail_from',
        'seo_homepage_title',
        'seo_homepage_description',
        'seo_og_title',
        'seo_og_description',
        'seo_twitter_title',
        'seo_twitter_description',
        'seo_fallback_text',
    ]

    platform_icon = ExtFileField(
        label=_('Platform icon'),
        ext_whitelist=PLATFORM_ICON_EXTENSIONS,
        max_size=settings.MAX_SIZE_CONFIG[SizeKey.UPLOAD_SIZE_IMAGE],
        required=False,
        widget=forms.ClearableFileInput(
            attrs={
                'accept': '.png,.svg,.webp,image/png,image/svg+xml,image/webp',
                'data-choose-file-label': _('Choose file'),
            }
        ),
        help_text=_(
            'Custom icon displayed next to the platform name in the top navigation bar. '
            'Supports PNG, SVG, and WebP. Aspect ratio is preserved automatically.'
        ),
    )
    platform_icon.widget.template_name = 'pretixcontrol/forms/widgets/platform_icon_input.html'

    seo_social_image = ExtFileField(
        label=_('Social preview image'),
        ext_whitelist=('.png', '.jpg', '.gif', '.jpeg', '.webp'),
        max_size=settings.MAX_SIZE_CONFIG[SizeKey.UPLOAD_SIZE_IMAGE],
        required=False,
        help_text=_(
            'This image is used for Open Graph and Twitter cards. '
            'We recommend an image 1200 px wide and 630 px in height.'
        ),
    )

    def _setting_default(self):
        """
        Load default email setting form .cfg file if not set
        """
        global_settings = self.obj.settings
        if global_settings.get(EVENT_SERIES_CREATION_ENABLED) is None:
            global_settings.set(EVENT_SERIES_CREATION_ENABLED, True)
        if global_settings.get(MEETUP_CREATION_ENABLED) is None:
            global_settings.set(MEETUP_CREATION_ENABLED, False)
        if global_settings.get('smtp_port') is None or global_settings.get('smtp_port') == '':
            self.obj.settings.set('smtp_port', settings.EMAIL_PORT)
        if global_settings.get('smtp_host') is None or global_settings.get('smtp_host') == '':
            self.obj.settings.set('smtp_host', settings.EMAIL_HOST)
        if global_settings.get('smtp_username') is None or global_settings.get('smtp_username') == '':
            self.obj.settings.set('smtp_username', settings.EMAIL_HOST_USER)
        if global_settings.get('smtp_password') is None or global_settings.get('smtp_password') == '':
            self.obj.settings.set('smtp_password', settings.EMAIL_HOST_PASSWORD)
        if global_settings.get('smtp_use_tls') is None or global_settings.get('smtp_use_tls') == '':
            self.obj.settings.set('smtp_use_tls', settings.EMAIL_USE_TLS)
        if global_settings.get('smtp_use_ssl') is None or global_settings.get('smtp_use_ssl') == '':
            self.obj.settings.set('smtp_use_ssl', settings.EMAIL_USE_SSL)
        if global_settings.get('email_vendor') is None or global_settings.get('email_vendor') == '':
            self.obj.settings.set('email_vendor', 'smtp')

    @staticmethod
    def _submitted_platform_locales(args, kwargs) -> list[str]:
        data = kwargs.get('data')
        if data is None and args:
            data = args[0]
        if data is None:
            return []
        if hasattr(data, 'getlist'):
            return [str(v).strip() for v in data.getlist(PLATFORM_NAME_LOCALES_SETTING) if str(v).strip()]
        value = data.get(PLATFORM_NAME_LOCALES_SETTING)
        if isinstance(value, (list, tuple)):
            return [str(v).strip() for v in value if str(v).strip()]
        return [str(value).strip()] if value else []

    def _resolve_platform_locales(self, args, kwargs) -> list[str]:
        valid_by_lower = {code.lower(): code for code, _label in settings.LANGUAGES}
        locales: list[str] = []
        # Use submitted locales when present so positional inputs (platform_name_0, ...)
        # match the rendered form exactly; fall back to stored locales otherwise.
        for lang in self._submitted_platform_locales(args, kwargs):
            canonical = valid_by_lower.get(lang.lower())
            if canonical and canonical not in locales:
                locales.append(canonical)
        if locales:
            return locales
        return get_platform_name_locales(self.obj.settings)

    @property
    def platform_locale_choices(self) -> list[tuple[str, str]]:
        names = dict(settings.LANGUAGES)
        return [(code, str(names.get(code, code))) for code in self._platform_locales]

    @property
    def available_platform_locale_choices(self) -> list[tuple[str, str]]:
        return [
            (code, str(name))
            for code, name in settings.LANGUAGES
            if code not in self._platform_locales
        ]

    def __init__(self, *args, **kwargs):
        self.obj = GlobalSettingsObject()
        self._setting_default()
        self._platform_locales = self._resolve_platform_locales(args, kwargs)

        super().__init__(*args, obj=self.obj, **kwargs)

        platform_name_field = I18nFormField(
            locales=self._platform_locales,
            required=False,
            label=_('Platform name'),
            help_text=_(
                'Name displayed in the top navigation bar across all components. '
                'Leave blank to use the default ("{default}"). Supports Unicode and right-to-left scripts.'
            ).format(default=get_default_platform_name()),
            widget=I18nTextInput,
            widget_kwargs={
                'attrs': {
                    'placeholder': get_default_platform_name(),
                    'dir': 'auto',
                    'autocomplete': 'off',
                }
            },
        )
        self.fields[PLATFORM_NAME_SETTING] = platform_name_field
        self.fields[PLATFORM_NAME_LOCALES_SETTING] = forms.MultipleChoiceField(
            choices=settings.LANGUAGES,
            required=False,
            widget=forms.MultipleHiddenInput,
        )
        self.initial[PLATFORM_NAME_LOCALES_SETTING] = self._platform_locales
        if isinstance(self.fields[PLATFORM_ICON_SETTING].widget, forms.ClearableFileInput):
            self.fields[PLATFORM_ICON_SETTING].widget.clear_checkbox_label = _('Reset to default icon')

        anti_abuse_providers = [
            ('disabled', _('Disabled')),
            ('turnstile', _('Cloudflare Turnstile')),
        ]
        login_modes = [
            ('disabled', _('Disabled')),
            ('always', _('Always require')),
            ('failed_attempts_only', _('Only after repeated failed login attempts')),
        ]
        smtp_select = [('sendgrid', _('SendGrid')), ('smtp', _('SMTP')), ('gmail_api', _('Gmail / Google Workspace API'))]

        self.fields = OrderedDict(
            list(self.fields.items())
            + [
                (
                    'anti_abuse_provider',
                    forms.ChoiceField(
                        label=_('Anti-Abuse / CAPTCHA Provider'),
                        required=True,
                        widget=forms.RadioSelect,
                        choices=anti_abuse_providers,
                        initial='disabled',
                    ),
                ),
                (
                    'turnstile_site_key',
                    forms.CharField(
                        required=False,
                        label=_('Cloudflare Turnstile Site Key'),
                        widget=forms.TextInput(attrs={
                            'placeholder': '0x4AAAAAA...',
                            'data-display-dependency': '#id_anti_abuse_provider_1',
                        }),
                    ),
                ),
                (
                    'turnstile_secret_key',
                    SecretKeySettingsField(
                        required=False,
                        label=_('Cloudflare Turnstile Secret Key'),
                        widget=SecretKeySettingsWidget(attrs={
                            'data-display-dependency': '#id_anti_abuse_provider_1',
                        }),
                    ),
                ),
                (
                    'turnstile_on_registration',
                    forms.BooleanField(
                        required=False,
                        label=_('Require Turnstile on user registration / signup'),
                        widget=forms.CheckboxInput(attrs={
                            'data-display-dependency': '#id_anti_abuse_provider_1',
                        }),
                    ),
                ),
                (
                    'turnstile_login_mode',
                    forms.ChoiceField(
                        label=_('Turnstile on user login'),
                        required=False,
                        choices=login_modes,
                        initial='disabled',
                        widget=forms.Select(attrs={
                            'data-display-dependency': '#id_anti_abuse_provider_1',
                        }),
                    ),
                ),
                (
                    'turnstile_failed_login_threshold',
                    forms.IntegerField(
                        label=_('Failed login attempt threshold'),
                        required=False,
                        min_value=1,
                        initial=3,
                        help_text=_(
                            'Number of consecutive failed login attempts before Turnstile challenge is required.'
                        ),
                        widget=forms.NumberInput(attrs={
                            'data-display-dependency': '#id_anti_abuse_provider_1',
                        }),
                    ),
                ),
                (
                    'turnstile_on_password_reset',
                    forms.BooleanField(
                        required=False,
                        label=_('Require Turnstile on password reset requests'),
                        widget=forms.CheckboxInput(attrs={
                            'data-display-dependency': '#id_anti_abuse_provider_1',
                        }),
                    ),
                ),
                (
                    'turnstile_on_organizer_create',
                    forms.BooleanField(
                        required=False,
                        label=_('Require Turnstile on organizer creation'),
                        widget=forms.CheckboxInput(attrs={
                            'data-display-dependency': '#id_anti_abuse_provider_1',
                        }),
                    ),
                ),
                (
                    'turnstile_on_contact',
                    forms.BooleanField(
                        required=False,
                        label=_('Require Turnstile on public contact and inquiry forms'),
                        widget=forms.CheckboxInput(attrs={
                            'data-display-dependency': '#id_anti_abuse_provider_1',
                        }),
                    ),
                ),
                (
                    'allow_all_users_create_organizer',
                    forms.BooleanField(
                        label=_('All registered users can create organizers'),
                        help_text=_('If enabled, all registered users will be allowed to create organizers. System admins can always create organizers.'),
                        required=False,
                    ),
                ),
                (
                    'allow_payment_users_create_organizer',
                    forms.BooleanField(
                        label=_('All accounts with payment information can create organizers'),
                        help_text=_('If enabled, users with valid payment information on file will be allowed to create organizers. System admins can always create organizers.'),
                        required=False,
                    ),
                ),
                (
                    EVENT_SERIES_CREATION_ENABLED,
                    forms.BooleanField(
                        required=False,
                        label=_('Allow event series creation'),
                        help_text=_(
                            'When enabled, organizers can create event series or time slot bookings in addition to singular events. '
                            'Disable this to restrict event creation to singular events and non-event shops only.'
                        ),
                    ),
                ),
                (
                    MEETUP_CREATION_ENABLED,
                    forms.BooleanField(
                        required=False,
                        label=_('Allow meetup creation'),
                        help_text=_(
                            'When enabled, organizers can create simplified meetup events in addition to standard events. '
                            'Disable this to restrict event creation to standard events only.'
                        ),
                    ),
                ),

                (
                    'opencagedata_apikey',
                    SecretKeySettingsField(
                        required=False,
                        label=_('OpenCage API key for geocoding'),
                    ),
                ),
                (
                    'mapquest_apikey',
                    SecretKeySettingsField(
                        required=False,
                        label=_('MapQuest API key for geocoding'),
                    ),
                ),
                (
                    'nominatim_geocoding_enabled',
                    forms.BooleanField(
                        required=False,
                        label=_('Enable public Nominatim geocoding'),
                        help_text=_(
                            'Can be used alongside OpenCage or MapQuest as a fallback. In development, Nominatim '
                            'is used automatically when no API key is configured. Only enable in production if your '
                            'deployment can comply with the public Nominatim usage policy.'
                        ),
                    ),
                ),
                (
                    'leaflet_tiles',
                    forms.CharField(
                        required=False,
                        label=_('Leaflet tiles URL pattern'),
                        help_text=_('e.g. {sample}').format(sample='https://a.tile.openstreetmap.org/{z}/{x}/{y}.png'),
                    ),
                ),
                (
                    'leaflet_tiles_attribution',
                    forms.CharField(
                        required=False,
                        label=_('Leaflet tiles attribution'),
                        help_text=_('e.g. {sample}').format(sample='&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors'),
                    ),
                ),

                (
                    'email_vendor',
                    forms.ChoiceField(
                        label=_('System Email'),
                        required=True,
                        widget=forms.RadioSelect,
                        choices=smtp_select,
                    ),
                ),
                (
                    'send_grid_api_key',
                    SecretKeySettingsField(
                        required=False,
                        label=_('Sendgrid token'),
                        widget=SecretKeySettingsWidget(attrs={
                            'placeholder': 'SG.xxxxxxxx',
                            'data-display-dependency': '#id_email_vendor_0',
                        }),
                    ),
                ),
                (
                    'gmail_client_id',
                    forms.CharField(
                        required=False,
                        label=_('Gmail OAuth client ID'),
                        help_text=_(
                            'Create an OAuth client in Google Cloud Console. The connect flow requests '
                            'Gmail send and user email scopes. Use the OAuth redirect URI shown below '
                            'as an authorized redirect URI.'
                        ),
                        widget=forms.TextInput(attrs={
                            'data-display-dependency': '#id_email_vendor_2',
                        }),
                    ),
                ),
                (
                    'gmail_client_secret',
                    SecretKeySettingsField(
                        required=False,
                        label=_('Gmail OAuth client secret'),
                        widget=SecretKeySettingsWidget(attrs={
                            'data-display-dependency': '#id_email_vendor_2',
                        }),
                    ),
                ),
                (
                    'smtp_host',
                    forms.CharField(
                        label=_('Hostname'),
                        required=False,
                        widget=forms.TextInput(attrs={
                            'placeholder': 'mail.example.org',
                            'data-display-dependency': '#id_email_vendor_1',
                        }),
                    ),
                ),
                (
                    'smtp_port',
                    forms.IntegerField(
                        label=_('Port'),
                        required=False,
                        widget=forms.TextInput(attrs={
                            'placeholder': 'e.g. 587, 465, 25, ...',
                            'data-display-dependency': '#id_email_vendor_1',
                        }),
                    ),
                ),
                (
                    'smtp_username',
                    forms.CharField(
                        label=_('Username'),
                        widget=forms.TextInput(attrs={
                            'placeholder': 'myuser@example.org',
                            'data-display-dependency': '#id_email_vendor_1',
                        }),
                        required=False,
                    ),
                ),
                (
                    'smtp_password',
                    SecretKeySettingsField(
                        label=_('Password'),
                        required=False,
                        widget=SecretKeySettingsWidget(
                            attrs={
                                'autocomplete': 'new-password',  # see https://bugs.chromium.org/p/chromium/issues/detail?id=370363#c7
                                'data-display-dependency': '#id_email_vendor_1',
                            }
                        ),
                    ),
                ),
                (
                    'smtp_use_tls',
                    forms.BooleanField(
                        label=_('Use STARTTLS'),
                        help_text=_('Commonly enabled on port 587.'),
                        required=False,
                        widget=forms.CheckboxInput(attrs={
                            'data-display-dependency': '#id_email_vendor_1',
                        }),
                    ),
                ),
                (
                    'smtp_use_ssl',
                    forms.BooleanField(
                        label=_('Use SSL'),
                        help_text=_('Commonly enabled on port 465.'),
                        required=False,
                        widget=forms.CheckboxInput(attrs={
                            'data-display-dependency': '#id_email_vendor_1',
                        }),
                    ),
                ),
                (
                    'update_check_perform',
                    forms.BooleanField(
                        required=False,
                        label=_('Perform update checks'),
                        help_text=_(
                            'During the update check, eventyay will report an anonymous, unique installation ID, '
                            'the current version of the system and your installed plugins and the number of active and '
                            'inactive events in your installation to servers operated by the eventyay developers. We '
                            'will only store anonymous data, never any IP addresses and we will not know who you are '
                            'or where to find your instance. You can disable this behavior here at any time.'
                        ),
                    ),
                ),
                (
                    'update_check_email',
                    forms.EmailField(
                        required=False,
                        label=_('E-mail notifications'),
                        help_text=_(
                            'We will notify you at this address if we detect that a new update is available. This '
                            'address will not be transmitted to eventyay.com, the emails will be sent by this server '
                            'locally.'
                        ),
                    ),
                ),
                (
                    'telemetry_enabled',
                    forms.BooleanField(
                        required=False,
                        label=_('Enable telemetry'),
                        help_text=_(
                            'Send anonymous usage statistics (bucketed counts, deployment info) to help track '
                            'version adoption and deployment patterns. No personal data is collected. '
                            'Data is sent approximately once per day.'
                        ),
                    ),
                ),
                (
                    'telemetry_endpoint',
                    forms.URLField(
                        required=False,
                        label=_('Telemetry endpoint'),
                        help_text=_('The URL where telemetry data will be sent (Google Apps Script URL).'),
                    ),
                ),
                (
                    'telemetry_api_key',
                    SecretKeySettingsField(
                        required=False,
                        label=_('Telemetry API key'),
                        help_text=_('API key for authenticating with the telemetry receiver.'),
                    ),
                ),
                (
                    'telemetry_contact_email',
                    forms.EmailField(
                        required=False,
                        label=_('Maintainer contact'),
                        help_text=_(
                            'Optional email address included in telemetry data to identify who maintains this instance. '
                            'Only visible to those with access to the telemetry data sheet.'
                        ),
                    ),
                ),
                # Etherpad collaborative notes
                (
                    'etherpad_enabled',
                    forms.BooleanField(
                        label=_('Enable Etherpad integration'),
                        help_text=_(
                            'When enabled, Etherpad collaborative pads can be created for schedule sessions.'
                        ),
                        required=False,
                    ),
                ),
                (
                    'etherpad_base_url',
                    forms.URLField(
                        label=_('Etherpad base URL'),
                        help_text=_('The root URL of your Etherpad instance, e.g. https://pad.example.com/'),
                        required=False,
                        widget=forms.URLInput(attrs={
                            'placeholder': 'https://pad.example.com/',
                            'data-display-dependency': '#id_etherpad_enabled',
                        }),
                    ),
                ),
                (
                    'etherpad_api_key',
                    SecretKeySettingsField(
                        label=_('Etherpad API key'),
                        help_text=_(
                            'Found in APIKEY.txt in your Etherpad installation directory.'
                        ),
                        required=False,
                        widget=SecretKeySettingsWidget(attrs={
                            'data-display-dependency': '#id_etherpad_enabled',
                        }),
                    ),
                ),
                (
                    'etherpad_pad_name_pattern',
                    forms.CharField(
                        label=_('Pad name pattern'),
                        help_text=_(
                            'Pattern used to generate Etherpad pad names. '
                            'Available placeholders: {submission} (session slug/code), {token} (unique random token). '
                            'Default: eventyay-{submission}-{token}'
                        ),
                        initial='eventyay-{submission}-{token}',
                        required=False,
                        widget=forms.TextInput(attrs={
                            'placeholder': 'eventyay-{submission}-{token}',
                            'data-display-dependency': '#id_etherpad_enabled',
                        }),
                    ),
                ),
            ]
        )

        if any(app.endswith('interpretation') or app == 'interpretation' for app in settings.INSTALLED_APPS):
            self.fields['voxbento_base_url'] = forms.URLField(
                label=_('VoxBento Base URL'),
                required=False,
                help_text=_('Base URL of the VoxBento interpretation server (e.g. https://interpretation.eventyay.com).'),
            )
            self.fields['voxbento_client_id'] = forms.CharField(
                label=_('VoxBento Client ID'),
                required=False,
                help_text=_('Client ID for authenticating with VoxBento API.'),
            )
            self.fields['voxbento_client_secret'] = SecretKeySettingsField(
                label=_('VoxBento Client Secret'),
                required=False,
                help_text=_('Client Secret for authenticating with VoxBento API.'),
            )

        # HubSpot
        if 'hubspot_client_id' not in self.fields:
            self.fields['hubspot_client_id'] = forms.CharField(
                label=_('HubSpot Client ID'),
                required=False,
            )
        if 'hubspot_client_secret' not in self.fields:
            self.fields['hubspot_client_secret'] = SecretKeySettingsField(
                label=_('HubSpot Client Secret'),
                required=False,
            )
        if 'hubspot_property_sync_ttl_minutes' not in self.fields:
            self.fields['hubspot_property_sync_ttl_minutes'] = forms.IntegerField(
                label=_('HubSpot Property Sync TTL (minutes)'),
                required=False,
                min_value=0,
                initial=60,
            )

        self.field_groups = [
            ('platform-info', _('Platform info'), [
                PLATFORM_NAME_SETTING,
                PLATFORM_ICON_SETTING,
            ]),
            ('meta-data', _('Meta data'), [
                'seo_homepage_title',
                'seo_homepage_description',
                'seo_og_title',
                'seo_og_description',
                'seo_twitter_title',
                'seo_twitter_description',
                'seo_fallback_text',
                'seo_social_image',
            ]),
            ('event-creation', _('Event Creation'), [
                EVENT_SERIES_CREATION_ENABLED,
                MEETUP_CREATION_ENABLED,
            ]),
            ('organizers', _('Organizers'), [
                'allow_all_users_create_organizer',
                'allow_payment_users_create_organizer',
            ]),
            ('localization', _('Localization'), [
                'region',
            ]),
            ('email', _('Email'), [
                'mail_from', 'email_vendor', 'send_grid_api_key',
                'gmail_client_id', 'gmail_client_secret',
                'smtp_host', 'smtp_port', 'smtp_username', 'smtp_password',
                'smtp_use_tls', 'smtp_use_ssl',
            ]),
            ('update-check', _('Update check'), [
                'update_check_perform',
                'update_check_email',
                'telemetry_enabled',
                'telemetry_endpoint',
                'telemetry_api_key',
                'telemetry_contact_email',
            ]),
            ('maps', _('Maps'), [
                'opencagedata_apikey', 'mapquest_apikey', 'nominatim_geocoding_enabled', 'leaflet_tiles', 'leaflet_tiles_attribution',
            ]),
            ('etherpad', _('Etherpad'), [
                'etherpad_enabled',
                'etherpad_base_url',
                'etherpad_api_key',
                'etherpad_pad_name_pattern',
            ]),
            ('security', _('Security & Anti-Abuse'), [
                'anti_abuse_provider',
                'turnstile_site_key',
                'turnstile_secret_key',
                'turnstile_on_registration',
                'turnstile_login_mode',
                'turnstile_failed_login_threshold',
                'turnstile_on_password_reset',
                'turnstile_on_organizer_create',
                'turnstile_on_contact',
            ]),
            ('voxbento', _('VoxBento'), [
                'voxbento_base_url',
                'voxbento_client_id',
                'voxbento_client_secret',
            ]),
            ('hubspot', _('HubSpot'), [
                'hubspot_client_id',
                'hubspot_client_secret',
                'hubspot_property_sync_ttl_minutes',
            ]),
        ]

        if 'turnstile_site_key' in self.fields:
            self.fields['turnstile_site_key']._required = True
        if 'turnstile_secret_key' in self.fields:
            self.fields['turnstile_secret_key']._required = True

        for name, field in self.fields.items():
            if name == PLATFORM_ICON_SETTING:
                continue
            if isinstance(field.widget, forms.ClearableFileInput):
                field.widget.attrs['data-eventyay-file-wrapper'] = 'disabled'
                field.widget.attrs['data-event-settings-image-tools'] = 'enabled'

    def clean_voxbento_base_url(self):
        url = (self.cleaned_data.get('voxbento_base_url') or '').strip()
        if url:
            if url.endswith('/'):
                url = url[:-1]
            if not url.startswith('http://') and not url.startswith('https://'):
                url = 'https://' + url
        return url

    def clean_etherpad_pad_name_pattern(self):
        pattern = (self.cleaned_data.get('etherpad_pad_name_pattern') or '').strip()
        if pattern and '{submission}' not in pattern and '{token}' not in pattern:
            raise forms.ValidationError(
                _('The pattern must contain {submission} or {token} so each session gets a unique pad.')
            )
        return pattern

    def clean(self):
        data = super().clean()

        # Validate SendGrid token is provided when SendGrid is selected
        if data.get('email_vendor') == 'sendgrid':
            if not data.get('send_grid_api_key'):
                raise forms.ValidationError({'send_grid_api_key': _('This field is required when using SendGrid as email vendor.')})
        if data.get('email_vendor') == 'gmail_api':
            if not (data.get('gmail_client_id') or '').strip():
                raise forms.ValidationError({'gmail_client_id': _('This field is required when using Gmail as email vendor.')})
            secret = data.get('gmail_client_secret')
            has_secret = (
                secret == SECRET_REDACTED
                or bool((secret or '').strip())
                or self.obj.settings.get('gmail_client_secret')
            )
            if not has_secret:
                raise forms.ValidationError({'gmail_client_secret': _('This field is required when using Gmail as email vendor.')})

        if data.get('anti_abuse_provider') == 'turnstile':
            turnstile_errors = {}
            if not (data.get('turnstile_site_key') or '').strip():
                turnstile_errors['turnstile_site_key'] = _(
                    'This field is required when Cloudflare Turnstile is enabled.'
                )
            turnstile_secret = data.get('turnstile_secret_key')
            has_turnstile_secret = (
                turnstile_secret == SECRET_REDACTED
                or bool((turnstile_secret or '').strip())
                or self.obj.settings.get('turnstile_secret_key')
            )
            if not has_turnstile_secret:
                turnstile_errors['turnstile_secret_key'] = _(
                    'This field is required when Cloudflare Turnstile is enabled.'
                )
            if turnstile_errors:
                raise forms.ValidationError(turnstile_errors)

        return data

    def clean_platform_icon(self):
        uploaded = self.cleaned_data.get(PLATFORM_ICON_SETTING)
        if isinstance(uploaded, UploadedFile):
            validate_platform_icon(uploaded)
        return uploaded

    def save(self):
        self.failed_image_uploads = []
        files_to_delete = []
        newly_saved_files = []

        # Persist active platform_name_locales (exact parity with Pages page_locales).
        if PLATFORM_NAME_LOCALES_SETTING in self.cleaned_data:
            submitted_locales = self.cleaned_data.get(PLATFORM_NAME_LOCALES_SETTING) or self._platform_locales
            self.cleaned_data[PLATFORM_NAME_LOCALES_SETTING] = list(submitted_locales)

        # Preserve any stored platform_name translations for locales omitted from this form
        # (including locales disabled in settings.LANGUAGES or added concurrently in another tab).
        if PLATFORM_NAME_SETTING in self.cleaned_data:
            existing_name = self.obj.settings.get(PLATFORM_NAME_SETTING, as_type=LazyI18nString)
            existing_data = existing_name.data if isinstance(existing_name, LazyI18nString) else existing_name
            if isinstance(existing_data, dict):
                rendered_locales = set(self._platform_locales)
                preserved_entries = {
                    k: v for k, v in existing_data.items() if k not in rendered_locales and v
                }
                if preserved_entries:
                    new_name = self.cleaned_data[PLATFORM_NAME_SETTING]
                    if isinstance(new_name, LazyI18nString) and isinstance(new_name.data, dict):
                        merged_data = {**preserved_entries, **new_name.data}
                    elif isinstance(new_name, dict):
                        merged_data = {**preserved_entries, **new_name}
                    elif isinstance(new_name, str) and new_name:
                        merged_data = {**preserved_entries, settings.LANGUAGE_CODE: new_name}
                    else:
                        merged_data = dict(preserved_entries)
                    self.cleaned_data[PLATFORM_NAME_SETTING] = LazyI18nString(merged_data)

        for image_field in ('seo_social_image', PLATFORM_ICON_SETTING):
            current_value = self.obj.settings.get(image_field, as_type=str, default='') or ''
            new_value = self.cleaned_data.get(image_field)

            if isinstance(new_value, UploadedFile):
                clean_name, ext = os.path.splitext(new_value.name or image_field)
                new_filename = self.get_new_filename(clean_name)
                base_path, _ = os.path.splitext(new_filename)
                stored_name = f'{base_path}{ext.lower()}'
                try:
                    stored_path = default_storage.save(stored_name, new_value)
                    self.cleaned_data[image_field] = f'file://{stored_path}'
                    newly_saved_files.append(stored_path)
                    current_file = get_file_url_path(current_value)
                    if current_file:
                        files_to_delete.append(current_file)
                except OSError:
                    logger.exception('Could not store original image for %s', image_field)
                    self.cleaned_data[image_field] = current_value
                    self.failed_image_uploads.append(image_field)
            elif new_value is False:
                current_file = get_file_url_path(current_value)
                if current_file:
                    files_to_delete.append(current_file)
                self.cleaned_data[image_field] = None if image_field == PLATFORM_ICON_SETTING else ''

        saved = False
        try:
            with transaction.atomic():
                result = super().save()
            saved = True
        finally:
            if not saved:
                self.obj.settings.flush()
                for stored_path in newly_saved_files:
                    try:
                        default_storage.delete(stored_path)
                    except OSError:
                        logger.exception('Could not clean up newly uploaded image %s', stored_path)

        for old_path in files_to_delete:
            try:
                default_storage.delete(old_path)
            except OSError:
                logger.exception('Could not delete replaced image %s', old_path)

        return result


class GlobalTicketingSettingsForm(SettingsForm):
    ticketing_retention_manual_min_days = forms.IntegerField(
        label=_('Minimum days after the event before manual anonymization'), min_value=0
    )
    ticketing_retention_periods = forms.CharField(
        label=_('Retention periods offered to organizers'),
        help_text=_('Enter a comma-separated list of days after the event.'),
    )
    ticketing_retention_warning_days = forms.IntegerField(
        label=_('First reminder (days before anonymization)'), min_value=1
    )
    ticketing_retention_allow_trash = forms.BooleanField(
        label=_('Keep original data in trash before permanent deletion'), required=False
    )
    ticketing_retention_trash_days = forms.IntegerField(label=_('Days to keep original data in trash'), min_value=1)
    ticketing_retention_postpone_cap_days = forms.IntegerField(
        label=_('Maximum postponement in days'), min_value=0, required=False,
        help_text=_('Leave blank for no cap. Enter zero to disable postponement.'),
    )

    def _setting_default(self):
        global_settings = self.obj.settings
        if global_settings.get('reservation_time') is None or global_settings.get('reservation_time') == '':
            global_settings.set('reservation_time', 30)
        if global_settings.get('max_products_per_order') is None or global_settings.get('max_products_per_order') == '':
            global_settings.set('max_products_per_order', 0)

    def __init__(self, *args, **kwargs):
        self.obj = GlobalSettingsObject()
        self._setting_default()
        super().__init__(*args, obj=self.obj, **kwargs)
        self.initial['ticketing_retention_periods'] = ', '.join(map(str, self.initial['ticketing_retention_periods']))

        self.fields = OrderedDict(
            list(self.fields.items())
            + [
                # Cart
                (
                    'reservation_time',
                    forms.IntegerField(
                        label=_('Reservation period'),
                        help_text=_("The number of minutes the items in a user's cart are reserved for this user."),
                        min_value=0,
                        required=True,
                    ),
                ),
                (
                    'max_products_per_order',
                    forms.IntegerField(
                        label=_('Maximum number of items per order'),
                        help_text=_('Add-on products will be excluded from the count. Set to 0 for unlimited.'),
                        min_value=0,
                        required=True,
                    ),
                ),
            ]
        )

        responses = register_global_settings.send(self)
        payment_gateway_fields = []
        for r, response in sorted(responses, key=lambda r: str(r[0])):
            for key, value in response.items():
                if key.startswith('payment_'):
                    if key not in self.fields:
                        self.fields[key] = value
                    if key not in payment_gateway_fields:
                        payment_gateway_fields.append(key)

        self.field_groups = [
            ('payment-gateways', _('Payment Gateways'), payment_gateway_fields),
            ('cart', _('Cart'), [
                'reservation_time',
                'max_products_per_order',
            ]),
        ]

    def clean_ticketing_retention_periods(self) -> list[int]:
        parts = [part.strip() for part in self.cleaned_data['ticketing_retention_periods'].split(',')]
        field = forms.IntegerField(min_value=1)
        return sorted({field.clean(part) for part in parts})


class SSOConfigForm(SettingsForm):
    redirect_url = forms.URLField(
        required=True,
        label=_('Redirect URL'),
        help_text=_('e.g. {sample}').format(sample='https://app-test.eventyay.com/talk/oauth2/callback/'),
    )

    def __init__(self, *args, **kwargs):
        self.obj = GlobalSettingsObject()
        super().__init__(*args, obj=self.obj, **kwargs)


class StripeKeyValidator:
    """
    Validates that a given Stripe key starts with the expected prefix(es).

    This validator ensures that Stripe API keys conform to the expected format
    by checking their prefixes. It supports both single prefix validation and
    multiple prefix validation.
    """

    def __init__(self, prefix: Union[str, List[str]]) -> None:
        if not prefix:
            raise ValueError('Prefix cannot be empty')

        if isinstance(prefix, list):
            if not all(isinstance(p, str) and p for p in prefix):
                raise ValueError('All prefixes must be non-empty strings')
            self._prefixes = prefix
        elif isinstance(prefix, str):
            if not prefix.strip():
                raise ValueError('Prefix cannot be whitespace')
            self._prefixes = [prefix]

    def __call__(self, value: str) -> None:
        if not value:
            raise forms.ValidationError(_('The Stripe key cannot be empty.'), code='invalid-stripe-key')

        if not any(value.startswith(p) for p in self._prefixes):
            if len(self._prefixes) == 1:
                message = _('The provided key does not look valid. It should start with "%(prefix)s".')
                params = {'value': value, 'prefix': self._prefixes[0]}
            else:
                message = _('The provided key does not look valid. It should start with one of: %(prefixes)s')
                params = {
                    'value': value,
                    'prefixes': ', '.join(f'"{p}"' for p in self._prefixes),
                }

            raise forms.ValidationError(message, code='invalid-stripe-key', params=params)


class PrivacySettingsForm(SettingsForm):
    """
    Privacy & Compliance configuration.

    The consent provider is a single choice rather than independent switches,
    which is what keeps the built-in Klaro banner and an external CMP from ever
    running at the same time (issue #5414, section 9).
    """

    auto_fields = [
        'privacy_cmp_provider_name',
        'privacy_cmp_script_url',
        'privacy_policy_url',
        'privacy_cookie_policy_url',
        'privacy_category_functional_enabled',
        'privacy_category_analytics_enabled',
        'privacy_category_marketing_enabled',
        'privacy_category_embed_enabled',
    ]

    def __init__(self, *args, **kwargs):
        """__init__ method."""
        self.obj = GlobalSettingsObject()
        super().__init__(*args, obj=self.obj, **kwargs)

        self.fields['privacy_consent_provider'] = forms.ChoiceField(
            label=_('Consent provider'),
            choices=ConsentProvider.choices,
            required=True,
            help_text=_(
                'Existing deployments stay on "Disabled" until an administrator turns consent on.'
            ),
        )

    def clean(self):
        """clean method."""
        data = super().clean()
        provider = data.get('privacy_consent_provider')

        if provider == ConsentProvider.EXTERNAL and not data.get('privacy_cmp_script_url'):
            raise ValidationError(
                {'privacy_cmp_script_url': _('An external CMP needs a script URL to load.')}
            )

        # A banner that points at a missing policy page is worse than no banner,
        # so refuse the combination instead of silently rendering a dead link.
        if provider == ConsentProvider.KLARO and not data.get('privacy_cookie_policy_url'):
            raise ValidationError(
                {'privacy_cookie_policy_url': _('Publish a Cookie Policy before enabling the banner.')}
            )

        # GDPR/ePrivacy require the banner to link to the overarching Privacy
        # Policy as well as the Cookie Policy, so enforce both the same way.
        if provider == ConsentProvider.KLARO and not data.get('privacy_policy_url'):
            raise ValidationError(
                {'privacy_policy_url': _('Publish a Privacy Policy before enabling the banner.')}
            )

        return data
