import json
import re
import uuid
from urllib.parse import unquote

from django.core.exceptions import ValidationError
from django.core.validators import URLValidator
from django.db import models
from django.db.models import Q
from django.utils.translation import gettext_lazy as _


class ConsentCategory(models.TextChoices):
    """
    Consent categories offered by the built-in consent manager.

    ``NECESSARY`` is special: services in this category are always active and
    cannot be switched off by the visitor, so it must never be rendered as an
    opt-in toggle.
    """

    NECESSARY = 'necessary', _('Strictly necessary')
    FUNCTIONAL = 'functional', _('Functional')
    ANALYTICS = 'analytics', _('Analytics')
    MARKETING = 'marketing', _('Marketing')
    EMBED = 'embed', _('Embedded content')

    @classmethod
    def optional(cls):
        """Categories the visitor may accept or reject."""
        return [c for c in cls if c != cls.NECESSARY]


def enabled_consent_categories(settings):
    """
    Optional categories an administrator has switched on.

    Shared by the frontend config builder and the admin overview so both agree
    on which categories are actually live.
    """
    return [
        category.value
        for category in ConsentCategory.optional()
        if settings.get(f'privacy_category_{category.value}_enabled', as_type=bool)
    ]


def published_services(settings):
    """
    Services that are published in the Klaro configuration.

    Only these can ever be consented to: strictly necessary services, plus
    enabled services whose category an administrator has switched on. Anything
    gated on consent must check against this set, otherwise it waits on a
    service Klaro does not know about and stays blocked forever.
    """
    return ThirdPartyService.objects.filter(enabled=True).filter(
        Q(category=ConsentCategory.NECESSARY) | Q(category__in=enabled_consent_categories(settings))
    )


class ConsentProvider(models.TextChoices):
    """ConsentProvider class implementation."""
    DISABLED = 'disabled', _('Disabled')
    KLARO = 'klaro', _('Built-in Eventyay consent using Klaro')
    EXTERNAL = 'external', _('External CMP script')


class DPAStatus(models.TextChoices):
    """Data Processing Agreement status for a third-party service."""
    UNKNOWN = 'unknown', _('Unknown / Not reviewed')
    SIGNED = 'signed', _('Signed')
    PENDING = 'pending', _('Pending')
    NOT_REQUIRED = 'not_required', _('Not required')


def validate_cookie_names(value):
    """
    Validate newline-separated cookie names or ``^``-prefixed regex patterns.
    """
    if not value:
        return
    for lineno, raw_line in enumerate(value.splitlines(), start=1):
        entry = raw_line.strip()
        if not entry:
            continue
        if entry.startswith('^'):
            try:
                re.compile(entry)
            except re.error as exc:
                raise ValidationError(
                    _('Line %(line)d has an invalid regular expression: %(error)s'),
                    params={'line': lineno, 'error': exc},
                )


