from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.timezone import override
from django.views.decorators.http import require_http_methods
from django_scopes import scope

from eventyay.base.models import Announcement
from eventyay.base.services.event_announcements import can_manage, enabled, transition
from eventyay.eventyay_common.forms.announcements import AnnouncementForm


@require_http_methods(['GET', 'POST'])
@transaction.atomic
def manage(request, organizer, event, pk=None):
    event = request.event
    if not enabled(event) or not can_manage(event, request.user, request):
        raise PermissionDenied
    with scope(event=event, organizer=event.organizer), override(event.timezone):
        items = event.announcements.order_by('-timestamp')
        queryset = items.select_for_update() if request.method == 'POST' else items
        item = get_object_or_404(queryset, pk=pk) if pk else None
        action = request.POST.get('action', 'save')
        form = AnnouncementForm(request.POST if request.method == 'POST' and action == 'save' else None, instance=item)
        if request.method == 'POST':
            if action == 'clone' and item:
                item = items.create(text=item.text, show_until=item.show_until)
            elif action in ('active', 'archived') and item:
                transition(event, item.pk, action)
            elif action == 'save' and (item is None or item.state == Announcement.States.DRAFT):
                if not form.is_valid():
                    return render(request, 'eventyay_common/event/announcements.html', {
                        'items': items, 'item': item, 'form': form,
                    })
                item = form.save(commit=False)
                item.event = event
                item.save()
            else:
                raise PermissionDenied
            return redirect('eventyay_common:event.announcement', organizer=organizer, event=event.slug, pk=item.pk)
        return render(request, 'eventyay_common/event/announcements.html', dict(items=items, item=item, form=form))
