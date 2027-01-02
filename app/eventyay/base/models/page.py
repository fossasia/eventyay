from django.db import models
from django.urls import reverse
from django.utils.translation import gettext_lazy as _
from i18nfield.fields import I18nCharField, I18nTextField

from eventyay.base.models import LoggedModel


class LegalPageRole(models.TextChoices):
    """Canonical legal page roles tracked in Privacy & Compliance."""

    NONE = '', _('Not a legal page')
    PRIVACY_POLICY = 'privacy', _('Privacy Policy')
    COOKIE_POLICY = 'cookies', _('Cookie Policy')
    TERMS = 'terms', _('Terms of Service')
    SUBPROCESSORS = 'subprocessors', _('Subprocessor List')
    IMPRINT = 'imprint', _('Imprint / Legal Notice')


LEGAL_ROLE_SETTING_FALLBACKS = {
    LegalPageRole.PRIVACY_POLICY.value: 'privacy_policy_url',
    LegalPageRole.COOKIE_POLICY.value: 'privacy_cookie_policy_url',
    LegalPageRole.TERMS.value: 'privacy_terms_url',
}


class Page(LoggedModel):
    title = I18nCharField(verbose_name=_('Page title'))
    slug = models.SlugField(
        max_length=150,
        db_index=True,
        verbose_name=_('URL form'),
        help_text=_(
            'This will be used to generate the URL of the page. Please only use latin letters, '
            'numbers, dots and dashes. You cannot change this afterwards.'
        ),
    )
    link_on_website_start_page = models.BooleanField(
        default=False, verbose_name=_('Show link on the website start page')
    )
    link_in_system = models.BooleanField(
        default=True,
        verbose_name=_('Show in header and footer on system pages'),
    )
    link_in_header = models.BooleanField(default=False, verbose_name=_('Show in header menu on all pages'))
    link_in_footer = models.BooleanField(default=False, verbose_name=_('Show in website footer menu on all pages'))
    confirmation_required = models.BooleanField(
        default=False,
        verbose_name=_(
            'Require the user to acknowledge this page before the sign up is created (e.g. for terms of service).'
        ),
    )
    text = I18nTextField(verbose_name=_('Page content'))
    legal_role = models.CharField(
        max_length=32,
        choices=LegalPageRole.choices,
        default=LegalPageRole.NONE,
        blank=True,
        db_index=True,
        verbose_name=_('Legal page role'),
    )
    version = models.CharField(
        max_length=50,
        blank=True,
        default='1',
        verbose_name=_('Version'),
    )
    is_published = models.BooleanField(
        default=True,
        verbose_name=_('Published'),
    )
    updated_at = models.DateTimeField(
        auto_now=True,
        verbose_name=_('Last updated'),
    )


def resolve_legal_page_status(role, settings):
    """
    Resolve legal page state in precedence order:
    1. Published ``Page`` assigned to ``role``
    2. Existing default-page content in GlobalSettings (``privacy`` / ``terms``)
    3. Configured fallback external URL setting
    """
    page = Page.objects.filter(legal_role=role).order_by('-updated_at', '-id').first()
    if page is not None:
        return {
            'role': role,
            'source': 'page',
            'source_label': _('Page'),
            'status': 'published' if page.is_published else 'draft',
            'url': reverse('page', kwargs={'slug': page.slug}),
            'page': page,
            'version': page.version or '1',
            'updated_at': page.updated_at,
        }

    # Bridge existing Eventyay DEFAULT_PAGE_SLUGS content stored in GlobalSettings.
    if role in (LegalPageRole.PRIVACY_POLICY.value, LegalPageRole.TERMS.value):
        setting_val = settings.get(f'footer_page_{role}_text')
        if setting_val and str(setting_val).strip():
            return {
                'role': role,
                'source': 'default_page',
                'source_label': _('Default page'),
                'status': 'published',
                'url': reverse('page', kwargs={'slug': role}),
                'page': None,
                'version': settings.get('privacy_policy_version') or '1',
                'updated_at': None,
            }

    fallback_key = LEGAL_ROLE_SETTING_FALLBACKS.get(role)
    if fallback_key:
        fallback_url = (settings.get(fallback_key) or '').strip()
        if fallback_url:
            return {
                'role': role,
                'source': 'external_url',
                'source_label': _('External URL'),
                'status': 'published',
                'url': fallback_url,
                'page': None,
                'version': settings.get('privacy_policy_version') or '1',
                'updated_at': None,
            }

    return {
        'role': role,
        'source': 'missing',
        'source_label': _('Missing'),
        'status': 'missing',
        'url': '',
        'page': None,
        'version': '',
        'updated_at': None,
    }
