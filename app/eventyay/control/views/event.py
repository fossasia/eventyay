import csv
import html
import io
import json
import logging
import operator
import re
import tempfile
from collections import OrderedDict
from datetime import timedelta
from decimal import Decimal, InvalidOperation
from functools import partial
from itertools import groupby
from urllib.parse import urlsplit

from django.conf import settings
from django.contrib import messages
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files import File
from django.db import transaction
from django.db.models import ProtectedError, Q
from django.forms import inlineformset_factory
from django.http import (
    Http404,
    HttpResponse,
    HttpResponseBadRequest,
    HttpResponseNotAllowed,
    JsonResponse,
    FileResponse,
)
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils.functional import cached_property
from django.utils.html import strip_tags
from django.utils.timezone import localtime, now
from django.utils.translation import gettext
from django.utils.translation import gettext_lazy as _
from django.views.generic import DeleteView, FormView, ListView
from django.views.generic.base import TemplateView, View
from django.views.generic.detail import SingleObjectMixin
from django_scopes import scope
from i18nfield.strings import LazyI18nString
from i18nfield.utils import I18nJSONEncoder
from kombu.exceptions import OperationalError as BrokerOperationalError

from eventyay.base.channels import get_all_sales_channels
from eventyay.base.email import get_available_placeholders
from eventyay.base.meetup import is_meetup_event
from eventyay.common.sanitizers import sanitize_email_html
from eventyay.timezones import localize_datetime
from eventyay.base.models import (
    CachedFile,
    Event,
    EventAnonymizationRun,
    Invoice,
    LogEntry,
    Order,
    OrderPosition,
    RequiredAction,
    TaxRule,
    Voucher,
)
from eventyay.base.models.event import EventMetaValue
from eventyay.base.models.global_plugin_config import GlobalPluginConfig
from eventyay.base.plugins import get_all_plugins
from eventyay.base.services import tickets
from eventyay.base.services.anonymization_export import export_anonymization_data
from eventyay.base.services.anonymization_trash import snapshot_is_live
from eventyay.base.services.event_anonymization import (
    ANONYMIZATION_RUN_QUEUE_TIMEOUT,
    anonymization_available_from,
    anonymize_event,
    clear_anonymization_run_active,
    is_anonymization_run_stalled,
    mark_anonymization_run_active,
)
from eventyay.base.services.organizer_creation import is_event_core_team_member
from eventyay.base.services.invoices import build_preview_invoice_pdf
from eventyay.base.signals import register_ticket_outputs
from eventyay.base.templatetags.rich_text import (
    expand_email_preview_placeholders,
    is_placeholder_html_sample,
    is_tiptap_email_html,
    markdown_compile_email,
)
from eventyay.base.views.tasks import AsyncAction
from eventyay.consts import BANK_TRANSFER_PLUGIN_MODULES
from eventyay.control.forms.event import (
    AnonymizationExportForm,
    CancelSettingsForm,
    CommentForm,
    EventAnonymizeForm,
    EventDeleteForm,
    EventMetaValueForm,
    GeneralEventSettingsForm,
    EventUpdateForm,
    InvoiceSettingsForm,
    MailSettingsForm,
    PaymentSettingsForm,
    ProductMetaPropertyForm,
    ProviderForm,
    QuickSetupForm,
    QuickSetupProductFormSet,
    TaxRuleForm,
    TaxRuleLineFormSet,
    TicketSettingsForm,
    WidgetCodeForm,
    can_change_run_keep_trash,
)
from eventyay.control.permissions import EventPermissionRequiredMixin
from eventyay.control.views.user import RecentAuthenticationRequiredMixin
from eventyay.helpers.database import rolledback_transaction
from eventyay.multidomain.urlreverse import get_event_domain
from eventyay.presale.style import regenerate_css

from ...base.configurations.lazy_i18n_string_list_base import (
    LazyI18nStringList,
)
from ...base.i18n import language
from ...base.models.product import (
    Product,
    ProductCategory,
    ProductMetaProperty,
    Question,
    Quota,
)
from ...base.settings import SETTINGS_AFFECTING_CSS
from ..logdisplay import OVERVIEW_BANLIST
from . import CreateView, PaginationMixin, UpdateView

logger = logging.getLogger(__name__)


class EventSettingsViewMixin:
    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx['is_event_settings'] = True
        return ctx


class MetaDataEditorMixin:
    meta_form = EventMetaValueForm
    meta_model = EventMetaValue

    @cached_property
    def meta_forms(self):
        if hasattr(self, 'object') and self.object:
            val_instances = {v.property_id: v for v in self.object.meta_values.all()}
        else:
            val_instances = {}

        formlist = []

        for p in self.request.organizer.meta_properties.all():
            formlist.append(self._make_meta_form(p, val_instances))
        return formlist

    def _make_meta_form(self, p, val_instances):
        return self.meta_form(
            prefix=f'prop-{p.pk}',
            property=p,
            disabled=(
                p.protected
                and not self.request.user.has_organizer_permission(
                    self.request.organizer,
                    'can_change_organizer_settings',
                    request=self.request,
                )
            ),
            instance=val_instances.get(p.pk, self.meta_model(property=p, event=self.object)),
            data=(self.request.POST if self.request.method == 'POST' else None),
        )

    def save_meta(self):
        for f in self.meta_forms:
            if f.cleaned_data.get('value'):
                f.save()
            elif f.instance and f.instance.pk:
                f.instance.delete()


class DecoupleMixin:
    def _save_decoupled(self, form):
        # Save fields that are currently only set via the organizer but should be decoupled
        fields = set()
        for f in self.request.POST.getlist('decouple'):
            fields |= set(f.split(','))
        for f in fields:
            if f not in form.fields:
                continue
            if f not in self.request.event.settings._cache():
                self.request.event.settings.set(f, self.request.event.settings.get(f))


class EventUpdate(
    DecoupleMixin,
    EventSettingsViewMixin,
    EventPermissionRequiredMixin,
    MetaDataEditorMixin,
    UpdateView,
):
    model = Event
    form_class = EventUpdateForm
    template_name = 'pretixcontrol/event/settings.html'
    permission = 'can_change_event_settings'

    @cached_property
    def object(self) -> Event:
        return self.request.event

    def get_object(self, queryset=None) -> Event:
        return self.object

    @cached_property
    def sform(self):
        return GeneralEventSettingsForm(
            obj=self.object,
            prefix='settings',
            data=self.request.POST if self.request.method == 'POST' else None,
            files=self.request.FILES if self.request.method == 'POST' else None,
        )

    def get_context_data(self, *args, **kwargs) -> dict:
        context = super().get_context_data(*args, **kwargs)
        context['sform'] = self.sform
        context['meta_forms'] = self.meta_forms
        context['product_meta_property_formset'] = self.product_meta_property_formset
        return context

    @transaction.atomic
    def form_valid(self, form):
        self._save_decoupled(self.sform)
        self.sform.save()
        form.instance.update_language_configuration(
            locales=self.sform.cleaned_data.get('locales'),
            default_locale=self.sform.cleaned_data.get('locale'),
        )
        self.save_meta()
        self.save_product_meta_property_formset(self.object)
        change_css = False

        if self.sform.has_changed():
            data = {k: self.request.event.settings.get(k) for k in self.sform.changed_data}
            self.request.event.log_action('eventyay.event.settings', user=self.request.user, data=data)
            if any(p in self.sform.changed_data for p in SETTINGS_AFFECTING_CSS):
                change_css = True
        if form.has_changed():
            self.request.event.log_action(
                'eventyay.event.changed',
                user=self.request.user,
                data={
                    k: (
                        form.cleaned_data.get(k).name
                        if isinstance(form.cleaned_data.get(k), File)
                        else form.cleaned_data.get(k)
                    )
                    for k in form.changed_data
                },
            )

        tickets.invalidate_cache.apply_async(kwargs={'event': self.request.event.pk})
        if change_css:
            transaction.on_commit(lambda: regenerate_css.apply_async(args=(self.request.event.pk,)))
            messages.success(
                self.request,
                _(
                    'Your changes have been saved. Please note that it can '
                    'take a short period of time until your changes become '
                    'active.'
                ),
            )
        else:
            messages.success(self.request, _('Your changes have been saved.'))
        return super().form_valid(form)

    def get_success_url(self) -> str:
        return reverse(
            'control:event.settings',
            kwargs={
                'organizer': self.object.organizer.slug,
                'event': self.object.slug,
            },
        )

    def post(self, request, *args, **kwargs):
        form = self.get_form()

        # Check each form individually and collect validation results
        form_valid = form.is_valid()
        sform_valid = self.sform.is_valid()
        meta_forms_valid = all([f.is_valid() for f in self.meta_forms])
        product_meta_property_formset_valid = self.product_meta_property_formset.is_valid()

        if (
            form_valid
            and sform_valid
            and meta_forms_valid
            and product_meta_property_formset_valid
        ):
            # Timezone processing for presale_start and presale_end (fields in this form)
            # is now handled within form.clean()
            return self.form_valid(form)
        else:
            # Add specific error messages for each form that failed validation
            error_messages = []
            if not form_valid:
                error_messages.append('Main form validation failed.')
            if not sform_valid:
                error_messages.append('Settings form validation failed.')
            if not meta_forms_valid:
                error_messages.append('Meta data form validation failed.')
            if not product_meta_property_formset_valid:
                error_messages.append('Product meta property form validation failed.')

            if error_messages:
                for msg in error_messages:
                    messages.error(self.request, msg)
            else:
                messages.error(
                    self.request,
                    _('We could not save your changes. See below for details.'),
                )
            return self.form_invalid(form)

    @staticmethod
    def reset_timezone(zone, dt):
        return localize_datetime(dt, zone)

    @cached_property
    def product_meta_property_formset(self):
        formsetclass = inlineformset_factory(
            Event,
            ProductMetaProperty,
            form=ProductMetaPropertyForm,
            can_order=False,
            can_delete=True,
            extra=0,
        )
        return formsetclass(
            self.request.POST if self.request.method == 'POST' else None,
            prefix='product-meta-property',
            instance=self.object,
            queryset=self.object.product_meta_properties.all(),
        )

    def save_product_meta_property_formset(self, obj):
        for form in self.product_meta_property_formset.initial_forms:
            if form in self.product_meta_property_formset.deleted_forms:
                if not form.instance.pk:
                    continue
                form.instance.delete()
                form.instance.pk = None
            elif form.has_changed():
                form.save()

        for form in self.product_meta_property_formset.extra_forms:
            if not form.has_changed():
                continue
            if self.product_meta_property_formset._should_delete_form(form):
                continue
            form.instance.event = obj
            form.save()