SERVICE_PRESETS = [
    {
        'name': 'cloudflare',
        'title': 'Cloudflare',
        'provider': 'Cloudflare, Inc.',
        'category': ConsentCategory.NECESSARY.value,
        'purpose': _('CDN, DNS, and DDoS protection.'),
        'cookie_names': '__cf_bm\n_cfuvid',
        'privacy_policy_url': 'https://www.cloudflare.com/privacypolicy/',
        'data_processed': _('IP address, request metadata, security tokens'),
        'country_region': 'United States / Global',
    },
    {
        'name': 'cloudflare-turnstile',
        'title': 'Cloudflare Turnstile',
        'provider': 'Cloudflare, Inc.',
        'category': ConsentCategory.NECESSARY.value,
        'purpose': _('Bot protection on authentication and public forms.'),
        'cookie_names': '',
        'privacy_policy_url': 'https://www.cloudflare.com/privacypolicy/',
        'data_processed': _('Browser signals, challenge token'),
        'country_region': 'United States / Global',
    },
    {
        'name': 'stripe',
        'title': 'Stripe',
        'provider': 'Stripe, Inc.',
        'category': ConsentCategory.NECESSARY.value,
        'purpose': _('Payment processing and fraud prevention.'),
        'cookie_names': '__stripe_mid\n__stripe_sid',
        'privacy_policy_url': 'https://stripe.com/privacy',
        'data_processed': _('Payment details, billing address, device metadata'),
        'country_region': 'United States / EU',
    },
    {
        'name': 'paypal',
        'title': 'PayPal',
        'provider': 'PayPal Holdings, Inc.',
        'category': ConsentCategory.NECESSARY.value,
        'purpose': _('Payment processing.'),
        'cookie_names': '',
        'privacy_policy_url': 'https://www.paypal.com/webapps/mpp/ua/privacy-full',
        'data_processed': _('Payment details, transaction metadata'),
        'country_region': 'United States / Global',
    },
    {
        'name': 'google-analytics',
        'title': 'Google Analytics',
        'provider': 'Google LLC',
        'category': ConsentCategory.ANALYTICS.value,
        'purpose': _('Usage statistics and traffic analysis.'),
        'cookie_names': '_ga\n^_ga_',
        'privacy_policy_url': 'https://policies.google.com/privacy',
        'data_processed': _('Page views, device/browser info, anonymized IP'),
        'country_region': 'United States / EU',
    },
    {
        'name': 'meta-pixel',
        'title': 'Meta Pixel',
        'provider': 'Meta Platforms, Inc.',
        'category': ConsentCategory.MARKETING.value,
        'purpose': _('Conversion tracking and advertising measurement.'),
        'cookie_names': '_fbp\n_fbc',
        'privacy_policy_url': 'https://www.facebook.com/privacy/policy/',
        'data_processed': _('Page views, interaction events, browser metadata'),
        'country_region': 'United States / Global',
    },
    {
        'name': 'hubspot',
        'title': 'HubSpot',
        'provider': 'HubSpot, Inc.',
        'category': ConsentCategory.MARKETING.value,
        'purpose': _('CRM, marketing automation, and analytics.'),
        'cookie_names': '__hstc\nhubspotutk\n__hssc\n__hssrc',
        'privacy_policy_url': 'https://legal.hubspot.com/privacy-policy',
        'data_processed': _('Visitor ID, page views, form submissions'),
        'country_region': 'United States / EU',
    },
    {
        'name': 'youtube',
        'title': 'YouTube',
        'provider': 'Google LLC',
        'category': ConsentCategory.EMBED.value,
        'purpose': _('Embedded video playback and livestreams.'),
        'cookie_names': 'YSC\nVISITOR_INFO1_LIVE',
        'privacy_policy_url': 'https://policies.google.com/privacy',
        'data_processed': _('IP address, video playback events'),
        'country_region': 'United States / Global',
    },
    {
        'name': 'jitsi',
        'title': 'Jitsi Meet',
        'provider': 'Jitsi',
        'category': ConsentCategory.EMBED.value,
        'purpose': _('Embedded video conferencing rooms.'),
        'cookie_names': '',
        'privacy_policy_url': '',
        'data_processed': _('Audio/video streams, participant display name'),
        'country_region': 'Self-hosted / Configurable',
    },
    {
        'name': 'bbb',
        'title': 'BigBlueButton',
        'provider': 'BigBlueButton',
        'category': ConsentCategory.EMBED.value,
        'purpose': _('Embedded virtual classrooms and webinars.'),
        'cookie_names': '',
        'privacy_policy_url': '',
        'data_processed': _('Audio/video streams, participant metadata'),
        'country_region': 'Self-hosted / Configurable',
    },
    {
        'name': 'janus',
        'title': 'Janus WebRTC',
        'provider': 'Meetecho',
        'category': ConsentCategory.EMBED.value,
        'purpose': _('WebRTC media gateway for live sessions.'),
        'cookie_names': '',
        'privacy_policy_url': '',
        'data_processed': _('WebRTC media streams, ICE metadata'),
        'country_region': 'Self-hosted / Configurable',
    },
    {
        'name': 'email-provider',
        'title': 'Email provider',
        'provider': '',
        'category': ConsentCategory.NECESSARY.value,
        'purpose': _('Transactional emails such as tickets, confirmations, and password resets.'),
        'cookie_names': '',
        'privacy_policy_url': '',
        'data_processed': _('Recipient email address, message content'),
        'country_region': 'Configurable',
    },
    {
        'name': 'storage-provider',
        'title': 'Storage provider',
        'provider': '',
        'category': ConsentCategory.NECESSARY.value,
        'purpose': _('Object storage for uploaded assets, badges, and invoices.'),
        'cookie_names': '',
        'privacy_policy_url': '',
        'data_processed': _('Uploaded files and access metadata'),
        'country_region': 'Configurable',
    },
]


