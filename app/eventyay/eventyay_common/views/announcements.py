from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import Http404
from django.shortcuts import redirect
from django.urls import reverse
from django.utils.translation import gettext_lazy as _
from django.views import View
from django.views.generic import CreateView, ListView, UpdateView

from eventyay.base.models.announcement import Announcement
from eventyay.base.services.announcement import broadcast_announcement, is_announcements_enabled
from eventyay.control.permissions import EventPermissionRequiredMixin
from eventyay.eventyay_common.forms.announcement import AnnouncementForm


def _log_data(announcement):
    return {
        'id': str(announcement.pk),
        'text': announcement.text,
        'show_until': announcement.show_until.isoformat() if announcement.show_until else None,
    }


class AnnouncementViewMixin(EventPermissionRequiredMixin):
    permission = 'can_change_event_settings'

    def dispatch(self, request, *args, **kwargs):
        if not is_announcements_enabled(request.event):
            raise Http404(_('Announcements are not enabled for this event.'))
        return super().dispatch(request, *args, **kwargs)

    def get_announcement(self, pk):
        try:
            return self.request.event.announcements.get(pk=pk)
        except (Announcement.DoesNotExist, ValidationError):
            raise Http404(_('The requested announcement does not exist.'))

    def get_object(self, queryset=None):
        return self.get_announcement(self.kwargs['announcement'])

    def _url(self, name, **kwargs):
        return reverse(
            f'eventyay_common:{name}',
            kwargs={
                'organizer': self.request.event.organizer.slug,
                'event': self.request.event.slug,
                **kwargs,
            },
        )

    def edit_url(self, announcement):
        return self._url('event.announcements.edit', announcement=announcement.pk)


class AnnouncementList(AnnouncementViewMixin, ListView):
    template_name = 'eventyay_common/event/announcements/index.html'
    context_object_name = 'announcements'

    def get_queryset(self):
        return self.request.event.announcements.order_by('-timestamp')


class AnnouncementCreate(AnnouncementViewMixin, CreateView):
    form_class = AnnouncementForm
    template_name = 'eventyay_common/event/announcements/edit.html'

    def get_initial(self):
        initial = super().get_initial()
        clone_from = self.request.GET.get('clone')
        if clone_from:
            source = self.get_announcement(clone_from)
            initial.update(text=source.text, show_until=source.show_until)
        return initial

    def form_valid(self, form):
        form.instance.event = self.request.event
        response = super().form_valid(form)
        self.request.event.log_action(
            'eventyay.event.announcement.added',
            user=self.request.user,
            data=_log_data(self.object),
        )
        messages.success(self.request, _('The announcement has been saved as a draft.'))
        return response

    def form_invalid(self, form):
        messages.error(self.request, _('We could not save your changes. See below for details.'))
        return super().form_invalid(form)

    def get_success_url(self):
        return self.edit_url(self.object)


class AnnouncementUpdate(AnnouncementViewMixin, UpdateView):
    form_class = AnnouncementForm
    template_name = 'eventyay_common/event/announcements/edit.html'
    context_object_name = 'announcement'

    def post(self, request, *args, **kwargs):
        announcement = self.get_object()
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
                data=_log_data(self.object),
            )
        messages.success(self.request, _('Your changes have been saved.'))
        return response

    def form_invalid(self, form):
        messages.error(self.request, _('We could not save your changes. See below for details.'))
        return super().form_invalid(form)

    def get_success_url(self):
        return self.edit_url(self.object)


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

    def post(self, request, *args, **kwargs):
        announcement = self.get_object()
        new_state = request.POST.get('state')
        if (
            new_state not in self.transitions
            or new_state == announcement.state
            or new_state not in announcement.allowed_states
        ):
            messages.error(request, _('This announcement cannot be changed to that state.'))
            return redirect(self.edit_url(announcement))

        action_type, message = self.transitions[new_state]
        with transaction.atomic():
            announcement.state = new_state
            announcement.save(update_fields=['state'])
            request.event.log_action(action_type, user=request.user, data=_log_data(announcement))
            broadcast_announcement(announcement)
        messages.success(request, message)
        return redirect(self.edit_url(announcement))