class EventPlugins(
    EventSettingsViewMixin,
    EventPermissionRequiredMixin,
    TemplateView,
    SingleObjectMixin,
):
    model = Event
    context_object_name = 'event'
    permission = 'can_change_event_settings'
    template_name = 'pretixcontrol/event/plugins.html'

    def get_object(self, queryset=None) -> Event:
        return self.request.event

    @cached_property
    def hidden_from_organizer(self):
        hidden_from_organizer = GlobalPluginConfig.get_hidden_from_organizer_modules()
        if settings.DISABLE_NEW_BANK_TRANSFER_PAYMENTS:
            hidden_from_organizer = hidden_from_organizer.union(BANK_TRANSFER_PLUGIN_MODULES)
        return hidden_from_organizer

    def get_context_data(self, *args, **kwargs) -> dict:
        context = super().get_context_data(*args, **kwargs)
        plugins = [
            p for p in get_all_plugins(self.object)
            if not p.name.startswith('.')
            and getattr(p, 'visible', True)
            and p.module not in self.hidden_from_organizer
        ]
        order = [
            'FEATURE',
            'PAYMENT',
            'INTEGRATION',
            'CUSTOMIZATION',
            'FORMAT',
            'API',
        ]
        labels = {
            'FEATURE': _('Features'),
            'PAYMENT': _('Payment providers'),
            'INTEGRATION': _('Integrations'),
            'CUSTOMIZATION': _('Customizations'),
            'FORMAT': _('Output and export formats'),
            'API': _('API features'),
        }
        context['plugins'] = sorted(
            [
                (c, labels.get(c, c), list(plist))
                for c, plist in groupby(
                    sorted(plugins, key=lambda p: str(getattr(p, 'category', _('Other')))),
                    lambda p: str(getattr(p, 'category', _('Other'))),
                )
            ],
            key=lambda c: (order.index(c[0]), c[1]) if c[0] in order else (999, str(c[1])),
        )
        context['plugins_active'] = self.object.get_plugins()
        return context

    def get(self, request, *args, **kwargs):
        self.object = self.get_object()
        context = self.get_context_data(object=self.object)
        return self.render_to_response(context)

    def post(self, request, *args, **kwargs):
        self.object = self.get_object()

        plugins_available = {
            p.module: p
            for p in get_all_plugins(self.object)
            if not p.name.startswith('.')
            and getattr(p, 'visible', True)
            and p.module not in self.hidden_from_organizer
        }

        with transaction.atomic():
            allow_restricted = request.user.has_active_staff_session(request.session.session_key)

            for key, value in request.POST.items():
                if key.startswith('plugin:'):
                    module = key.split(':')[1]
                    if settings.DISABLE_NEW_BANK_TRANSFER_PAYMENTS and module in BANK_TRANSFER_PLUGIN_MODULES:
                        continue
                    if value == 'enable' and module in plugins_available:
                        if getattr(plugins_available[module], 'restricted', False):
                            if not allow_restricted:
                                continue

                        self.request.event.log_action(
                            'eventyay.event.plugins.enabled',
                            user=self.request.user,
                            data={'plugin': module},
                        )
                        self.object.enable_plugin(module, allow_restricted=allow_restricted)
                    else:
                        self.request.event.log_action(
                            'eventyay.event.plugins.disabled',
                            user=self.request.user,
                            data={'plugin': module},
                        )
                        self.object.disable_plugin(module)
            self.object.save()
        messages.success(self.request, _('Your changes have been saved.'))
        return redirect(self.get_success_url())

    def get_success_url(self) -> str:
        return reverse(
            'control:event.settings.plugins',
            kwargs={
                'organizer': self.get_object().organizer.slug,
                'event': self.get_object().slug,
            },
        )


class PaymentProviderSettings(
    EventSettingsViewMixin,
    EventPermissionRequiredMixin,
    TemplateView,
    SingleObjectMixin,
):
    model = Event
    context_object_name = 'event'
    permission = 'can_change_event_settings'
    template_name = 'pretixcontrol/event/payment_provider.html'

    def get_success_url(self) -> str:
        return reverse(
            'control:event.settings.payment',
            kwargs={
                'organizer': self.get_object().organizer.slug,
                'event': self.get_object().slug,
            },
        )

    @cached_property
    def object(self):
        return self.request.event

    def get_object(self, queryset=None):
        return self.object

    @cached_property
    def provider(self):
        provider = self.request.event.get_payment_providers(for_new_payment=True).get(self.kwargs['provider'])
        return provider

    @cached_property
    def form(self):
        form = ProviderForm(
            obj=self.request.event,
            settingspref=self.provider.settings.get_prefix(),
            data=(self.request.POST if self.request.method == 'POST' else None),
            files=(self.request.FILES if self.request.method == 'POST' else None),
            provider=self.provider,
        )
        form.fields = OrderedDict(
            [
                ('%s%s' % (self.provider.settings.get_prefix(), k), v)
                for k, v in self.provider.settings_form_fields.items()
            ]
        )
        form.prepare_fields()
        return form

    def dispatch(self, request, *args, **kwargs):
        if not self.provider:
            messages.error(
                self.request,
                _('This payment provider does not exist or the respective plugin is disabled.'),
            )
            return redirect(self.get_success_url())
        return super().dispatch(request, *args, **kwargs)

    @cached_property
    def settings_content(self):
        return self.provider.settings_content_render(self.request)

    def get_context_data(self, *args, **kwargs) -> dict:
        context = super().get_context_data(*args, **kwargs)
        context['form'] = self.form
        context['provider'] = self.provider
        context['settings_content'] = self.settings_content
        return context

    @transaction.atomic
    def post(self, request, *args, **kwargs):
        if self.form.is_valid():
            if self.form.has_changed():
                self.request.event.log_action(
                    'eventyay.event.payment.provider.' + self.provider.identifier,
                    user=self.request.user,
                    data={k: self.form.cleaned_data.get(k) for k in self.form.changed_data},
                )
                self.form.save()
            messages.success(self.request, _('Your changes have been saved.'))
            return redirect(self.get_success_url())
        else:
            messages.error(
                self.request,
                _('We could not save your changes. See below for details.'),
            )
            return self.get(request)


class EventSettingsFormView(EventPermissionRequiredMixin, DecoupleMixin, FormView):
    model = Event
    permission = 'can_change_event_settings'

    def get_context_data(self, *args, **kwargs) -> dict:
        context = super().get_context_data(*args, **kwargs)
        return context

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs['obj'] = self.request.event
        return kwargs

    def form_success(self):
        pass

    @transaction.atomic
    def post(self, request, *args, **kwargs):
        form = self.get_form()
        if form.is_valid():
            form.save()
            self._save_decoupled(form)
            if form.has_changed():
                self.request.event.log_action(
                    'eventyay.event.settings',
                    user=self.request.user,
                    data={
                        k: (
                            form.cleaned_data.get(k).name
                            if isinstance(form.cleaned_data.get(k), File)
                            else form.cleaned_data.get(k)
                        )
                        for k in form.changed_data
                    },
                )
            self.form_success()
            messages.success(self.request, _('Your changes have been saved.'))
            return redirect(self.get_success_url())
        else:
            messages.error(
                self.request,
                _('We could not save your changes. See below for details.'),
            )
            return self.render_to_response(self.get_context_data(form=form))


