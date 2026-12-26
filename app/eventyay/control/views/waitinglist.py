import csv
import io

from django.contrib import messages
from django.db import transaction
from django.db.models import F, Max, Min, Q, Sum
from django.db.models.functions import Coalesce
from django.http import Http404, HttpResponse, HttpResponseRedirect
from django.shortcuts import redirect
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme as is_safe_url
from django.utils.timezone import now
from django.utils.translation import gettext_lazy as _
from django.utils.translation import pgettext
from django.views import View
from django.views.generic import ListView
from django.views.generic.edit import DeleteView

from eventyay.base.models import Product, WaitingListEntry
from eventyay.base.models.waitinglist import WaitingListException
from eventyay.base.services.waitinglist import assign_automatically
from eventyay.base.views.tasks import AsyncAction
from eventyay.control.permissions import EventPermissionRequiredMixin
from eventyay.control.views import PaginationMixin


class AutoAssign(EventPermissionRequiredMixin, AsyncAction, View):
    task = assign_automatically
    known_errortypes = ['WaitingListError']
    permission = 'can_change_orders'

    def get_success_message(self, value):
        return _('{num} vouchers have been created and sent out via email.').format(num=value)

    def get_success_url(self, value):
        return self.get_error_url()

    def get_error_url(self):
        return reverse(
            'control:event.orders.waitinglist',
            kwargs={
                'event': self.request.event.slug,
                'organizer': self.request.event.organizer.slug,
            },
        )

    def post(self, request, *args, **kwargs):
        return self.do(
            self.request.event.id,
            self.request.user.id,
            self.request.POST.get('subevent'),
        )


