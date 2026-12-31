import csv
from datetime import date
from decimal import Decimal

from dateutil.relativedelta import relativedelta
from django.contrib import messages
from django.db import transaction
from django.db.models import Case, Count, F, OuterRef, Q, QuerySet, Subquery, Sum, Value, When
from django.db.models.functions import Coalesce
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.decorators import method_decorator
from django.utils.functional import cached_property
from django.utils.timezone import now
from django.utils.translation import gettext_lazy as _
from django.views import View
from django.views.decorators.cache import never_cache
from django.views.generic import ListView
from django_scopes import scope

from eventyay.base.models import BillingInvoice, Event, Order, OrderPosition, OrganizerBillingModel
from eventyay.base.services.event import get_event_timezone
from eventyay.control.forms.admin.sales import EVENT_STATUSES, INVOICE_STATUSES, InvoiceStatusForm, SalesFilterForm
from eventyay.control.permissions import AdministratorPermissionRequiredMixin
from eventyay.control.views import PaginationMixin
from eventyay.helpers.i18n import i18ncomp


def csv_text(value: object) -> str:
    text = str(value)
    if text.lstrip().startswith(('=', '+', '-', '@')) or text.startswith(('\t', '\r', '\n')):
        return "'" + text
    return text


def event_date(event: Event) -> date:
    return event.date_from.astimezone(get_event_timezone(event)).date()


def due_date(invoice: BillingInvoice) -> date:
    # Use the same calendar month deadline as the billing reminder task.
    return invoice.created_at.date() + relativedelta(months=1)


@method_decorator(never_cache, name='dispatch')
class SalesList(AdministratorPermissionRequiredMixin, PaginationMixin, ListView):
    template_name = 'pretixcontrol/admin/sales/index.html'
    invoices = False
    statuses = ()
    columns = ()
    placeholder = ''
    filename = ''

    @cached_property
    def filter_form(self):
        return SalesFilterForm(self.request.GET, statuses=self.statuses, placeholder=self.placeholder)

    @cached_property
    def current_sort(self) -> str:
        key = self.request.GET.get('sort', '')
        allowed = {column[0] for column in self.columns}
        return key if key.removeprefix('-') in allowed else '-date'

    def get_queryset(self) -> QuerySet:
        if not self.filter_form.is_valid():
            return self.model.objects.none()

        filters = self.filter_form.cleaned_data
        rows = self.sales_rows(filters['query'])
        if filters['status']:
            rows = rows.filter(sales_status=filters['status'])

        fields = {name: field for name, field, *_ in self.columns}
        field = fields[self.current_sort.removeprefix('-')]
        return rows.order_by(f'-{field}' if self.current_sort.startswith('-') else field, 'pk')

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.update(
            invoices=self.invoices,
            columns=self.columns,
            current_sort=self.current_sort,
            filter_form=self.filter_form,
            manual_statuses=BillingInvoice.MANUAL_STATUSES,
            editable_statuses=dict(BillingInvoice.MANUAL_STATUSES),
        )
        return context

    def get(self, request: HttpRequest, *args, **kwargs) -> HttpResponse:
        if request.GET.get('export') != 'csv':
            return super().get(request, *args, **kwargs)

        response = HttpResponse(content_type='text/csv; charset=utf-8')
        response['Content-Disposition'] = f'attachment; filename="{self.filename}.csv"'
        writer = csv.writer(response)
        writer.writerow([column[2] for column in self.columns] + [_('Currency')])
        for row in self.get_queryset().iterator(chunk_size=500):
            writer.writerow(self.csv_row(row))
        return response


class EventPerformance(SalesList):
    model = Event
    statuses = EVENT_STATUSES
    placeholder = _('Event or organizer')
    filename = 'event-performance'
    columns = (
        ('event', 'name', _('Event name'), 'text'),
        ('organizer', 'organizer__name', _('Organizer'), 'text'),
        ('tickets', 'tickets_sold', _('Tickets sold'), 'number'),
        ('revenue', 'revenue', _('Revenue'), 'number'),
        ('date', 'date_from', _('Event date'), 'date'),
        ('status', 'sales_status', _('Status'), 'text'),
    )

    def sales_rows(self, query: str) -> QuerySet:
        events = self.model.objects.select_related('organizer').prefetch_related(
            '_settings_objects', 'organizer___settings_objects'
        )
        if query:
            events = events.filter(Q(name__icontains=i18ncomp(query)) | Q(organizer__name__icontains=query))

        # Count admissions separately so joining multiple positions cannot multiply order totals.
        event = OuterRef('pk')
        with scope(event=event, organizer=OuterRef('organizer_id')):
            tickets = (
                OrderPosition.objects.filter(
                    order__event=event, order__status=Order.STATUS_PAID, order__testmode=False, product__admission=True
                )
                .order_by()
                .values('order__event')
                .annotate(total=Count('pk'))
                .values('total')
            )
            paid = Q(orders__status=Order.STATUS_PAID, orders__testmode=False)
            return events.annotate(
                tickets_sold=Coalesce(Subquery(tickets), 0),
                revenue=Sum('orders__total', filter=paid, default=Decimal('0.00')),
                sales_status=Case(
                    When(date_to__lt=now(), then=Value('completed')),
                    When(live=True, then=Value('active')),
                    default=Value('draft'),
                ),
            )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        for event in context['object_list']:
            event.sales_date = event_date(event)
            event.status_label = dict(self.statuses)[event.sales_status]
        return context

    def csv_row(self, event: Event) -> tuple:
        return (
            csv_text(event.name),
            csv_text(event.organizer.name),
            event.tickets_sold,
            event.revenue,
            event_date(event),
            dict(self.statuses)[event.sales_status],
            csv_text(event.currency),
        )