class PaymentSettings(EventSettingsViewMixin, EventSettingsFormView):
    template_name = 'pretixcontrol/event/payment.html'
    form_class = PaymentSettingsForm
    permission = 'can_change_event_settings'

    def get_success_url(self) -> str:
        return reverse(
            'control:event.settings.payment',
            kwargs={
                'organizer': self.request.organizer.slug,
                'event': self.request.event.slug,
            },
        )

    def get_context_data(self, *args, **kwargs) -> dict:
        context = super().get_context_data(*args, **kwargs)
        context['providers'] = sorted(
            [
                p
                for p in self.request.event.get_payment_providers(for_new_payment=True).values()
                if not (p.is_implicit(self.request) if callable(p.is_implicit) else p.is_implicit)
                and (p.settings_form_fields or p.settings_content_render(self.request))
            ],
            key=lambda s: s.verbose_name,
        )

        sales_channels = get_all_sales_channels()
        for p in context['providers']:
            p.show_enabled = p.is_enabled
            p.sales_channels = [
                sales_channels[channel]
                for channel in p.settings.get('_restrict_to_sales_channels', as_type=list, default=['web'])
            ]
            if p.is_meta:
                p.show_enabled = p.settings._enabled in (True, 'True')
        return context


class InvoiceSettings(EventSettingsViewMixin, EventSettingsFormView):
    model = Event
    form_class = InvoiceSettingsForm
    template_name = 'pretixcontrol/event/invoicing.html'
    permission = 'can_change_event_settings'

    def get_success_url(self) -> str:
        if 'preview' in self.request.POST:
            return reverse(
                'control:event.settings.invoice.preview',
                kwargs={
                    'organizer': self.request.event.organizer.slug,
                    'event': self.request.event.slug,
                },
            )
        return reverse(
            'control:event.settings.invoice',
            kwargs={
                'organizer': self.request.event.organizer.slug,
                'event': self.request.event.slug,
            },
        )


class CancelSettings(EventSettingsViewMixin, EventSettingsFormView):
    model = Event
    form_class = CancelSettingsForm
    template_name = 'pretixcontrol/event/cancel.html'
    permission = 'can_change_event_settings'

    def get_success_url(self) -> str:
        return reverse(
            'control:event.settings.cancel',
            kwargs={
                'organizer': self.request.event.organizer.slug,
                'event': self.request.event.slug,
            },
        )

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data()

        # Check notification settings with fallback for errors
        try:
            ctx['gets_notification'] = self.request.user.notifications_send and (
                (
                    self.request.user.notification_settings.filter(
                        event=self.request.event,
                        action_type='eventyay.event.order.refund.requested',
                        enabled=True,
                    ).exists()
                )
                or (
                    self.request.user.notification_settings.filter(
                        event__isnull=True,
                        action_type='eventyay.event.order.refund.requested',
                        enabled=True,
                    ).exists()
                    and not self.request.user.notification_settings.filter(
                        event=self.request.event,
                        action_type='eventyay.event.order.refund.requested',
                        enabled=False,
                    ).exists()
                )
            )
        except Exception as e:
            # Log unexpected errors for debugging while maintaining functionality
            logging.getLogger(__name__).warning(
                'Error checking notification settings for user %s: %s',
                getattr(self.request.user, 'pk', 'unknown'),
                str(e),
                exc_info=True,
            )
            ctx['gets_notification'] = False

        return ctx


class InvoicePreview(EventPermissionRequiredMixin, View):
    permission = 'can_change_event_settings'

    def get(self, request, *args, **kwargs):
        fname, ftype, fcontent = build_preview_invoice_pdf(request.event)
        if isinstance(fcontent, bytes):
            resp = FileResponse(io.BytesIO(fcontent), content_type=ftype)
        else:
            resp = HttpResponse(fcontent, content_type=ftype)
        resp['Content-Disposition'] = f'inline; filename="{fname}"'
        resp.xframe_options_exempt = True
        return resp





class DisplaySettings(View):
    def get(self, request, *wargs, **kwargs):
        return redirect(
            reverse(
                'control:event.settings',
                kwargs={
                    'organizer': self.request.event.organizer.slug,
                    'event': self.request.event.slug,
                },
            )
            + '#tab-0-3-open'
        )


class MailSettings(EventSettingsViewMixin, EventSettingsFormView):
    model = Event
    form_class = MailSettingsForm
    template_name = 'pretixcontrol/event/mail.html'
    permission = 'can_change_event_settings'

    def get_success_url(self) -> str:
        return reverse(
            'control:event.settings.mail',
            kwargs={
                'organizer': self.request.event.organizer.slug,
                'event': self.request.event.slug,
            },
        )

    def get_form(self):
        form = super().get_form()

        exclude_fields = [
            # Fields now managed in the common Email settings tab
            'mail_prefix',
            'mail_from',
            'mail_from_name',
            'mail_reply_to',
            'mail_bcc',
            'mail_text_signature',
            'mail_html_renderer',
            'mail_attach_tickets',
            'mail_attach_ical',
            'mail_sales_channel_placed_paid',
            'mail_sales_channel_download_reminder',
            # Email-content template fields (edited per-email on dedicated pages)
            'mail_text_order_placed',
            'mail_send_order_placed_attendee',
            'mail_text_order_placed_attendee',
            'mail_text_order_paid',
            'mail_send_order_paid_attendee',
            'mail_text_order_paid_attendee',
            'mail_text_order_free',
            'mail_send_order_free_attendee',
            'mail_text_order_free_attendee',
            'mail_text_meetup_registration',
            'mail_send_meetup_registration_attendee',
            'mail_text_meetup_registration_attendee',
            'mail_text_resend_link',
            'mail_text_resend_all_links',
            'mail_text_order_changed',
            'mail_days_order_expire_warning',
            'mail_text_order_expire_warning',
            'mail_text_waiting_list',
            'mail_text_order_canceled',
            'mail_text_order_custom_mail',
            'mail_text_download_reminder',
            'mail_send_download_reminder_attendee',
            'mail_text_download_reminder_attendee',
            'mail_days_download_reminder',
            'mail_sales_channel_download_reminder',
            'mail_text_order_placed_require_approval',
            'mail_text_order_approved',
            'mail_text_order_approved_free',
            'mail_text_order_denied',
        ]

        for field in exclude_fields:
            form.fields.pop(field, None)

        return form

    @transaction.atomic
    def post(self, request, *args, **kwargs):
        form = self.get_form()
        if form.is_valid():
            form.save()
            if form.has_changed():
                self.request.event.log_action(
                    'eventyay.event.settings',
                    user=self.request.user,
                    data={k: form.cleaned_data.get(k) for k in form.changed_data},
                )

            messages.success(self.request, _('Your changes have been saved.'))
            return redirect(self.get_success_url())
        else:
            messages.error(
                self.request,
                _('We could not save your changes. See below for details.'),
            )
            return self.get(request)


# Exceptions a malformed mail template can raise while interpolating
# placeholders (str.format_map / attribute / index lookups on sample values).
# They are turned into a 400 validation response instead of an HTTP 500.
TEMPLATE_FORMAT_ERRORS = (ValueError, KeyError, IndexError, AttributeError, TypeError)


class MailSettingsPreview(EventPermissionRequiredMixin, View):
    permission = 'can_change_event_settings'

    # return the origin text if key is missing in dict
    class SafeDict(dict):
        def __missing__(self, key):
            return '{' + key + '}'

    # create index-language mapping
    @cached_property
    def supported_locale(self):
        locales = {}
        for idx, val in enumerate(settings.LANGUAGES):
            if val[0] in self.request.event.settings.locales:
                locales[str(idx)] = val[0]
        return locales

    # get all supported placeholders with dummy values
    def placeholders(self, product):
        ctx = {}
        url_pattern = re.compile(r'^(https?://|www\.)[^\s]+$')

        for p in get_available_placeholders(self.request.event, MailSettingsForm.base_context[product]).values():
            sample = p.render_sample(self.request.event)
            s = str(sample).strip()

            # Markdown list samples (e.g. {orders}) stay raw so markdown_compile_email
            # renders the list; its output is bleach-cleaned either way.
            if s.startswith('*') or is_placeholder_html_sample(sample):
                ctx[p.identifier] = s
            elif url_pattern.match(s):
                ctx[p.identifier] = f'<a href="{s}" target="_blank" rel="noopener noreferrer">{s}</a>'
            else:
                ctx[p.identifier] = '<span class="placeholder" title="{}">{}</span>'.format(
                    _('This value will be replaced based on dynamic parameters.'),
                    html.escape(s),
                )
        return self.SafeDict(ctx)

    @staticmethod
    def _invalid_template_response():
        return JsonResponse(
            {
                'error': _(
                    'Invalid email template! '
                    'Please check that you don’t have stray { or } somewhere, '
                    'and that there are no spaces inside the {} blocks.'
                )
            },
            status=400,
        )

    def post(self, request, *args, **kwargs):
        preview_product = request.POST.get('product', '')
        if preview_product not in MailSettingsForm.base_context:
            return HttpResponseBadRequest(_('invalid product'))

        # Meetup-only templates must not be previewed on non-meetup events.
        meetup_only = {
            'mail_text_meetup_registration',
            'mail_text_meetup_registration_attendee',
        }
        if preview_product in meetup_only and not is_meetup_event(request.event):
            return HttpResponseBadRequest(_('invalid product'))

        regex = r'^' + re.escape(preview_product) + r'_(?P<idx>[\d+])$'
        msgs = {}
        for k, v in request.POST.items():
            # only accept allowed fields
            matched = re.search(regex, k)
            if matched is not None:
                idx = matched.group('idx')
                if idx in self.supported_locale:
                    locale = self.supported_locale[idx]
                    with language(locale, self.request.event.settings.region):
                        if is_tiptap_email_html(v):
                            # Bodies edited with the Tiptap email editor are already
                            # HTML; sanitize, then expand {placeholder} tokens and chips.
                            safe_html = sanitize_email_html(v)
                            try:
                                msgs[locale] = expand_email_preview_placeholders(
                                    safe_html,
                                    self.request.event,
                                    locale=locale,
                                    base_parameters=MailSettingsForm.base_context[preview_product],
                                )
                            except TEMPLATE_FORMAT_ERRORS:
                                return self._invalid_template_response()
                            continue
                        try:
                            formatted = v.format_map(self.placeholders(preview_product))
                        except TEMPLATE_FORMAT_ERRORS:
                            return self._invalid_template_response()
                        msgs[locale] = markdown_compile_email(formatted)

        return JsonResponse({'product': preview_product, 'msgs': msgs})


