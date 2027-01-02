import json

from django.contrib import messages
from django.contrib.contenttypes.models import ContentType
from django.core.paginator import Paginator
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils.translation import gettext_lazy as _
from django.views import View
from django.views.generic import CreateView, DeleteView, FormView, ListView, TemplateView, UpdateView

from eventyay.base.models.log import LogEntry
from eventyay.base.models.page import LegalPageRole, Page, resolve_legal_page_status
from eventyay.base.models.privacy import (
    ConsentProvider,
    ConsentRecord,
    SERVICE_PRESETS,
    ThirdPartyService,
    enabled_consent_categories,
)
from eventyay.base.settings import GlobalSettingsObject
from eventyay.control.forms.privacy_admin import (
    LegalPageAssignForm,
    PrivacyCookieConsentForm,
    PrivacyExternalCMPForm,
    PrivacyLegalUrlsForm,
    ThirdPartyServiceForm,
)
from eventyay.control.permissions import AdministratorPermissionRequiredMixin


def record_privacy_audit(user, action_type, target_obj=None, data=None):
    """
    Record an admin privacy configuration change in Eventyay's ``LogEntry`` table.
    """
    model = target_obj.__class__ if target_obj is not None else ThirdPartyService
    object_id = target_obj.pk if target_obj is not None else 0
    return LogEntry.objects.create(
        content_type=ContentType.objects.get_for_model(model),
        object_id=object_id,
        user=user if getattr(user, 'is_authenticated', False) else None,
        action_type=action_type,
        data=json.dumps(data or {}),
    )


def build_privacy_tabs(active_tab):
    tabs = [
        {'key': 'overview', 'label': _('Overview'), 'url': reverse('eventyay_admin:admin.global.privacy')},
        {'key': 'legal', 'label': _('Legal pages'), 'url': reverse('eventyay_admin:admin.global.privacy.legal')},
        {'key': 'consent', 'label': _('Cookie consent'), 'url': reverse('eventyay_admin:admin.global.privacy.consent')},
        {'key': 'services', 'label': _('Third-party services'), 'url': reverse('eventyay_admin:admin.global.privacy.services')},
        {'key': 'external', 'label': _('External CMP'), 'url': reverse('eventyay_admin:admin.global.privacy.external')},
        {'key': 'records', 'label': _('Consent records'), 'url': reverse('eventyay_admin:admin.global.privacy.records')},
        {'key': 'audit', 'label': _('Audit log'), 'url': reverse('eventyay_admin:admin.global.privacy.audit')},
    ]
    for tab in tabs:
        tab['active'] = tab['key'] == active_tab
    return tabs


class PrivacyTabMixin(AdministratorPermissionRequiredMixin):
    active_tab = 'overview'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['privacy_tabs'] = build_privacy_tabs(self.active_tab)
        context['active_privacy_tab'] = self.active_tab
        return context


class PrivacyOverviewView(PrivacyTabMixin, TemplateView):
    template_name = 'pretixcontrol/admin/privacy/overview.html'
    active_tab = 'overview'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        gs = GlobalSettingsObject()
        settings = gs.settings
        provider = settings.get('privacy_consent_provider') or ConsentProvider.DISABLED
        services = list(ThirdPartyService.objects.all())
        enabled_categories = enabled_consent_categories(settings)

        unpublished = [
            service
            for service in services
            if service.enabled and not service.required and service.category not in enabled_categories
        ]
        unclassified_services = [service for service in unpublished if not service.category]
        category_disabled_services = [service for service in unpublished if service.category]

        legal_statuses = [
            resolve_legal_page_status(role.value, settings)
            for role in LegalPageRole
            if role != LegalPageRole.NONE
        ]
        missing_roles = [item for item in legal_statuses if item['status'] != 'published']

        context.update(
            {
                'provider': provider,
                'provider_label': dict(ConsentProvider.choices).get(provider, provider),
                'enabled_categories': enabled_categories,
                'service_count': len(services),
                'enabled_service_count': sum(1 for s in services if s.enabled),
                'consent_record_count': ConsentRecord.objects.count(),
                'legal_statuses': legal_statuses,
                'missing_legal_roles': missing_roles,
                'unclassified_services': unclassified_services,
                'category_disabled_services': category_disabled_services,
                'external_cmp_active': provider == ConsentProvider.EXTERNAL,
                'klaro_active': provider == ConsentProvider.KLARO,
                'missing_cookie_policy': any(
                    item['role'] == LegalPageRole.COOKIE_POLICY.value and item['status'] != 'published'
                    for item in legal_statuses
                ),
                'missing_privacy_policy': any(
                    item['role'] == LegalPageRole.PRIVACY_POLICY.value and item['status'] != 'published'
                    for item in legal_statuses
                ),
            }
        )
        return context


