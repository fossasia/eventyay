import datetime as dt

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import Http404
from django.shortcuts import redirect
from django.urls import reverse
from django.utils.timezone import now
from django.utils.translation import gettext_lazy as _
from django.views import View
from django.views.generic import CreateView, TemplateView, UpdateView

from eventyay.base.models.announcement import Announcement
from eventyay.base.services.announcement import (
    MANAGE_ANNOUNCEMENTS_PERMISSIONS,
    broadcast_announcement,
    is_announcements_enabled,
)
from eventyay.control.permissions import EventPermissionRequiredMixin
from eventyay.eventyay_common.forms.announcement import AnnouncementForm, event_wall_time


STATE_ORDER = {
    Announcement.States.DRAFT: 0,
    Announcement.States.ACTIVE: 1,
    Announcement.States.ARCHIVED: 2,
}


def announcement_log_data(announcement):
    return {
        'id': str(announcement.pk),
        'text': announcement.text,
        'show_until': announcement.show_until.isoformat() if announcement.show_until else None,
    }


def sorted_announcements(event):
    """Same order as the old video admin list: draft, active (expired last), archived, then newest show_until."""
    announcements = list(event.announcements.all())
    # A fixed sentinel: now().replace(year=1) fails on 29 February.
    far_past = dt.datetime.min.replace(tzinfo=dt.UTC)
    announcements.sort(key=lambda a: a.show_until or far_past, reverse=True)
    announcements.sort(
        key=lambda a: (STATE_ORDER[a.state], a.state == Announcement.States.ACTIVE and not a.is_visible)
    )
    return announcements


class AnnouncementViewMixin(EventPermissionRequiredMixin):
    permission = MANAGE_ANNOUNCEMENTS_PERMISSIONS
    template_name = 'eventyay_common/event/announcements/index.html'

    def dispatch(self, request, *args, **kwargs):
        if not is_announcements_enabled(request.event):
            raise Http404(_('Announcements are not enabled for this event.'))
        return super().dispatch(request, *args, **kwargs)

    def get_announcement(self, pk, for_update=False):
        announcements = self.request.event.announcements.all()
        if for_update:
            # Lock the row so the state check and the write see the same state.
            announcements = announcements.select_for_update()
        try:
            return announcements.get(pk=pk)
        except (Announcement.DoesNotExist, ValidationError):
            raise Http404(_('The requested announcement does not exist.'))

    def get_object(self, queryset=None):
        return self.get_announcement(self.kwargs['announcement'])

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx['announcements'] = sorted_announcements(self.request.event)
        for announcement in ctx['announcements']:
            announcement.show_until_wall = event_wall_time(announcement.show_until)
        return ctx

    def edit_url(self, announcement):
        return reverse(
            'eventyay_common:event.announcements.edit',
            kwargs={
                'organizer': self.request.event.organizer.slug,
                'event': self.request.event.slug,
                'announcement': announcement.pk,
            },
        )


class AnnouncementFormMixin(AnnouncementViewMixin):
    form_class = AnnouncementForm

    def form_invalid(self, form):
        messages.error(self.request, _('We could not save your changes. See below for details.'))
        return super().form_invalid(form)

    def get_success_url(self):
        return self.edit_url(self.object)


class AnnouncementList(AnnouncementViewMixin, TemplateView):
    pass


class AnnouncementCreate(AnnouncementFormMixin, CreateView):
    def get_initial(self):
        initial = super().get_initial()
        clone_from = self.request.GET.get('clone')
        if clone_from:
            source = self.get_announcement(clone_from)
            initial.update(text=source.text, show_until=source.show_until)
        return initial

    @transaction.atomic
    def form_valid(self, form):
        form.instance.event = self.request.event
        response = super().form_valid(form)
        self.request.event.log_action(
            'eventyay.event.announcement.added',
            user=self.request.user,
            data=announcement_log_data(self.object),
        )
        messages.success(self.request, _('The announcement has been saved as a draft.'))
        return response


class AnnouncementUpdate(AnnouncementFormMixin, UpdateView):
    context_object_name = 'announcement'

    @transaction.atomic
    def post(self, request, *args, **kwargs):
        announcement = self.get_announcement(self.kwargs['announcement'], for_update=True)
        if announcement.state != Announcement.States.DRAFT:
            messages.error(request, _('Only draft announcements can be edited.'))
            return redirect(self.edit_url(announcement))
        return super().post(request, *args, **kwargs)

    def form_valid(self, form):
        response = super().form_valid(form)
        if form.has_changed():
            self.request.event.log_action(
                'eventyay.event.announcement.changed',
                user=self.request.user,
                data=announcement_log_data(self.object),
            )
        messages.success(self.request, _('Your changes have been saved.'))
        return response


class AnnouncementStateChange(AnnouncementViewMixin, View):
    http_method_names = ['post']
    transitions = {
        Announcement.States.ACTIVE: (
            'eventyay.event.announcement.activated',
            _('The announcement is now active.'),
        ),
        Announcement.States.ARCHIVED: (
            'eventyay.event.announcement.archived',
            _('The announcement has been archived.'),
        ),
    }

    @transaction.atomic
    def post(self, request, *args, **kwargs):
        announcement = self.get_announcement(self.kwargs['announcement'], for_update=True)
        new_state = request.POST.get('state')
        if (
            new_state not in self.transitions
            or new_state == announcement.state
            or new_state not in announcement.allowed_states
        ):
            messages.error(request, _('This announcement cannot be changed to that state.'))
            return redirect(self.edit_url(announcement))

        action_type, message = self.transitions[new_state]
        was_visible = announcement.is_visible
        announcement.state = new_state
        if new_state == Announcement.States.ACTIVE:
            # Attendees see the newest first, so a draft prepared earlier counts from its activation.
            announcement.timestamp = now()
        announcement.save(update_fields=['state', 'timestamp'])
        request.event.log_action(action_type, user=request.user, data=announcement_log_data(announcement))
        # Clients only care if it was or becomes visible.
        if was_visible or announcement.is_visible:
            broadcast_announcement(announcement, is_new=new_state == Announcement.States.ACTIVE)
        messages.success(request, message)
        return redirect(self.edit_url(announcement))