class MailSettingsRendererPreview(MailSettingsPreview):
    permission = 'can_change_event_settings'

    def post(self, request, *args, **kwargs):
        return HttpResponse(status=405)

    def get(self, request, *args, **kwargs):
        v = str(request.event.settings.mail_text_order_placed)
        v = v.format_map(self.placeholders('mail_text_order_placed'))
        renderers = request.event.get_html_mail_renderers()
        if request.GET.get('renderer') in renderers:
            with rolledback_transaction():
                order = request.event.orders.create(
                    status=Order.STATUS_PENDING,
                    datetime=now(),
                    expires=now(),
                    code='PREVIEW',
                    total=119,
                )
                product = request.event.products.create(
                    name=gettext('Sample product'),
                    default_price=42.23,
                    description=gettext('Sample product description'),
                )
                order.positions.create(
                    product=product,
                    attendee_name_parts={'_legacy': gettext('John Doe')},
                    price=product.default_price,
                    subevent=request.event.subevents.last(),
                )
                v = renderers[request.GET.get('renderer')].render(
                    v,
                    str(request.event.settings.mail_text_signature),
                    gettext('Your order: %(code)s') % {'code': order.code},
                    order,
                    position=None,
                )
                r = HttpResponse(v, content_type='text/html')
                r._csp_ignore = True
                return r
        else:
            raise Http404(_('Unknown e-mail renderer.'))


class EditorEmailPreview(EventPermissionRequiredMixin, View):
    """AJAX endpoint for previewing email body HTML from the Tiptap email editor.

    Supports two request formats:

    1. JSON body ``{ "html": "<p>...</p>", "locale": "en" }`` — used by the
       toolbar popup preview button.  Returns ``{ "html": "<p>...</p>" }``.

    2. Form-encoded body with ``body_<locale>`` fields (one per locale) — used
       by the tab-based Edit/Preview component (richtextPreview.js).
       Returns ``{ "previews": { "en": "...", "de": "..." } }``.
    """

    permission = ('can_change_orders', 'can_change_event_settings', 'can_change_vouchers')

    def post(self, request, *args, **kwargs):
        content_type = request.content_type or ''

        if 'application/json' in content_type:
            return self._handle_json(request)
        return self._handle_form(request)

    def _handle_json(self, request):
        try:
            payload = json.loads(request.body)
        except (json.JSONDecodeError, UnicodeDecodeError):
            return HttpResponseBadRequest('Invalid JSON body')

        raw_html = payload.get('html', '')
        if not isinstance(raw_html, str):
            return HttpResponseBadRequest('html must be a string')

        locale = payload.get('locale')
        if locale is not None and not isinstance(locale, str):
            return HttpResponseBadRequest('locale must be a string')

        safe_html = sanitize_email_html(raw_html)
        preview_html = expand_email_preview_placeholders(
            safe_html,
            request.event,
            locale=locale or None,
            preview_context=request.GET.get('context'),
        )
        return JsonResponse({'html': preview_html})

    def _handle_form(self, request):
        event = request.event
        previews = {}

        for key, values in request.POST.lists():
            if not key.startswith('body_') or not values:
                continue
            locale = key[5:]
            body = values[0]
            if not body:
                continue
            safe_html = sanitize_email_html(body)
            previews[locale] = expand_email_preview_placeholders(
                safe_html,
                event,
                locale=locale,
                preview_context=request.GET.get('context'),
            )

        if not previews:
            body = request.POST.get('body', '')
            if body:
                safe_html = sanitize_email_html(body)
                event_locales = list(event.settings.locales)
                previews[event_locales[0] if event_locales else 'en'] = expand_email_preview_placeholders(
                    safe_html,
                    event,
                    preview_context=request.GET.get('context'),
                )

        return JsonResponse({'previews': previews})


class TicketSettingsPreview(EventPermissionRequiredMixin, View):
    permission = 'can_change_event_settings'

    @cached_property
    def output(self):
        responses = register_ticket_outputs.send(self.request.event)
        for receiver, response in responses:
            provider = response(self.request.event)
            if provider.identifier == self.kwargs.get('output'):
                return provider

    def get(self, request, *args, **kwargs):
        if not self.output:
            messages.error(request, _('You requested an invalid ticket output type.'))
            return redirect(self.get_error_url())

        fname, mimet, data = tickets.preview(self.request.event.pk, self.output.identifier)
        if isinstance(data, bytes):
            resp = FileResponse(io.BytesIO(data), content_type=mimet)
        else:
            resp = HttpResponse(data, content_type=mimet)
        ftype = fname.split('.')[-1]
        resp['Content-Disposition'] = f'inline; filename="ticket-preview.{ftype}"'
        resp.xframe_options_exempt = True
        return resp

    def get_error_url(self) -> str:
        return reverse(
            'control:event.settings.tickets',
            kwargs={
                'organizer': self.request.event.organizer.slug,
                'event': self.request.event.slug,
            },
        )


class TicketSettings(EventSettingsViewMixin, EventPermissionRequiredMixin, FormView):
    model = Event
    form_class = TicketSettingsForm
    template_name = 'pretixcontrol/event/tickets.html'
    permission = 'can_change_event_settings'

    def get_context_data(self, *args, **kwargs) -> dict:
        context = super().get_context_data(*args, **kwargs)
        context['providers'] = self.provider_forms

        context['any_enabled'] = False
        responses = register_ticket_outputs.send(self.request.event)
        for receiver, response in responses:
            provider = response(self.request.event)
            if provider.identifier == 'badge':
                continue
            if provider.is_enabled:
                context['any_enabled'] = True
                break

        return context

    def get_success_url(self) -> str:
        return reverse(
            'control:event.settings.tickets',
            kwargs={
                'organizer': self.request.event.organizer.slug,
                'event': self.request.event.slug,
            },
        )

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs['obj'] = self.request.event
        return kwargs

    def get_form(self, form_class=None):
        form = super().get_form(form_class)
        form.prepare_fields()
        return form

    def form_invalid(self, form):
        messages.error(self.request, _('We could not save your changes. See below for details.'))
        return super().form_invalid(form)

    @transaction.atomic
    def post(self, request, *args, **kwargs):
        success = True
        for provider in self.provider_forms:
            if provider.form.is_valid():
                provider.form.save()
                if provider.form.has_changed():
                    self.request.event.log_action(
                        'eventyay.event.tickets.provider.' + provider.identifier,
                        user=self.request.user,
                        data={
                            k: (
                                provider.form.cleaned_data.get(k).name
                                if isinstance(provider.form.cleaned_data.get(k), File)
                                else provider.form.cleaned_data.get(k)
                            )
                            for k in provider.form.changed_data
                        },
                    )
                    tickets.invalidate_cache.apply_async(
                        kwargs={
                            'event': self.request.event.pk,
                            'provider': provider.identifier,
                        }
                    )
            else:
                success = False
        form = self.get_form(self.get_form_class())
        if success and form.is_valid():
            form.save()
            if form.has_changed():
                self.request.event.log_action(
                    'eventyay.event.tickets.settings',
                    user=self.request.user,
                    data={k: form.cleaned_data.get(k) for k in form.changed_data},
                )

            messages.success(self.request, _('Your changes have been saved.'))
            return redirect(self.get_success_url())
        else:
            return self.form_invalid(form)

    @cached_property
    def provider_forms(self) -> list:
        providers = []
        responses = register_ticket_outputs.send(self.request.event)
        for receiver, response in responses:
            provider = response(self.request.event)
            if provider.identifier == 'badge':
                continue
            provider.form = ProviderForm(
                obj=self.request.event,
                settingspref=f'ticketoutput_{provider.identifier}_',
                data=(self.request.POST if self.request.method == 'POST' else None),
                files=(self.request.FILES if self.request.method == 'POST' else None),
            )
            provider.form.fields = OrderedDict(
                [(f'ticketoutput_{provider.identifier}_{k}', v) for k, v in provider.settings_form_fields.items()]
            )
            provider.settings_content = provider.settings_content_render(self.request)
            provider.form.prepare_fields()

            provider.evaluated_preview_allowed = True
            if not provider.preview_allowed:
                provider.evaluated_preview_allowed = False
            else:
                for k, v in provider.settings_form_fields.items():
                    if v.required and not self.request.event.settings.get(
                        f'ticketoutput_{provider.identifier}_{k}'
                    ):
                        provider.evaluated_preview_allowed = False
                        break

            providers.append(provider)
        return providers