class PrivacyLegalPagesView(PrivacyTabMixin, FormView):
    template_name = 'pretixcontrol/admin/privacy/legal_pages.html'
    form_class = PrivacyLegalUrlsForm
    active_tab = 'legal'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        gs = GlobalSettingsObject()
        role_labels = dict(LegalPageRole.choices)
        legal_statuses = []
        for role in LegalPageRole:
            if role == LegalPageRole.NONE:
                continue
            item = resolve_legal_page_status(role.value, gs.settings)
            item['label'] = role_labels.get(role.value, role.value)
            legal_statuses.append(item)
        context['legal_statuses'] = legal_statuses
        context['assign_form'] = LegalPageAssignForm()
        context['all_pages'] = Page.objects.all().order_by('slug')
        return context

    def form_valid(self, form):
        form.save()
        record_privacy_audit(
            self.request.user,
            'eventyay.privacy.legal_page.updated',
            data={'changed_fields': list(form.changed_data)},
        )
        messages.success(self.request, _('Legal page settings have been saved.'))
        return super().form_valid(form)

    def get_success_url(self):
        return reverse('eventyay_admin:admin.global.privacy.legal')


class PrivacyLegalPageAssignView(AdministratorPermissionRequiredMixin, View):
    def post(self, request, *args, **kwargs):
        form = LegalPageAssignForm(request.POST)
        if form.is_valid():
            page = form.cleaned_data['page']
            was_published = page.is_published
            page.legal_role = form.cleaned_data['legal_role']
            if form.cleaned_data['version']:
                page.version = form.cleaned_data['version']
            page.is_published = bool(form.cleaned_data['is_published'])
            page.save()
            action = (
                'eventyay.privacy.legal_page.published'
                if page.is_published and not was_published
                else 'eventyay.privacy.legal_page.updated'
            )
            record_privacy_audit(
                request.user,
                action,
                target_obj=page,
                data={
                    'slug': page.slug,
                    'legal_role': page.legal_role,
                    'version': page.version,
                    'is_published': page.is_published,
                },
            )
            messages.success(request, _('Legal page assignment updated.'))
        else:
            messages.error(request, _('Could not update legal page assignment.'))
        return redirect('eventyay_admin:admin.global.privacy.legal')


class PrivacyCookieConsentView(PrivacyTabMixin, FormView):
    template_name = 'pretixcontrol/admin/privacy/cookie_consent.html'
    form_class = PrivacyCookieConsentForm
    active_tab = 'consent'

    def form_valid(self, form):
        gs = GlobalSettingsObject()
        old_provider = gs.settings.get('privacy_consent_provider') or ConsentProvider.DISABLED
        form.save()
        new_provider = form.cleaned_data.get('privacy_consent_provider')
        if new_provider != old_provider:
            record_privacy_audit(
                self.request.user,
                'eventyay.privacy.provider.changed',
                data={'old': old_provider, 'new': new_provider},
            )
        cat_changes = [f for f in form.changed_data if f.startswith('privacy_category_')]
        if cat_changes:
            record_privacy_audit(
                self.request.user,
                'eventyay.privacy.category.changed',
                data={'changed': cat_changes},
            )
        messages.success(self.request, _('Cookie consent settings have been saved.'))
        return super().form_valid(form)

    def get_success_url(self):
        return reverse('eventyay_admin:admin.global.privacy.consent')


class PrivacyExternalCMPView(PrivacyTabMixin, FormView):
    template_name = 'pretixcontrol/admin/privacy/external_cmp.html'
    form_class = PrivacyExternalCMPForm
    active_tab = 'external'

    def form_valid(self, form):
        form.save()
        record_privacy_audit(
            self.request.user,
            'eventyay.privacy.external_cmp.changed',
            data={
                'provider_name': form.cleaned_data.get('privacy_cmp_provider_name', ''),
                'script_url': form.cleaned_data.get('privacy_cmp_script_url', ''),
                'active': bool(form.cleaned_data.get('activate_external_cmp')),
            },
        )
        messages.success(self.request, _('External CMP settings have been saved.'))
        return super().form_valid(form)

    def get_success_url(self):
        return reverse('eventyay_admin:admin.global.privacy.external')


class PrivacyServiceListView(PrivacyTabMixin, ListView):
    template_name = 'pretixcontrol/admin/privacy/services_list.html'
    model = ThirdPartyService
    context_object_name = 'services'
    active_tab = 'services'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        existing = set(ThirdPartyService.objects.values_list('name', flat=True))
        context['available_presets'] = [
            preset for preset in SERVICE_PRESETS if preset['name'] not in existing
        ]
        return context


