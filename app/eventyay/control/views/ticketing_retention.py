from datetime import datetime, timedelta

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.shortcuts import redirect
from django.urls import reverse
from django.utils.timezone import now
from django.utils.translation import gettext_lazy as _
from django.views.generic import TemplateView
from django_scopes import scope

from eventyay.base.models import Event, EventAnonymizationRun, EventDataRetention
from eventyay.base.services.organizer_creation import is_event_core_team_member
from eventyay.base.services.ticketing_retention import retention_dates
from eventyay.base.settings import GlobalSettingsObject
from eventyay.control.forms.ticketing_retention import EventRetentionForm, PostponeRetentionForm
from eventyay.control.permissions import EventPermissionRequiredMixin
from eventyay.control.views.user import RecentAuthenticationRequiredMixin


class EventRetention(EventPermissionRequiredMixin, RecentAuthenticationRequiredMixin, TemplateView):
    permission = 'can_change_event_settings'
    template_name = 'pretixcontrol/event/ticketing_retention.html'

    def dispatch(self, request, *args, **kwargs):
        if not (
            is_event_core_team_member(request.user, request.event)
            or (request.user.is_authenticated and request.user.has_active_staff_session(request.session.session_key))
        ):
            raise PermissionDenied(_('Only members of the Core Organizing Team can manage ticketing data retention.'))
        with scope(event=request.event, organizer=request.organizer):
            return super().dispatch(request, *args, **kwargs)

    def retention_context(self, event, data=None):
        policy = EventDataRetention.objects.filter(event=event).first() or EventDataRetention(event=event)
        run = EventAnonymizationRun.objects.filter(event=event).first()
        platform_settings = GlobalSettingsObject().settings
        _, due = retention_dates(event, policy)
        cap = platform_settings.ticketing_retention_postpone_cap_days
        remaining_days = None if cap is None or due is None else max(0, cap - policy.postponed_days)
        can_postpone = (
            not run
            and policy.enabled
            and due is not None
            and due > now()
            and (remaining_days is None or remaining_days > 0)
        )
        max_days = None
        if due is not None:
            max_days = (datetime.max.replace(tzinfo=due.tzinfo) - due).days
            if remaining_days is not None:
                max_days = min(max_days, remaining_days)
        action = data.get('action') if data is not None else None
        return {
            'policy': policy,
            'run': run,
            'due': due if policy.enabled else None,
            'can_postpone': can_postpone,
            'remaining_days': remaining_days,
            'form': EventRetentionForm(
                data if action == 'save' else None,
                instance=policy,
                platform_settings=platform_settings,
            ),
            'postpone_form': PostponeRetentionForm(
                data if action == 'postpone' else None,
                max_days=max_days,
            ),
        }

    def get(self, request, *args, **kwargs):
        return self.render_to_response(self.retention_context(request.event))

    @transaction.atomic
    def post(self, request, *args, **kwargs):
        event = Event.objects.select_for_update().get(pk=request.event.pk)
        context = self.retention_context(event, request.POST)
        action = request.POST.get('action')
        policy = context['policy']
        if context['run']:
            messages.error(request, _('The policy cannot be changed after anonymization has started.'))
        elif action == 'save':
            form = context['form']
            if not form.is_valid():
                return self.render_to_response(context)
            form.save()
            event.log_action(
                'eventyay.event.ticketing_data.retention.changed', user=request.user, data=form.cleaned_data
            )
            messages.success(request, _('The data retention policy was saved.'))
        elif action == 'postpone' and context['can_postpone']:
            form = context['postpone_form']
            if not form.is_valid():
                return self.render_to_response(context)
            policy.postponed_until = context['due'] + timedelta(days=form.cleaned_data['days'])
            policy.postponed_days += form.cleaned_data['days']
            policy.save(update_fields=['postponed_until', 'postponed_days'])
            event.log_action(
                'eventyay.event.ticketing_data.retention.postponed',
                user=request.user,
                data={'until': policy.postponed_until.isoformat()},
            )
            messages.success(request, _('Ticketing anonymization was postponed.'))
        elif action == 'postpone':
            messages.error(request, _('The scheduled anonymization cannot be postponed.'))
        return redirect(
            reverse('control:event.retention', kwargs={'organizer': request.organizer.slug, 'event': event.slug})
        )
