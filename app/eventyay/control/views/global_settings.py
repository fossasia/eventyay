import json
import logging
import secrets

from django.conf import settings
from django.contrib import messages
from django.core.exceptions import ObjectDoesNotExist, ValidationError
from django.core.mail import EmailMessage
from django.core.paginator import Paginator
from django.core.validators import validate_email
from django.db import IntegrityError, OperationalError, ProgrammingError
from django.http import HttpRequest, HttpResponse, HttpResponseBadRequest, JsonResponse
from django.shortcuts import get_object_or_404, redirect, reverse
from django.urls import NoReverseMatch, reverse_lazy
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext_lazy as _
from django.views import View
from django.views.generic import DeleteView, FormView, RedirectView, TemplateView
from i18nfield.strings import LazyI18nString
from python_http_client.exceptions import HTTPError

from eventyay.api.models import OAuthApplication
from eventyay.base.email import CustomSMTPBackend, SendGridEmail
from eventyay.base.gmail.errors import GmailDailyLimitError, GmailPermanentError, GmailTemporaryError
from eventyay.base.models import Event, GlobalPluginConfig, LogEntry, Organizer, OrderPayment, OrderRefund
from eventyay.base.operational_logging import OUTCOME_FAILURE, log_event
from eventyay.base.plugins import get_all_plugins
from eventyay.base.forms import SECRET_REDACTED
from eventyay.base.services.mail import get_mail_backend
from eventyay.base.services.turnstile import test_turnstile_connection
from eventyay.base.services.update_check import check_result_table, update_check
from eventyay.base.models.privacy import ThirdPartyService, enabled_consent_categories
from eventyay.base.settings import GlobalSettingsObject
from eventyay.common.branding import PLATFORM_NAME_SETTING, get_platform_branding
from eventyay.common.sanitizers import sanitize_rich_text
from eventyay.control.forms.global_settings import (
    PLATFORM_NAME_LOCALES_SETTING,
    GlobalSettingsForm,
    GlobalTicketingSettingsForm,
    SSOConfigForm,
    PrivacySettingsForm,
    get_platform_name_locales,
)
from eventyay.control.permissions import (
    AdministratorPermissionRequiredMixin,
    StaffMemberRequiredMixin,
)

from eventyay.control.views import PaginationMixin
from eventyay.control.views.anonymization import get_anonymization_runs, ticketing_retention_url


logger = logging.getLogger(__name__)


def business_settings_url():
    try:
        return reverse('plugins:eventyay_business:settings')
    except NoReverseMatch:
        return reverse('eventyay_admin:admin.vouchers')


