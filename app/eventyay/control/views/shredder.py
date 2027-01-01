import json
import logging
from collections import OrderedDict
from zipfile import ZipFile

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils.functional import cached_property
from django.utils.http import urlencode
from django.utils.translation import gettext_lazy as _
from django.views import View
from django.views.generic import TemplateView

from eventyay.base.models import CachedFile
from eventyay.base.services.shredder import export, shred
from eventyay.base.shredder import ShredError, shred_constraints
from eventyay.base.views.tasks import AsyncAction
from eventyay.control.permissions import EventPermissionRequiredMixin
from eventyay.control.views.user import RecentAuthenticationRequiredMixin
from eventyay.helpers.security import checkout_task_owner


logger = logging.getLogger(__name__)


class ShredderMixin:
    @cached_property
    def shredders(self):
        return OrderedDict(
            sorted(
                self.request.event.get_data_shredders().items(),
                key=lambda s: s[1].verbose_name,
            )
        )


class StartShredView(
    RecentAuthenticationRequiredMixin,
    EventPermissionRequiredMixin,
    ShredderMixin,
    TemplateView,
):
    permission = 'can_change_orders'
    template_name = 'pretixcontrol/shredder/index.html'

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx['shredders'] = self.shredders
        ctx['constraints'] = shred_constraints(self.request.event)
        done = [i for i in self.request.GET.get('done', '').split(',') if i in self.shredders]
        ctx['completed'] = [self.shredders[i] for i in done]
        return ctx


class ShredDownloadView(
    RecentAuthenticationRequiredMixin,
    EventPermissionRequiredMixin,
    ShredderMixin,
    TemplateView,
):
    permission = 'can_change_orders'
    template_name = 'pretixcontrol/shredder/download.html'

    def get(self, request, *args, **kwargs):
        try:
            context = self.get_context_data(**kwargs)
        except ShredError as exc:
            messages.error(request, str(exc))
            return redirect(
                reverse(
                    'control:event.shredder.start',
                    kwargs={
                        'event': request.event.slug,
                        'organizer': request.organizer.slug,
                    },
                )
            )
        return self.render_to_response(context)

    def get_context_data(self, **kwargs):
        try:
            cf = CachedFile.objects.get(pk=kwargs['file'])
        except (CachedFile.DoesNotExist, ValidationError, ValueError):
            raise ShredError(_('The download file could no longer be found on the server, please try to start again.'))

        if not cf.file:
            raise ShredError(_('The download file could no longer be found on the server, please try to start again.'))

        with ZipFile(cf.file.file, 'r') as zipfile:
            indexdata = json.loads(zipfile.read('index.json').decode())

        if indexdata['organizer'] != kwargs['organizer'] or indexdata['event'] != kwargs['event']:
            raise ShredError(_('This file is from a different event.'))

        shredders = []
        for s in indexdata['shredders']:
            shredder = self.shredders.get(s)
            if not shredder:
                continue
            shredders.append(shredder)

        ctx = super().get_context_data(**kwargs)
        ctx['shredders'] = self.shredders
        ctx['download_on_shred'] = any(shredder.require_download_confirmation for shredder in shredders)
        ctx['file'] = get_object_or_404(CachedFile, pk=kwargs.get('file'))
        return ctx


class ShredExportView(
    RecentAuthenticationRequiredMixin,
    EventPermissionRequiredMixin,
    ShredderMixin,
    AsyncAction,
    View,
):
    permission = 'can_change_orders'
    task = export
    known_errortypes = ['ShredError']

    def get_success_message(self, value):
        return None

    def get_success_url(self, value):
        return reverse(
            'control:event.shredder.download',
            kwargs={
                'event': self.request.event.slug,
                'organizer': self.request.event.organizer.slug,
                'file': str(value),
            },
        )

    def get_error_url(self):
        return reverse(
            'control:event.shredder.start',
            kwargs={
                'event': self.request.event.slug,
                'organizer': self.request.event.organizer.slug,
            },
        )

    def post(self, request, *args, **kwargs):
        constr = shred_constraints(self.request.event)
        if constr:
            return self.error(ShredError(constr))

        if not request.POST.getlist('shredder'):
            return self.error(ShredError(_('Please select at least one kind of data to shred.')))

        return self.do(
            self.request.event.id,
            request.POST.getlist('shredder'),
            checkout_task_owner(self.request),
        )


class ShredDoView(
    RecentAuthenticationRequiredMixin,
    EventPermissionRequiredMixin,
    ShredderMixin,
    AsyncAction,
    View,
):
    permission = 'can_change_orders'
    task = shred
    known_errortypes = ['ShredError']

    def get_success_url(self, value):
        url = reverse(
            'control:event.shredder.start',
            kwargs={
                'event': self.request.event.slug,
                'organizer': self.request.event.organizer.slug,
            },
        )
        if value:
            url += '?' + urlencode({'done': ','.join(value)})
        return url

    def get_success_message(self, value):
        return _('The selected data was deleted successfully.')

    def get_check_url(self, task_id, ajax):
        url = super().get_check_url(task_id, ajax)
        file_id = self.request.POST.get('file') or self.request.GET.get('file')
        if file_id:
            url += '&' + urlencode({'file': file_id})
        return url

    def get_error_url(self):
        file_id = self.request.POST.get('file') or self.request.GET.get('file')
        if file_id:
            try:
                if CachedFile.objects.filter(pk=file_id).exists():
                    return reverse(
                        'control:event.shredder.download',
                        kwargs={
                            'event': self.request.event.slug,
                            'organizer': self.request.event.organizer.slug,
                            'file': file_id,
                        },
                    )
            except (ValidationError, ValueError):
                pass
        return reverse(
            'control:event.shredder.start',
            kwargs={
                'event': self.request.event.slug,
                'organizer': self.request.event.organizer.slug,
            },
        )

    def post(self, request, *args, **kwargs):
        constr = shred_constraints(self.request.event)
        if constr:
            return self.error(ShredError(constr))

        if request.event.slug != request.POST.get('slug'):
            return self.error(ShredError(_('The slug you entered was not correct.')))

        return self.do(
            self.request.event.id,
            request.POST.get('file'),
            request.POST.get('confirm_code'),
        )