class EventPermissions(EventSettingsViewMixin, EventPermissionRequiredMixin, TemplateView):
    template_name = 'pretixcontrol/event/permissions.html'


class EventLive(EventPermissionRequiredMixin, View):
    permission = 'can_change_event_settings'

    def _central_url(self):
        return reverse(
            'eventyay_common:event.live',
            kwargs={
                'organizer': self.request.event.organizer.slug,
                'event': self.request.event.slug,
            },
        )

    def get(self, request, *args, **kwargs):
        return redirect(self._central_url())

    def post(self, request, *args, **kwargs):
        return redirect(self._central_url())


class EventDelete(RecentAuthenticationRequiredMixin, EventPermissionRequiredMixin, FormView):
    permission = 'can_change_event_settings'
    template_name = 'pretixcontrol/event/delete.html'
    form_class = EventDeleteForm

    def post(self, request, *args, **kwargs):
        if not self.request.event.allow_delete():
            messages.error(self.request, _('This event can not be deleted.'))
            return self.get(self.request, *self.args, **self.kwargs)
        return super().post(request, *args, **kwargs)

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs['event'] = self.request.event
        return kwargs

    def form_valid(self, form):
        try:
            with transaction.atomic():
                self.request.organizer.log_action(
                    'eventyay.event.deleted',
                    user=self.request.user,
                    data={
                        'event_id': self.request.event.pk,
                        'name': str(self.request.event.name),
                        'slug': self.request.event.slug,
                        'logentries': list(self.request.event.logentry_set.values_list('pk', flat=True)),
                    },
                )
                self.request.event.delete_sub_objects()
                self.request.event.delete()
            messages.success(self.request, _('The event has been deleted.'))
            return redirect(self.get_success_url())
        except ProtectedError:
            messages.error(
                self.request,
                _(
                    'The event could not be deleted as some constraints (e.g. data created by '
                    'plug-ins) do not allow it.'
                ),
            )
            return self.get(self.request, *self.args, **self.kwargs)

    def get_success_url(self) -> str:
        return reverse('eventyay_common:dashboard')


class EventAnonymizationAccessMixin(RecentAuthenticationRequiredMixin, EventPermissionRequiredMixin):
    def dispatch(self, request, *args, **kwargs):
        if not (
            is_event_core_team_member(request.user, request.event)
            or (request.user.is_authenticated and request.user.has_active_staff_session(request.session.session_key))
        ):
            raise PermissionDenied(_('Only members of the Core Organizing Team can anonymize ticketing data.'))
        return super().dispatch(request, *args, **kwargs)


class EventAnonymize(EventAnonymizationAccessMixin, FormView):
    """
    Anonymize the buyer and attendee identity of every order of the event.

    Only members of the Core Organizing Team or platform administrators with an active staff session may open
    this page, and only once the event has ended and the waiting period configured by the platform
    administrators has passed.
    """

    permission = 'can_change_event_settings'
    template_name = 'pretixcontrol/event/anonymize.html'
    form_class = EventAnonymizeForm

    @cached_property
    def run(self):
        return EventAnonymizationRun.objects.filter(event=self.request.event).first()

    @cached_property
    def available_from(self):
        return anonymization_available_from(self.request.event)

    @property
    def waiting_period_over(self) -> bool:
        return self.available_from is not None and now() >= self.available_from

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs['event'] = self.request.event
        kwargs['run'] = self.run
        return kwargs

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        event = self.request.event
        orders = Order.objects.filter(event=event)
        finished = bool(self.run and self.run.status == EventAnonymizationRun.Status.COMPLETED)
        stalled = bool(self.run and is_anonymization_run_stalled(self.run))
        running = bool(self.run and self.run.status == EventAnonymizationRun.Status.RUNNING and not stalled)
        ctx.update(
            run=self.run,
            available_from=self.available_from,
            waiting_period_over=self.waiting_period_over,
            order_count=orders.count(),
            remaining_order_count=orders.filter(is_anonymized=False).count(),
            position_count=OrderPosition.all.filter(order__event=event, order__is_anonymized=False).count(),
            invoice_count=Invoice.objects.filter(event=event, order__is_anonymized=False).count(),
            export_form=AnonymizationExportForm()
            if self.run is None or self.run.status == EventAnonymizationRun.Status.FAILED
            else None,
            finished=finished,
            running=running,
        )
        return ctx

    def get_success_url(self) -> str:
        return reverse(
            'control:event.anonymize',
            kwargs={'organizer': self.request.organizer.slug, 'event': self.request.event.slug},
        )

    def post(self, request, *args, **kwargs):
        if not self.waiting_period_over:
            messages.error(request, _('The waiting period after this event has not ended.'))
            return redirect(self.get_success_url())
        if (
            self.run
            and self.run.status != EventAnonymizationRun.Status.FAILED
            and not is_anonymization_run_stalled(self.run)
        ):
            messages.error(request, _('The ticketing data of this event is already being anonymized or has been.'))
            return redirect(self.get_success_url())
        return super().post(request, *args, **kwargs)

    def form_valid(self, form):
        event = self.request.event
        with transaction.atomic():
            # Two requests must not both pass the admission check, so they queue up on the event row first.
            Event.objects.select_for_update().filter(pk=event.pk).first()
            run, created = EventAnonymizationRun.objects.get_or_create(
                event=event,
                defaults={
                    'trigger': EventAnonymizationRun.Trigger.MANUAL,
                    'requested_by': self.request.user,
                    'keep_trash': form.cleaned_data.get('keep_trash', False),
                },
            )
            if not created:
                run = EventAnonymizationRun.objects.select_for_update().get(pk=run.pk)
                if run.status != EventAnonymizationRun.Status.FAILED and not is_anonymization_run_stalled(run):
                    messages.error(
                        self.request, _('The ticketing data of this event is already being anonymized or has been.')
                    )
                    return redirect(self.get_success_url())
                update_fields = ['status', 'started', 'error', 'finished']
                if can_change_run_keep_trash(run) and 'keep_trash' in form.cleaned_data:
                    run.keep_trash = form.cleaned_data['keep_trash']
                    update_fields.append('keep_trash')
                    if not run.keep_trash or not snapshot_is_live(run):
                        run.snapshot_key = ''
                        # Keep the abandoned path discoverable by cleanup when opting out.
                        run.snapshot_expires = now() if run.snapshot_path and not run.keep_trash else None
                        update_fields += ['snapshot_key', 'snapshot_expires']
                run.status = EventAnonymizationRun.Status.RUNNING
                run.started = now()
                run.error = ''
                run.finished = None
                run.save(update_fields=update_fields)
            mark_anonymization_run_active(run.pk, timeout=ANONYMIZATION_RUN_QUEUE_TIMEOUT)
            event.log_action('eventyay.event.ticketing_data.anonymization.requested', user=self.request.user)
            transaction.on_commit(partial(self._queue_run, run.pk, run.trigger, self.request.user.pk))
        return redirect(self.get_success_url())

    def _queue_run(self, run_pk: int, trigger: str, user_pk: int) -> None:
        event = self.request.event
        try:
            anonymize_event.apply_async(args=(event.pk, trigger, user_pk), kwargs={'run_id': run_pk})
            messages.success(self.request, _('The ticketing data of this event is being anonymized.'))
        except BrokerOperationalError:
            logger.exception('Could not queue the anonymization of event %s', event.pk)
            clear_anonymization_run_active(run_pk)
            # The task never started, so leave the run in a state the page offers to resume.
            with scope(event=event):
                EventAnonymizationRun.objects.filter(pk=run_pk).update(
                    status=EventAnonymizationRun.Status.FAILED, error='QueueUnavailable', finished=now()
                )
            messages.error(
                self.request, _('The anonymization could not be started. Please try again in a few minutes.')
            )


class EventAnonymizationExport(EventAnonymizationAccessMixin, AsyncAction, View):
    permission = 'can_view_orders'
    task = export_anonymization_data
    known_errortypes = ['ValidationError', 'ExportError']

    def post(self, request, *args, **kwargs):
        form = AnonymizationExportForm(request.POST)
        if not form.is_valid():
            return self.error(ValidationError(' '.join(form.errors['categories'])))
        created = now()
        cached_file = CachedFile.objects.create(
            date=created,
            expires=created + timedelta(hours=24),
            filename=f'{request.event.slug}-ticketing-data.zip',
            type='application/zip',
            session_key=request.session.session_key,
            web_download=True,
        )
        return self.do(request.event.pk, str(cached_file.pk), form.cleaned_data['categories'])

    def get_success_message(self, value):
        return None

    def get_success_url(self, value):
        return reverse('cachedfile.download', kwargs={'id': value})

    def get_error_url(self):
        return reverse(
            'control:event.anonymize',
            kwargs={'organizer': self.request.organizer.slug, 'event': self.request.event.slug},
        )