class GlobalSettingsView(AdministratorPermissionRequiredMixin, FormView):
    template_name = 'pretixcontrol/global_settings.html'
    form_class = GlobalSettingsForm

    def get(self, request, *args, **kwargs):
        tab = request.GET.get('tab', '').lower()
        if tab in ('vouchers', 'event_vouchers'):
            return redirect(reverse('eventyay_admin:admin.vouchers'))
        if tab in ('organizer_billing', 'ticket_fee', 'billing_validation', 'business'):
            target_hash = f'#tab-{tab}' if tab in ('organizer_billing', 'billing_validation') else ''
            return redirect(business_settings_url() + target_hash)
        if tab in ('payment_gateways', 'payment-gateways', 'payment', 'gateways'):
            return redirect(reverse('eventyay_admin:admin.global.ticketing') + '#tab-payment-gateways')
        if tab in ('cart',):
            return redirect(reverse('eventyay_admin:admin.global.ticketing') + '#tab-cart')
        if tab in ('platform_info', 'platform-info', 'branding'):
            return redirect(reverse('eventyay_admin:admin.global.settings') + '#tab-platform-info')
        if tab in ('meta_data', 'metadata', 'meta-data'):
            return redirect(reverse('eventyay_admin:admin.global.settings') + '#tab-meta-data')
        if tab in ('update_check', 'update', 'update-check'):
            return redirect(reverse('eventyay_admin:admin.global.settings') + '#tab-update-check')
        return super().get(request, *args, **kwargs)

    def post(self, request, *args, **kwargs):
        if 'trigger' in request.POST:
            update_check.apply()
            messages.success(request, _('Update check has been performed.'))
            return redirect(reverse('eventyay_admin:admin.global.settings') + '#tab-update-check')
        return super().post(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        from eventyay.base.gmail.models import GmailOAuthCredential

        context = super().get_context_data(**kwargs)
        context['gmail_migration_pending'] = not GmailOAuthCredential.is_table_available()
        context['gmail_credential'] = GmailOAuthCredential.get_active_global_safe()
        context['gmail_callback_url'] = self.request.build_absolute_uri(
            reverse('eventyay_admin:admin.global.gmail.callback')
        )
        context['gmail_connect_url'] = reverse('eventyay_admin:admin.global.gmail.connect')
        context['gmail_disconnect_url'] = reverse('eventyay_admin:admin.global.gmail.disconnect')
        context['test_email_feedback'] = self.request.session.pop('admin_test_email_feedback', None)
        context['test_turnstile_feedback'] = self.request.session.pop('admin_test_turnstile_feedback', None)
        context['business_settings_url'] = business_settings_url()
        context['gs'] = GlobalSettingsObject()
        context['platform_branding'] = get_platform_branding(
            locale=getattr(self.request, 'LANGUAGE_CODE', None),
            global_settings=context['gs'].settings,
        )
        context['gs'].settings.set('update_check_ack', True)
        context['tbl'] = check_result_table()
        return context

    def form_valid(self, form):
        form.save()
        if getattr(form, 'failed_image_uploads', None):
            messages.error(
                self.request,
                _('Some settings were saved, but the uploaded image could not be stored. The previous image was kept.'),
            )
        else:
            messages.success(self.request, _('Your changes have been saved.'))
        return super().form_valid(form)

    def form_invalid(self, form):
        messages.error(self.request, _('Your changes have not been saved, see below for errors.'))
        return super().form_invalid(form)

    def get_success_url(self):
        return reverse('eventyay_admin:admin.global.settings')


class PlatformBrandingLocaleRemoveView(AdministratorPermissionRequiredMixin, View):
    """Remove a language from platform_name and platform_name_locales (mirrors PagesLocaleRemoveView)."""

    def post(self, request, *args, **kwargs):
        locale = (request.POST.get('locale') or '').strip().lower()
        valid_codes = {code.lower(): code for code, _name in settings.LANGUAGES}
        fallback_url = reverse('eventyay_admin:admin.global.settings') + '#tab-platform-info'
        if not locale or locale not in valid_codes:
            messages.error(request, _('Invalid language code.'))
            return redirect(fallback_url)

        canonical_locale = valid_codes[locale]
        gs = GlobalSettingsObject().settings
        locales = get_platform_name_locales(gs)

        if canonical_locale not in locales:
            messages.warning(request, _('That language is not currently active.'))
            return redirect(fallback_url)

        if len(locales) <= 1:
            messages.error(request, _('You must keep at least one language.'))
            return redirect(fallback_url)

        raw_val = gs.get(PLATFORM_NAME_SETTING)
        if raw_val is not None:
            if isinstance(raw_val, LazyI18nString):
                data = dict(raw_val.data) if isinstance(raw_val.data, dict) else raw_val.data
            elif isinstance(raw_val, str):
                try:
                    data = json.loads(raw_val)
                except (json.JSONDecodeError, TypeError):
                    data = raw_val
            else:
                data = dict(raw_val) if isinstance(raw_val, dict) else raw_val
            if isinstance(data, dict) and canonical_locale in data:
                del data[canonical_locale]
                gs.set(PLATFORM_NAME_SETTING, LazyI18nString(data))

        locales = [code for code in locales if code != canonical_locale]
        gs.set(PLATFORM_NAME_LOCALES_SETTING, locales)

        messages.success(request, _('Language removed from platform name.'))

        referer = request.POST.get('next') or request.META.get('HTTP_REFERER') or ''
        if referer and url_has_allowed_host_and_scheme(
            referer, allowed_hosts={request.get_host()}, require_https=request.is_secure()
        ):
            return redirect(referer)
        return redirect(fallback_url)


class GlobalTicketingSettingsView(AdministratorPermissionRequiredMixin, PaginationMixin, FormView):
    template_name = 'pretixcontrol/admin/ticketing_settings.html'
    form_class = GlobalTicketingSettingsForm

    paginate_by = PaginationMixin.DEFAULT_PAGINATION

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        paginator = Paginator(get_anonymization_runs(), context['page_size'])
        page = paginator.get_page(self.request.GET.get('page'))
        context.update(runs=page.object_list, page_obj=page, is_paginated=paginator.num_pages > 1)
        return context

    def form_valid(self, form):
        form.save()
        messages.success(self.request, _('Your changes have been saved.'))
        return super().form_valid(form)

    def form_invalid(self, form):
        messages.error(self.request, _('Your changes have not been saved, see below for errors.'))
        return super().form_invalid(form)

    def get_success_url(self):
        return reverse('eventyay_admin:admin.global.ticketing')


class TicketingRetentionRedirectView(AdministratorPermissionRequiredMixin, RedirectView):
    def get_redirect_url(self, *args, **kwargs):
        return ticketing_retention_url()


class LegacyBusinessSettingsRedirectView(AdministratorPermissionRequiredMixin, RedirectView):
    def get_redirect_url(self, *args, **kwargs):
        return business_settings_url()


class MetaDataSettingsView(AdministratorPermissionRequiredMixin, View):
    def get(self, request, *args, **kwargs):
        return redirect(reverse('eventyay_admin:admin.global.settings') + '#tab-meta-data')

    def post(self, request, *args, **kwargs):
        return redirect(reverse('eventyay_admin:admin.global.settings') + '#tab-meta-data')


class UpdateRedirectView(StaffMemberRequiredMixin, View):
    def get(self, request, *args, **kwargs):
        return redirect(reverse('eventyay_admin:admin.global.settings') + '#tab-update-check')

    def post(self, request, *args, **kwargs):
        if request.POST.get('trigger') == '1':
            update_check.apply()
        return redirect(reverse('eventyay_admin:admin.global.settings') + '#tab-update-check')


class SSOView(AdministratorPermissionRequiredMixin, FormView):
    template_name = 'pretixcontrol/global_sso.html'
    form_class = SSOConfigForm

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        oauth_applications = OAuthApplication.objects.all()
        context['oauth_applications'] = oauth_applications
        return context

    def form_valid(self, form):
        url = form.cleaned_data['redirect_url']

        try:
            result = self.create_oauth_application(url)
        except (IntegrityError, ValidationError, ObjectDoesNotExist) as e:
            error_type = type(e).__name__
            log_event('core', 'oauth.application', OUTCOME_FAILURE, error_code='create_failed')
            logger.error('Error while creating OAuth2 application: %s - %s', error_type, e)
            return self.render_to_response({'error_message': f'{error_type}: {e}'})

        return self.render_to_response(self.get_context_data(form=form, result=result))

    def form_invalid(self, form):
        messages.error(self.request, _('Your changes have not been saved, see below for errors.'))
        return super().form_invalid(form)

    def get_success_url(self):
        return reverse('eventyay_admin:admin.global.sso')

    def create_oauth_application(self, redirect_uris):
        application, created = OAuthApplication.objects.get_or_create(
            redirect_uris=redirect_uris,
            defaults={
                'name': 'Talk SSO Client',
                'client_type': OAuthApplication.CLIENT_CONFIDENTIAL,
                'authorization_grant_type': OAuthApplication.GRANT_AUTHORIZATION_CODE,
                'user': None,
                'client_id': secrets.token_urlsafe(32),
                'client_secret': secrets.token_urlsafe(64),
                'hash_client_secret': False,
                'skip_authorization': True,
            },
        )

        return {
            'success_message': (
                'Successfully created OAuth2 Application'
                if created
                else 'OAuth2 Application with this redirect URI already exists'
            ),
            'client_id': application.client_id,
            'client_secret': application.client_secret,
        }


class DeleteOAuthApplicationView(AdministratorPermissionRequiredMixin, DeleteView):
    model = OAuthApplication
    success_url = reverse_lazy('eventyay_admin:admin.global.sso')


class MessageView(AdministratorPermissionRequiredMixin, TemplateView):
    template_name = 'pretixcontrol/global_message.html'


def log_gmail_test_failure(error: GmailTemporaryError | GmailDailyLimitError | GmailPermanentError) -> None:
    # Gmail exception messages can include the raw HTTP response.
    response = getattr(error.__cause__, 'resp', None)
    logger.warning(
        'Admin Gmail test failed (%s, HTTP status=%s)',
        type(error).__name__, getattr(response, 'status', None),
    )


class GlobalSettingsTestEmailView(AdministratorPermissionRequiredMixin, View):
    """
    Tests the current system-level email configuration without saving settings.
    """

    EMAIL_TAB_HASH = '#tab-email'

    def _respond(self, request: HttpRequest, level: str, message: str) -> HttpResponse:
        """Return JSON for AJAX callers; redirect with session feedback for plain form POSTs."""
        if (
            request.headers.get('Accept', '').startswith('application/json')
            or request.headers.get('X-Requested-With') == 'XMLHttpRequest'
        ):
            return JsonResponse({'status': level, 'message': str(message)})
        request.session['admin_test_email_feedback'] = {
            'level': level,
            'message': str(message),
        }
        return redirect(reverse('eventyay_admin:admin.global.settings') + self.EMAIL_TAB_HASH)

    def post(self, request, *args, **kwargs):
        recipients_raw = request.POST.get('test_email', '').strip()
        recipients = [r.strip() for r in recipients_raw.split(',') if r.strip()]

        if not recipients:
            return self._respond(
                request,
                'error',
                _('Please enter at least one valid recipient email address.'),
            )

        for recipient in recipients:
            try:
                validate_email(recipient)
            except ValidationError:
                return self._respond(
                    request,
                    'error',
                    _('Please enter a valid recipient email address ("%(email)s" is invalid).')
                    % {'email': recipient},
                )

        gs = GlobalSettingsObject()
        raw_from = gs.settings.get('mail_from') or getattr(settings, 'DEFAULT_FROM_EMAIL', '')
        mail_from = str(raw_from).strip() if raw_from else ''

        if not mail_from:
            return self._respond(
                request,
                'error',
                _(
                    'No sender address is configured. '
                    'Please set the "Sender address" field in the Email tab and save first.'
                ),
            )

        try:
            validate_email(mail_from)
        except ValidationError:
            return self._respond(
                request,
                'error',
                _(
                    'The sender address "%(addr)s" is not a valid email address. '
                    'Please correct the "Sender address" field and save again.'
                )
                % {'addr': mail_from},
            )

        try:
            mail_from.encode('ascii')
        except UnicodeEncodeError:
            return self._respond(
                request,
                'error',
                _(
                    'The sender address "%(addr)s" contains non-ASCII characters '
                    'which are not allowed in SMTP. '
                    'Please correct the "Sender address" field and save again.'
                )
                % {'addr': mail_from},
            )

        try:
            if gs.settings.email_vendor == 'sendgrid':
                if not gs.settings.send_grid_api_key:
                    return self._respond(
                        request,
                        'error',
                        _('SendGrid API key is missing. Please configure it and save.'),
                    )
                backend = SendGridEmail(api_key=gs.settings.send_grid_api_key)
                backend.test(from_addr=mail_from, to_addrs=recipients)
            elif gs.settings.email_vendor == 'gmail_api':
                from eventyay.base.gmail.resolver import get_gmail_mail_backend

                backend = get_gmail_mail_backend(timeout=10)
                if not backend:
                    return self._respond(
                        request,
                        'error',
                        _('Gmail is selected but no account is connected. Connect Gmail in the settings first.'),
                    )
                backend.test(from_addr=mail_from, to_addrs=recipients)
            elif gs.settings.email_vendor == 'smtp':
                if not gs.settings.smtp_host or not gs.settings.smtp_port:
                    return self._respond(
                        request,
                        'error',
                        _('SMTP host or port is missing. Please configure them and save.'),
                    )
                backend = CustomSMTPBackend(
                    host=gs.settings.smtp_host,
                    port=gs.settings.smtp_port,
                    username=gs.settings.smtp_username,
                    password=gs.settings.smtp_password,
                    use_tls=gs.settings.smtp_use_tls,
                    use_ssl=gs.settings.smtp_use_ssl,
                    fail_silently=False,
                    timeout=10,
                )
                email = EmailMessage(
                    subject=_('Eventyay system - test email'),
                    body=_('This is a test email from your Eventyay system email configuration.'),
                    from_email=mail_from,
                    to=recipients,
                    connection=backend,
                )
                email.send(fail_silently=False)
            else:
                backend = get_mail_backend(timeout=10)
                email = EmailMessage(
                    subject=_('Eventyay system - test email'),
                    body=_('This is a test email from your Eventyay system email configuration.'),
                    from_email=mail_from,
                    to=recipients,
                    connection=backend,
                )
                email.send(fail_silently=False)
        except UnicodeEncodeError:
            # Stored credentials or recipient may contain non-ASCII (e.g. NBSP from clipboard).
            logger.warning(
                'Admin SMTP test failed — credentials or recipient contain non-ASCII characters (from=%s)',
                mail_from,
            )
            return self._respond(
                request,
                'error',
                _(
                    'SMTP authentication or email sending failed because the password, '
                    'username, or recipient address contains an invisible non-ASCII '
                    'character (e.g. a no-break space pasted from the clipboard). '
                    'Please verify these fields and try again.'
                ),
            )
        except HTTPError:
            log_event('mail', 'mail.send', OUTCOME_FAILURE, error_code='test_failed', backend='sendgrid')
            logger.exception('Admin SendGrid test failed')
            return self._respond(request, 'error', _('SendGrid test email failed to connect or send.'))
        except ImportError:
            log_event('mail', 'mail.send', OUTCOME_FAILURE, error_code='gmail_missing_deps', backend='gmail')
            logger.exception('Admin Gmail test failed because dependencies are missing')
            return self._respond(request, 'error', _('The Gmail test could not run because dependencies are missing.'))
        except GmailTemporaryError as exc:
            log_gmail_test_failure(exc)
            return self._respond(
                request,
                'warning',
                _('Gmail test email is temporarily delayed. Please try again later.'),
            )
        except (GmailDailyLimitError, GmailPermanentError) as exc:
            log_gmail_test_failure(exc)
            return self._respond(request, 'error', _('Gmail test email could not be sent.'))
        except OSError:
            log_event('mail', 'mail.send', OUTCOME_FAILURE, error_code='test_failed', backend='smtp')
            logger.exception('Admin SMTP test failed')
            return self._respond(request, 'error', _('Test email failed to connect or send.'))

        recipients_str = ', '.join(recipients)
        logger.info('Admin test email sent to %d recipient(s)', len(recipients))
        return self._respond(
            request,
            'success',
            _('Test email sent to %(email)s — check inbox.') % {'email': recipients_str},
        )


class GlobalSettingsTestTurnstileView(AdministratorPermissionRequiredMixin, View):
    """
    Tests the Cloudflare Turnstile configuration (connectivity and secret key) with Cloudflare API.
    """

    SECURITY_TAB_HASH = '#tab-security'

    def _respond(self, request, level, message):
        """Redirect back to the security tab with inline feedback. Does not save settings."""
        request.session['admin_test_turnstile_feedback'] = {
            'level': level,
            'message': str(message),
        }
        return redirect(reverse('eventyay_admin:admin.global.settings') + self.SECURITY_TAB_HASH)

    def post(self, request, *args, **kwargs):
        gs = GlobalSettingsObject()
        secret = request.POST.get('turnstile_secret_key', '').strip()
        if not secret or secret == SECRET_REDACTED:
            secret = gs.settings.get('turnstile_secret_key', as_type=str, default='') or ''

        if not secret:
            return self._respond(
                request,
                'error',
                _('Turnstile secret key is not configured. Please enter and save the secret key first.'),
            )

        success, message = test_turnstile_connection(secret_key=secret)
        return self._respond(
            request,
            'success' if success else 'error',
            message,
        )


class LogDetailView(AdministratorPermissionRequiredMixin, View):
    def get(self, request, *args, **kwargs):
        le = get_object_or_404(LogEntry, pk=request.GET.get('pk'))
        data = le.parsed_data
        if data is None:
            data = {}
        return JsonResponse({'data': data})


class GlobalPluginManagementView(AdministratorPermissionRequiredMixin, TemplateView):
    template_name = 'pretixcontrol/global_plugins.html'

    CONFIGURED_VIA_LABELS: dict[str, str] = {
        'payment_settings': _('Payment settings'),
        'platform': _('Platform'),
    }

    KNOWN_SYSTEM_MODULES: frozenset[str] = frozenset({
        'eventyay.plugins.socialauth',
        'eventyay.plugins.reports',
        'eventyay.plugins.checkinlists',
    })

    # Report exporter and Check-in list exporter are deeply integrated
    # system features used across many parts of the platform (PDF exports,
    # check-in infrastructure, etc.).  They are always active behind the
    # scenes and are not meaningful for admins to manage through this page,
    # so they are excluded from the UI while remaining fully functional in
    # the system.
    HIDDEN_SYSTEM_MODULES: frozenset[str] = frozenset({
        'eventyay.plugins.reports',
        'eventyay.plugins.checkinlists',
    })

    REQUIRED_MODULES: frozenset[str] = frozenset({
        'eventyay.plugins.checkinlists',
    })

    @classmethod
    def _classify_plugin(cls, plugin) -> tuple[str, bool, str]:
        """
        Derive plugin classification from runtime metadata.

        Returns (plugin_type, is_required, configured_via) based on
        the plugin's EventyayPluginMeta attributes.
        """
        module = plugin.module
        category = str(getattr(plugin, 'category', ''))

        if category == 'PAYMENT':
            return (
                GlobalPluginConfig.PluginType.PAYMENT_PROVIDER,
                False,
                'payment_settings',
            )

        if module in cls.KNOWN_SYSTEM_MODULES or not getattr(plugin, 'visible', True):
            return (
                GlobalPluginConfig.PluginType.SYSTEM,
                module in cls.REQUIRED_MODULES,
                'platform',
            )

        return (GlobalPluginConfig.PluginType.EXTERNAL, False, '')

    @staticmethod
    def _count_events_using_plugins(modules: set[str]) -> dict[str, int]:
        counts: dict[str, int] = {m: 0 for m in modules}
        for event in Event.objects.exclude(plugins='').exclude(plugins__isnull=True).iterator():
            active = set(event.plugins.split(','))
            for m in modules & active:
                counts[m] += 1
        return counts

    def _build_row(self, plugin, config: GlobalPluginConfig | None, usage_count: int = 0) -> dict:
        module = plugin.module

        # Runtime classification is the source of truth for type/required/configured_via.
        # DB config may override these if a row exists with a non-default plugin_type.
        rt_type, rt_required, rt_configured_via = self._classify_plugin(plugin)

        if config and config.plugin_type != GlobalPluginConfig.PluginType.EXTERNAL:
            plugin_type = config.plugin_type
        else:
            plugin_type = rt_type

        is_required = (config.is_required if config else False) or rt_required
        configured_via_raw = config.configured_via if config and config.configured_via else rt_configured_via

        is_platform = plugin_type in (
            GlobalPluginConfig.PluginType.PAYMENT_PROVIDER,
            GlobalPluginConfig.PluginType.SYSTEM,
        )

        return {
            'module': module,
            'name': str(plugin.name),
            'description': str(getattr(plugin, 'description', '')),
            'version': getattr(plugin, 'version', ''),
            'category': str(getattr(plugin, 'category', '')),
            'plugin_type': plugin_type,
            'plugin_type_label': str(
                GlobalPluginConfig.PluginType(plugin_type).label
            ),
            'is_platform': is_platform,
            'is_active': config.is_active if config else True,
            'is_required': is_required,
            'enable_by_default': config.enable_by_default if config else False,
            'show_in_organizer_list': config.show_in_organizer_list if config else (not is_platform),
            'configured_via': str(
                self.CONFIGURED_VIA_LABELS.get(configured_via_raw, configured_via_raw)
            ),
            'usage_count': usage_count,
        }

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        all_plugins = get_all_plugins(include_inactive=True)

        try:
            configs = {c.module: c for c in GlobalPluginConfig.objects.all()}
        except (ProgrammingError, OperationalError):
            configs = {}

        for plugin in all_plugins:
            if plugin.module not in configs:
                rt_type, rt_required, rt_configured_via = self._classify_plugin(plugin)
                is_platform = rt_type in (
                    GlobalPluginConfig.PluginType.PAYMENT_PROVIDER,
                    GlobalPluginConfig.PluginType.SYSTEM,
                )
                try:
                    obj, created = GlobalPluginConfig.objects.get_or_create(
                        module=plugin.module,
                        defaults={
                            'plugin_type': rt_type,
                            'is_active': True,
                            'is_required': rt_required,
                            'enable_by_default': False,
                            'show_in_organizer_list': not is_platform,
                            'configured_via': rt_configured_via,
                        },
                    )
                    if created:
                        configs[plugin.module] = obj
                except (ProgrammingError, OperationalError):
                    pass

        all_modules = {p.module for p in all_plugins}
        try:
            usage_counts = self._count_events_using_plugins(all_modules)
        except (ProgrammingError, OperationalError):
            usage_counts = {}

        platform_rows = []
        external_rows = []
        for plugin in all_plugins:
            if plugin.module in self.HIDDEN_SYSTEM_MODULES:
                continue
            row = self._build_row(
                plugin,
                configs.get(plugin.module),
                usage_count=usage_counts.get(plugin.module, 0),
            )
            if row['is_platform']:
                platform_rows.append(row)
            else:
                external_rows.append(row)

        context['platform_plugin_rows'] = platform_rows
        context['external_plugin_rows'] = external_rows
        active_tab = self.request.GET.get('tab', 'platform')
        context['active_tab'] = active_tab if active_tab in ('platform', 'external') else 'platform'
        return context

    def post(self, request, *args, **kwargs):
        all_plugins = get_all_plugins(include_inactive=True)
        plugins_by_module = {p.module: p for p in all_plugins}
        newly_disabled = set()
        platform_managed = set()

        try:
            configs = {c.module: c for c in GlobalPluginConfig.objects.all()}
        except (ProgrammingError, OperationalError):
            configs = {}

        try:
            for module, plugin in plugins_by_module.items():
                if module in self.HIDDEN_SYSTEM_MODULES:
                    continue
                config = configs.get(module)
                rt_type, rt_required, rt_configured_via = self._classify_plugin(plugin)

                if config and config.plugin_type != GlobalPluginConfig.PluginType.EXTERNAL:
                    plugin_type = config.plugin_type
                else:
                    plugin_type = rt_type

                is_platform = plugin_type in (
                    GlobalPluginConfig.PluginType.PAYMENT_PROVIDER,
                    GlobalPluginConfig.PluginType.SYSTEM,
                )
                is_required = (config.is_required if config else False) or rt_required

                is_active = request.POST.get(f'is_active_{module}') == 'on'

                if is_required:
                    is_active = True

                if is_platform:
                    enable_by_default = False
                    show_in_organizer_list = False
                else:
                    enable_by_default = request.POST.get(f'enable_by_default_{module}') == 'on'
                    show_in_organizer_list = request.POST.get(f'show_in_organizer_list_{module}') == 'on'

                if not is_active:
                    enable_by_default = False
                    show_in_organizer_list = False
                    newly_disabled.add(module)
                elif not show_in_organizer_list:
                    platform_managed.add(module)

                GlobalPluginConfig.objects.update_or_create(
                    module=module,
                    defaults={
                        'plugin_type': plugin_type,
                        'is_active': is_active,
                        'is_required': is_required,
                        'enable_by_default': enable_by_default,
                        'show_in_organizer_list': show_in_organizer_list,
                        'configured_via': (
                            config.configured_via if config and config.configured_via
                            else rt_configured_via
                        ),
                    },
                )
        except (ProgrammingError, OperationalError):
            messages.error(request, _('Plugin configuration table is not available. Please run migrations.'))
            return redirect(reverse('eventyay_admin:admin.global.plugins'))

        if newly_disabled:
            self._strip_disabled_from_events(newly_disabled)
        if platform_managed:
            self._ensure_enabled_on_all_events(platform_managed)

        messages.success(request, _('Plugin settings have been saved.'))
        active_tab = request.POST.get('active_tab', 'platform')
        if active_tab not in ('platform', 'external'):
            active_tab = 'platform'
        return redirect(reverse('eventyay_admin:admin.global.plugins') + f'?tab={active_tab}')

    @staticmethod
    def _strip_disabled_from_events(disabled_modules: set[str]):
        for event in Event.objects.exclude(plugins='').exclude(plugins__isnull=True).iterator():
            current = [p for p in event.plugins.split(',') if p]
            filtered = [p for p in current if p not in disabled_modules]
            if len(filtered) != len(current):
                event.plugins = ','.join(filtered)
                event.save(update_fields=['plugins'])

    @staticmethod
    def _ensure_enabled_on_all_events(modules: set[str]):
        for event in Event.objects.iterator():
            current = [p for p in (event.plugins or '').split(',') if p]
            missing = [m for m in modules if m not in current]
            if missing:
                event.plugins = ','.join(current + missing)
                event.save(update_fields=['plugins'])


class PaymentDetailView(AdministratorPermissionRequiredMixin, View):
    def get(self, request, *args, **kwargs):
        p = get_object_or_404(OrderPayment, pk=request.GET.get('pk'))
        return JsonResponse({'data': p.info_data})


class RefundDetailView(AdministratorPermissionRequiredMixin, View):
    def get(self, request, *args, **kwargs):
        p = get_object_or_404(OrderRefund, pk=request.GET.get('pk'))
        return JsonResponse({'data': p.info_data})


class GlobalSettingsPagePreviewView(AdministratorPermissionRequiredMixin, View):
    """AJAX endpoint for previewing multi-lingual rich text page content."""

    def post(self, request, *args, **kwargs):
        content_type = request.content_type or ''
        if 'application/json' in content_type:
            try:
                payload = json.loads(request.body)
            except (json.JSONDecodeError, UnicodeDecodeError):
                return HttpResponseBadRequest('Invalid JSON body')
            raw_html = payload.get('html', '')
            safe_html = sanitize_rich_text(raw_html) if isinstance(raw_html, str) else ''
            return JsonResponse({'html': safe_html})

        previews = {}
        for key, values in request.POST.lists():
            if not values:
                continue
            body = values[0]
            safe_html = sanitize_rich_text(body) if body else ''
            if key.startswith('body_'):
                locale = key[5:]
                previews[locale] = safe_html
            elif key == 'content':
                return JsonResponse({'html': safe_html})

        if not previews:
            body = request.POST.get('body', '')
            if body:
                safe_html = sanitize_rich_text(body)
                previews['en'] = safe_html

        return JsonResponse({'previews': previews})


class PrivacySettingsView(AdministratorPermissionRequiredMixin, FormView):
    """PrivacySettingsView class implementation."""
    template_name = 'pretixcontrol/admin/privacy_settings.html'
    form_class = PrivacySettingsForm

    def get_context_data(self, **kwargs):
        """get_context_data method."""
        context = super().get_context_data(**kwargs)
        gs = GlobalSettingsObject()
        services = ThirdPartyService.objects.all()

        context['services'] = services
        context['provider'] = gs.settings.get('privacy_consent_provider', 'disabled')
        # Surfaced as warnings on the overview so misconfiguration is visible
        # rather than silently shipping a banner that blocks nothing.
        #
        # An enabled optional service is left out of the consent config in two
        # distinct ways, which need different fixes from the administrator:
        # it has no category assigned yet (`category` is blank by default), or
        # its category exists but is switched off.
        enabled_categories = enabled_consent_categories(gs.settings)
        unpublished = [
            service
            for service in services
            if service.enabled
            and not service.required
            and service.category not in enabled_categories
        ]
        context['unclassified_services'] = [service for service in unpublished if not service.category]
        context['category_disabled_services'] = [service for service in unpublished if service.category]
        # Mirrors PrivacySettingsForm.clean(), which requires both pages before
        # the built-in banner can be enabled.
        context['missing_cookie_policy'] = not gs.settings.get('privacy_cookie_policy_url')
        context['missing_privacy_policy'] = not gs.settings.get('privacy_policy_url')
        return context

    def form_valid(self, form):
        """form_valid method."""
        form.save()
        messages.success(self.request, _('Your changes have been saved.'))
        return super().form_valid(form)

    def form_invalid(self, form):
        """form_invalid method."""
        messages.error(self.request, _('Your changes have not been saved, see below for errors.'))
        return super().form_invalid(form)

    def get_success_url(self):
        """get_success_url method."""
        return reverse('eventyay_admin:admin.global.privacy')


class RevealSecretSettingView(View):
    """
    Step-up authentication endpoint that reveals a stored secret setting value.

    Security:
    - Requires an active session.
    - Re-validates the user's account password inline before returning anything.
    - Only whitelisted setting keys can be revealed; any other key yields HTTP 403.
    - Scope parameter determines if we check global settings or organizer settings.
    - If scope=global, requires staff access.
    - If scope=organizer, requires 'can_change_organizer_settings' permission on the organizer.
    """

    ALLOWED_KEYS: frozenset[str] = frozenset({
        # Global email
        'smtp_password',
        'send_grid_api_key',
        'gmail_client_secret',
        # Global security
        'turnstile_secret_key',
        # Global maps
        'opencagedata_apikey',
        'mapquest_apikey',
        # Global telemetry
        'telemetry_api_key',
        # Global integrations
        'etherpad_api_key',
        'voxbento_client_secret',
        'hubspot_client_secret',
        # Global payment (ticketing & billing)
        'payment_stripe_connect_secret_key',
        'payment_stripe_connect_test_secret_key',
        'payment_stripe_connect_publishable_key',
        'payment_stripe_connect_test_publishable_key',
        'payment_paypal_connect_secret_key',
        'payment_stripe_secret_key',
        'payment_stripe_test_secret_key',
        'stripe_webhook_secret_key',
    })

    GLOBAL_ONLY_KEYS: frozenset[str] = frozenset({
        'payment_stripe_connect_secret_key',
        'payment_stripe_connect_test_secret_key',
        'payment_paypal_connect_secret_key',
        'payment_stripe_secret_key',
        'payment_stripe_test_secret_key',
        'stripe_webhook_secret_key',
    })

    def post(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return JsonResponse({'error': 'forbidden', 'detail': 'Authentication required.'}, status=403)

        key = (request.POST.get('key') or '').strip()
        password = request.POST.get('password', '')
        scope = request.POST.get('scope', 'global')

        if not key or key not in self.ALLOWED_KEYS:
            return JsonResponse({'error': 'forbidden', 'detail': 'Key not allowed.'}, status=403)

        if not password:
            return JsonResponse(
                {'error': 'invalid_password', 'detail': str(_('Please enter your password.'))},
                status=403,
            )

        if scope == 'global':
            if not (request.user.is_staff or request.user.is_superuser):
                return JsonResponse({'error': 'forbidden', 'detail': 'Administrator access required.'}, status=403)
            gs = GlobalSettingsObject()
        elif scope == 'organizer':
            if key in self.GLOBAL_ONLY_KEYS:
                return JsonResponse({'error': 'forbidden', 'detail': 'Key not allowed for organizer scope.'}, status=403)
            organizer_slug = request.POST.get('organizer', '')
            if not organizer_slug:
                return JsonResponse({'error': 'forbidden', 'detail': 'Organizer slug required.'}, status=403)
            try:
                organizer = Organizer.objects.get(slug=organizer_slug)
            except Organizer.DoesNotExist:
                return JsonResponse({'error': 'not_found', 'detail': 'Organizer not found.'}, status=404)
            
            if not (request.user.is_staff or request.user.is_superuser or request.user.has_organizer_permission(organizer, 'can_change_organizer_settings', request=request)):
                return JsonResponse({'error': 'forbidden', 'detail': 'Organizer permission required.'}, status=403)
            gs = organizer
        else:
            return JsonResponse({'error': 'forbidden', 'detail': 'Invalid scope.'}, status=403)

        # Step-up: verify the administrator's/organizer's current account password directly.
        if not request.user.check_password(password):
            logger.warning(
                'Secret reveal re-auth failed for user %s (key=%s, scope=%s)',
                request.user.pk,
                key,
                scope,
            )
            return JsonResponse(
                {'error': 'invalid_password', 'detail': str(_('The password you entered was invalid.'))},
                status=403,
            )

        value = gs.settings.get(key, as_type=str, default='') or ''

        if not value:
            return JsonResponse(
                {'error': 'not_set', 'detail': str(_('No value is stored for this setting.'))},
                status=404,
            )

        logger.info(
            'User %s revealed secret setting key=%s via step-up auth (scope=%s)',
            request.user.pk,
            key,
            scope,
        )
        response = JsonResponse({'value': value})
        response['Cache-Control'] = 'no-store'
        return response