class OrganizerInvoices(SalesList):
    model = BillingInvoice
    invoices = True
    statuses = INVOICE_STATUSES
    placeholder = _('Invoice number, event or organizer')
    filename = 'organizer-invoices'
    columns = (
        ('number', 'pk', _('Invoice number'), 'number'),
        ('event', 'event__name', _('Event name'), 'text'),
        ('date', 'created_at', _('Invoice date'), 'date'),
        ('due', 'created_at', _('Due date'), 'date'),
        ('amount', 'final_ticket_fee', _('Amount'), 'number'),
        ('email', 'recipient', _('Sent to email'), 'text'),
        ('status', 'status_label', _('Status'), 'text'),
    )

    def sales_rows(self, query: str) -> QuerySet:
        # The notification job sends to the organizer's first billing contact.
        contact = OrganizerBillingModel.objects.filter(organizer=OuterRef('organizer_id')).order_by('pk')
        with scope(organizer=F('event__organizer_id')):
            invoices = (
                self.model.objects.select_related('event')
                .annotate(
                    recipient=Subquery(contact.values('primary_contact_email')[:1]),
                    sales_status=Case(
                        When(status=BillingInvoice.STATUS_PENDING, then=Value(BillingInvoice.STATUS_DUE)),
                        default=F('status'),
                    ),
                )
                .annotate(
                    status_label=Case(
                        *(When(sales_status=key, then=Value(str(label))) for key, label in self.statuses),
                        default=Value(''),
                    )
                )
            )
        if query:
            invoices = invoices.filter(
                Q(pk__icontains=query.removeprefix('#') or query)
                | Q(event__name__icontains=i18ncomp(query))
                | Q(organizer__name__icontains=query)
            )
        return invoices

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        for invoice in context['object_list']:
            invoice.invoice_date = invoice.created_at.date()
            invoice.due_date = due_date(invoice)
        return context

    def csv_row(self, invoice: BillingInvoice) -> tuple:
        return (
            invoice.pk,
            csv_text(invoice.event.name),
            invoice.created_at.date(),
            due_date(invoice),
            invoice.final_ticket_fee,
            csv_text(invoice.recipient or ''),
            invoice.status_label,
            csv_text(invoice.currency),
        )


@method_decorator(never_cache, name='dispatch')
class InvoicePayment(AdministratorPermissionRequiredMixin, View):
    status_action = 'eventyay.billing.invoice.status.changed'

    def get(self, request: HttpRequest, event_id: int, pk: int) -> HttpResponse:
        event = get_object_or_404(Event.objects.select_related('organizer'), pk=event_id)
        with scope(event=event, organizer=event.organizer):
            invoice = get_object_or_404(BillingInvoice, event=event, pk=pk)
            # A manual status change has an audit timestamp, not a provider payment date.
            marked_paid_at = None
            if invoice.status == BillingInvoice.STATUS_PAID and not invoice.paid_datetime:
                change = invoice.all_logentries().filter(action_type=self.status_action).first()
                if change and change.json_data.get('status') == BillingInvoice.STATUS_PAID:
                    marked_paid_at = change.datetime
            return render(
                request,
                'pretixcontrol/admin/sales/payment.html',
                {
                    'invoice': invoice,
                    'event': event,
                    'due_date': due_date(invoice),
                    'pending': BillingInvoice.STATUS_PENDING,
                    'marked_paid_at': marked_paid_at,
                },
            )

    @transaction.atomic
    def post(self, request: HttpRequest, event_id: int, pk: int) -> HttpResponse:
        form = InvoiceStatusForm(request.POST)
        if not form.is_valid():
            return HttpResponse(_('Invalid invoice status.'), status=400)

        event = get_object_or_404(Event.objects.select_related('organizer'), pk=event_id)
        with scope(event=event, organizer=event.organizer):
            invoice = get_object_or_404(BillingInvoice.objects.select_for_update(), event=event, pk=pk)
            previous = invoice.status
            status = form.cleaned_data['status']
            if form.cleaned_data['previous_status'] != previous:
                messages.warning(request, _('This invoice has changed. Check its current status and try again.'))
            elif status != previous and (previous, status) != (
                BillingInvoice.STATUS_PENDING,
                BillingInvoice.STATUS_DUE,
            ):
                invoice.status = status
                invoice.updated_by = str(request.user.pk)
                invoice.save(update_fields=['status', 'updated_at', 'updated_by'])
                invoice.log_action(
                    self.status_action,
                    user=request.user,
                    data={'previous_status': previous, 'status': status},
                )
                messages.success(request, _('Invoice status updated.'))

        params = request.GET.copy()
        if params.get('status'):
            params.pop('page', None)
        return redirect(reverse('eventyay_admin:admin.sales.invoices', query=params))