def _csv_text(value):
    """Keep spreadsheet apps from running exported text as a formula."""
    value = str(value)
    if value.startswith(('\t', '\r', '\n')) or value.lstrip().startswith(('=', '+', '-', '@')):
        return f"'{value}"
    return value


def _csv_plain_text(value):
    """Export the text of a value the page shows as HTML, such as a link to an object."""
    return _csv_text(html.unescape(strip_tags(str(value))))


class EventLog(EventPermissionRequiredMixin, PaginationMixin, ListView):
    template_name = 'pretixcontrol/event/logs.html'
    model = LogEntry
    context_object_name = 'logs'

    def get_queryset(self):
        qs = (
            self.request.event.logentry_set.all()
            .select_related('user', 'content_type', 'api_token', 'oauth_application', 'device')
            .order_by('-datetime')
        )
        qs = qs.exclude(action_type__in=OVERVIEW_BANLIST)
        if not self.request.user.has_event_permission(
            self.request.organizer,
            self.request.event,
            'can_view_orders',
            request=self.request,
        ):
            qs = qs.exclude(content_type=ContentType.objects.get_for_model(Order))
        if not self.request.user.has_event_permission(
            self.request.organizer,
            self.request.event,
            'can_view_vouchers',
            request=self.request,
        ):
            qs = qs.exclude(content_type=ContentType.objects.get_for_model(Voucher))
        if not self.request.user.has_event_permission(
            self.request.organizer,
            self.request.event,
            'can_change_event_settings',
            request=self.request,
        ):
            allowed_types = [
                ContentType.objects.get_for_model(Voucher),
                ContentType.objects.get_for_model(Order),
            ]
            if self.request.user.has_event_permission(
                self.request.organizer,
                self.request.event,
                'can_change_items',
                request=self.request,
            ):
                allowed_types += [
                    ContentType.objects.get_for_model(Product),
                    ContentType.objects.get_for_model(ProductCategory),
                    ContentType.objects.get_for_model(Quota),
                    ContentType.objects.get_for_model(Question),
                ]
            qs = qs.filter(content_type__in=allowed_types)

        if self.request.GET.get('user') == 'yes':
            qs = qs.filter(user__isnull=False)
        elif self.request.GET.get('user') == 'no':
            qs = qs.filter(user__isnull=True)
        elif self.request.GET.get('user', '').startswith('d-'):
            qs = qs.filter(device_id=self.request.GET.get('user')[2:])
        elif self.request.GET.get('user'):
            qs = qs.filter(user_id=self.request.GET.get('user'))

        if self.request.GET.get('content_type'):
            qs = qs.filter(content_type=get_object_or_404(ContentType, pk=self.request.GET.get('content_type')))

            if self.request.GET.get('object'):
                qs = qs.filter(object_id=self.request.GET.get('object'))

        query = self.request.GET.get('q', '').strip()
        if query:
            search_filter = (
                Q(action_type__icontains=query)
                | Q(user__fullname__icontains=query)
                | Q(user__email__icontains=query)
                | Q(device__name__icontains=query)
                | Q(api_token__name__icontains=query)
                | Q(oauth_application__name__icontains=query)
            )
            if self.request.user.has_active_staff_session(
                self.request.session.session_key
            ):
                search_filter |= Q(data__icontains=query)

            qs = qs.filter(search_filter)

        return qs

    def get(self, request, *args, **kwargs):
        if request.GET.get('download', '') == 'yes':
            return self._download_csv()
        return super().get(request, *args, **kwargs)

    def _download_csv(self):
        """Export every log entry that matches the current filters, not only the current page.

        The rows are written to a temporary file, which moves to disk once it gets
        large, and the log entries are loaded in chunks, so a long log does not
        have to fit into memory.
        """
        output = tempfile.SpooledTemporaryFile(max_size=10 * 1024 * 1024)
        text = io.TextIOWrapper(output, encoding='utf-8', newline='')
        writer = csv.writer(text, quoting=csv.QUOTE_NONNUMERIC, delimiter=',')
        writer.writerow([_('Date'), _('User'), _('Object'), _('Action')])

        logs = self.get_queryset().exclude_unresolvable_content_types().prefetch_related('content_object')
        for log in logs.iterator(chunk_size=500):
            if log.user:
                user = log.user.get_full_name()
                if log.oauth_application:
                    user = f'{user} ({log.oauth_application.name})'
            elif log.device:
                user = log.device.name
            elif log.api_token:
                user = log.api_token.name
            else:
                user = ''
            writer.writerow(
                [
                    localtime(log.datetime).replace(microsecond=0).isoformat(),
                    _csv_text(user),
                    _csv_plain_text(log.display_object),
                    _csv_plain_text(log.display()),
                ]
            )

        text.flush()
        text.detach()
        output.seek(0)
        return FileResponse(
            output,
            as_attachment=True,
            filename=f'{self.request.event.slug}-logs.csv',
            content_type='text/csv',
        )

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data()
        params = self.request.GET.copy()
        params.pop('q', None)
        params.pop('page', None)
        ctx['clear_search_query'] = params.urlencode()
        # String ids, so the template can compare them with request.GET['user'].
        ctx['userlist'] = [
            {'user__id': str(row['user__id']), 'user__email': row['user__email']}
            for row in self.request.event.logentry_set.order_by().distinct().values('user__id', 'user__email')
            if row['user__id']
        ]
        ctx['devicelist'] = (
            self.request.event.logentry_set.order_by('device__name').distinct().values('device__id', 'device__name')
        )
        return ctx


class EventActions(EventPermissionRequiredMixin, ListView):
    template_name = 'pretixcontrol/event/actions.html'
    model = RequiredAction
    context_object_name = 'actions'
    paginate_by = 20
    permission = 'can_change_orders'

    def get_queryset(self):
        qs = self.request.event.requiredaction_set.filter(done=False)
        return qs

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data()
        for a in ctx['actions']:
            a.display = a.display(self.request)
        return ctx


class EventActionDiscard(EventPermissionRequiredMixin, View):
    permission = 'can_change_orders'

    def post(self, request, **kwargs):
        action = get_object_or_404(RequiredAction, event=request.event, pk=kwargs.get('id'))
        action.done = True
        action.user = request.user
        action.save()
        messages.success(request, _('The issue has been marked as resolved!'))
        return redirect(self.get_success_url())

    def get_success_url(self) -> str:
        return reverse(
            'control:event.index',
            kwargs={
                'organizer': self.request.event.organizer.slug,
                'event': self.request.event.slug,
            },
        )


class EventComment(EventPermissionRequiredMixin, View):
    permission = 'can_change_event_settings'

    def post(self, *args, **kwargs):
        form = CommentForm(self.request.POST)
        if form.is_valid():
            self.request.event.comment = form.cleaned_data.get('comment')
            self.request.event.save()
            self.request.event.log_action(
                'eventyay.event.comment',
                user=self.request.user,
                data={'new_comment': form.cleaned_data.get('comment')},
            )
            messages.success(self.request, _('The comment has been updated.'))
        else:
            messages.error(self.request, _('Could not update the comment.'))
        return redirect(self.get_success_url())

    def get(self, *args, **kwargs):
        return HttpResponseNotAllowed(['POST'])

    def get_success_url(self) -> str:
        return reverse(
            'control:event.index',
            kwargs={
                'organizer': self.request.event.organizer.slug,
                'event': self.request.event.slug,
            },
        )


class TaxList(EventSettingsViewMixin, EventPermissionRequiredMixin, PaginationMixin, ListView):
    model = TaxRule
    context_object_name = 'taxrules'
    template_name = 'pretixcontrol/event/tax_index.html'
    permission = 'can_change_event_settings'

    def get_queryset(self):
        return self.request.event.tax_rules.all()


class TaxCreate(EventSettingsViewMixin, EventPermissionRequiredMixin, CreateView):
    model = TaxRule
    form_class = TaxRuleForm
    template_name = 'pretixcontrol/event/tax_edit.html'
    permission = 'can_change_event_settings'
    context_object_name = 'taxrule'

    def get_success_url(self) -> str:
        return reverse(
            'control:event.settings.tax',
            kwargs={
                'organizer': self.request.event.organizer.slug,
                'event': self.request.event.slug,
            },
        )

    def get_initial(self):
        return {'name': LazyI18nString.from_gettext(gettext('VAT'))}

    def post(self, request, *args, **kwargs):
        self.object = None
        form = self.get_form()
        if form.is_valid() and self.formset.is_valid():
            return self.form_valid(form)
        else:
            return self.form_invalid(form)

    @cached_property
    def formset(self):
        return TaxRuleLineFormSet(
            data=self.request.POST if self.request.method == 'POST' else None,
            event=self.request.event,
        )

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx['formset'] = self.formset
        return ctx

    @transaction.atomic
    def form_valid(self, form):
        form.instance.event = self.request.event
        form.instance.custom_rules = json.dumps(
            [f.cleaned_data for f in self.formset.ordered_forms if f not in self.formset.deleted_forms],
            cls=I18nJSONEncoder,
        )
        messages.success(self.request, _('The new tax rule has been created.'))
        ret = super().form_valid(form)
        form.instance.log_action(
            'eventyay.event.taxrule.added',
            user=self.request.user,
            data=dict(form.cleaned_data),
        )
        return ret

    def form_invalid(self, form):
        messages.error(self.request, _('We could not save your changes. See below for details.'))
        return super().form_invalid(form)


