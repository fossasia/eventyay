import json
from urllib.parse import quote, urlsplit

from django import forms
from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.http import JsonResponse
from django.urls import reverse
from django.utils.translation import get_language, gettext_lazy as _
from django.views import View
from django.views.generic import FormView

from eventyay.base.models.privacy import (
    ConsentCategory,
    ConsentProvider,
    ConsentRecord,
    ThirdPartyService,
    build_klaro_cookie_value,
    enabled_consent_categories,
)
from eventyay.base.settings import GlobalSettingsObject
from eventyay.base.templatetags.privacy_consent import public_http_url

from .common import AccountMenuMixIn


def _sanitize_source_page(raw_value):
    """Strip query strings and fragments so tokens/PII never enter ConsentRecord."""
    if not isinstance(raw_value, str):
        return ''
    path = urlsplit(raw_value.strip()).path or ''
    return path[:255]


def _normalize_categories(raw_categories, enabled_optional):
    """
    Build a sanitized category map containing ``necessary=True`` and booleans
    only for optional categories currently enabled by the administrator.
    """
    normalized = {ConsentCategory.NECESSARY.value: True}
    for cat in enabled_optional:
        normalized[cat] = bool(raw_categories.get(cat, False))
    return normalized


class PrivacyPreferencesForm(forms.Form):
    """Form allowing authenticated users to toggle enabled optional consent categories."""

    def __init__(self, *args, enabled_categories=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.enabled_categories = list(enabled_categories or [])
        label_map = dict(ConsentCategory.choices)
        for cat in self.enabled_categories:
            self.fields[f'category_{cat}'] = forms.BooleanField(
                required=False,
                label=label_map.get(cat, cat),
            )

    def cleaned_category_map(self):
        return {
            cat: bool(self.cleaned_data.get(f'category_{cat}', False))
            for cat in self.enabled_categories
        }


class ConsentPreferencesAPIView(LoginRequiredMixin, View):
    """
    JSON endpoint syncing an authenticated user's consent decisions.

    Anonymous visitors are rejected by ``LoginRequiredMixin``; their consent
    remains solely in the ``eventyay_consent`` Klaro cookie.
    """

    def handle_no_permission(self):
        return JsonResponse({'error': 'authentication_required'}, status=401)

    def get(self, request, *args, **kwargs):
        gs = GlobalSettingsObject()
        settings = gs.settings
        latest = ConsentRecord.latest_for_user(request.user)
        return JsonResponse(
            {
                'provider': settings.get('privacy_consent_provider') or ConsentProvider.DISABLED,
                'consent_version': settings.get('privacy_consent_version') or '1',
                'policy_version': settings.get('privacy_policy_version') or '1',
                'enabled_categories': enabled_consent_categories(settings),
                'record': latest.serialize_public() if latest else None,
            }
        )

    def post(self, request, *args, **kwargs):
        gs = GlobalSettingsObject()
        settings = gs.settings
        provider = settings.get('privacy_consent_provider') or ConsentProvider.DISABLED
        if provider != ConsentProvider.KLARO:
            return JsonResponse({'error': 'klaro_not_active'}, status=400)

        try:
            payload = json.loads(request.body.decode('utf-8')) if request.body else {}
        except (UnicodeDecodeError, ValueError):
            return JsonResponse({'error': 'invalid_json'}, status=400)

        if not isinstance(payload, dict):
            return JsonResponse({'error': 'invalid_payload'}, status=400)

        raw_categories = payload.get('categories')
        if not isinstance(raw_categories, dict):
            return JsonResponse({'error': 'categories_must_be_object'}, status=400)

        enabled_optional = enabled_consent_categories(settings)
        normalized = _normalize_categories(raw_categories, enabled_optional)
        locale = (get_language() or 'en')[:16]
        source_page = _sanitize_source_page(payload.get('source_page'))

        record = ConsentRecord.objects.create(
            user=request.user,
            categories=normalized,
            consent_version=str(settings.get('privacy_consent_version') or '1')[:50],
            policy_version=str(settings.get('privacy_policy_version') or '1')[:50],
            locale=locale,
            source_page=source_page,
        )
        return JsonResponse({'record': record.serialize_public()}, status=201)


class PrivacySettingsAccountView(AccountMenuMixIn, LoginRequiredMixin, FormView):
    """Dedicated Account Settings → Privacy & Cookies page for logged-in users."""

    template_name = 'eventyay_common/account/privacy-settings.html'
    form_class = PrivacyPreferencesForm

    def _get_settings(self):
        return GlobalSettingsObject().settings

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        settings = self._get_settings()
        enabled_optional = enabled_consent_categories(settings)
        kwargs['enabled_categories'] = enabled_optional
        latest = ConsentRecord.latest_for_user(self.request.user)
        if latest and isinstance(latest.categories, dict):
            kwargs['initial'] = {
                f'category_{cat}': bool(latest.categories.get(cat, False))
                for cat in enabled_optional
            }
        return kwargs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        settings = self._get_settings()
        provider = settings.get('privacy_consent_provider') or ConsentProvider.DISABLED
        enabled_optional = enabled_consent_categories(settings)
        services_by_cat = {}
        for service in ThirdPartyService.objects.filter(enabled=True).order_by('title'):
            services_by_cat.setdefault(service.category, []).append(service)

        label_map = dict(ConsentCategory.choices)
        context.update(
            {
                'provider': provider,
                'klaro_active': provider == ConsentProvider.KLARO,
                'necessary_services': services_by_cat.get(ConsentCategory.NECESSARY.value, []),
                'category_rows': [
                    {
                        'key': cat,
                        'label': label_map.get(cat, cat),
                        'field': context['form'][f'category_{cat}'],
                        'services': services_by_cat.get(cat, []),
                    }
                    for cat in enabled_optional
                ],
                'privacy_policy_url': public_http_url(settings.get('privacy_policy_url')),
                'cookie_policy_url': public_http_url(settings.get('privacy_cookie_policy_url')),
                'terms_url': public_http_url(settings.get('privacy_terms_url')),
                'consent_history': ConsentRecord.objects.filter(user=self.request.user)[:20],
            }
        )
        return context

    def form_valid(self, form):
        settings = self._get_settings()
        provider = settings.get('privacy_consent_provider') or ConsentProvider.DISABLED
        if provider != ConsentProvider.KLARO:
            messages.warning(self.request, _('Built-in cookie consent is not currently enabled.'))
            return super().form_valid(form)

        enabled_optional = enabled_consent_categories(settings)
        normalized = _normalize_categories(form.cleaned_category_map(), enabled_optional)
        ConsentRecord.objects.create(
            user=self.request.user,
            categories=normalized,
            consent_version=str(settings.get('privacy_consent_version') or '1')[:50],
            policy_version=str(settings.get('privacy_policy_version') or '1')[:50],
            locale=(get_language() or 'en')[:16],
            source_page=_sanitize_source_page(self.request.path),
        )
        messages.success(self.request, _('Your privacy preferences have been saved.'))
        response = super().form_valid(form)
        response.set_cookie(
            'eventyay_consent',
            quote(build_klaro_cookie_value(normalized, settings), safe=''),
            max_age=60 * 60 * 24 * 365,
            samesite='Lax',
            httponly=False,
        )
        return response

    def get_success_url(self):
        return reverse('eventyay_common:account.privacy')