class WaitingListView(EventPermissionRequiredMixin, PaginationMixin, ListView):
    model = WaitingListEntry
    context_object_name = 'entries'
    template_name = 'pretixcontrol/waitinglist/index.html'
    permission = 'can_view_orders'

    def post(self, request, *args, **kwargs):
        if not request.user.has_event_permission(
            request.organizer, request.event, 'can_change_orders', request=request
        ):
            messages.error(request, _('You do not have permission to do this'))
            return self._redirect_back()

        if 'assign' in request.POST:
            try:
                wle = WaitingListEntry.objects.get(
                    pk=request.POST.get('assign'),
                    event=self.request.event,
                )
                try:
                    wle.send_voucher(user=request.user)
                except WaitingListException as e:
                    messages.error(request, str(e))
                else:
                    messages.success(
                        request,
                        _('An email containing a voucher code has been sent to the specified address.'),
                    )
                return self._redirect_back()
            except WaitingListEntry.DoesNotExist:
                messages.error(request, _('Waiting list entry not found.'))
                return self._redirect_back()

        if 'move_top' in request.POST:
            try:
                wle = WaitingListEntry.objects.get(
                    pk=request.POST.get('move_top'),
                    event=self.request.event,
                )
                wle.priority = self.request.event.waitinglistentries.aggregate(m=Max('priority'))['m'] + 1
                wle.save(update_fields=['priority'])
                messages.success(request, _('The waiting list entry has been moved to the top.'))
                return self._redirect_back()
            except WaitingListEntry.DoesNotExist:
                messages.error(request, _('Waiting list entry not found.'))
                return self._redirect_back()

        if 'move_end' in request.POST:
            try:
                wle = WaitingListEntry.objects.get(
                    pk=request.POST.get('move_end'),
                    event=self.request.event,
                )
                wle.priority = self.request.event.waitinglistentries.aggregate(m=Min('priority'))['m'] - 1
                wle.save(update_fields=['priority'])
                messages.success(
                    request,
                    _('The waiting list entry has been moved to the end of the list.'),
                )
                return self._redirect_back()
            except WaitingListEntry.DoesNotExist:
                messages.error(request, _('Waiting list entry not found.'))
                return self._redirect_back()
        return self._redirect_back()

    def _redirect_back(self):
        if 'next' in self.request.GET and is_safe_url(self.request.GET.get('next'), allowed_hosts=None):
            return redirect(self.request.GET.get('next'))
        return redirect(
            reverse(
                'control:event.orders.waitinglist',
                kwargs={
                    'event': self.request.event.slug,
                    'organizer': self.request.event.organizer.slug,
                },
            )
        )

    def get_queryset(self):
        qs = (
            WaitingListEntry.objects.filter(event=self.request.event)
            .select_related('product', 'variation', 'voucher')
            .prefetch_related('product__quotas', 'variation__quotas')
        )

        s = self.request.GET.get('status', '')
        if s == 's':
            qs = qs.filter(voucher__isnull=False)
        elif s == 'w':
            qs = qs.filter(voucher__isnull=True)
        elif s == 'r':
            qs = qs.filter(
                voucher__isnull=False,
                voucher__redeemed__gte=F('voucher__max_usages'),
            )
        elif s == 'v':
            qs = qs.filter(
                voucher__isnull=False,
                voucher__redeemed__lt=F('voucher__max_usages'),
            ).filter(Q(voucher__valid_until__isnull=True) | Q(voucher__valid_until__gt=now()))
        elif s == 'e':
            qs = qs.filter(
                voucher__isnull=False,
                voucher__redeemed__lt=F('voucher__max_usages'),
                voucher__valid_until__isnull=False,
                voucher__valid_until__lte=now(),
            )
        elif s == 'a':
            pass
        else:
            pass

        if self.request.GET.get('product', '') != '':
            i = self.request.GET.get('product', '')
            qs = qs.filter(product_id=i)

        if self.request.GET.get('subevent', '') != '':
            s = self.request.GET.get('subevent', '')
            qs = qs.filter(subevent_id=s)

        return qs

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx['products'] = Product.objects.filter(event=self.request.event)
        ctx['filtered'] = 'status' in self.request.GET or 'product' in self.request.GET

        productvar_cache = {}
        quota_cache = {}
        any_avail = False
        for wle in ctx[self.context_object_name]:
            if (wle.product, wle.variation, wle.subevent) in productvar_cache:
                wle.availability = productvar_cache.get((wle.product, wle.variation, wle.subevent))
            else:
                ev = wle.subevent or self.request.event
                disabled = (
                    not ev.presale_is_running
                    or (wle.subevent and not wle.subevent.active)
                    or not wle.product.is_available()
                )
                if disabled:
                    wle.availability = (0, 'forbidden')
                else:
                    wle.availability = (
                        wle.variation.check_quotas(
                            count_waitinglist=False,
                            subevent=wle.subevent,
                            _cache=quota_cache,
                        )
                        if wle.variation
                        else wle.product.check_quotas(
                            count_waitinglist=False,
                            subevent=wle.subevent,
                            _cache=quota_cache,
                        )
                    )
                productvar_cache[(wle.product, wle.variation, wle.subevent)] = wle.availability
            if wle.availability[0] == 100:
                any_avail = True

        ctx['any_avail'] = any_avail
        ctx['estimate'] = self.get_sales_estimate()

        ctx['running'] = self.request.event.live and (
            self.request.event.has_subevents or self.request.event.presale_is_running
        )

        return ctx

    def get_sales_estimate(self):
        qs = WaitingListEntry.objects.filter(event=self.request.event, voucher__isnull=True).aggregate(
            s=Sum(Coalesce('variation__default_price', 'product__default_price'))
        )
        return qs['s']

    def get(self, request, *args, **kwargs):
        if request.GET.get('download', '') == 'yes':
            return self._download_csv()
        return super().get(request, *args, **kwargs)

    def _download_csv(self):
        output = io.StringIO()
        writer = csv.writer(output, quoting=csv.QUOTE_NONNUMERIC, delimiter=',')

        headers = [
            _('Name'),
            _('E-mail address'),
            _('Phone number'),
            _('Product'),
            _('On list since'),
            _('Status'),
            _('Voucher code'),
            _('Language'),
            _('Priority'),
        ]
        if self.request.event.has_subevents:
            headers.append(pgettext('subevent', 'Date'))
        writer.writerow(headers)

        for w in self.get_queryset():
            if w.product:
                if w.variation:
                    prod = '%s – %s' % (str(w.product), str(w.variation))
                else:
                    prod = '%s' % str(w.product)
            if w.voucher:
                if w.voucher.redeemed >= w.voucher.max_usages:
                    status = _('Voucher redeemed')
                elif not w.voucher.is_active():
                    status = _('Voucher expired')
                else:
                    status = _('Voucher assigned')
            else:
                status = _('Waiting')

            row = [
                w.name,
                w.email,
                w.phone,
                prod,
                w.created.isoformat(),
                status,
                w.voucher.code if w.voucher else '',
                w.locale,
                str(w.priority),
            ]
            if self.request.event.has_subevents:
                row.append(str(w.subevent))
            writer.writerow([
                f"'{c}" if isinstance(c, str) and c and c[0] in ('=', '+', '-', '@', '\t', '\r') else c
                for c in row
            ])

        r = HttpResponse(output.getvalue().encode('utf-8'), content_type='text/csv')
        r['Content-Disposition'] = 'attachment; filename="waitinglist.csv"'
        return r


class EntryDelete(EventPermissionRequiredMixin, DeleteView):
    model = WaitingListEntry
    template_name = 'pretixcontrol/waitinglist/delete.html'
    permission = 'can_change_orders'
    context_object_name = 'entry'

    def get_object(self, queryset=None, *, for_update: bool = False) -> WaitingListEntry:
        qs = queryset if queryset is not None else self.request.event.waitinglistentries
        if for_update:
            qs = qs.select_for_update()
        try:
            return qs.get(
                id=self.kwargs['entry'],
                voucher__isnull=True,
            )
        except WaitingListEntry.DoesNotExist:
            raise Http404(_('The requested entry does not exist.'))

    @transaction.atomic
    def form_valid(self, form):
        self.object = self.get_object(for_update=True)
        success_url = self.get_success_url()
        self.object.log_action('eventyay.event.orders.waitinglist.deleted', user=self.request.user)
        self.object.delete()
        messages.success(self.request, _('The selected entry has been deleted.'))
        if 'next' in self.request.GET and is_safe_url(self.request.GET.get('next'), allowed_hosts=None):
            return redirect(self.request.GET.get('next'))
        return HttpResponseRedirect(success_url)

    def get_success_url(self) -> str:
        return reverse(
            'control:event.orders.waitinglist',
            kwargs={
                'event': self.request.event.slug,
                'organizer': self.request.event.organizer.slug,
            },
        )