class TaxUpdate(EventSettingsViewMixin, EventPermissionRequiredMixin, UpdateView):
    model = TaxRule
    form_class = TaxRuleForm
    template_name = 'pretixcontrol/event/tax_edit.html'
    permission = 'can_change_event_settings'
    context_object_name = 'rule'

    def get_object(self, queryset=None) -> TaxRule:
        try:
            return self.request.event.tax_rules.get(id=self.kwargs['rule'])
        except TaxRule.DoesNotExist:
            raise Http404(_('The requested tax rule does not exist.'))

    def post(self, request, *args, **kwargs):
        self.object = self.get_object(self.get_queryset())
        form = self.get_form()
        if form.is_valid() and self.formset.is_valid():
            return self.form_valid(form)
        else:
            return self.form_invalid(form)

    @cached_property
    def formset(self):
        return TaxRuleLineFormSet(
            data=self.request.POST if self.request.method == 'POST' else None,
            event=self.request.event,
            initial=json.loads(self.object.custom_rules) if self.object.custom_rules else [],
        )

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx['formset'] = self.formset
        return ctx

    @transaction.atomic
    def form_valid(self, form):
        messages.success(self.request, _('Your changes have been saved.'))
        form.instance.custom_rules = json.dumps(
            [f.cleaned_data for f in self.formset.ordered_forms if f not in self.formset.deleted_forms],
            cls=I18nJSONEncoder,
        )
        if form.has_changed():
            self.object.log_action(
                'eventyay.event.taxrule.changed',
                user=self.request.user,
                data={k: form.cleaned_data.get(k) for k in form.changed_data},
            )
        return super().form_valid(form)

    def get_success_url(self) -> str:
        return reverse(
            'control:event.settings.tax',
            kwargs={
                'organizer': self.request.event.organizer.slug,
                'event': self.request.event.slug,
            },
        )

    def form_invalid(self, form):
        messages.error(self.request, _('We could not save your changes. See below for details.'))
        return super().form_invalid(form)


class TaxDelete(EventSettingsViewMixin, EventPermissionRequiredMixin, DeleteView):
    model = TaxRule
    template_name = 'pretixcontrol/event/tax_delete.html'
    permission = 'can_change_event_settings'
    context_object_name = 'taxrule'

    def get_object(self, queryset=None) -> TaxRule:
        try:
            return self.request.event.tax_rules.get(id=self.kwargs['rule'])
        except TaxRule.DoesNotExist:
            raise Http404(_('The requested tax rule does not exist.'))

    @transaction.atomic
    def form_valid(self, form):
        self.object = self.get_object()
        success_url = self.get_success_url()
        if self.object.allow_delete():
            self.object.log_action(action='eventyay.event.taxrule.deleted', user=self.request.user)
            self.object.delete()
            messages.success(self.request, _('The selected tax rule has been deleted.'))
        else:
            messages.error(self.request, _('The selected tax rule can not be deleted.'))
        return redirect(success_url)

    def get_success_url(self) -> str:
        return reverse(
            'control:event.settings.tax',
            kwargs={
                'organizer': self.request.event.organizer.slug,
                'event': self.request.event.slug,
            },
        )

    def get_context_data(self, *args, **kwargs) -> dict:
        context = super().get_context_data(*args, **kwargs)
        context['possible'] = self.object.allow_delete()
        return context


class WidgetSettings(EventSettingsViewMixin, EventPermissionRequiredMixin, FormView):
    template_name = 'pretixcontrol/event/widget.html'
    permission = 'can_change_event_settings'
    form_class = WidgetCodeForm

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs['event'] = self.request.event
        return kwargs

    def form_valid(self, form):
        ctx = self.get_context_data()
        ctx['form'] = form
        ctx['valid'] = True
        return self.render_to_response(ctx)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx['urlprefix'] = settings.SITE_URL.rstrip('/')
        domain = get_event_domain(self.request.event, fallback=True)
        if domain:
            siteurlsplit = urlsplit(settings.SITE_URL)
            if siteurlsplit.port and siteurlsplit.port not in (80, 443):
                domain = '%s:%d' % (domain, siteurlsplit.port)  # noqa: UP031
            ctx['urlprefix'] = f'{siteurlsplit.scheme}://{domain}'
        return ctx


