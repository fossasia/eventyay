from django import forms
from django.core.exceptions import ValidationError
from django.utils.translation import gettext_lazy as _

from eventyay.base.forms import SettingsForm
from eventyay.base.models.page import LegalPageRole, Page
from eventyay.base.models.privacy import (
    ConsentProvider,
    ThirdPartyService,
    validate_cookie_names,
)
from eventyay.base.settings import GlobalSettingsObject


class PrivacyCookieConsentForm(SettingsForm):
    """Settings form for the Consent Provider & Cookie Consent categories tab."""

    auto_fields = [
        'privacy_category_functional_enabled',
        'privacy_category_analytics_enabled',
        'privacy_category_marketing_enabled',
        'privacy_category_embed_enabled',
        'privacy_consent_version',
        'privacy_policy_version',
    ]

    def __init__(self, *args, **kwargs):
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
        data = super().clean()
        provider = data.get('privacy_consent_provider')

        if provider == ConsentProvider.EXTERNAL and not self.obj.settings.get('privacy_cmp_script_url'):
            raise ValidationError(
                {
                    'privacy_consent_provider': _(
                        'Configure an external CMP script URL in the External CMP tab before activating it.'
                    )
                }
            )

        if provider == ConsentProvider.KLARO:
            from eventyay.base.models.page import resolve_legal_page_status

            privacy_status = resolve_legal_page_status(LegalPageRole.PRIVACY_POLICY.value, self.obj.settings)
            cookie_status = resolve_legal_page_status(LegalPageRole.COOKIE_POLICY.value, self.obj.settings)
            if privacy_status['status'] != 'published':
                raise ValidationError(
                    {
                        'privacy_consent_provider': _(
                            'Publish a Privacy Policy before enabling the built-in Klaro banner.'
                        )
                    }
                )
            if cookie_status['status'] != 'published':
                raise ValidationError(
                    {
                        'privacy_consent_provider': _(
                            'Publish a Cookie Policy before enabling the built-in Klaro banner.'
                        )
                    }
                )
        return data


class PrivacyExternalCMPForm(SettingsForm):
    """
    External CMP configuration form.

    Intentionally excludes any inline script field for CSP/XSS safety: only an
    external HTTPS/HTTP script URL may be configured.
    """

    auto_fields = [
        'privacy_cmp_provider_name',
        'privacy_cmp_script_url',
    ]

    def __init__(self, *args, **kwargs):
        self.obj = GlobalSettingsObject()
        super().__init__(*args, obj=self.obj, **kwargs)
        self.fields['activate_external_cmp'] = forms.BooleanField(
            required=False,
            initial=(self.obj.settings.get('privacy_consent_provider') == ConsentProvider.EXTERNAL),
            label=_('Activate external CMP mode'),
            help_text=_(
                'Enabling external CMP mode automatically disables the built-in Klaro banner.'
            ),
        )

    def clean(self):
        data = super().clean()
        if data.get('activate_external_cmp') and not data.get('privacy_cmp_script_url'):
            raise ValidationError(
                {'privacy_cmp_script_url': _('An external CMP needs a script URL to load.')}
            )
        return data

    def save(self):
        super().save()
        if self.cleaned_data.get('activate_external_cmp'):
            self.obj.settings.set('privacy_consent_provider', ConsentProvider.EXTERNAL)
        elif self.obj.settings.get('privacy_consent_provider') == ConsentProvider.EXTERNAL:
            self.obj.settings.set('privacy_consent_provider', ConsentProvider.DISABLED)


class PrivacyLegalUrlsForm(SettingsForm):
    """Fallback external legal page URLs managed alongside Page records."""

    auto_fields = [
        'privacy_policy_url',
        'privacy_cookie_policy_url',
        'privacy_terms_url',
    ]

    def __init__(self, *args, **kwargs):
        self.obj = GlobalSettingsObject()
        super().__init__(*args, obj=self.obj, **kwargs)


class LegalPageAssignForm(forms.Form):
    """Assign an existing Page (or update its role/version/published state)."""

    page = forms.ModelChoiceField(
        queryset=Page.objects.all().order_by('slug'),
        label=_('Page'),
    )
    legal_role = forms.ChoiceField(
        choices=LegalPageRole.choices,
        required=False,
        label=_('Legal role'),
    )
    version = forms.CharField(
        max_length=50,
        required=False,
        label=_('Version'),
    )
    is_published = forms.BooleanField(
        required=False,
        label=_('Published'),
    )


class ThirdPartyServiceForm(forms.ModelForm):
    """Admin CRUD form for ``ThirdPartyService`` registry entries."""

    class Meta:
        model = ThirdPartyService
        fields = [
            'name',
            'title',
            'provider',
            'purpose',
            'category',
            'enabled',
            'script_source',
            'privacy_policy_url',
            'cookie_names',
            'data_processed',
            'country_region',
            'dpa_status',
        ]
        widgets = {
            'purpose': forms.Textarea(attrs={'rows': 3}),
            'cookie_names': forms.Textarea(attrs={'rows': 4}),
            'data_processed': forms.Textarea(attrs={'rows': 3}),
        }

    def clean_cookie_names(self):
        value = self.cleaned_data.get('cookie_names', '')
        validate_cookie_names(value)
        return value