class PrivacyServiceCreateView(PrivacyTabMixin, CreateView):
    template_name = 'pretixcontrol/admin/privacy/service_form.html'
    model = ThirdPartyService
    form_class = ThirdPartyServiceForm
    active_tab = 'services'

    def form_valid(self, form):
        response = super().form_valid(form)
        record_privacy_audit(
            self.request.user,
            'eventyay.privacy.service.created',
            target_obj=self.object,
            data={'name': self.object.name, 'category': self.object.category},
        )
        messages.success(self.request, _('Third-party service added.'))
        return response

    def get_success_url(self):
        return reverse('eventyay_admin:admin.global.privacy.services')


class PrivacyServiceUpdateView(PrivacyTabMixin, UpdateView):
    template_name = 'pretixcontrol/admin/privacy/service_form.html'
    model = ThirdPartyService
    form_class = ThirdPartyServiceForm
    active_tab = 'services'

    def form_valid(self, form):
        response = super().form_valid(form)
        record_privacy_audit(
            self.request.user,
            'eventyay.privacy.service.updated',
            target_obj=self.object,
            data={'name': self.object.name, 'category': self.object.category},
        )
        messages.success(self.request, _('Third-party service updated.'))
        return response

    def get_success_url(self):
        return reverse('eventyay_admin:admin.global.privacy.services')


class PrivacyServiceToggleView(AdministratorPermissionRequiredMixin, View):
    def post(self, request, pk, *args, **kwargs):
        service = get_object_or_404(ThirdPartyService, pk=pk)
        service.enabled = not service.enabled
        service.save(update_fields=['enabled'])
        record_privacy_audit(
            request.user,
            'eventyay.privacy.service.toggled',
            target_obj=service,
            data={'name': service.name, 'enabled': service.enabled},
        )
        messages.success(
            request,
            _('%(name)s has been %(state)s.')
            % {'name': service.title, 'state': _('enabled') if service.enabled else _('disabled')},
        )
        return redirect('eventyay_admin:admin.global.privacy.services')


class PrivacyServiceDeleteView(PrivacyTabMixin, DeleteView):
    template_name = 'pretixcontrol/admin/privacy/service_delete.html'
    model = ThirdPartyService
    context_object_name = 'service'
    active_tab = 'services'

    def form_valid(self, form):
        service_name = self.object.name
        service_pk = self.object.pk
        record_privacy_audit(
            self.request.user,
            'eventyay.privacy.service.deleted',
            target_obj=self.object,
            data={'name': service_name, 'id': service_pk},
        )
        messages.success(self.request, _('Third-party service deleted.'))
        return super().form_valid(form)

    def get_success_url(self):
        return reverse('eventyay_admin:admin.global.privacy.services')


class PrivacyServicePresetAddView(AdministratorPermissionRequiredMixin, View):
    def post(self, request, *args, **kwargs):
        preset_name = request.POST.get('preset', '')
        preset = next((item for item in SERVICE_PRESETS if item['name'] == preset_name), None)
        if preset is None:
            messages.error(request, _('Unknown service preset.'))
            return redirect('eventyay_admin:admin.global.privacy.services')

        service, created = ThirdPartyService.objects.get_or_create(
            name=preset['name'],
            defaults={
                'title': str(preset['title']),
                'provider': str(preset['provider']),
                'category': preset['category'],
                'purpose': str(preset['purpose']),
                'cookie_names': preset['cookie_names'],
                'privacy_policy_url': preset['privacy_policy_url'],
                'data_processed': str(preset['data_processed']),
                'country_region': preset['country_region'],
                'enabled': False,
            },
        )
        if created:
            record_privacy_audit(
                request.user,
                'eventyay.privacy.service.created',
                target_obj=service,
                data={'name': service.name, 'category': service.category, 'preset': True},
            )
            messages.success(request, _('Preset "%(name)s" added (disabled until reviewed).') % {'name': service.title})
        else:
            messages.info(request, _('Service "%(name)s" already exists.') % {'name': service.title})
        return redirect('eventyay_admin:admin.global.privacy.services')


class PrivacyConsentRecordsView(PrivacyTabMixin, TemplateView):
    template_name = 'pretixcontrol/admin/privacy/consent_records.html'
    active_tab = 'records'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        qs = ConsentRecord.objects.select_related('user').all()
        query = (self.request.GET.get('q') or '').strip()
        if query:
            qs = qs.filter(user__email__icontains=query)
        paginator = Paginator(qs, 25)
        context['page_obj'] = paginator.get_page(self.request.GET.get('page'))
        context['query'] = query
        return context


class PrivacyAuditLogView(PrivacyTabMixin, TemplateView):
    template_name = 'pretixcontrol/admin/privacy/audit_log.html'
    active_tab = 'audit'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        qs = LogEntry.objects.filter(action_type__startswith='eventyay.privacy.').select_related('user')
        paginator = Paginator(qs, 25)
        context['page_obj'] = paginator.get_page(self.request.GET.get('page'))
        return context