class QuickSetupView(EventPermissionRequiredMixin, FormView):
    template_name = 'pretixcontrol/event/quick_setup.html'
    permission = 'can_change_event_settings'
    form_class = QuickSetupForm

    def dispatch(self, request, *args, **kwargs):
        if request.event.products.exists() or request.event.quotas.exists():
            messages.info(request, _('Your event is not empty, you need to set it up manually.'))
            return redirect(
                reverse(
                    'control:event.index',
                    kwargs={
                        'organizer': request.event.organizer.slug,
                        'event': request.event.slug,
                    },
                )
            )
        return super().dispatch(request, *args, **kwargs)

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs['event'] = self.request.event
        return kwargs

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data()
        ctx['formset'] = self.formset
        return ctx

    def get_initial(self):
        initial = {
            'currency': self.request.event.currency,
            'waiting_list_enabled': True,
            'ticket_download': True,
            'require_registered_account_for_tickets': True,
        }
        draft_str = self.request.event.settings.get('quickstart_draft')
        if draft_str:
            try:
                draft_data = json.loads(draft_str)
                if draft_data.get('form'):
                    initial.update(draft_data['form'])
            except Exception:
                pass
        return initial

    def post(self, request, *args, **kwargs):
        form = self.get_form()
        form_is_valid = form.is_valid()
        formset_is_valid = self.formset.is_valid()
        is_draft = request.POST.get('action') == 'draft'

        if form_is_valid and formset_is_valid and not is_draft:
            named_tickets = [
                f
                for f in self.formset
                if f not in self.formset.deleted_forms
                and f.cleaned_data.get('name')
                and str(f.cleaned_data.get('name')).strip()
            ]
            if not named_tickets:
                form.add_error(None, _('At least one ticket type is required to continue.'))
                form_is_valid = False

            has_paid_ticket = any(
                (f.cleaned_data.get('default_price') or Decimal('0')) > Decimal('0')
                for f in named_tickets
            )
            if has_paid_ticket:
                payment_enabled = any(
                    bool(form.cleaned_data.get(k))
                    for k in (
                        'payment_banktransfer__enabled',
                        'payment_manualpayment__enabled',
                        'payment_stripe__enabled',
                        'payment_paypal__enabled',
                    )
                )
                if not payment_enabled:
                    form.add_error(None, _('At least one payment method is required for paid tickets.'))
                    form_is_valid = False

        if form_is_valid and formset_is_valid:
            return self.form_valid(form)
        else:
            plugins_active = self.request.event.get_plugins()
            payment_plugins = {
                'eventyay.plugins.banktransfer',
                'eventyay.plugins.stripe',
                'eventyay.plugins.paypal',
                'eventyay.plugins.manualpayment',
            }
            if not payment_plugins.intersection(plugins_active):
                messages.error(
                    self.request,
                    _("""We could not save your changes. See below for details.

                To start accepting orders, please activate a payment option.
                ->Open "Plugins" and switch on one or more payment plugins.
                ->Then go to the "Payments" tab to configure your chosen methods.
                Save your changes to begin accepting payments."""),
                )
            else:
                messages.error(self.request, _('We could not save your changes. See below for details.'))
            return self.form_invalid(form)

    @transaction.atomic
    def form_valid(self, form):
        if self.request.POST.get('action') == 'draft':
            draft_tickets = []
            for f in self.formset:
                if f in self.formset.deleted_forms:
                    continue
                name_val = f.cleaned_data.get('name')
                if not name_val or not str(name_val).strip():
                    continue
                draft_tickets.append({
                    'name': name_val.data if hasattr(name_val, 'data') else str(name_val),
                    'default_price': str(f.cleaned_data.get('default_price') or '0.00'),
                    'quota': f.cleaned_data.get('quota'),
                })
            draft_form = {}
            for k, v in form.cleaned_data.items():
                if isinstance(v, Decimal):
                    draft_form[k] = str(v)
                elif isinstance(v, (str, int, float, bool)) or v is None:
                    draft_form[k] = v
            draft_data = {
                'form': draft_form,
                'tickets': draft_tickets,
            }
            self.request.event.settings.set('quickstart_draft', json.dumps(draft_data))

            if form.cleaned_data.get('currency'):
                self.request.event.currency = form.cleaned_data['currency']
                self.request.event.save(update_fields=['currency'])
            if form.cleaned_data.get('show_quota_left') is not None:
                self.request.event.settings.show_quota_left = form.cleaned_data['show_quota_left']
            if form.cleaned_data.get('waiting_list_enabled') is not None:
                self.request.event.settings.waiting_list_enabled = form.cleaned_data['waiting_list_enabled']
            if form.cleaned_data.get('attendee_names_required') is not None:
                self.request.event.settings.attendee_names_required = form.cleaned_data['attendee_names_required']
            if form.cleaned_data.get('ticket_download') is not None:
                self.request.event.settings.ticket_download = form.cleaned_data['ticket_download']
            if form.cleaned_data.get('require_registered_account_for_tickets') is not None:
                self.request.event.settings.require_registered_account_for_tickets = form.cleaned_data['require_registered_account_for_tickets']

            messages.success(
                self.request,
                _('Your draft ticketing setup has been saved.'),
            )
            return redirect(
                reverse(
                    'control:event.index',
                    kwargs={
                        'organizer': self.request.event.organizer.slug,
                        'event': self.request.event.slug,
                    },
                )
            )

        plugins_active = self.request.event.get_plugins()
        if form.cleaned_data['ticket_download']:
            self.request.event.settings.ticket_download = True
            self.request.event.settings.ticketoutput_pdf__enabled = True

            try:
                import pretix_passbook  # noqa
            except ImportError:
                pass
            else:
                if 'eventyay_passbook' not in plugins_active:
                    self.request.event.log_action(
                        'eventyay.event.plugins.enabled',
                        user=self.request.user,
                        data={'plugin': 'eventyay_passbook'},
                    )
                    plugins_active.append('eventyay_passbook')
                self.request.event.settings.ticketoutput_passbook__enabled = True

        else:
            self.request.event.settings.ticket_download = False

        if form.cleaned_data.get('payment_banktransfer__enabled', None):
            if 'eventyay.plugins.banktransfer' not in plugins_active:
                self.request.event.log_action(
                    'eventyay.event.plugins.enabled',
                    user=self.request.user,
                    data={'plugin': 'eventyay.plugins.banktransfer'},
                )
                plugins_active.append('eventyay.plugins.banktransfer')
            self.request.event.settings.payment_banktransfer__enabled = True
            for f in (
                'bank_details',
                'bank_details_type',
                'bank_details_sepa_name',
                'bank_details_sepa_iban',
                'bank_details_sepa_bic',
                'bank_details_sepa_bank',
            ):
                self.request.event.settings.set(
                    'payment_banktransfer_%s' % f,
                    form.cleaned_data.get('payment_banktransfer_%s' % f),
                )

        if form.cleaned_data.get('payment_stripe__enabled', None):
            if 'eventyay.plugins.stripe' not in plugins_active:
                self.request.event.log_action(
                    'eventyay.event.plugins.enabled',
                    user=self.request.user,
                    data={'plugin': 'eventyay.plugins.stripe'},
                )
                plugins_active.append('eventyay.plugins.stripe')

        if form.cleaned_data.get('payment_paypal__enabled', None):
            if 'eventyay.plugins.paypal' not in plugins_active:
                self.request.event.log_action(
                    'eventyay.event.plugins.enabled',
                    user=self.request.user,
                    data={'plugin': 'eventyay.plugins.paypal'},
                )
                plugins_active.append('eventyay.plugins.paypal')

        if form.cleaned_data.get('payment_manualpayment__enabled', None):
            if 'eventyay.plugins.manualpayment' not in plugins_active:
                self.request.event.log_action(
                    'eventyay.event.plugins.enabled',
                    user=self.request.user,
                    data={'plugin': 'eventyay.plugins.manualpayment'},
                )
                plugins_active.append('eventyay.plugins.manualpayment')

        if form.cleaned_data['currency'] != self.request.event.currency:
            self.request.event.currency = form.cleaned_data['currency']
            self.request.event.save(update_fields=['currency'])
            self.request.event.log_action(
                'eventyay.event.changed',
                user=self.request.user,
                data={'currency': form.cleaned_data['currency']},
            )

        self.request.event.settings.show_quota_left = form.cleaned_data['show_quota_left']
        self.request.event.settings.waiting_list_enabled = form.cleaned_data['waiting_list_enabled']
        self.request.event.settings.attendee_names_required = form.cleaned_data['attendee_names_required']
        settings_changed_data = [k for k in form.changed_data if k != 'currency']
        if settings_changed_data:
            self.request.event.log_action(
                'eventyay.event.settings',
                user=self.request.user,
                data={k: self.request.event.settings.get(k) for k in settings_changed_data},
            )
        self.request.event.settings.require_registered_account_for_tickets = form.cleaned_data[
            'require_registered_account_for_tickets'
        ]

        products = []
        category = None
        if form.cleaned_data.get('tax_name') and form.cleaned_data.get('tax_rate') is not None:
            tax_rule = self.request.event.tax_rules.create(
                name=form.cleaned_data['tax_name'],
                rate=form.cleaned_data['tax_rate'],
                price_includes_tax=form.cleaned_data.get('tax_price_includes_tax', True),
            )
            tax_rule.log_action(
                'eventyay.event.taxrule.added',
                user=self.request.user,
                data={
                    'name': str(tax_rule.name),
                    'rate': str(tax_rule.rate),
                    'price_includes_tax': tax_rule.price_includes_tax,
                },
            )
        else:
            tax_rule = self.request.event.tax_rules.first()
        if any(f not in self.formset.deleted_forms for f in self.formset):
            category = self.request.event.categories.create(name=LazyI18nString.from_gettext(gettext('Tickets')))
            category.log_action(
                'eventyay.event.category.added',
                data={'name': gettext('Tickets')},
                user=self.request.user,
            )

        subevent = self.request.event.subevents.first()
        for i, f in enumerate(self.formset):
            if f in self.formset.deleted_forms or not f.has_changed() or not f.cleaned_data.get('name'):
                continue

            product = self.request.event.products.create(
                name=f.cleaned_data['name'],
                category=category,
                active=True,
                default_price=f.cleaned_data['default_price'] or 0,
                tax_rule=tax_rule,
                admission=True,
                position=i,
                sales_channels=list(get_all_sales_channels().keys()),
                available_until=self.request.event.date_to,
            )
            product.log_action(
                'eventyay.event.product.added',
                user=self.request.user,
                data=dict(f.cleaned_data),
            )
            if f.cleaned_data['quota'] or not form.cleaned_data['total_quota']:
                quota = self.request.event.quotas.create(
                    name=str(f.cleaned_data['name']),
                    subevent=subevent,
                    size=f.cleaned_data['quota'],
                )
                quota.log_action(
                    'eventyay.event.quota.added',
                    user=self.request.user,
                    data=dict(f.cleaned_data),
                )
                quota.products.add(product)
            products.append(product)

        if form.cleaned_data['total_quota']:
            quota = self.request.event.quotas.create(
                name=gettext('Tickets'),
                size=form.cleaned_data['total_quota'],
                subevent=subevent,
            )
            quota.log_action(
                'eventyay.event.quota.added',
                user=self.request.user,
                data={'name': gettext('Tickets'), 'size': quota.size},
            )
            quota.products.add(*products)

        self.request.event.plugins = ','.join(plugins_active)
        self.request.event.save()
        self.request.event.settings.delete('quickstart_draft')
        messages.success(
            self.request,
            _(
                'Your changes have been saved. You can now go on with looking at the details '
                'or take your event live to start selling!'
            ),
        )
        return redirect(
            reverse(
                'control:event.live',
                kwargs={
                    'organizer': self.request.event.organizer.slug,
                    'event': self.request.event.slug,
                },
            )
        )

    @cached_property
    def formset(self):
        initial = [
            {
                'name': LazyI18nString.from_gettext(gettext('Standard Ticket')),
                'default_price': Decimal('49.00'),
                'quota': 200,
            },
            {
                'name': LazyI18nString.from_gettext(gettext('Virtual Ticket')),
                'default_price': Decimal('0.00'),
                'quota': 500,
            },
        ]
        draft_str = self.request.event.settings.get('quickstart_draft')
        if draft_str:
            try:
                draft_data = json.loads(draft_str)
                if 'tickets' in draft_data and isinstance(draft_data['tickets'], list):
                    parsed_tickets = []
                    for t in draft_data['tickets']:
                        if not isinstance(t, dict) or 'name' not in t:
                            continue
                        name_val = t.get('name')
                        if not name_val or not str(name_val).strip():
                            continue
                        raw_price = t.get('default_price')
                        if raw_price is None or raw_price == '':
                            price = Decimal('0.00')
                        else:
                            try:
                                price = Decimal(str(raw_price))
                            except (InvalidOperation, TypeError, ValueError):
                                continue
                        quota = t.get('quota')
                        if quota is not None and quota != '':
                            try:
                                quota = int(quota)
                            except (TypeError, ValueError):
                                quota = None
                        else:
                            quota = None
                        parsed_tickets.append({
                            'name': LazyI18nString(name_val) if isinstance(name_val, (dict, str)) else str(name_val),
                            'default_price': price,
                            'quota': quota,
                        })
                    initial = parsed_tickets
            except (json.JSONDecodeError, TypeError, KeyError, ValueError, InvalidOperation):
                pass

        return QuickSetupProductFormSet(
            data=self.request.POST if self.request.method == 'POST' else None,
            event=self.request.event,
            initial=initial if self.request.method != 'POST' else [],
        )