class ThirdPartyService(models.Model):
    """
    Admin-managed registry of third-party services and the consent category
    each one belongs to.

    The registry is what the Klaro configuration is built from. Registering a
    service lists it in the consent modal and lets Klaro clear its cookies when
    consent is declined or withdrawn. It does not block anything on its own:
    only content rendered through a consent-gated tag such as
    ``{% consent_embed %}`` is held back until the visitor consents.
    """

    name = models.SlugField(
        max_length=100,
        unique=True,
        verbose_name=_('Service identifier'),
        help_text=_(
            'Short machine name, e.g. "google-analytics". Consent-gated embeds refer to the service by this name.'
        ),
    )
    title = models.CharField(max_length=200, verbose_name=_('Display name'))
    provider = models.CharField(max_length=200, blank=True, verbose_name=_('Provider'))
    purpose = models.TextField(blank=True, verbose_name=_('Description / purpose'))
    category = models.CharField(
        max_length=20,
        choices=ConsentCategory.choices,
        blank=True,
        default='',
        verbose_name=_('Consent category'),
    )
    enabled = models.BooleanField(default=True, verbose_name=_('Enabled'))
    privacy_policy_url = models.CharField(
        max_length=500,
        blank=True,
        validators=[URLValidator()],
        verbose_name=_('Privacy policy URL'),
    )
    cookie_names = models.TextField(
        blank=True,
        validators=[validate_cookie_names],
        verbose_name=_('Cookie names'),
        help_text=_(
            'One cookie name per line, matched exactly. For services that set '
            'dynamic cookies, start the line with ^ to use a regular expression, '
            'e.g. ^_ga_ for Google Analytics; otherwise those cookies are not '
            'cleared when consent is withdrawn.'
        ),
    )
    script_source = models.CharField(
        max_length=500,
        blank=True,
        default='',
        verbose_name=_('Script source / identifier'),
        help_text=_('Optional script URL or identifier associated with this service.'),
    )
    data_processed = models.TextField(
        blank=True,
        default='',
        verbose_name=_('Data processed'),
    )
    country_region = models.CharField(
        max_length=120,
        blank=True,
        default='',
        verbose_name=_('Country / region'),
    )
    dpa_status = models.CharField(
        max_length=20,
        choices=DPAStatus.choices,
        default=DPAStatus.UNKNOWN,
        verbose_name=_('DPA status'),
    )

    class Meta:
        """Meta class implementation."""
        ordering = ('category', 'title')
        verbose_name = _('Third-party service')
        verbose_name_plural = _('Third-party services')

    def __str__(self):
        """__str__ method."""
        return self.title

    @property
    def required(self):
        """required method."""
        return self.category == ConsentCategory.NECESSARY

    @property
    def cookie_name_list(self):
        """``cookie_names`` as a list, one entry per non-empty line."""
        return [line.strip() for line in self.cookie_names.splitlines() if line.strip()]

    def serialize_public(self):
        """Shape expected by the Klaro ``services`` config array."""
        return {
            'name': self.name,
            'title': str(self.title),
            'purposes': [self.category],
            'required': self.required,
            'default': self.required,
            'description': str(self.purpose),
            # Klaro clears these when the visitor declines or withdraws consent.
            'cookies': self.cookie_name_list,
        }


class ConsentRecord(models.Model):
    """
    Server-side audit record of an authenticated user's consent decision.

    Anonymous visitors' decisions remain solely in the ``eventyay_consent``
    Klaro cookie so the platform does not store anonymous visitor IDs or
    unnecessary personal data server-side.
    """

    consent_id = models.UUIDField(
        default=uuid.uuid4,
        unique=True,
        editable=False,
        db_index=True,
        verbose_name=_('Consent ID'),
    )
    user = models.ForeignKey(
        'User',
        on_delete=models.CASCADE,
        related_name='consent_records',
        verbose_name=_('User'),
    )
    categories = models.JSONField(
        default=dict,
        verbose_name=_('Consent categories'),
    )
    timestamp = models.DateTimeField(
        auto_now_add=True,
        db_index=True,
        verbose_name=_('Consent timestamp'),
    )
    consent_version = models.CharField(
        max_length=50,
        default='1',
        verbose_name=_('Consent version'),
    )
    policy_version = models.CharField(
        max_length=50,
        blank=True,
        default='',
        verbose_name=_('Policy version'),
    )
    locale = models.CharField(
        max_length=16,
        default='en',
        verbose_name=_('Locale'),
    )
    source_page = models.CharField(
        max_length=255,
        blank=True,
        default='',
        verbose_name=_('Source page'),
    )

    class Meta:
        ordering = ('-timestamp', '-id')
        indexes = [
            models.Index(fields=('user', '-timestamp'), name='base_consen_user_id_ts_idx'),
        ]
        verbose_name = _('Consent record')
        verbose_name_plural = _('Consent records')

    def __str__(self):
        return f'{self.consent_id} ({self.user_id})'

    @classmethod
    def latest_for_user(cls, user):
        """Return the newest consent record for ``user``, or ``None``."""
        if not user or not getattr(user, 'is_authenticated', False):
            return None
        return cls.objects.filter(user=user).order_by('-timestamp', '-id').first()

    def granted_categories(self):
        """Return sorted category slugs granted by this record (always includes ``necessary``)."""
        granted = {ConsentCategory.NECESSARY.value}
        if isinstance(self.categories, dict):
            for key, value in self.categories.items():
                if value is True:
                    granted.add(key)
        return sorted(granted)

    def serialize_public(self):
        """Serialize safe metadata for API responses and frontend sync."""
        return {
            'consent_id': str(self.consent_id),
            'categories': dict(self.categories or {}),
            'timestamp': self.timestamp.isoformat(),
            'consent_version': self.consent_version,
            'policy_version': self.policy_version,
            'locale': self.locale,
            'source_page': self.source_page,
        }


def build_klaro_cookie_value(categories, settings):
    """
    Build the JSON payload Klaro expects in the ``eventyay_consent`` cookie.
    """
    payload = {}
    for service in published_services(settings):
        if service.required:
            payload[service.name] = True
        else:
            payload[service.name] = bool(categories.get(service.category, False))
    return json.dumps(payload, separators=(',', ':'))


def has_consent(request_or_user, target):
    """
    Check whether consent has been granted for a category slug or service name.

    ``target`` may be a ``ConsentCategory`` value (e.g. ``'analytics'``) or a
    registered ``ThirdPartyService.name`` (e.g. ``'google-analytics'``).
    Returns ``True`` when the consent provider is disabled, or when the target
    belongs to ``ConsentCategory.NECESSARY``.
    """
    from eventyay.base.settings import GlobalSettingsObject

    gs = GlobalSettingsObject()
    settings = gs.settings
    provider = settings.get('privacy_consent_provider') or ConsentProvider.DISABLED
    if provider != ConsentProvider.KLARO:
        return True

    category = target
    service_name = None
    valid_categories = {c.value for c in ConsentCategory}
    if target not in valid_categories:
        service = ThirdPartyService.objects.filter(name=target).only('name', 'category').first()
        if not service:
            return True
        service_name = service.name
        category = service.category

    if category == ConsentCategory.NECESSARY.value:
        return True

    user = getattr(request_or_user, 'user', request_or_user)
    if user and getattr(user, 'is_authenticated', False):
        latest = ConsentRecord.latest_for_user(user)
        if latest is not None and isinstance(latest.categories, dict):
            return bool(latest.categories.get(category, False))

    cookies = getattr(request_or_user, 'COOKIES', None)
    if cookies:
        raw_cookie = cookies.get('eventyay_consent')
        if raw_cookie:
            try:
                parsed = json.loads(unquote(raw_cookie))
            except (TypeError, ValueError):
                parsed = None
            if isinstance(parsed, dict):
                if service_name and service_name in parsed:
                    return bool(parsed[service_name])
                if category in parsed:
                    return bool(parsed[category])

    return False
