import hashlib
import json
import logging
import mimetypes
import os
import re
import uuid
from datetime import datetime, time, timedelta
from decimal import Decimal
from functools import partial
from typing import TypedDict
from urllib.parse import quote, urlencode
from zoneinfo import ZoneInfo

import vat_moss_lite.errors
import vat_moss_lite.id
from django.conf import settings
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import DatabaseError, transaction
from django.db.models import (
    Count,
    Exists,
    IntegerField,
    OuterRef,
    Prefetch,
    ProtectedError,
    Q,
    Subquery,
    Sum,
)
from django.forms import formset_factory
from django.http import (
    FileResponse,
    Http404,
    HttpResponseNotAllowed,
    HttpResponseRedirect,
    JsonResponse,
)
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.functional import cached_property
from django.utils.http import url_has_allowed_host_and_scheme as is_safe_url
from django.utils.timezone import make_aware, now
from django.utils.translation import gettext, ngettext
from django.utils.translation import gettext_lazy as _
from django.views.generic import (
    DetailView,
    FormView,
    ListView,
    TemplateView,
    View,
)
from django_scopes import scope
from i18nfield.strings import LazyI18nString

from eventyay.base.channels import get_all_sales_channels
from eventyay.base.decimal import round_decimal
from eventyay.base.email import get_email_context
from eventyay.base.exporter import EXPORTER_CATEGORIES, BaseExporter
from eventyay.base.i18n import language
from eventyay.base.models import (
    CachedCombinedTicket,
    CachedFile,
    CachedTicket,
    Checkin,
    Invoice,
    InvoiceAddress,
    LogEntry,
    Order,
    Product,
    ProductVariation,
    QuestionAnswer,
    Quota,
    generate_secret,
)
from eventyay.base.models.orders import (
    CancellationRequest,
    OrderFee,
    OrderPayment,
    OrderPosition,
    OrderRefund,
    OrderRefundBatch,
    OrderRefundBatchItem,
)
from eventyay.base.models.tax import cc_to_vat_prefix, is_eu_country
from eventyay.base.operational_logging import OUTCOME_FAILURE, log_event
from eventyay.base.payment import PaymentException
from eventyay.base.secrets import assign_ticket_secret
from eventyay.base.services import tickets
from eventyay.base.services.anonymize import (
    ANONYMIZED_ORDER_EDIT_ERROR,
    anonymize_order,
    is_order_event_ended,
    lock_order_for_identity_edit,
)
from eventyay.base.services.bulk_refunds import (
    allowed_bulk_refund_methods,
    bulk_refund_selection_snapshot,
    compute_order_refund_amount,
    create_bulk_refund_batch,
    dispatch_bulk_refund_batch,
    prefetched_order_refund_sum,
    reconcile_bulk_refund_items,
)
from eventyay.base.services.cancelevent import cancel_event
from eventyay.base.services.export import export
from eventyay.base.services.invoices import (
    generate_cancellation,
    generate_invoice,
    invoice_pdf,
    invoice_pdf_task,
    invoice_qualified,
    regenerate_invoice,
)
from eventyay.base.services.locking import LockTimeoutException
from eventyay.base.services.mail import (
    SendMailException,
    render_mail,
)
from eventyay.base.services.orders import (
    OrderChangeManager,
    OrderError,
    approve_order,
    approve_order_without_side_effects,
    cancel_order,
    deny_order,
    deny_order_without_side_effects,
    extend_order,
    mark_order_expired,
    mark_order_refunded,
    notify_user_changed_order,
    reactivate_order,
    send_order_approved_notifications,
    send_order_denied_notifications,
)
from eventyay.base.services.system_questions import (
    get_enabled_system_question_fields,
    get_system_question_base_states,
    get_system_question_product_overrides,
)
from eventyay.base.services.stats import group_overview_by_classification, order_overview
from eventyay.base.services.tickets import generate
from eventyay.base.signals import (
    order_modified,
    register_data_exporters,
    register_ticket_outputs,
)
from eventyay.base.templatetags.money import money_filter
from eventyay.base.templatetags.rich_text import compile_email_body
from eventyay.base.views.mixins import OrderQuestionsViewMixin, loggable_value
from eventyay.base.views.tasks import AsyncAction
from eventyay.control.forms.filter import (
    EventOrderExpertFilterForm,
    EventOrderFilterForm,
    OverviewFilterForm,
    RefundFilterForm,
    advanced_filter_count,
    advanced_filters_open_from_get,
)
from eventyay.control.forms.orders import (
    CancelForm,
    CommentForm,
    ConfirmPaymentForm,
    EventCancelForm,
    ExporterForm,
    ExtendForm,
    MarkPaidForm,
    OrderBulkRefundForm,
    OrderContactForm,
    OrderFeeChangeForm,
    OrderLocaleForm,
    OrderMailForm,
    OrderPositionAddForm,
    OrderPositionAddFormset,
    OrderPositionChangeForm,
    OrderPositionMailForm,
    OrderRefundForm,
    OtherOperationsForm,
    ReactivateOrderForm,
    RefundAmountField,
)
from eventyay.control.permissions import EventPermissionRequiredMixin
from eventyay.control.signals import order_search_forms
from eventyay.control.views import PaginationMixin
from eventyay.helpers.database import OF_SELF
from eventyay.helpers.safedownload import check_token
from eventyay.presale.utils import build_position_additional_fields

logger = logging.getLogger(__name__)


class OrderSearchMixin:
    def get_forms(self):
        f = [
            EventOrderExpertFilterForm(
                data=self.request.GET,
                event=self.request.event,
                prefix='expert',
            )
        ]
        for recv, resp in order_search_forms.send(sender=self.request.event, request=self.request):
            f.append(resp)
        return f


class OrderSearch(OrderSearchMixin, EventPermissionRequiredMixin, TemplateView):
    template_name = 'pretixcontrol/orders/search.html'
    permission = 'can_view_orders'

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx['forms'] = self.get_forms()
        return ctx


class OrderList(OrderSearchMixin, EventPermissionRequiredMixin, PaginationMixin, ListView):
    model = Order
    context_object_name = 'orders'
    template_name = 'pretixcontrol/orders/index.html'
    permission = 'can_view_orders'

    def get_queryset(self):
        qs = Order.objects.filter(event=self.request.event).select_related('invoice_address').prefetch_related(
            Prefetch(
                'all_positions',
                queryset=OrderPosition.objects.filter(canceled=False).select_related('product'),
                to_attr='active_positions'
            )
        )

        if self.filter_form.is_valid():
            qs = self.filter_form.filter_qs(qs)

        for f in self.get_forms():
            if any(k.startswith(f.prefix) for k in self.request.GET.keys()) and f.is_valid():
                qs = f.filter_qs(qs)

        return qs

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx['filter_form'] = self.filter_form
        ctx['advanced_filters_open'] = advanced_filters_open_from_get(self.filter_form)
        ctx['advanced_filter_count'] = advanced_filter_count(self.filter_form)

        ctx['filter_strings'] = []
        for f in self.get_forms():
            if any(k.startswith(f.prefix) for k in self.request.GET.keys()) and f.is_valid():
                ctx['filter_strings'] += f.filter_to_strings()

        # Only compute this annotations for this page (query optimization)
        s = (
            OrderPosition.objects.filter(order=OuterRef('pk'))
            .order_by()
            .values('order')
            .annotate(k=Count('id'))
            .values('k')
        )
        i = (
            Invoice.objects.filter(
                order=OuterRef('pk'),
                is_cancellation=False,
                refered__isnull=True,
            )
            .order_by()
            .values('order')
            .annotate(k=Count('id'))
            .values('k')
        )
        annotated = {
            o['pk']: o
            for o in Order.annotate_overpayments(Order.objects, sums=True)
            .filter(pk__in=[o.pk for o in ctx['orders']])
            .annotate(
                pcnt=Subquery(s, output_field=IntegerField()),
                icnt=Subquery(i, output_field=IntegerField()),
                has_cancellation_request=Exists(CancellationRequest.objects.filter(order=OuterRef('pk'))),
            )
            .values(
                'pk',
                'pcnt',
                'is_overpaid',
                'is_underpaid',
                'is_pending_with_full_payment',
                'has_external_refund',
                'has_pending_refund',
                'has_cancellation_request',
                'computed_payment_refund_sum',
                'icnt',
            )
        }

        scs = get_all_sales_channels()
        for o in ctx['orders']:
            if o.pk not in annotated:
                continue
            data = annotated[o.pk]
            o.pcnt = data['pcnt']
            o.is_overpaid = data['is_overpaid']
            o.is_underpaid = data['is_underpaid']
            o.is_pending_with_full_payment = data['is_pending_with_full_payment']
            o.has_external_refund = data['has_external_refund']
            o.has_pending_refund = data['has_pending_refund']
            o.has_cancellation_request = data['has_cancellation_request']
            o.computed_payment_refund_sum = data['computed_payment_refund_sum']
            o.icnt = data['icnt']
            o.sales_channel_obj = scs[o.sales_channel]

        for o in ctx['orders']:
            o.bulk_approval_eligible = o.status == Order.STATUS_PENDING and o.require_approval
            o.bulk_refund_eligible = (
                getattr(o, 'computed_payment_refund_sum', Decimal('0.00')) or Decimal('0.00')
            ) > Decimal('0.00')

        if ctx['page_obj'].paginator.count < 1000:
            # Performance safeguard: Only count positions if the data set is small
            ctx['sums'] = (
                self.get_queryset()
                .annotate(pcnt=Subquery(s, output_field=IntegerField()))
                .aggregate(s=Sum('total'), pc=Sum('pcnt'), c=Count('id'))
            )
        else:
            ctx['sums'] = self.get_queryset().aggregate(s=Sum('total'), c=Count('id'))
        return ctx

    @cached_property
    def filter_form(self):
        return EventOrderFilterForm(data=self.request.GET, event=self.request.event)


class OrderBulkAction(EventPermissionRequiredMixin, View):
    permission = 'can_change_orders'

    def _redirect_back(self):
        if 'next' in self.request.POST and is_safe_url(self.request.POST.get('next'), allowed_hosts=None):
            return redirect(self.request.POST.get('next'))
        return redirect(
            'control:event.orders',
            event=self.request.event.slug,
            organizer=self.request.event.organizer.slug,
        )

    def post(self, *args, **kwargs):
        action = self.request.POST.get('action')
        if action not in ('approve', 'deny', 'refund'):
            messages.error(self.request, _('Please select a valid action.'))
            return self._redirect_back()

        selected_codes = [code.strip().upper() for code in self.request.POST.getlist('order') if code.strip()]
        selected_codes = list(dict.fromkeys(selected_codes))
        selected_orders = []

        if not selected_codes:
            messages.error(self.request, _('Please select at least one order.'))
            return self._redirect_back()

        if action == 'refund':
            with scope(organizer=self.request.organizer, event=self.request.event):
                found_orders = list(
                    self.request.event.orders.filter(code__in=selected_codes).prefetch_related('payments', 'refunds')
                )
            if len(found_orders) != len(selected_codes):
                messages.error(self.request, _('At least one selected order does not exist anymore.'))
                return self._redirect_back()

            found_by_code = {order.code: order for order in found_orders}
            ordered_found = [found_by_code[code] for code in selected_codes]
            if not any(prefetched_order_refund_sum(order) > Decimal('0.00') for order in ordered_found):
                messages.error(
                    self.request,
                    _('None of the selected orders have a refundable balance.'),
                )
                return self._redirect_back()

            query_items = [('order', code) for code in selected_codes]
            next_url = self.request.POST.get('next', '')
            if next_url and is_safe_url(next_url, allowed_hosts=None):
                query_items.append(('next', next_url))
            bulk_url = reverse(
                'control:event.orders.refunds.bulk',
                kwargs={
                    'event': self.request.event.slug,
                    'organizer': self.request.event.organizer.slug,
                },
            )
            return redirect(f'{bulk_url}?{urlencode(query_items)}')

        try:
            with transaction.atomic():
                selected_orders = list(self.request.event.orders.select_for_update().filter(code__in=selected_codes))
                if len(selected_orders) != len(selected_codes):
                    messages.error(self.request, _('At least one selected order does not exist anymore.'))
                    return self._redirect_back()

                selected_by_code = {order.code: order for order in selected_orders}
                selected_orders = [selected_by_code[code] for code in selected_codes]

                eligible_orders = [
                    order
                    for order in selected_orders
                    if order.status == Order.STATUS_PENDING and order.require_approval
                ]
                skipped_orders = [
                    order
                    for order in selected_orders
                    if order.status != Order.STATUS_PENDING or not order.require_approval
                ]

                if not eligible_orders:
                    messages.error(
                        self.request,
                        _('None of the selected orders are pending approval. Bulk actions require at least one approval-pending order.'),
                    )
                    return self._redirect_back()

                if skipped_orders:
                    messages.warning(
                        self.request,
                        ngettext(
                            '%(count)d order was skipped because it is not pending approval: %(codes)s',
                            '%(count)d orders were skipped because they are not pending approval: %(codes)s',
                            len(skipped_orders),
                        ) % {
                            'count': len(skipped_orders),
                            'codes': ', '.join(o.code for o in skipped_orders),
                        },
                    )

                for order in eligible_orders:
                    if action == 'approve':
                        invoice = approve_order_without_side_effects(order, user=self.request.user)
                        # Signals and emails must only run after the bulk transaction commits.
                        transaction.on_commit(
                            lambda order=order, invoice=invoice: send_order_approved_notifications(
                                order,
                                invoice=invoice,
                                user=self.request.user,
                            )
                        )
                    else:
                        deny_order_without_side_effects(order, user=self.request.user)
                        transaction.on_commit(
                            lambda order=order: send_order_denied_notifications(order, user=self.request.user)
                        )
        except OrderError as e:
            messages.error(self.request, str(e))
            return self._redirect_back()

        if action == 'approve':
            messages.success(
                self.request,
                ngettext(
                    '%(count)d order has been approved.',
                    '%(count)d orders have been approved.',
                    len(eligible_orders),
                )
                % {'count': len(eligible_orders)},
            )
        else:
            messages.success(
                self.request,
                ngettext(
                    '%(count)d order has been denied and is now canceled.',
                    '%(count)d orders have been denied and are now canceled.',
                    len(eligible_orders),
                )
                % {'count': len(eligible_orders)},
            )
        return self._redirect_back()

    def get(self, *args, **kwargs):
        return HttpResponseNotAllowed(['POST'])


class OrderView(EventPermissionRequiredMixin, DetailView):
    context_object_name = 'order'
    model = Order

    def get_object(self, queryset=None):
        try:
            return self.request.event.orders.get(code=self.kwargs['code'].upper())
        except Order.DoesNotExist:
            raise Http404()

    def _redirect_back(self):
        return redirect(
            'control:event.order',
            event=self.request.event.slug,
            organizer=self.request.event.organizer.slug,
            code=self.order.code,
        )

    @cached_property
    def order(self):
        if hasattr(self, 'object') and self.object:
            return self.object
        return self.get_object()

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx['can_generate_invoice'] = (
            invoice_qualified(self.order)
            and (self.request.event.settings.invoice_generate in ('admin', 'user', 'paid', 'True'))
            and (
                not self.order.invoices.exists()
                or (
                    self.order.status in (Order.STATUS_PAID, Order.STATUS_PENDING)
                    and self.order.invoices.filter(is_cancellation=True).count()
                    >= self.order.invoices.filter(is_cancellation=False).count()
                )
            )
        )
        return ctx

    def get_order_url(self):
        return reverse(
            'control:event.order',
            kwargs={
                'event': self.request.event.slug,
                'organizer': self.request.event.organizer.slug,
                'code': self.order.code,
            },
        )


class OrderDetail(OrderView):
    template_name = 'pretixcontrol/order/index.html'
    permission = 'can_view_orders'

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx['items'] = self.get_products()
        ctx['event'] = self.request.event
        ctx['payments'] = self.order.payments.order_by('-created')
        ctx['refunds'] = self.order.refunds.select_related('payment').order_by('-created')
        for p in ctx['payments']:
            if p.payment_provider:
                p.html_info = (p.payment_provider.payment_control_render(self.request, p) or '').strip()
        for r in ctx['refunds']:
            if r.payment_provider:
                r.html_info = (r.payment_provider.refund_control_render(self.request, r) or '').strip()
        ctx['invoices'] = list(self.order.invoices.all().select_related('event'))
        ctx['comment_form'] = CommentForm(
            initial={
                'comment': self.order.comment,
                'checkin_attention': self.order.checkin_attention,
            }
        )
        ctx['display_locale'] = dict(settings.LANGUAGES)[self.object.locale or self.request.event.settings.locale]

        ctx['overpaid'] = self.order.pending_sum * -1
        ctx['sales_channel'] = get_all_sales_channels().get(self.order.sales_channel)
        ctx['download_buttons'] = self.download_buttons
        ctx['payment_refund_sum'] = self.order.payment_refund_sum
        ctx['pending_sum'] = self.order.pending_sum
        ctx['can_anonymize'] = is_order_event_ended(self.order)
        return ctx

    @cached_property
    def download_buttons(self):
        buttons = []

        responses = register_ticket_outputs.send(self.request.event)
        for receiver, response in responses:
            provider = response(self.request.event)
            buttons.append(
                {
                    'text': provider.download_button_text or 'Ticket',
                    'icon': provider.download_button_icon or 'fa-download',
                    'identifier': provider.identifier,
                    'multi': provider.multi_download_enabled,
                    'javascript_required': provider.javascript_required,
                }
            )
        return buttons

    def get_products(self):
        queryset = self.object.all_positions

        cartpos = (
            queryset.order_by('product', 'variation')
            .select_related('product', 'variation', 'addon_to', 'tax_rule')
            .prefetch_related(
                'product__questions',
                'issued_gift_cards',
                'addons',
                Prefetch(
                    'answers',
                    queryset=QuestionAnswer.objects.prefetch_related('options').select_related('question'),
                ),
                Prefetch(
                    'checkins',
                    queryset=Checkin.objects.select_related('list').order_by('datetime'),
                ),
            )
            .order_by('positionid')
        )

        positions = []
        base_states = get_system_question_base_states(self.request.event)
        product_overrides = get_system_question_product_overrides(self.request.event)
        enabled_system_fields_by_product_id: dict[int, set[str]] = {}

        def get_enabled_system_fields_for_product(product) -> set[str]:
            if product.pk not in enabled_system_fields_by_product_id:
                enabled_system_fields_by_product_id[product.pk] = get_enabled_system_question_fields(
                    self.request.event,
                    product,
                    base_states=base_states,
                    product_overrides=product_overrides,
                )
            return enabled_system_fields_by_product_id[product.pk]

        for p in cartpos:
            p.additional_fields = build_position_additional_fields(self.request.event, p)

            enabled_system_fields = get_enabled_system_fields_for_product(p.product)
            p.has_questions = (
                p.additional_fields
                or bool(enabled_system_fields)
                or p.product.questions.all()
            )
            p.ask_attendee_name_parts = 'attendee_name_parts' in enabled_system_fields
            p.ask_attendee_email = 'attendee_email' in enabled_system_fields
            p.ask_attendee_company = 'company' in enabled_system_fields
            p.ask_attendee_job_title = 'job_title' in enabled_system_fields
            p.ask_attendee_address = 'street' in enabled_system_fields
            p.cache_answers()
            p.order = self.order

            positions.append(p)

        positions.sort(key=lambda p: p.sort_key)

        return {
            'positions': positions,
            'raw': cartpos,
            'total': self.object.total,
            'fees': self.object.all_fees.all(),
            'net_total': self.object.net_total,
            'tax_total': self.object.tax_total,
        }


class OrderDownload(AsyncAction, OrderView):
    task = generate
    permission = 'can_view_orders'

    def get_success_url(self, value):
        return self.get_self_url()

    def get_error_url(self):
        return self.get_order_url()

    def get_self_url(self):
        return reverse('control:event.order.download.ticket', kwargs=self.kwargs)

    @cached_property
    def output(self):
        responses = register_ticket_outputs.send(self.request.event)
        for receiver, response in responses:
            provider = response(self.request.event)
            if provider.identifier == self.kwargs.get('output'):
                return provider

    @cached_property
    def order_position(self):
        try:
            return self.order.positions.get(pk=self.kwargs.get('position'))
        except OrderPosition.DoesNotExist:
            return None

    def get(self, request, *args, **kwargs):
        if 'async_id' in request.GET and settings.HAS_CELERY:
            return self.get_result(request)
        ct = self.get_last_ct()
        if ct:
            return self.success(ct)
        return self.http_method_not_allowed(request)

    def post(self, request, *args, **kwargs):
        if not self.output:
            return self.error(_('You requested an invalid ticket output type.'))
        if not self.order_position:
            raise Http404(_('Unknown order code or not authorized to access this order.'))
        if 'position' in kwargs and not self.order_position.generate_ticket:
            return self.error(_('Ticket download is not enabled for this product.'))

        ct = self.get_last_ct()
        if ct:
            return self.success(ct)
        return self.do(
            'orderposition' if 'position' in kwargs else 'order',
            self.order_position.pk if 'position' in kwargs else self.order.pk,
            self.output.identifier,
        )

    def get_success_message(self, value):
        return ''

    def success(self, value):
        if 'ajax' in self.request.POST or 'ajax' in self.request.GET:
            return JsonResponse(
                {
                    'ready': True,
                    'success': True,
                    'redirect': self.get_success_url(value),
                    'message': str(self.get_success_message(value)),
                }
            )
        if isinstance(value, CachedTicket):
            if value.type == 'text/uri-list':
                resp = HttpResponseRedirect(value.file.file.read())
                return resp
            else:
                resp = FileResponse(value.file.file, content_type=value.type)
                resp['Content-Disposition'] = 'attachment; filename="{}-{}-{}{}"'.format(
                    self.request.event.slug.upper(),
                    self.order.code,
                    self.order_position.positionid,
                    value.extension,
                )
                return resp
        elif isinstance(value, CachedCombinedTicket):
            resp = FileResponse(value.file.file, content_type=value.type)
            resp['Content-Disposition'] = 'attachment; filename="{}-{}{}"'.format(
                self.request.event.slug.upper(),
                self.order.code,
                value.extension,
            )
            return resp
        else:
            return redirect(self.get_self_url())

    def get_last_ct(self):
        if 'position' in self.kwargs:
            ct = CachedTicket.objects.filter(
                order_position=self.order_position,
                provider=self.output.identifier,
                file__isnull=False,
            ).last()
        else:
            ct = CachedCombinedTicket.objects.filter(
                order=self.order, provider=self.output.identifier, file__isnull=False
            ).last()
        if not ct or not ct.file:
            return None
        return ct


class OrderComment(OrderView):
    permission = 'can_change_orders'

    @transaction.atomic
    def post(self, *args, **kwargs):
        form = CommentForm(self.request.POST)
        if form.is_valid():
            self.order = lock_order_for_identity_edit(self.order)
            update_fields = ['checkin_attention']
            comment = form.cleaned_data.get('comment')
            if self.order.is_anonymized and comment and comment != self.order.comment:
                messages.error(self.request, ANONYMIZED_ORDER_EDIT_ERROR)
                return redirect(self.get_order_url())
            if not self.order.is_anonymized and comment != self.order.comment:
                update_fields.append('comment')
                self.order.comment = form.cleaned_data.get('comment')
                self.order.log_action(
                    'eventyay.event.order.comment',
                    user=self.request.user,
                    data={'new_comment': form.cleaned_data.get('comment')},
                )

            if form.cleaned_data.get('checkin_attention') != self.order.checkin_attention:
                self.order.checkin_attention = form.cleaned_data.get('checkin_attention')
                self.order.log_action(
                    'eventyay.event.order.checkin_attention',
                    user=self.request.user,
                    data={'new_value': form.cleaned_data.get('checkin_attention')},
                )
            self.order.save(update_fields=update_fields)
            messages.success(self.request, _('The comment has been updated.'))
        else:
            messages.error(self.request, _('Could not update the comment.'))
        return redirect(self.get_order_url())

    def get(self, *args, **kwargs):
        return HttpResponseNotAllowed(['POST'])


class OrderApprove(OrderView):
    permission = 'can_change_orders'

    def post(self, *args, **kwargs):
        if self.order.require_approval:
            try:
                approve_order(self.order, user=self.request.user)
            except OrderError as e:
                messages.error(self.request, str(e))
            else:
                messages.success(self.request, _('The order has been approved.'))
        return redirect(self.get_order_url())

    def get(self, *args, **kwargs):
        return render(
            self.request,
            'pretixcontrol/order/approve.html',
            {
                'order': self.order,
            },
        )


class OrderDelete(OrderView):
    permission = 'can_change_orders'

    def post(self, *args, **kwargs):
        if self.order.testmode:
            try:
                with transaction.atomic():
                    self.order.gracefully_delete(user=self.request.user)
                messages.success(self.request, _('The order has been deleted.'))
                return redirect(
                    reverse(
                        'control:event.orders',
                        kwargs={
                            'event': self.request.event.slug,
                            'organizer': self.request.organizer.slug,
                        },
                    )
                )
            except ProtectedError:
                messages.error(
                    self.request,
                    _(
                        'The order could not be deleted as some constraints (e.g. data created '
                        'by plug-ins) do not allow it.'
                    ),
                )
                return self.get(self.request, *self.args, **self.kwargs)

        return redirect(self.get_order_url())

    def get(self, *args, **kwargs):
        if not self.order.testmode:
            messages.error(self.request, _('Only orders created in test mode can be deleted.'))
            return redirect(self.get_order_url())
        return render(
            self.request,
            'pretixcontrol/order/delete.html',
            {
                'order': self.order,
            },
        )


class OrderAnonymize(OrderView):
    permission = 'can_change_orders'

    def get(self, *args, **kwargs):
        if not is_order_event_ended(self.order):
            messages.error(
                self.request,
                _('Order ticketing data cannot be anonymized before the associated event has ended.')
            )
            return redirect(self.get_order_url())
        return render(
            self.request,
            'pretixcontrol/order/anonymize.html',
            {
                'order': self.order,
            },
        )

    def post(self, *args, **kwargs):
        try:
            anonymize_order(self.order, user=self.request.user)
            messages.success(
                self.request,
                _('The ticket sales and personal attendee data for this order have been anonymized.')
            )
        except ValidationError as e:
            messages.error(
                self.request,
                e.message if hasattr(e, 'message') else (e.messages[0] if hasattr(e, 'messages') else str(e))
            )
        except DatabaseError:
            logger.exception('Failed to anonymize order %s', self.order.code)
            messages.error(self.request, _('An error occurred while anonymizing the order ticketing data.'))
        return redirect(self.get_order_url())


class OrderDeny(OrderView):
    permission = 'can_change_orders'

    def post(self, *args, **kwargs):
        if self.order.require_approval:
            try:
                deny_order(
                    self.order,
                    user=self.request.user,
                    comment=self.request.POST.get('comment'),
                    send_mail=self.request.POST.get('send_email') == 'on',
                )
            except OrderError as e:
                messages.error(self.request, str(e))
            else:
                messages.success(
                    self.request,
                    _('The order has been denied and is therefore now canceled.'),
                )
        return redirect(self.get_order_url())

    def get(self, *args, **kwargs):
        return render(
            self.request,
            'pretixcontrol/order/deny.html',
            {
                'order': self.order,
            },
        )


class OrderPaymentCancel(OrderView):
    permission = 'can_change_orders'

    @cached_property
    def payment(self):
        return get_object_or_404(self.order.payments, pk=self.kwargs['payment'])

    def post(self, *args, **kwargs):
        if self.payment.state in (
            OrderPayment.PAYMENT_STATE_CREATED,
            OrderPayment.PAYMENT_STATE_PENDING,
        ):
            try:
                with transaction.atomic():
                    self.payment.cancel()
                    self.order.log_action(
                        'eventyay.event.order.payment.canceled',
                        {
                            'local_id': self.payment.local_id,
                            'provider': self.payment.provider,
                        },
                        user=self.request.user if self.request.user.is_authenticated else None,
                    )
            except PaymentException as e:
                self.order.log_action(
                    'eventyay.event.order.payment.canceled.failed',
                    {
                        'local_id': self.payment.local_id,
                        'provider': self.payment.provider,
                        'error': str(e),
                    },
                    user=self.request.user if self.request.user.is_authenticated else None,
                )
                messages.error(self.request, str(e))
            else:
                messages.success(self.request, _('This payment has been canceled.'))
        else:
            messages.error(self.request, _('This payment can not be canceled at the moment.'))
        return redirect(self.get_order_url())

    def get(self, *args, **kwargs):
        return render(
            self.request,
            'pretixcontrol/order/pay_cancel.html',
            {
                'order': self.order,
            },
        )


class OrderRefundCancel(OrderView):
    permission = 'can_change_orders'

    @cached_property
    def refund(self):
        return get_object_or_404(self.order.refunds, pk=self.kwargs['refund'])

    def post(self, *args, **kwargs):
        with transaction.atomic():
            # Lock and recheck so a refund completed concurrently, e.g. by a bulk refund, is never canceled.
            refund = get_object_or_404(self.order.refunds.select_for_update(of=OF_SELF), pk=self.kwargs['refund'])
            cancelable = refund.state in (
                OrderRefund.REFUND_STATE_CREATED,
                OrderRefund.REFUND_STATE_TRANSIT,
                OrderRefund.REFUND_STATE_EXTERNAL,
            )
            if cancelable:
                refund.state = OrderRefund.REFUND_STATE_CANCELED
                refund.save(update_fields=['state'])
                self.order.log_action(
                    'eventyay.event.order.refund.canceled',
                    {
                        'local_id': refund.local_id,
                        'provider': refund.provider,
                    },
                    user=self.request.user,
                )
        if cancelable:
            messages.success(self.request, _('The refund has been canceled.'))
        else:
            messages.error(self.request, _('This refund can not be canceled at the moment.'))
        if 'next' in self.request.GET and is_safe_url(self.request.GET.get('next'), allowed_hosts=None):
            return redirect(self.request.GET.get('next'))
        return redirect(self.get_order_url())

    def get(self, *args, **kwargs):
        return render(
            self.request,
            'pretixcontrol/order/refund_cancel.html',
            {
                'order': self.order,
            },
        )


class OrderRefundProcess(OrderView):
    permission = 'can_change_orders'

    @cached_property
    def refund(self):
        return get_object_or_404(self.order.refunds, pk=self.kwargs['refund'])

    def post(self, *args, **kwargs):
        if self.refund.state == OrderRefund.REFUND_STATE_EXTERNAL:
            self.refund.done(user=self.request.user)

            if self.order.status != Order.STATUS_CANCELED and self.order.positions.exists():
                if self.request.POST.get('action') == 'r':
                    mark_order_refunded(self.order, user=self.request.user)
                elif not (self.order.status == Order.STATUS_PAID and self.order.pending_sum <= 0):
                    self.order.status = Order.STATUS_PENDING
                    self.order.set_expires(
                        now(),
                        self.order.event.subevents.filter(
                            id__in=self.order.positions.values_list('subevent_id', flat=True)
                        ),
                    )
                    self.order.save(update_fields=['status', 'expires'])

            messages.success(self.request, _('The refund has been processed.'))
        else:
            messages.error(self.request, _('This refund can not be processed at the moment.'))
        if 'next' in self.request.GET and is_safe_url(self.request.GET.get('next'), allowed_hosts=None):
            return redirect(self.request.GET.get('next'))
        return redirect(self.get_order_url())

    def get(self, *args, **kwargs):
        return render(
            self.request,
            'pretixcontrol/order/refund_process.html',
            {
                'order': self.order,
                'refund': self.refund,
                'pending_sum': self.order.pending_sum + self.refund.amount,
                'propose_cancel': self.order.pending_sum + self.refund.amount >= self.order.total,
            },
        )


class OrderRefundDone(OrderView):
    permission = 'can_change_orders'

    @cached_property
    def refund(self):
        return get_object_or_404(self.order.refunds, pk=self.kwargs['refund'])

    def post(self, *args, **kwargs):
        with transaction.atomic():
            # Lock and recheck so a refund canceled concurrently is never completed.
            refund = get_object_or_404(self.order.refunds.select_for_update(of=OF_SELF), pk=self.kwargs['refund'])
            completable = refund.can_mark_done_manually()
            if completable:
                refund.done(user=self.request.user)
        if completable:
            messages.success(self.request, _('The refund has been marked as done.'))
        else:
            messages.error(self.request, _('This refund can not be processed at the moment.'))
        if 'next' in self.request.GET and is_safe_url(self.request.GET.get('next'), allowed_hosts=None):
            return redirect(self.request.GET.get('next'))
        return redirect(self.get_order_url())

    def get(self, *args, **kwargs):
        return render(
            self.request,
            'pretixcontrol/order/refund_done.html',
            {
                'order': self.order,
            },
        )


class OrderCancellationRequestDelete(OrderView):
    permission = 'can_change_orders'

    @cached_property
    def req(self):
        return get_object_or_404(self.order.cancellation_requests, pk=self.kwargs['req'])

    def post(self, *args, **kwargs):
        with transaction.atomic():
            self.req.delete()
            self.order.log_action(
                'eventyay.event.order.cancellationrequest.deleted',
                {},
                user=self.request.user,
            )

        messages.success(
            self.request,
            _('The request has been removed. If you want, you can now inform the user.'),
        )
        with language(self.order.locale, self.request.event.settings.region):
            return redirect(
                reverse(
                    'control:event.order.sendmail',
                    kwargs={
                        'event': self.request.event.slug,
                        'organizer': self.request.event.organizer.slug,
                        'code': self.order.code,
                    },
                )
                + '?'
                + urlencode(
                    {
                        'subject': _('Your cancellation request'),
                        'message': _(
                            'Hello,\n\nunfortunately, we were unable to accommodate your request and cancel your '
                            'order.\n\n'
                            'Your {event} team'
                        ).format(
                            event='{event}',
                        ),
                    }
                )
            )

    def get(self, *args, **kwargs):
        return render(
            self.request,
            'pretixcontrol/order/cancellation_request_delete.html',
            {
                'order': self.order,
            },
        )


class OrderPaymentConfirm(OrderView):
    permission = 'can_change_orders'

    @cached_property
    def payment(self):
        return get_object_or_404(self.order.payments, pk=self.kwargs['payment'])

    @cached_property
    def mark_paid_form(self):
        return ConfirmPaymentForm(
            instance=self.order,
            data=self.request.POST if self.request.method == 'POST' else None,
        )

    def post(self, *args, **kwargs):
        if self.payment.state in (
            OrderPayment.PAYMENT_STATE_CREATED,
            OrderPayment.PAYMENT_STATE_PENDING,
        ):
            if not self.mark_paid_form.is_valid():
                return render(
                    self.request,
                    'pretixcontrol/order/pay_complete.html',
                    {
                        'form': self.mark_paid_form,
                        'order': self.order,
                    },
                )
            try:
                self.payment.confirm(
                    user=self.request.user,
                    count_waitinglist=False,
                    force=self.mark_paid_form.cleaned_data.get('force', False),
                )
            except Quota.QuotaExceededException as e:
                messages.error(self.request, str(e))
            except PaymentException as e:
                messages.error(self.request, str(e))
            except SendMailException:
                messages.warning(
                    self.request,
                    _('The payment has been marked as complete, but we were unable to send a confirmation mail.'),
                )
            else:
                messages.success(self.request, _('The payment has been marked as complete.'))
        else:
            messages.error(self.request, _('This payment can not be confirmed at the moment.'))
        return redirect(self.get_order_url())

    def get(self, *args, **kwargs):
        return render(
            self.request,
            'pretixcontrol/order/pay_complete.html',
            {
                'form': self.mark_paid_form,
                'order': self.order,
            },
        )


def _clean_refund_amount(amount_field: RefundAmountField, raw_value: str) -> Decimal:
    """Validate a typed refund amount, treating an empty input as zero."""
    return amount_field.clean(raw_value or '0')


class OrderRefundView(OrderView):
    permission = 'can_change_orders'

    @cached_property
    def available_order_balance(self):
        return self.order.available_refund_balance

    @cached_property
    def start_form(self):
        return OrderRefundForm(
            order=self.order,
            data=self.request.POST
            if self.request.method == 'POST'
            else (self.request.GET if 'start-action' in self.request.GET else None),
            prefix='start',
            initial={
                'partial_amount': self.available_order_balance,
                'action': ('mark_pending' if self.order.status == Order.STATUS_PAID else 'do_nothing'),
            },
        )

    @staticmethod
    def _compute_refund_revision(order) -> str:
        entries = order.refunds.order_by('pk').values_list('pk', 'state', 'amount')
        payload = ';'.join(f'{pk}:{state}:{amount}' for pk, state, amount in entries)
        return hashlib.sha256(payload.encode()).hexdigest()[:16]

    def _refund_revision(self) -> str:
        return self._compute_refund_revision(self.order)

    def _record_aborted_refund_outcomes(self, refunds, executed_refunds, uncertain_refund, start_idx):
        """
        Record outcomes when refund execution exits early due to an unhandled exception.

        Keeps the raising refund in CREATED (reserved), cancels unattempted CREATED refunds,
        logs audit entries, and attaches a status summary message for the organizer.
        """
        processed_ids = {r.pk for r in executed_refunds}
        if uncertain_refund is not None:
            processed_ids.add(uncertain_refund.pk)
        unattempted = [
            u
            for u in refunds[start_idx:]
            if u.pk not in processed_ids and u.state == OrderRefund.REFUND_STATE_CREATED
        ]

        canceled_ids = []
        with scope(organizer=self.request.organizer, event=self.request.event):
            if uncertain_refund is not None:
                try:
                    uncertain_refund.refresh_from_db(fields=['state', 'info'])
                except DatabaseError:
                    logger.exception('Failed to refresh uncertain refund %s', uncertain_refund.pk)
                try:
                    self.order.log_action(
                        'eventyay.event.order.refund.failed',
                        {
                            'local_id': uncertain_refund.local_id,
                            'provider': uncertain_refund.provider,
                            'uncertain': True,
                        },
                        user=self.request.user,
                    )
                except DatabaseError:
                    logger.exception('Failed to log uncertain refund %s', uncertain_refund.pk)

            for u in unattempted:
                try:
                    u.state = OrderRefund.REFUND_STATE_CANCELED
                    u.save(update_fields=['state'])
                    canceled_ids.append(u.local_id)
                    self.order.log_action(
                        'eventyay.event.order.refund.canceled',
                        {'local_id': u.local_id, 'provider': u.provider},
                        user=self.request.user,
                    )
                except DatabaseError:
                    logger.exception('Failed to cancel unattempted refund %s', u.pk)

            executed_desc = ', '.join(f'#{r.local_id} ({r.state})' for r in executed_refunds) or gettext('none')
            uncertain_desc = (
                f'#{uncertain_refund.local_id} ({uncertain_refund.state})'
                if uncertain_refund is not None
                else gettext('none')
            )
            canceled_desc = ', '.join(f'#{lid}' for lid in canceled_ids) or gettext('none')
            summary = gettext(
                'Refund processing aborted unexpectedly. Executed: %(executed)s; '
                'uncertain (kept reserved in created state): %(uncertain)s; '
                'unattempted canceled: %(canceled)s.'
            ) % {
                'executed': executed_desc,
                'uncertain': uncertain_desc,
                'canceled': canceled_desc,
            }
            try:
                self.order.log_action(
                    'eventyay.event.order.refund.note',
                    {'note': summary},
                    user=self.request.user,
                )
            except DatabaseError:
                logger.exception('Failed to log aborted refund outcome note for order %s', self.order.pk)
            messages.error(self.request, summary)

    def choose_form(self):
        """
        Render and process the order refund selection form.

        Locks targeted payment and order rows with select_for_update(of=OF_SELF) inside
        an atomic transaction, rechecks available refundable balances to prevent concurrent
        over-refunds, and persists OrderRefund records.
        """
        payments = list(self.order.payments.filter(state=OrderPayment.PAYMENT_STATE_CONFIRMED))
        comment = self.request.POST.get('comment') or self.request.GET.get('comment') or None
        if self.start_form.cleaned_data.get('mode') == 'full':
            full_refund = self.available_order_balance
        else:
            full_refund = self.start_form.cleaned_data.get('partial_amount')
        full_refund = round_decimal(full_refund, self.request.event.currency)

        allow_giftcard = self.order.event.allows_refund('giftcard')
        allow_manual = self.order.event.allows_refund('manual')
        proposals = self.order.propose_auto_refunds(full_refund, payments=payments)
        if self.request.GET.get('giftcard', 'false') == 'true' and allow_giftcard:
            proposals = {None: full_refund}
            giftcard_proposal = full_refund
        else:
            giftcard_proposal = Decimal('0.00')
        to_refund = full_refund - sum(proposals.values())
        for p in payments:
            p.propose_refund = proposals.get(p, 0)

        revision = self._refund_revision()
        if 'perform' in self.request.POST:
            refund_selected = Decimal('0.00')
            refunds = []
            completed_giftcard = None

            is_valid = True
            amount_field = RefundAmountField(
                min_value=0,
                max_digits=10,
                decimal_places=self.start_form.fields['partial_amount'].decimal_places,
                localize=True,
            )
            manual_value = Decimal('0.00')
            try:
                manual_value = _clean_refund_amount(amount_field, self.request.POST.get('refund-manual', '0'))
            except ValidationError:
                messages.error(self.request, _('You entered an invalid number.'))
                is_valid = False
            else:
                if manual_value < Decimal('0.00'):
                    messages.error(self.request, _('You entered an invalid number.'))
                    is_valid = False
                elif manual_value > Decimal('0.00'):
                    refund_selected += manual_value
                    refunds.append(
                        OrderRefund(
                            order=self.order,
                            payment=None,
                            source=OrderRefund.REFUND_SOURCE_ADMIN,
                            state=(
                                OrderRefund.REFUND_STATE_DONE
                                if self.request.POST.get('manual_state') == 'done'
                                else OrderRefund.REFUND_STATE_CREATED
                            ),
                            amount=manual_value,
                            comment=comment,
                            provider='manual',
                        )
                    )

            giftcard_value = Decimal('0.00')
            try:
                giftcard_value = _clean_refund_amount(amount_field, self.request.POST.get('refund-new-giftcard', '0'))
            except ValidationError:
                messages.error(self.request, _('You entered an invalid number.'))
                is_valid = False
            else:
                if giftcard_value < Decimal('0.00'):
                    messages.error(self.request, _('You entered an invalid number.'))
                    is_valid = False
                elif giftcard_value > Decimal('0.00'):
                    refund_selected += giftcard_value
                    refunds.append(
                        OrderRefund(
                            order=self.order,
                            payment=None,
                            source=OrderRefund.REFUND_SOURCE_ADMIN,
                            state=OrderRefund.REFUND_STATE_CREATED,
                            execution_date=now(),
                            amount=giftcard_value,
                            provider='giftcard',
                            comment=comment,
                            info_data={OrderRefund.GIFT_CARD_PROVIDER_MANAGED: True},
                        )
                    )

            offsetting_value = Decimal('0.00')
            try:
                offsetting_value = _clean_refund_amount(amount_field, self.request.POST.get('refund-offsetting', '0'))
            except ValidationError:
                messages.error(self.request, _('You entered an invalid number.'))
                is_valid = False
            else:
                if offsetting_value < Decimal('0.00'):
                    messages.error(self.request, _('You entered an invalid number.'))
                    is_valid = False
                elif offsetting_value > Decimal('0.00'):
                    refund_selected += offsetting_value
                    try:
                        order = Order.objects.get(
                            code=self.request.POST.get('order-offsetting'),
                            event__organizer=self.request.organizer,
                        )
                    except Order.DoesNotExist:
                        messages.error(
                            self.request,
                            _('You entered an order that could not be found.'),
                        )
                        is_valid = False
                    else:
                        refunds.append(
                            OrderRefund(
                                order=self.order,
                                payment=None,
                                source=OrderRefund.REFUND_SOURCE_ADMIN,
                                state=OrderRefund.REFUND_STATE_DONE,
                                execution_date=now(),
                                amount=offsetting_value,
                                provider='offsetting',
                                comment=comment,
                                info=json.dumps({'orders': [order.code]}),
                            )
                        )

            if (giftcard_value and not allow_giftcard) or ((manual_value or offsetting_value) and not allow_manual):
                messages.error(self.request, _('This refund method is disabled in the event cancellation settings.'))
                is_valid = False
            for identifier, prov in self.request.event.get_payment_providers().items():
                if not self.order.event.allows_refund(identifier):
                    continue
                try:
                    prof_value = _clean_refund_amount(amount_field, self.request.POST.get(f'newrefund-{identifier}', '0'))
                except ValidationError:
                    messages.error(self.request, _('You entered an invalid number.'))
                    is_valid = False
                    continue
                if prof_value < Decimal('0.00'):
                    messages.error(self.request, _('You entered an invalid number.'))
                    is_valid = False
                    continue
                elif prof_value > Decimal('0.00'):
                    try:
                        refund = prov.new_refund_control_form_process(self.request, prof_value, self.order)
                    except ValidationError as e:
                        for err in e:
                            messages.error(self.request, err)
                        is_valid = False
                        continue
                    if refund:
                        refund.amount = round_decimal(refund.amount, self.request.event.currency)
                        refund_selected += refund.amount
                        refund.comment = comment
                        refund.source = OrderRefund.REFUND_SOURCE_ADMIN
                        refunds.append(refund)

            for p in payments:
                try:
                    value = _clean_refund_amount(amount_field, self.request.POST.get(f'refund-{p.pk}', '0'))
                except ValidationError:
                    messages.error(self.request, _('You entered an invalid number.'))
                    is_valid = False
                else:
                    if value == 0:
                        continue
                    elif not (p.partial_refund_possible or p.full_refund_possible):
                        messages.error(self.request, _('This payment does not support the selected refund.'))
                        is_valid = False
                        break
                    elif value > p.available_amount:
                        messages.error(
                            self.request,
                            _('You can not refund more than the amount of a payment that is not yet refunded.'),
                        )
                        is_valid = False
                        break
                    elif value != p.amount and not p.partial_refund_possible:
                        messages.error(
                            self.request,
                            _('You selected a partial refund for a payment method that only supports full refunds.'),
                        )
                        is_valid = False
                        break
                    elif (p.partial_refund_possible or p.full_refund_possible) and value > 0:
                        refund_selected += value
                        refunds.append(
                            OrderRefund(
                                order=self.order,
                                payment=p,
                                source=OrderRefund.REFUND_SOURCE_ADMIN,
                                state=OrderRefund.REFUND_STATE_CREATED,
                                amount=value,
                                comment=comment,
                                provider=p.provider,
                                info_data={OrderRefund.GIFT_CARD_PROVIDER_MANAGED: True}
                                if p.provider == 'giftcard'
                                else {},
                            )
                        )

            any_success = False
            any_failed = False
            uncertain_refund_ids = set()
            stale_revision = False
            refund_selected = round_decimal(refund_selected, self.request.event.currency)
            if refund_selected == full_refund and is_valid:
                payment_ids = sorted(list({r.payment_id for r in refunds if r.payment_id}))
                with transaction.atomic():
                    with scope(organizer=self.request.organizer, event=self.request.event):
                        locked_order = (
                            self.request.event.orders.select_for_update(of=OF_SELF).get(pk=self.order.pk)
                        )
                        if payment_ids:
                            locked_payments = {
                                p.pk: p
                                for p in locked_order.payments.filter(
                                    pk__in=payment_ids,
                                )
                                .select_for_update(of=OF_SELF)
                                .order_by('pk')
                            }
                        else:
                            locked_payments = {}

                        if refund_selected > locked_order.available_refund_balance:
                            messages.error(
                                self.request,
                                _(
                                    'You can not refund more than the amount of a payment '
                                    'that is not yet refunded.'
                                ),
                            )
                            is_valid = False

                        if is_valid and payment_ids:
                            refund_sums = {
                                item['payment']: item['s']
                                for item in locked_order.refunds.filter(
                                    payment_id__in=payment_ids,
                                    state__in=(
                                        OrderRefund.REFUND_STATE_DONE,
                                        OrderRefund.REFUND_STATE_TRANSIT,
                                        OrderRefund.REFUND_STATE_CREATED,
                                        OrderRefund.REFUND_STATE_EXTERNAL,
                                    ),
                                )
                                .order_by()
                                .values('payment')
                                .annotate(s=Sum('amount'))
                            }
                            payment_available = {
                                pk: p.amount - refund_sums.get(pk, Decimal('0.00'))
                                for pk, p in locked_payments.items()
                            }
                            for r in refunds:
                                if r.payment_id:
                                    lp = locked_payments.get(r.payment_id)
                                    available = payment_available.get(r.payment_id, Decimal('0.00'))
                                    if lp and lp.payment_provider:
                                        try:
                                            full_refund_possible = (
                                                lp.payment_provider.payment_refund_supported(lp)
                                            )
                                            partial_refund_possible = (
                                                lp.payment_provider.payment_partial_refund_supported(lp)
                                            )
                                        except (PaymentException, ValidationError):
                                            full_refund_possible = False
                                            partial_refund_possible = False
                                    else:
                                        full_refund_possible = False
                                        partial_refund_possible = False

                                    if (
                                        not lp
                                        or lp.state != OrderPayment.PAYMENT_STATE_CONFIRMED
                                        or r.amount > available
                                    ):
                                        messages.error(
                                            self.request,
                                            _(
                                                'You can not refund more than the amount of a payment '
                                                'that is not yet refunded.'
                                            ),
                                        )
                                        is_valid = False
                                        break
                                    elif r.amount != lp.amount and not partial_refund_possible:
                                        messages.error(
                                            self.request,
                                            _(
                                                'You selected a partial refund for a payment method '
                                                'that only supports full refunds.'
                                            ),
                                        )
                                        is_valid = False
                                        break
                                    elif r.amount == lp.amount and not (
                                        full_refund_possible or partial_refund_possible
                                    ):
                                        messages.error(
                                            self.request,
                                            _(
                                                'You can not refund more than the amount of a payment '
                                                'that is not yet refunded.'
                                            ),
                                        )
                                        is_valid = False
                                        break
                                    payment_available[r.payment_id] -= r.amount
                                    r.payment = lp

                        if is_valid and self.request.POST.get('refund_revision') != self._compute_refund_revision(
                            locked_order
                        ):
                            messages.error(
                                self.request,
                                _('The refund history changed. Review the current balance before continuing.'),
                            )
                            stale_revision = True
                            is_valid = False

                        if is_valid:
                            for r in refunds:
                                r.order = locked_order
                                r.save()

                if stale_revision:
                    return self._redirect_back()

            if refund_selected == full_refund and is_valid:
                executed_refunds = []
                active_refund = None
                executing_provider = False
                current_idx = 0
                loop_completed = False
                try:
                    for idx, r in enumerate(refunds):
                        current_idx = idx
                        active_refund = r
                        executing_provider = False
                        try:
                            self.order.log_action(
                                'eventyay.event.order.refund.created',
                                {
                                    'local_id': r.local_id,
                                    'provider': r.provider,
                                },
                                user=self.request.user,
                            )
                        except DatabaseError:
                            logger.exception('Failed to log refund creation for refund %s', r.pk)

                        if r.provider != 'manual':
                            is_new_giftcard = r.provider == 'giftcard' and r.payment_id is None
                            prev_info = r.info
                            giftcard = None
                            try:
                                executing_provider = True
                                if is_new_giftcard:
                                    with transaction.atomic():
                                        card_id = r.info_data.get('gift_card')
                                        if not card_id:
                                            giftcard = self.request.organizer.issued_gift_cards.create(
                                                expires=self.request.organizer.default_gift_card_expiry,
                                                currency=self.request.event.currency,
                                                testmode=self.order.testmode,
                                            )
                                            giftcard.log_action('eventyay.giftcards.created', user=self.request.user, data={})
                                            info = dict(r.info_data)
                                            info['gift_card'] = giftcard.pk
                                            r.info_data = info
                                            r.save(update_fields=['info'])
                                        else:
                                            giftcard = self.request.organizer.issued_gift_cards.get(pk=card_id)
                                        r.payment_provider.execute_refund(r)
                                else:
                                    r.payment_provider.execute_refund(r)
                                executing_provider = False
                            except PaymentException as e:
                                executing_provider = False
                                any_failed = True
                                if is_new_giftcard:
                                    r.info = prev_info
                                r.state = OrderRefund.REFUND_STATE_FAILED
                                r.save()
                                executed_refunds.append(r)
                                self.order.log_action(
                                    'eventyay.event.order.refund.failed',
                                    {'local_id': r.local_id, 'provider': r.provider, 'error_code': 'payment_exception'},
                                    user=self.request.user,
                                )
                                messages.error(
                                    self.request,
                                    _(
                                        'One of the refunds failed to be processed. You should '
                                        'retry to refund in a different way. The error message '
                                        'was: {}'
                                    ).format(str(e)),
                                )
                            except (DatabaseError, ValidationError, OSError):
                                executing_provider = False
                                any_failed = True
                                if is_new_giftcard:
                                    r.info = prev_info
                                uncertain_refund_ids.add(r.pk)
                                executed_refunds.append(r)
                                logger.exception('Unexpected error executing refund %s', r.pk)
                                try:
                                    self.order.log_action(
                                        'eventyay.event.order.refund.failed',
                                        {'local_id': r.local_id, 'provider': r.provider, 'uncertain': True},
                                        user=self.request.user,
                                    )
                                except DatabaseError:
                                    logger.exception('Failed to log uncertain refund %s', r.pk)
                                messages.error(
                                    self.request,
                                    _(
                                        'One of the refunds encountered an unexpected error and its '
                                        'status could not be confirmed. Check the refund status before retrying.'
                                    ),
                                )
                            else:
                                executed_refunds.append(r)
                                if r.state in (OrderRefund.REFUND_STATE_FAILED, OrderRefund.REFUND_STATE_CANCELED):
                                    any_failed = True
                                    r.save(update_fields=['state'])
                                    self.order.log_action(
                                        'eventyay.event.order.refund.failed',
                                        {'local_id': r.local_id, 'provider': r.provider},
                                        user=self.request.user,
                                    )
                                    messages.error(self.request, _('The payment provider declined the refund.'))
                                    continue
                                any_success = True
                                if r.state == OrderRefund.REFUND_STATE_DONE:
                                    if is_new_giftcard and giftcard:
                                        completed_giftcard = giftcard
                                    messages.success(
                                        self.request,
                                        _('A refund of {} has been processed.').format(
                                            money_filter(r.amount, self.request.event.currency)
                                        ),
                                    )
                                elif r.state == OrderRefund.REFUND_STATE_TRANSIT:
                                    messages.info(
                                        self.request,
                                        _('A refund of {} has been started and is currently in transit.').format(
                                            money_filter(r.amount, self.request.event.currency)
                                        ),
                                    )
                                elif r.state == OrderRefund.REFUND_STATE_CREATED:
                                    messages.info(
                                        self.request,
                                        _(
                                            'A refund of {} has been saved, but not yet '
                                            'fully executed. You can mark it as complete '
                                            'below.'
                                        ).format(money_filter(r.amount, self.request.event.currency)),
                                    )
                        else:
                            any_success = True
                            if r.state == OrderRefund.REFUND_STATE_DONE:
                                r.done(user=self.request.user)
                            executed_refunds.append(r)
                    active_refund = None
                    loop_completed = True
                finally:
                    if not loop_completed:
                        self._record_aborted_refund_outcomes(
                            refunds,
                            executed_refunds,
                            active_refund if executing_provider else None,
                            current_idx,
                        )

                note = self.request.POST.get('internal_note', '').strip()
                if note:
                    self.order.log_action('eventyay.event.order.refund.note', {'note': note}, user=self.request.user)
                successful_refunds = [
                    r
                    for r in refunds
                    if r.pk not in uncertain_refund_ids
                    and r.state not in (OrderRefund.REFUND_STATE_FAILED, OrderRefund.REFUND_STATE_CANCELED)
                ]
                if self.request.POST.get('notify_attendee') and self.order.email and any_success and successful_refunds:
                    with language(self.order.locale, self.order.event.settings.region):
                        summary = '\n'.join(
                            f'{money_filter(r.amount, self.order.event.currency)} — {r.get_state_display()}'
                            for r in successful_refunds
                        )
                        transaction.on_commit(partial(
                            self.order.send_mail, gettext('Refund update for your order'),
                            LazyI18nString(gettext('Your refund status:') + '\n' + summary),
                            context={}, user=self.request.user,
                        ), robust=True)
                if any_success and not any_failed:
                    if self.start_form.cleaned_data.get('action') == 'mark_refunded':
                        try:
                            mark_order_refunded(self.order, user=self.request.user)
                        except OrderError as e:
                            messages.error(self.request, str(e))
                    elif self.start_form.cleaned_data.get('action') == 'mark_pending':
                        if not (self.order.status == Order.STATUS_PAID and self.order.pending_sum <= 0):
                            self.order.status = Order.STATUS_PENDING
                            self.order.set_expires(
                                now(),
                                self.order.event.subevents.filter(
                                    id__in=self.order.positions.values_list('subevent_id', flat=True)
                                ),
                            )
                            self.order.save(update_fields=['status', 'expires'])

                if completed_giftcard and self.order.email:
                    messages.success(
                        self.request,
                        _('A new gift card was created. You can now send the user their gift card code.'),
                    )
                    with language(self.order.locale, self.request.event.settings.region):
                        return redirect(
                            reverse(
                                'control:event.order.sendmail',
                                kwargs={
                                    'event': self.request.event.slug,
                                    'organizer': self.request.event.organizer.slug,
                                    'code': self.order.code,
                                },
                            )
                            + '?'
                            + urlencode(
                                {
                                    'subject': gettext('Your gift card code'),
                                    'message': gettext(
                                        'Hello,\n\nwe have refunded you {amount} for your order.\n\nYou can use the gift '
                                        'card code {giftcard} to pay for future ticket purchases in our shop.\n\n'
                                        'Your {event} team'
                                    ).format(
                                        event='{event}',
                                        amount=money_filter(
                                            giftcard_value,
                                            self.request.event.currency,
                                        ),
                                        giftcard=completed_giftcard.secret,
                                    ),
                                }
                            )
                        )
                return redirect(self.get_order_url())
            elif refund_selected != full_refund:
                messages.error(
                    self.request,
                    _('The refunds you selected do not match the selected total refund amount.'),
                )

        new_refunds = []
        for identifier, prov in self.request.event.get_payment_providers().items():
            if not self.order.event.allows_refund(identifier):
                continue
            form = prov.new_refund_control_form_render(self.request, self.order)
            if form:
                new_refunds.append((prov, form))

        payments = [p for p in payments if self.order.event.allows_refund(p.provider, original=True)]
        for p in payments:
            if p.payment_provider:
                p.html_info = (p.payment_provider.payment_control_render_short(p) or '').strip()
            # A payment can take part of this refund only while its provider can refund what is left of it.
            # A full-only provider refunds the whole payment or nothing, so the payment must be untouched
            # and fit within the refund total.
            p.refund_selectable = p.available_amount > 0 and (
                p.partial_refund_possible
                or (p.full_refund_possible and p.available_amount == p.amount and p.amount <= full_refund)
            )
            if p.refund_selectable:
                p.refund_unavailable_reason = ''
            elif not (p.partial_refund_possible or p.full_refund_possible):
                p.refund_unavailable_reason = _('This payment method does not support automatic refunds.')
            elif p.available_amount <= 0:
                p.refund_unavailable_reason = _('This payment has already been refunded in full.')
            else:
                p.refund_unavailable_reason = _('This payment can only be refunded automatically for its full amount.')

        # Manual refunds come with "Transfer to other order", so they add two methods.
        refund_method_count = (
            sum(1 for p in payments if p.refund_selectable)
            + len(new_refunds)
            + (1 if allow_giftcard else 0)
            + (2 if allow_manual else 0)
        )

        return render(
            self.request,
            'pretixcontrol/order/refund_choose.html',
            {
                'payments': payments,
                'new_refunds': new_refunds,
                'allow_manual': allow_manual,
                'allow_giftcard': allow_giftcard,
                'show_split_refund': refund_method_count > 1,
                'refund_revision': revision,
                'refund_amount': full_refund,
                'remainder': to_refund,
                'order': self.order,
                'comment': comment,
                'giftcard_proposal': giftcard_proposal,
                'partial_amount': (
                    self.request.POST.get('start-partial_amount')
                    if self.request.method == 'POST'
                    else self.request.GET.get('start-partial_amount')
                ),
                'start_form': self.start_form,
            },
        )

    def post(self, *args, **kwargs):
        # Check for a stale page before validating the amount step: a refund made meanwhile (another tab or a
        # repeated click) can lower the refundable balance below the amount the page still carries.
        if 'perform' in self.request.POST and self.request.POST.get('refund_revision') != self._refund_revision():
            messages.error(
                self.request,
                _('The refund history changed. Review the current balance before continuing.'),
            )
            return self._redirect_back()
        if self.start_form.is_valid():
            return self.choose_form()
        return self.get(*args, **kwargs)

    def get(self, *args, **kwargs):
        if self.start_form.is_valid():
            return self.choose_form()
        return render(
            self.request,
            'pretixcontrol/order/refund_start.html',
            {
                'form': self.start_form,
                'order': self.order,
            },
        )


class OrderTransition(OrderView):
    permission = 'can_change_orders'

    @cached_property
    def req(self):
        if 'req' not in self.request.GET:
            return None
        return get_object_or_404(self.order.cancellation_requests, pk=self.request.GET.get('req'))

    @cached_property
    def mark_paid_form(self):
        return MarkPaidForm(
            instance=self.order,
            data=self.request.POST if self.request.method == 'POST' else None,
        )

    @cached_property
    def mark_canceled_form(self):
        return CancelForm(
            instance=self.order,
            data=self.request.POST if self.request.method == 'POST' else None,
            initial={'cancellation_fee': self.req.cancellation_fee if self.req else None},
        )

    def post(self, *args, **kwargs):
        to = self.request.POST.get('status', '')
        if (
            self.order.status in (Order.STATUS_PENDING, Order.STATUS_EXPIRED)
            and to == 'p'
            and self.mark_paid_form.is_valid()
        ):
            ps = self.mark_paid_form.cleaned_data['amount']
            try:
                p = self.order.payments.get(
                    state__in=(
                        OrderPayment.PAYMENT_STATE_PENDING,
                        OrderPayment.PAYMENT_STATE_CREATED,
                    ),
                    provider='manual',
                    amount=ps,
                )
            except OrderPayment.DoesNotExist:
                for p in self.order.payments.filter(
                    state__in=(
                        OrderPayment.PAYMENT_STATE_PENDING,
                        OrderPayment.PAYMENT_STATE_CREATED,
                    )
                ):
                    try:
                        with transaction.atomic():
                            p.cancel()
                            self.order.log_action(
                                'eventyay.event.order.payment.canceled',
                                {
                                    'local_id': p.local_id,
                                    'provider': p.provider,
                                },
                                user=self.request.user if self.request.user.is_authenticated else None,
                            )
                    except PaymentException as e:
                        self.order.log_action(
                            'eventyay.event.order.payment.canceled.failed',
                            {
                                'local_id': p.local_id,
                                'provider': p.provider,
                                'error': str(e),
                            },
                            user=self.request.user if self.request.user.is_authenticated else None,
                        )
                p = self.order.payments.create(
                    state=OrderPayment.PAYMENT_STATE_CREATED,
                    provider='manual',
                    amount=ps,
                    fee=None,
                )

            payment_date = None
            if self.mark_paid_form.cleaned_data['payment_date'] != now().date():
                payment_date = make_aware(
                    datetime.combine(
                        self.mark_paid_form.cleaned_data['payment_date'],
                        time(hour=0, minute=0, second=0),
                    ),
                    ZoneInfo(self.order.event.settings.timezone),
                )

            try:
                p.confirm(
                    user=self.request.user,
                    count_waitinglist=False,
                    payment_date=payment_date,
                    send_mail=self.mark_paid_form.cleaned_data['send_email'],
                    force=self.mark_paid_form.cleaned_data.get('force', False),
                )
            except Quota.QuotaExceededException as e:
                p.state = OrderPayment.PAYMENT_STATE_FAILED
                p.save()
                self.order.log_action(
                    'eventyay.event.order.payment.failed',
                    {'local_id': p.local_id, 'provider': p.provider, 'message': str(e)},
                )
                messages.error(self.request, str(e))
            except PaymentException as e:
                p.state = OrderPayment.PAYMENT_STATE_FAILED
                p.save()
                self.order.log_action(
                    'eventyay.event.order.payment.failed',
                    {'local_id': p.local_id, 'provider': p.provider, 'message': str(e)},
                )
                messages.error(self.request, str(e))
            except SendMailException:
                messages.warning(
                    self.request,
                    _('The order has been marked as paid, but we were unable to send a confirmation mail.'),
                )
            else:
                messages.success(self.request, _('The payment has been created successfully.'))
        elif self.order.cancel_allowed() and to == 'c' and self.mark_canceled_form.is_valid():
            try:
                cancel_order(
                    self.order.pk,
                    user=self.request.user,
                    send_mail=self.mark_canceled_form.cleaned_data['send_email'],
                    cancel_invoice=self.mark_canceled_form.cleaned_data.get('cancel_invoice', True),
                    cancellation_fee=self.mark_canceled_form.cleaned_data.get('cancellation_fee'),
                )
            except OrderError as e:
                messages.error(self.request, str(e))
            else:
                self.order.refresh_from_db()
                if self.order.pending_sum < 0:
                    messages.success(
                        self.request,
                        _(
                            'The order has been canceled. You can now select how you want to '
                            'transfer the money back to the user.'
                        ),
                    )
                    with language(self.order.locale):
                        return redirect(
                            reverse(
                                'control:event.order.refunds.start',
                                kwargs={
                                    'event': self.request.event.slug,
                                    'organizer': self.request.event.organizer.slug,
                                    'code': self.order.code,
                                },
                            )
                            + '?start-action=do_nothing&start-mode=partial&start-partial_amount={}&giftcard={}&comment={}'.format(
                                round_decimal(self.order.pending_sum * -1),
                                'true' if self.req and self.req.refund_as_giftcard else 'false',
                                quote(gettext('Order canceled')),
                            )
                        )

                messages.success(self.request, _('The order has been canceled.'))
        elif self.order.status == Order.STATUS_PENDING and to == 'e':
            mark_order_expired(self.order, user=self.request.user)
            messages.success(self.request, _('The order has been marked as expired.'))
        return redirect(self.get_order_url())

    def get(self, *args, **kwargs):
        to = self.request.GET.get('status', '')
        if self.order.status in (Order.STATUS_PENDING, Order.STATUS_EXPIRED) and to == 'p':
            return render(
                self.request,
                'pretixcontrol/order/pay.html',
                {
                    'form': self.mark_paid_form,
                    'order': self.order,
                },
            )
        elif self.order.cancel_allowed() and to == 'c':
            return render(
                self.request,
                'pretixcontrol/order/cancel.html',
                {
                    'form': self.mark_canceled_form,
                    'order': self.order,
                },
            )
        else:
            return HttpResponseNotAllowed(['POST'])


class OrderInvoiceCreate(OrderView):
    permission = 'can_change_orders'

    def post(self, *args, **kwargs):
        has_inv = self.order.invoices.exists() and not (
            self.order.status in (Order.STATUS_PAID, Order.STATUS_PENDING)
            and self.order.invoices.filter(is_cancellation=True).count()
            >= self.order.invoices.filter(is_cancellation=False).count()
        )
        if self.request.event.settings.get('invoice_generate') not in (
            'admin',
            'user',
            'paid',
            'True',
        ) or not invoice_qualified(self.order):
            messages.error(self.request, _('You cannot generate an invoice for this order.'))
        elif has_inv:
            messages.error(self.request, _('An invoice for this order already exists.'))
        else:
            inv = generate_invoice(self.order)
            self.order.log_action(
                'eventyay.event.order.invoice.generated',
                user=self.request.user,
                data={'invoice': inv.pk},
            )
            messages.success(self.request, _('The invoice has been generated.'))
        return redirect(self.get_order_url())

    def get(self, *args, **kwargs):
        return HttpResponseNotAllowed(['POST'])


class OrderCheckVATID(OrderView):
    permission = 'can_change_orders'

    @transaction.atomic
    def post(self, *args, **kwargs):
        self.order = lock_order_for_identity_edit(self.order)
        if self.order.is_anonymized:
            messages.error(self.request, ANONYMIZED_ORDER_EDIT_ERROR)
            return redirect(self.get_order_url())

        try:
            ia = self.order.invoice_address
        except InvoiceAddress.DoesNotExist:
            messages.error(self.request, _('No VAT ID specified.'))
            return redirect(self.get_order_url())
        else:
            if not ia.vat_id:
                messages.error(self.request, _('No VAT ID specified.'))
                return redirect(self.get_order_url())

            if not ia.country:
                messages.error(self.request, _('No country specified.'))
                return redirect(self.get_order_url())

            if not is_eu_country(ia.country):
                messages.error(
                    self.request,
                    _('VAT ID could not be checked since a non-EU country has been specified.'),
                )
                return redirect(self.get_order_url())

            if ia.vat_id[:2] != cc_to_vat_prefix(str(ia.country)):
                messages.error(self.request, _('Your VAT ID does not match the selected country.'))
                return redirect(self.get_order_url())

            try:
                result = vat_moss_lite.id.validate(ia.vat_id)
                if result:
                    country_code, normalized_id, company_name = result
                    ia.vat_id_validated = True
                    ia.vat_id = normalized_id
                    ia.save()
            except vat_moss_lite.errors.InvalidError:
                messages.error(self.request, _('This VAT ID is not valid.'))
            except vat_moss_lite.errors.WebServiceUnavailableError:
                log_event('tickets', 'connection.vat', OUTCOME_FAILURE, error_code='vies_unavailable', backend='vies')
                logger.exception('VAT ID checking failed')
                messages.error(
                    self.request,
                    _(
                        'The VAT ID could not be checked, as the VAT checking service of '
                        'the country is currently not available.'
                    ),
                )
            else:
                messages.success(self.request, _('This VAT ID is valid.'))
            return redirect(self.get_order_url())

    def get(self, *args, **kwargs):  # NOQA
        return HttpResponseNotAllowed(['POST'])


class OrderInvoiceRegenerate(OrderView):
    permission = 'can_change_orders'

    def post(self, *args, **kwargs):
        try:
            inv = self.order.invoices.get(pk=kwargs.get('id'))
        except Invoice.DoesNotExist:
            messages.error(self.request, _('Unknown invoice.'))
        else:
            if inv.canceled:
                messages.error(self.request, _('The invoice has already been canceled.'))
            elif inv.shredded:
                messages.error(self.request, _('The invoice has been cleaned of personal data.'))
            else:
                inv = regenerate_invoice(inv)
                self.order.log_action(
                    'eventyay.event.order.invoice.regenerated',
                    user=self.request.user,
                    data={'invoice': inv.pk},
                )
                messages.success(self.request, _('The invoice has been regenerated.'))
        return redirect(self.get_order_url())

    def get(self, *args, **kwargs):  # NOQA
        return HttpResponseNotAllowed(['POST'])


class OrderInvoiceReissue(OrderView):
    permission = 'can_change_orders'

    def post(self, *args, **kwargs):
        try:
            inv = self.order.invoices.get(pk=kwargs.get('id'))
        except Invoice.DoesNotExist:
            messages.error(self.request, _('Unknown invoice.'))
        else:
            if inv.canceled:
                messages.error(self.request, _('The invoice has already been canceled.'))
            elif inv.shredded:
                messages.error(self.request, _('The invoice has been cleaned of personal data.'))
            else:
                c = generate_cancellation(inv)
                if self.order.status != Order.STATUS_CANCELED:
                    inv = generate_invoice(self.order)
                else:
                    inv = c
                self.order.log_action(
                    'eventyay.event.order.invoice.reissued',
                    user=self.request.user,
                    data={'invoice': inv.pk},
                )
                messages.success(self.request, _('The invoice has been reissued.'))
        return redirect(self.get_order_url())

    def get(self, *args, **kwargs):  # NOQA
        return HttpResponseNotAllowed(['POST'])


class OrderResendLink(OrderView):
    permission = 'can_change_orders'

    def post(self, *args, **kwargs):
        try:
            if 'position' in kwargs:
                p = get_object_or_404(self.order.positions, pk=kwargs['position'])
                p.resend_link(user=self.request.user)
            else:
                self.order.resend_link(user=self.request.user)
        except SendMailException:
            messages.error(
                self.request,
                _('There was an error sending the mail. Please try again later.'),
            )
            return redirect(self.get_order_url())

        messages.success(self.request, _('The email has been queued to be sent.'))
        return redirect(self.get_order_url())

    def get(self, *args, **kwargs):
        return HttpResponseNotAllowed(['POST'])


class OrderPositionReinstate(OrderView):
    permission = 'can_change_orders'

    def post(self, *args, **kwargs):
        try:
            pos = get_object_or_404(
                OrderPosition.all.filter(order=self.order, canceled=True),
                pk=kwargs['position'],
            )
        except Http404:
            messages.error(self.request, _('Position not found or not canceled.'))
            return self._redirect_back()

        if pos.addon_to_id and OrderPosition.all.filter(pk=pos.addon_to_id, canceled=True).exists():
            messages.error(
                self.request,
                _('This is an add-on ticket whose base ticket is still canceled. Please reinstate the base ticket instead.'),
            )
            return self._redirect_back()

        ocm = OrderChangeManager(self.order, user=self.request.user)
        try:
            ocm.reinstate(pos)
            ocm.commit()
        except OrderError as e:
            messages.error(self.request, str(e))
        else:
            messages.success(self.request, _('The ticket has been reinstated.'))
        return self._redirect_back()

    def get(self, *args, **kwargs):
        return HttpResponseNotAllowed(['POST'])


class InvoiceDownload(EventPermissionRequiredMixin, View):
    permission = 'can_view_orders'

    def get_order_url(self):
        return reverse(
            'control:event.order',
            kwargs={
                'event': self.request.event.slug,
                'organizer': self.request.event.organizer.slug,
                'code': self.invoice.order.code,
            },
        )

    def get(self, request, *args, **kwargs):
        try:
            self.invoice = Invoice.objects.get(event=self.request.event, id=self.kwargs['invoice'])
        except Invoice.DoesNotExist:
            raise Http404(_('This invoice has not been found'))

        if not self.invoice.file:
            invoice_pdf(self.invoice.pk)
            self.invoice = Invoice.objects.get(pk=self.invoice.pk)

        if self.invoice.shredded:
            messages.error(request, _('The invoice file is no longer stored on the server.'))
            return redirect(self.get_order_url())

        if not self.invoice.file:
            # This happens if we have celery installed and the file will be generated in the background
            messages.warning(
                request,
                _(
                    'The invoice file has not yet been generated, we will generate it for you '
                    'now. Please try again in a few seconds.'
                ),
            )
            return redirect(self.get_order_url())

        try:
            resp = FileResponse(self.invoice.file.file, content_type='application/pdf')
        except FileNotFoundError:
            invoice_pdf_task.apply(args=(self.invoice.pk,))
            return self.get(request, *args, **kwargs)

        resp['Content-Disposition'] = 'inline; filename="{}.pdf"'.format(self.invoice.number)
        resp._csp_ignore = True  # Some browser's PDF readers do not work with CSP
        return resp


class OrderExtend(OrderView):
    permission = 'can_change_orders'

    def post(self, *args, **kwargs):
        if self.form.is_valid():
            try:
                extend_order(
                    self.order,
                    new_date=self.form.cleaned_data.get('expires'),
                    force=self.form.cleaned_data.get('quota_ignore', False),
                    user=self.request.user,
                )
                messages.success(self.request, _('The payment term has been changed.'))
            except OrderError as e:
                messages.error(self.request, str(e))
                return self._redirect_here()
            except LockTimeoutException:
                messages.error(
                    self.request,
                    _('We were not able to process the request completely as the server was too busy.'),
                )
            return self._redirect_back()
        else:
            return self.get(*args, **kwargs)

    def dispatch(self, request, *args, **kwargs):
        if self.order.status not in (Order.STATUS_PENDING, Order.STATUS_EXPIRED):
            messages.error(self.request, _('This action is only allowed for pending orders.'))
            return self._redirect_back()
        return super().dispatch(request, *kwargs, **kwargs)

    def _redirect_here(self):
        return redirect(
            'control:event.order.extend',
            event=self.request.event.slug,
            organizer=self.request.event.organizer.slug,
            code=self.order.code,
        )

    def get(self, *args, **kwargs):
        return render(
            self.request,
            'pretixcontrol/order/extend.html',
            {
                'order': self.order,
                'form': self.form,
            },
        )

    @cached_property
    def form(self):
        return ExtendForm(
            instance=self.order,
            data=self.request.POST if self.request.method == 'POST' else None,
        )


class OrderReactivate(OrderView):
    permission = 'can_change_orders'

    @cached_property
    def reactivate_form(self):
        return ReactivateOrderForm(
            instance=self.order,
            data=self.request.POST if self.request.method == 'POST' else None,
        )

    def post(self, *args, **kwargs):
        if not self.reactivate_form.is_valid():
            return render(
                self.request,
                'pretixcontrol/order/reactivate.html',
                {
                    'form': self.reactivate_form,
                    'order': self.order,
                },
            )
        try:
            reactivate_order(
                self.order,
                user=self.request.user,
                force=self.reactivate_form.cleaned_data.get('force', False),
            )
            messages.success(self.request, _('The order has been reactivated.'))
        except OrderError as e:
            messages.error(self.request, str(e))
            return self._redirect_here()
        except LockTimeoutException:
            messages.error(
                self.request,
                _('We were not able to process the request completely as the server was too busy.'),
            )
        return self._redirect_back()

    def dispatch(self, request, *args, **kwargs):
        if self.order.status != Order.STATUS_CANCELED:
            messages.error(self.request, _('This action is only allowed for canceled orders.'))
            return self._redirect_back()
        return super().dispatch(request, *kwargs, **kwargs)

    def _redirect_here(self):
        return redirect(
            'control:event.order.reactivate',
            event=self.request.event.slug,
            organizer=self.request.event.organizer.slug,
            code=self.order.code,
        )

    def get(self, *args, **kwargs):
        return render(
            self.request,
            'pretixcontrol/order/reactivate.html',
            {
                'form': self.reactivate_form,
                'order': self.order,
            },
        )


class OrderChange(OrderView):
    permission = 'can_change_orders'
    template_name = 'pretixcontrol/order/change.html'

    def dispatch(self, request, *args, **kwargs):
        if self.order.status not in (Order.STATUS_PENDING, Order.STATUS_PAID):
            messages.error(
                self.request,
                _('This action is only allowed for pending or paid orders.'),
            )
            return self._redirect_back()
        return super().dispatch(request, *args, **kwargs)

    @cached_property
    def other_form(self):
        return OtherOperationsForm(
            prefix='other',
            order=self.order,
            data=self.request.POST if self.request.method == 'POST' else None,
        )

    @cached_property
    def add_formset(self):
        ff = formset_factory(
            OrderPositionAddForm,
            formset=OrderPositionAddFormset,
            can_order=False,
            can_delete=True,
            extra=0,
        )
        return ff(
            prefix='add',
            order=self.order,
            products=self.products,
            data=self.request.POST if self.request.method == 'POST' else None,
        )

    @cached_property
    def products(self):
        return self.request.event.products.prefetch_related('variations', 'tax_rule').all()

    @cached_property
    def fees(self):
        fees = list(self.order.fees.all())
        for f in fees:
            f.form = OrderFeeChangeForm(
                prefix='of-{}'.format(f.pk),
                instance=f,
                data=self.request.POST if self.request.method == 'POST' else None,
            )
        return fees

    @cached_property
    def positions(self):
        positions = list(self.order.positions.select_related('product', 'product__tax_rule'))
        for p in positions:
            p.form = OrderPositionChangeForm(
                prefix='op-{}'.format(p.pk),
                instance=p,
                products=self.products,
                initial={'seat': p.seat.seat_guid if p.seat else None},
                data=self.request.POST if self.request.method == 'POST' else None,
            )
        return positions

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx['positions'] = self.positions
        ctx['fees'] = self.fees
        ctx['add_formset'] = self.add_formset
        ctx['other_form'] = self.other_form
        return ctx

    def _process_other(self, ocm):
        if not self.other_form.is_valid():
            return False
        else:
            if self.other_form.cleaned_data['recalculate_taxes']:
                ocm.recalculate_taxes(keep=self.other_form.cleaned_data['recalculate_taxes'])
            return True

    def _process_add(self, ocm):
        if not self.add_formset.is_valid():
            return False
        else:
            for f in self.add_formset.forms:
                if f in self.add_formset.deleted_forms or not f.has_changed():
                    continue

                if '-' in f.cleaned_data['productvar']:
                    productid, varid = f.cleaned_data['productvar'].split('-')
                else:
                    productid, varid = f.cleaned_data['productvar'], None

                product = Product.objects.get(pk=productid, event=self.request.event)
                if varid:
                    variation = ProductVariation.objects.get(pk=varid, product=product)
                else:
                    variation = None
                try:
                    ocm.add_position(
                        product,
                        variation,
                        f.cleaned_data['price'],
                        f.cleaned_data.get('addon_to'),
                        f.cleaned_data.get('subevent'),
                        f.cleaned_data.get('seat'),
                    )
                except OrderError as e:
                    f.custom_error = str(e)
                    return False
        return True

    def _process_fees(self, ocm):
        for f in self.fees:
            if not f.form.is_valid():
                return False

            try:
                if f.form.cleaned_data['operation_cancel']:
                    ocm.cancel_fee(f)
                    continue

                if f.form.cleaned_data['value'] != f.value:
                    ocm.change_fee(f, f.form.cleaned_data['value'])

                if f.form.cleaned_data['tax_rule'] and f.form.cleaned_data['tax_rule'] != f.tax_rule:
                    ocm.change_tax_rule(f, f.form.cleaned_data['tax_rule'])

            except OrderError as e:
                f.custom_error = str(e)
                return False
        return True

    def _process_change(self, ocm):
        for p in self.positions:
            if not p.form.is_valid():
                return False

            try:
                if p.form.cleaned_data['operation_cancel']:
                    ocm.cancel(p)
                    continue

                change_product = None
                if p.form.cleaned_data['productvar']:
                    if '-' in p.form.cleaned_data['productvar']:
                        productid, varid = p.form.cleaned_data['productvar'].split('-')
                    else:
                        productid, varid = p.form.cleaned_data['productvar'], None

                    product = Product.objects.get(pk=productid, event=self.request.event)
                    if varid:
                        variation = ProductVariation.objects.get(pk=varid, product=product)
                    else:
                        variation = None
                    if product != p.product or variation != p.variation:
                        change_product = (product, variation)

                change_subevent = None
                if (
                    self.request.event.has_subevents
                    and p.form.cleaned_data['subevent']
                    and p.form.cleaned_data['subevent'] != p.subevent
                ):
                    change_subevent = (p.form.cleaned_data['subevent'],)

                if change_product is not None and change_subevent is not None:
                    ocm.change_product_and_subevent(p, *change_product, *change_subevent)
                elif change_product is not None:
                    ocm.change_product(p, *change_product)
                elif change_subevent is not None:
                    ocm.change_subevent(p, *change_subevent)

                if p.form.cleaned_data.get('seat') and (
                    not p.seat or p.form.cleaned_data['seat'] != p.seat.seat_guid or change_subevent
                ):
                    ocm.change_seat(p, p.form.cleaned_data['seat'])

                if p.form.cleaned_data['price'] is not None and p.form.cleaned_data['price'] != p.price:
                    ocm.change_price(p, p.form.cleaned_data['price'])

                if p.form.cleaned_data['tax_rule'] and p.form.cleaned_data['tax_rule'] != p.tax_rule:
                    ocm.change_tax_rule(p, p.form.cleaned_data['tax_rule'])

                if p.form.cleaned_data['operation_split']:
                    ocm.split(p)

                if p.form.cleaned_data['operation_secret']:
                    ocm.regenerate_secret(p)

            except OrderError as e:
                p.custom_error = str(e)
                return False
        return True

    def post(self, *args, **kwargs):
        notify = self.other_form.cleaned_data['notify'] if self.other_form.is_valid() else True
        ocm = OrderChangeManager(
            self.order,
            user=self.request.user,
            notify=notify,
            reissue_invoice=self.other_form.cleaned_data['reissue_invoice'] if self.other_form.is_valid() else True,
        )
        form_valid = (
            self._process_add(ocm)
            and self._process_fees(ocm)
            and self._process_change(ocm)
            and self._process_other(ocm)
        )

        if not form_valid:
            messages.error(self.request, _('An error occurred. Please see the details below.'))
        else:
            try:
                ocm.commit(check_quotas=not self.other_form.cleaned_data['ignore_quotas'])
            except OrderError as e:
                messages.error(self.request, str(e))
            else:
                if notify:
                    messages.success(
                        self.request,
                        _('The order has been changed and the user has been notified.'),
                    )
                else:
                    messages.success(self.request, _('The order has been changed.'))
                return self._redirect_back()

        return self.get(*args, **kwargs)


class OrderModifyInformation(OrderQuestionsViewMixin, OrderView):
    permission = 'can_change_orders'
    template_name = 'pretixcontrol/order/change_questions.html'
    only_user_visible = False
    all_optional = True

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx['other_form'] = self.other_form
        return ctx

    @cached_property
    def other_form(self):
        return OtherOperationsForm(
            prefix='other',
            order=self.order,
            initial={'notify': False},
            data=self.request.POST if self.request.method == 'POST' else None,
        )

    @transaction.atomic
    def post(self, request, *args, **kwargs):
        self.order = lock_order_for_identity_edit(self.order)
        if self.order.is_anonymized:
            messages.error(self.request, ANONYMIZED_ORDER_EDIT_ERROR)
            return redirect(self.get_order_url())

        failed = not self.save() or not self.invoice_form.is_valid() or not self.other_form.is_valid()
        notify = self.other_form.cleaned_data['notify'] if self.other_form.is_valid() else True
        if failed:
            messages.error(
                self.request,
                _('We had difficulties processing your input. Please review the errors below.'),
            )
            return self.get(request, *args, **kwargs)

        if notify:
            notify_user_changed_order(self.order)

        if hasattr(self.invoice_form, 'save'):
            self.invoice_form.save()
        self.order.log_action(
            'eventyay.event.order.modified',
            {
                'invoice_data': self.invoice_form.cleaned_data,
                'data': [
                    dict(
                        position=f.orderpos.pk,
                        **{k: loggable_value(f.cleaned_data.get(k)) for k in f.changed_data},
                    )
                    for f in self.forms
                ],
            },
            user=request.user,
        )
        if self.invoice_form.has_changed():
            success_message = (
                'The invoice address has been updated. If you want to generate a new invoice, '
                'you need to do this manually.'
            )
            messages.success(self.request, _(success_message))

        transaction.on_commit(
            partial(
                tickets.invalidate_cache.apply_async,
                kwargs={'event': self.request.event.pk, 'order': self.order.pk},
            )
        )
        from eventyay.plugins.badges.utils import invalidate_badge_cache_for_order

        invalidate_badge_cache_for_order(self.order)

        order_modified.send(sender=self.request.event, order=self.order)
        return redirect(self.get_order_url())


class OrderContactChange(OrderView):
    permission = 'can_change_orders'
    template_name = 'pretixcontrol/order/change_contact.html'

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data()
        ctx['form'] = self.form
        return ctx

    @cached_property
    def form(self):
        return OrderContactForm(
            instance=self.order,
            data=self.request.POST if self.request.method == 'POST' else None,
        )

    @transaction.atomic
    def post(self, *args, **kwargs):
        self.order = lock_order_for_identity_edit(self.order)
        if self.order.is_anonymized:
            messages.error(self.request, ANONYMIZED_ORDER_EDIT_ERROR)
            return redirect(self.get_order_url())

        old_email = self.order.email
        old_phone = self.order.phone
        changed = False
        if self.form.is_valid():
            new_email = self.form.cleaned_data['email']
            if new_email != old_email:
                changed = True
                self.order.log_action(
                    'eventyay.event.order.contact.changed',
                    data={
                        'old_email': old_email,
                        'new_email': self.form.cleaned_data['email'],
                    },
                    user=self.request.user,
                )

            new_phone = self.form.cleaned_data.get('phone')
            if new_phone != old_phone:
                changed = True
                self.order.log_action(
                    'eventyay.event.order.phone.changed',
                    data={
                        'old_phone': old_phone,
                        'new_phone': self.form.cleaned_data['phone'],
                    },
                    user=self.request.user,
                )
            if self.form.cleaned_data['regenerate_secrets']:
                changed = True
                self.order.secret = generate_secret()
                for op in self.order.all_positions.all():
                    assign_ticket_secret(
                        self.request.event,
                        position=op,
                        force_invalidate=True,
                        save=True,
                    )
                transaction.on_commit(
                    partial(
                        tickets.invalidate_cache.apply_async,
                        kwargs={'event': self.request.event.pk, 'order': self.order.pk},
                    )
                )
                self.order.log_action('eventyay.event.order.secret.changed', user=self.request.user)

            self.form.save()
            if changed:
                messages.success(self.request, _('The order has been changed.'))
            else:
                messages.success(self.request, _('Nothing about the order had to be changed.'))
            return redirect(self.get_order_url())
        return self.get(*args, **kwargs)


class OrderLocaleChange(OrderView):
    permission = 'can_change_orders'
    template_name = 'pretixcontrol/order/change_locale.html'

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data()
        ctx['form'] = self.form
        return ctx

    @cached_property
    def form(self):
        return OrderLocaleForm(
            instance=self.order,
            data=self.request.POST if self.request.method == 'POST' else None,
        )

    def post(self, *args, **kwargs):
        old_locale = self.order.locale
        if self.form.is_valid():
            self.order.log_action(
                'eventyay.event.order.locale.changed',
                data={
                    'old_locale': old_locale,
                    'new_locale': self.form.cleaned_data['locale'],
                },
                user=self.request.user,
            )

            self.form.save(commit=False).save(update_fields=['locale'])
            tickets.invalidate_cache.apply_async(kwargs={'event': self.request.event.pk, 'order': self.order.pk})
            messages.success(self.request, _('The order has been changed.'))
            return redirect(self.get_order_url())
        return self.get(*args, **kwargs)


class OrderViewMixin:
    def get_object(self, queryset=None):
        try:
            return Order.objects.get(event=self.request.event, code=self.kwargs['code'].upper())
        except Order.DoesNotExist:
            raise Http404()

    @cached_property
    def order(self):
        return self.get_object()

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx['order'] = self.order
        return ctx


class OrderSendMail(EventPermissionRequiredMixin, OrderViewMixin, FormView):
    template_name = 'pretixcontrol/order/sendmail.html'
    permission = 'can_change_orders'
    form_class = OrderMailForm

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs['order'] = Order.objects.get(event=self.request.event, code=self.kwargs['code'].upper())
        kwargs['initial'] = {}
        if self.request.GET.get('subject'):
            kwargs['initial']['subject'] = self.request.GET.get('subject')
        if self.request.GET.get('message'):
            kwargs['initial']['message'] = self.request.GET.get('message')
        return kwargs

    def form_invalid(self, form):
        messages.error(self.request, _('We could not send the email. See below for details.'))
        return super().form_invalid(form)

    def form_valid(self, form):
        order = Order.objects.get(event=self.request.event, code=self.kwargs['code'].upper())
        with language(order.locale, self.request.event.settings.region):
            email_context = get_email_context(event=order.event, order=order)
        email_template = LazyI18nString(form.cleaned_data['message'])
        try:
            order.send_mail(
                form.cleaned_data['subject'],
                email_template,
                email_context,
                'eventyay.event.order.email.custom_sent',
                self.request.user,
                auto_email=False,
            )
            messages.success(
                self.request,
                _('Your message has been queued and will be sent to %(email)s.') % {'email': order.email},
            )
        except SendMailException:
            messages.error(
                self.request,
                _('Failed to send mail to the following user: %(email)s.') % {'email': order.email},
            )
        return super(OrderSendMail, self).form_valid(form)

    def get_success_url(self):
        return reverse(
            'control:event.order',
            kwargs={
                'event': self.request.event.slug,
                'organizer': self.request.event.organizer.slug,
                'code': self.kwargs['code'],
            },
        )

    def get_context_data(self, *args, **kwargs):
        ctx = super().get_context_data(*args, **kwargs)
        ctx['order_mail_preview_url'] = reverse(
            'control:event.order.sendmail.preview',
            kwargs={
                'event': self.request.event.slug,
                'organizer': self.request.event.organizer.slug,
                'code': self.kwargs['code'],
            },
        )
        return ctx


class OrderMailPreview(EventPermissionRequiredMixin, OrderViewMixin, View):
    permission = 'can_change_orders'

    def post(self, request, *args, **kwargs):
        order = self.order
        position = None
        if kwargs.get('position'):
            position = get_object_or_404(
                OrderPosition,
                order=order,
                pk=kwargs['position'],
                attendee_email__isnull=False,
            )
        with language(order.locale, request.event.settings.region):
            email_context = get_email_context(event=order.event, order=order, position=position)
        email_content = render_mail(LazyI18nString(request.POST.get('content', '')), email_context)
        return JsonResponse({'html': compile_email_body(email_content)})


class OrderPositionSendMail(OrderSendMail):
    form_class = OrderPositionMailForm

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs['position'] = get_object_or_404(
            OrderPosition,
            order__event=self.request.event,
            order__code=self.kwargs['code'].upper(),
            pk=self.kwargs['position'],
            attendee_email__isnull=False,
        )
        return kwargs

    def form_valid(self, form):
        position = get_object_or_404(
            OrderPosition,
            order__event=self.request.event,
            order__code=self.kwargs['code'].upper(),
            pk=self.kwargs['position'],
            attendee_email__isnull=False,
        )
        with language(position.order.locale, self.request.event.settings.region):
            email_context = get_email_context(event=position.order.event, order=position.order, position=position)
        email_template = LazyI18nString(form.cleaned_data['message'])
        try:
            position.send_mail(
                form.cleaned_data['subject'],
                email_template,
                email_context,
                'eventyay.event.order.position.email.custom_sent',
                self.request.user,
            )
            messages.success(
                self.request,
                _('Your message has been queued and will be sent to %(email)s.') % {'email': position.attendee_email},
            )
        except SendMailException:
            messages.error(
                self.request,
                _('Failed to send mail to the following user: %(email)s.') % {'email': position.attendee_email},
            )
        return super(OrderSendMail, self).form_valid(form)

    def get_context_data(self, *args, **kwargs):
        ctx = super().get_context_data(*args, **kwargs)
        ctx['order_mail_preview_url'] = reverse(
            'control:event.order.position.sendmail.preview',
            kwargs={
                'event': self.request.event.slug,
                'organizer': self.request.event.organizer.slug,
                'code': self.kwargs['code'],
                'position': self.kwargs['position'],
            },
        )
        return ctx


class OrderEmailHistory(EventPermissionRequiredMixin, OrderViewMixin, ListView):
    template_name = 'pretixcontrol/order/mail_history.html'
    permission = 'can_view_orders'
    model = LogEntry
    context_object_name = 'logs'
    paginate_by = 10

    def get_queryset(self):
        order = get_object_or_404(Order, event=self.request.event, code=self.kwargs['code'].upper())
        qs = order.all_logentries()
        qs = qs.filter(Q(action_type__contains='order.email') | Q(action_type__contains='order.position.email'))
        return qs


class AnswerDownload(EventPermissionRequiredMixin, OrderViewMixin, ListView):
    permission = 'can_view_orders'

    def get(self, request, *args, **kwargs):
        answid = kwargs.get('answer')
        token = request.GET.get('token', '')

        answer = get_object_or_404(QuestionAnswer, orderposition__order=self.order, id=answid)
        if not answer.file:
            raise Http404()
        if not check_token(request, answer, token):
            raise Http404(_('This link is no longer valid. Please go back, refresh the page, and try again.'))

        ftype, ignored = mimetypes.guess_type(answer.file.name)
        resp = FileResponse(answer.file, content_type=ftype or 'application/binary')
        resp['Content-Disposition'] = 'attachment; filename="{}-{}-{}-{}"'.format(
            self.request.event.slug.upper(),
            self.order.code,
            answer.orderposition.positionid,
            os.path.basename(answer.file.name).split('.', 1)[1],
        )
        return resp


class OverView(EventPermissionRequiredMixin, TemplateView):
    template_name = 'pretixcontrol/orders/overview.html'
    permission = 'can_view_orders'

    @cached_property
    def filter_form(self):
        return OverviewFilterForm(data=self.request.GET, event=self.request.event)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data()

        if self.filter_form.is_valid():
            products_by_category, ctx['total'] = order_overview(
                self.request.event,
                subevent=self.filter_form.cleaned_data.get('subevent'),
                date_filter=self.filter_form.cleaned_data['date_axis'],
                date_from=self.filter_form.cleaned_data['date_from'],
                date_until=self.filter_form.cleaned_data['date_until'],
                fees=True,
                browser_timezone=self.filter_form.cleaned_data.get('browser_timezone'),
            )
        else:
            products_by_category, ctx['total'] = order_overview(self.request.event, fees=True)
        ctx['items_by_classification'] = group_overview_by_classification(products_by_category)
        ctx['subevent_warning'] = (
            self.request.event.has_subevents
            and self.filter_form.is_valid()
            and self.filter_form.cleaned_data.get('subevent')
            and OrderFee.objects.filter(order__event=self.request.event).exclude(value=0).exists()
        )
        ctx['filter_form'] = self.filter_form
        return ctx


class OrderGo(EventPermissionRequiredMixin, View):
    permission = 'can_view_orders'

    def get_order(self, code):
        try:
            return Order.objects.get(code=code, event=self.request.event)
        except Order.DoesNotExist:
            return Order.objects.get(
                code=Order.normalize_code(code, is_fallback=True),
                event=self.request.event,
            )

    def get(self, request, *args, **kwargs):
        code = request.GET.get('code', '').upper().strip()
        if '://' in code:
            m = re.match(
                '.*/ORDER/([A-Z0-9]{' + str(settings.ENTROPY['order_code']) + '})/.*',
                code,
            )
            if m:
                code = m.group(1)
        try:
            if code.startswith(request.event.slug.upper()):
                code = code[len(request.event.slug) :]
            if code.startswith('-'):
                code = code[1:]
            order = self.get_order(code)
            return redirect(
                'control:event.order',
                event=request.event.slug,
                organizer=request.event.organizer.slug,
                code=order.code,
            )
        except Order.DoesNotExist:
            try:
                i = self.request.event.invoices.get(Q(invoice_no=code) | Q(full_invoice_no=code))
                return redirect(
                    'control:event.order',
                    event=request.event.slug,
                    organizer=request.event.organizer.slug,
                    code=i.order.code,
                )
            except Invoice.DoesNotExist:
                pass

            messages.error(request, _('There is no order with the given order code.'))
            return redirect(
                'control:event.orders',
                event=request.event.slug,
                organizer=request.event.organizer.slug,
            )


# The order of the exporters inside their group on the export page. Exporters that are not listed
# here, e.g. from plugins, follow in alphabetical order.
EXPORTER_ORDER = (
    'orderpositionlist',
    'orderlist',
    'mailaddrs',
    'answerfiles',
    'json',
    'paymentlist',
    'invoices',
    'invoicedata',
    'ordertaxeslist',
    'ordertaxes',
    'pdfreport',
    'giftcardredemptionlist',
    'checkinlist',
    'checkinlistpdf',
    'checkinlog',
    'badges',
    'pdfoutput_all_tickets',
    'voucherattendees',
    'waitinglist',
    'quotalist',
)


class ExporterGroup(TypedDict):
    category: str
    label: str
    exporters: list[BaseExporter]


def group_exporters(exporters: list[BaseExporter]) -> tuple[list[ExporterGroup], list[BaseExporter]]:
    """
    Sort the exporters into the groups of the export page. Returns the groups in the order of
    ``EXPORTER_CATEGORIES`` and the exporters without a known category, shown as "Advanced / integrations".
    """

    def sort_key(exporter):
        if exporter.identifier in EXPORTER_ORDER:
            return EXPORTER_ORDER.index(exporter.identifier), ''
        return len(EXPORTER_ORDER), str(exporter.verbose_name)

    groups = [ExporterGroup(category=key, label=label, exporters=[]) for key, label in EXPORTER_CATEGORIES]
    exporters_by_category = {group['category']: group['exporters'] for group in groups}
    advanced = []
    for exporter in sorted(exporters, key=sort_key):
        exporters_by_category.get(exporter.category, advanced).append(exporter)
    return groups, advanced


class ExportMixin:
    @cached_property
    def exporters(self) -> list[BaseExporter]:
        if 'can_view_orders' not in self.request.eventpermset:
            return []
        exporters = []
        responses = register_data_exporters.send(self.request.event)
        for ex in sorted(
            [response(self.request.event) for r, response in responses],
            key=lambda ex: str(ex.verbose_name),
        ):
            if self.request.GET.get('identifier') and ex.identifier != self.request.GET.get('identifier'):
                continue

            # Try to extract initial values from GET parameters
            test_form = ExporterForm(data=self.request.GET, prefix=ex.identifier)
            test_form.fields = ex.export_form_fields
            if test_form.is_valid():
                initial = {
                    k: v for k, v in test_form.cleaned_data.items() if f'{ex.identifier}-{k}' in self.request.GET
                }
            else:
                initial = {}

            ex.form = ExporterForm(
                data=(self.request.POST if self.request.method == 'POST' else None),
                prefix=ex.identifier,
                initial=initial,
            )
            ex.form.fields = ex.export_form_fields
            exporters.append(ex)
        return exporters

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx['exporters'] = self.exporters
        ctx['exporter_groups'], ctx['advanced_exporters'] = group_exporters(self.exporters)
        can_view_orders = 'can_view_orders' in self.request.eventpermset
        can_change_orders = 'can_change_orders' in self.request.eventpermset

        default_tab = 'export'
        if not can_view_orders and can_change_orders:
            default_tab = 'import'

        active_tab = self.request.GET.get('tab', default_tab)
        if active_tab not in ('export', 'import'):
            active_tab = default_tab
        elif active_tab == 'export' and not can_view_orders:
            active_tab = default_tab
        elif active_tab == 'import' and not can_change_orders:
            active_tab = default_tab

        ctx['active_tab'] = active_tab
        ctx['can_change_orders'] = can_change_orders
        return ctx


class ExportDoView(EventPermissionRequiredMixin, ExportMixin, AsyncAction, TemplateView):
    permission = 'can_view_orders'
    known_errortypes = ['ExportError']
    task = export
    template_name = 'pretixcontrol/orders/import_export.html'

    def get_success_message(self, value):
        return None

    def get_success_url(self, value):
        return reverse('cachedfile.download', kwargs={'id': str(value)})

    def get_error_url(self) -> str:
        query: dict[str, str] = {}
        if self.exporter:
            query['identifier'] = self.exporter.identifier
        base_url = reverse(
            'control:event.orders.import_export',
            kwargs={
                'event': self.request.event.slug,
                'organizer': self.request.event.organizer.slug,
            },
        )
        return f'{base_url}?{urlencode(query)}' if query else base_url

    @cached_property
    def exporter(self) -> BaseExporter | None:
        for ex in self.exporters:
            if ex.identifier == self.request.POST.get('exporter'):
                return ex

    def get(self, request, *args, **kwargs):
        if 'async_id' in request.GET and settings.HAS_CELERY:
            return self.get_result(request)
        return TemplateView.get(self, request, *args, **kwargs)

    def post(self, request, *args, **kwargs):
        if not self.exporter:
            messages.error(self.request, _('The selected exporter was not found.'))
            return redirect(
                reverse(
                    'control:event.orders.import_export',
                    kwargs={
                        'event': self.request.event.slug,
                        'organizer': self.request.event.organizer.slug,
                    },
                )
            )

        if not self.exporter.form.is_valid():
            messages.error(
                self.request,
                _('There was a problem processing your input. See below for error details.'),
            )
            return self.get(request, *args, **kwargs)

        cf = CachedFile(web_download=True, session_key=request.session.session_key)
        cf.date = now()
        cf.expires = now() + timedelta(hours=24)
        cf.save()
        return self.do(
            self.request.event.id,
            str(cf.id),
            self.exporter.identifier,
            self.exporter.form.cleaned_data,
        )


class InvoiceDownloadsView(EventPermissionRequiredMixin, TemplateView):
    permission = 'can_view_orders'
    template_name = 'pretixcontrol/orders/invoice_downloads.html'


class ExportView(EventPermissionRequiredMixin, ExportMixin, TemplateView):
    permission = ('can_view_orders', 'can_change_orders')
    template_name = 'pretixcontrol/orders/import_export.html'


def _bulk_batch_status_label_class(status: str) -> str:
    if status == OrderRefundBatch.STATUS_COMPLETED:
        return 'success'
    if status == OrderRefundBatch.STATUS_FAILED:
        return 'danger'
    return 'warning'


def _bulk_batch_progress_bar_class(status: str, is_in_progress: bool) -> str:
    if is_in_progress:
        return 'progress-bar progress-bar-striped active'
    if status == OrderRefundBatch.STATUS_COMPLETED:
        return 'progress-bar progress-bar-success'
    if status == OrderRefundBatch.STATUS_FAILED:
        return 'progress-bar progress-bar-danger'
    return 'progress-bar'


def _bulk_item_status_label_class(status: str) -> str:
    if status == OrderRefundBatchItem.STATUS_SUCCEEDED:
        return 'success'
    if status == OrderRefundBatchItem.STATUS_PENDING:
        return 'warning'
    if status == OrderRefundBatchItem.STATUS_FAILED:
        return 'danger'
    return 'default'


class RefundList(EventPermissionRequiredMixin, PaginationMixin, ListView):
    model = OrderRefund
    context_object_name = 'refunds'
    template_name = 'pretixcontrol/orders/refunds.html'
    permission = 'can_view_orders'

    def get_queryset(self):
        qs = OrderRefund.objects.filter(order__event=self.request.event).select_related('order')

        if self.filter_form.is_valid():
            qs = self.filter_form.filter_qs(qs)

        return qs.distinct()

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx['filter_form'] = self.filter_form
        with scope(organizer=self.request.organizer, event=self.request.event):
            recent_batches = list(
                OrderRefundBatch.objects.filter(event=self.request.event).select_related('user')[:5]
            )
        for batch in recent_batches:
            batch.status_label_class = _bulk_batch_status_label_class(batch.status)
        ctx['recent_bulk_batches'] = recent_batches
        return ctx

    @cached_property
    def filter_form(self):
        return RefundFilterForm(data=self.request.GET, event=self.request.event, initial={'status': 'open'})


class OrderBulkRefundView(EventPermissionRequiredMixin, TemplateView):
    template_name = 'pretixcontrol/orders/bulk_refund.html'
    permission = 'can_change_orders'
    max_filtered_orders = 500

    def _explicit_order_codes(self) -> list[str]:
        raw_codes = (
            self.request.POST.getlist('order')
            if self.request.method == 'POST'
            else self.request.GET.getlist('order')
        )
        return list(dict.fromkeys(code.strip().upper() for code in raw_codes if code.strip()))

    @cached_property
    def selection_mode(self) -> str:
        return 'selected' if self._explicit_order_codes() else 'filtered'

    @cached_property
    def filter_form(self) -> EventOrderFilterForm:
        if self.selection_mode == 'selected':
            return EventOrderFilterForm(data=None, event=self.request.event)
        filter_keys = (
            'query',
            'status',
            'product',
            'provider',
            'subevent',
            'created_from',
            'created_from_0',
            'created_from_1',
            'created_to',
            'created_to_0',
            'created_to_1',
            'browser_timezone',
        )
        if any(k in self.request.GET for k in filter_keys):
            data = self.request.GET
        else:
            data = {'status': Order.STATUS_PAID}
        return EventOrderFilterForm(data=data, event=self.request.event)

    @cached_property
    def refund_form(self) -> OrderBulkRefundForm:
        if self.request.method == 'POST':
            return OrderBulkRefundForm(data=self.request.POST, event=self.request.event)
        return OrderBulkRefundForm(
            event=self.request.event,
            initial={'idempotency_key': uuid.uuid4().hex},
        )

    def _load_orders(self) -> tuple[list[Order], list[Order], list[str], bool]:
        event = self.request.event
        providers = event.get_payment_providers(cached=True)
        missing_codes: list[str] = []
        truncated = False

        with scope(organizer=self.request.organizer, event=event):
            if self.selection_mode == 'selected':
                codes = self._explicit_order_codes()
                qs = (
                    event.orders.filter(code__in=codes)
                    .select_related('invoice_address')
                    .prefetch_related('payments', 'refunds')
                )
                by_code = {order.code: order for order in qs}
                loaded_orders = [by_code[code] for code in codes if code in by_code]
                missing_codes = [code for code in codes if code not in by_code]
            else:
                if not self.filter_form.is_valid():
                    loaded_orders = []
                else:
                    qs = (
                        Order.annotate_overpayments(event.orders, sums=True)
                        .filter(computed_payment_refund_sum__gt=Decimal('0.00'))
                        .select_related('invoice_address')
                        .prefetch_related('payments', 'refunds')
                    )
                    qs = self.filter_form.filter_qs(qs)
                    loaded_orders = list(qs[:self.max_filtered_orders + 1])
                    truncated = len(loaded_orders) > self.max_filtered_orders
                    loaded_orders = loaded_orders[:self.max_filtered_orders]

        eligible: list[Order] = []
        ineligible: list[Order] = []
        for order in loaded_orders:
            refundable = prefetched_order_refund_sum(order)
            order.bulk_refundable_amount = refundable
            confirmed = [p for p in order.payments.all() if p.state == OrderPayment.PAYMENT_STATE_CONFIRMED]
            provider_labels = list(
                dict.fromkeys(
                    str(providers[p.provider].verbose_name) if p.provider in providers else (p.provider or '')
                    for p in confirmed
                )
            )
            order.bulk_provider_labels = ', '.join(label for label in provider_labels if label)
            order.bulk_auto_supported = any(
                p.provider in providers
                and event.allows_refund(p.provider, original=True)
                and (
                    providers[p.provider].payment_refund_supported(p)
                    or providers[p.provider].payment_partial_refund_supported(p)
                )
                for p in confirmed
            )
            if refundable > Decimal('0.00'):
                eligible.append(order)
            else:
                ineligible.append(order)

        return eligible, ineligible, missing_codes, truncated

    def _get_cancel_url(self) -> str:
        next_url = self.request.POST.get('next') or self.request.GET.get('next') or ''
        if next_url and is_safe_url(next_url, allowed_hosts=None):
            return next_url
        if self.selection_mode == 'selected':
            return reverse(
                'control:event.orders',
                kwargs={
                    'event': self.request.event.slug,
                    'organizer': self.request.event.organizer.slug,
                },
            )
        return reverse(
            'control:event.orders.refunds',
            kwargs={
                'event': self.request.event.slug,
                'organizer': self.request.event.organizer.slug,
            },
        )

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        eligible, ineligible, missing_codes, truncated = self._load_orders()
        form = self.refund_form
        mode = form['mode'].value() or OrderRefundBatch.MODE_FULL
        partial_val = form.cleaned_data.get('partial_amount') if form.is_bound and form.is_valid() else None
        pct_val = form.cleaned_data.get('percentage') if form.is_bound and form.is_valid() else None
        for order in eligible:
            order.bulk_preview_amount = compute_order_refund_amount(
                order,
                mode,
                self.request.event.currency,
                partial_amount=partial_val,
                percentage=pct_val,
                available_amount=order.bulk_refundable_amount,
            )

        ctx['form'] = form
        ctx['filter_form'] = self.filter_form
        ctx['selection_mode'] = self.selection_mode
        ctx['eligible_orders'] = eligible
        ctx['ineligible_orders'] = ineligible
        ctx['missing_codes'] = missing_codes
        ctx['selection_truncated'] = truncated
        ctx['max_filtered_orders'] = self.max_filtered_orders
        ctx['total_refundable'] = sum((o.bulk_refundable_amount for o in eligible), Decimal('0.00'))
        ctx['total_estimated'] = sum((o.bulk_preview_amount for o in eligible), Decimal('0.00'))
        ctx['selection_snapshot'] = bulk_refund_selection_snapshot(eligible)
        ctx['allowed_methods'] = allowed_bulk_refund_methods(self.request.event)
        ctx['has_allowed_methods'] = form.has_allowed_methods
        ctx['cancel_url'] = self._get_cancel_url()
        ctx['next_url'] = self.request.POST.get('next') or self.request.GET.get('next') or ''
        ctx['decimal_places'] = form.fields['partial_amount'].decimal_places
        return ctx

    def post(self, request, *args, **kwargs):
        # Resolve an existing idempotency token before checking current order eligibility so
        # reposting an already-submitted batch redirects to it even after orders are fully refunded.
        raw_idempotency_key = (request.POST.get('idempotency_key') or '').strip()
        if raw_idempotency_key and len(raw_idempotency_key) <= 64:
            with scope(organizer=request.organizer, event=request.event):
                existing_batch = OrderRefundBatch.objects.filter(
                    event=request.event,
                    idempotency_key=raw_idempotency_key,
                ).first()
            if existing_batch is not None:
                if (
                    existing_batch.status == OrderRefundBatch.STATUS_PENDING
                    and existing_batch.dispatched_at is None
                ):
                    dispatch_bulk_refund_batch(request.event, existing_batch)
                messages.info(
                    request,
                    _('This bulk refund batch was already submitted. Showing the existing batch results.'),
                )
                return redirect(
                    'control:event.orders.refunds.bulk.detail',
                    organizer=request.event.organizer.slug,
                    event=request.event.slug,
                    batch=str(existing_batch.pk),
                )

        order_codes = self._explicit_order_codes()
        if not order_codes:
            # Confirmations act only on the orders shown in the preview, never on a filter query.
            messages.error(request, _('Please select at least one order to refund.'))
            return self.render_to_response(self.get_context_data())

        form = self.refund_form
        if not form.is_valid():
            messages.error(request, _('Please check your input below and try again.'))
            return self.render_to_response(self.get_context_data())

        expected_snapshot = request.POST.get('selection_snapshot')
        if not expected_snapshot:
            messages.error(
                request,
                _('The selected orders changed since you reviewed them. Check the updated preview and confirm again.'),
            )
            return self.render_to_response(self.get_context_data())

        cd = form.cleaned_data
        try:
            batch, created = create_bulk_refund_batch(
                event=request.event,
                order_codes=order_codes,
                expected_snapshot=expected_snapshot,
                idempotency_key=cd['idempotency_key'],
                mode=cd['mode'],
                partial_amount=cd.get('partial_amount'),
                percentage=cd.get('percentage'),
                refund_method=cd['refund_method'],
                manual_fallback=cd.get('manual_fallback', False),
                manual_state=cd.get('manual_state', 'created'),
                order_action=cd['order_action'],
                comment=cd.get('comment', ''),
                internal_note=cd.get('internal_note', ''),
                notify_attendee=cd.get('notify_attendee', False),
                user=request.user,
            )
        except OrderError as exc:
            messages.error(request, str(exc))
            return self.render_to_response(self.get_context_data())
        if not created:
            messages.info(
                request,
                _('This bulk refund batch was already submitted. Showing the existing batch results.'),
            )
        elif batch.status == OrderRefundBatch.STATUS_PENDING and batch.dispatched_at is None:
            messages.warning(
                request,
                _(
                    'The bulk refund batch was saved, but it could not be queued for processing. '
                    'Use "Queue batch again" on this page to retry.'
                ),
            )

        return redirect(
            'control:event.orders.refunds.bulk.detail',
            organizer=request.event.organizer.slug,
            event=request.event.slug,
            batch=str(batch.pk),
        )


class OrderBulkRefundDetailView(EventPermissionRequiredMixin, TemplateView):
    template_name = 'pretixcontrol/orders/bulk_refund_detail.html'
    permission = 'can_change_orders'

    @cached_property
    def batch(self) -> OrderRefundBatch:
        with scope(organizer=self.request.organizer, event=self.request.event):
            return get_object_or_404(
                OrderRefundBatch.objects.select_related('user'),
                pk=self.kwargs['batch'],
                event=self.request.event,
            )

    def _attach_pending_amounts_and_summary(
        self, items: list[OrderRefundBatchItem]
    ) -> dict[str, int | Decimal]:
        with scope(organizer=self.request.organizer, event=self.request.event):
            reconcile_bulk_refund_items(items)

        counts = {
            OrderRefundBatchItem.STATUS_SUCCEEDED: 0,
            OrderRefundBatchItem.STATUS_PENDING: 0,
            OrderRefundBatchItem.STATUS_FAILED: 0,
            OrderRefundBatchItem.STATUS_SKIPPED: 0,
            OrderRefundBatchItem.STATUS_QUEUED: 0,
            OrderRefundBatchItem.STATUS_PROCESSING: 0,
        }
        total_requested = Decimal('0.00')
        total_refunded = Decimal('0.00')
        total_pending = Decimal('0.00')
        for item in items:
            if item.status in counts:
                counts[item.status] += 1
            item.status_label_class = _bulk_item_status_label_class(item.status)
            total_requested += item.requested_amount
            total_refunded += item.refunded_amount
            total_pending += item.pending_amount
        return {
            'succeeded': counts[OrderRefundBatchItem.STATUS_SUCCEEDED],
            'pending': counts[OrderRefundBatchItem.STATUS_PENDING],
            'failed': counts[OrderRefundBatchItem.STATUS_FAILED],
            'skipped': counts[OrderRefundBatchItem.STATUS_SKIPPED],
            'queued': counts[OrderRefundBatchItem.STATUS_QUEUED] + counts[OrderRefundBatchItem.STATUS_PROCESSING],
            # Deleting a test order also deletes its batch item; the stored total still includes it.
            'deleted': max(0, self.batch.total_orders - len(items)),
            'total_requested': total_requested,
            'total_refunded': total_refunded,
            'total_pending': total_pending,
        }

    def post(self, request, *args, **kwargs):
        batch = self.batch
        with scope(organizer=request.organizer, event=request.event):
            can_resume = batch.status == OrderRefundBatch.STATUS_FAILED and batch.items.filter(
                status__in=(OrderRefundBatchItem.STATUS_QUEUED, OrderRefundBatchItem.STATUS_PROCESSING),
            ).exists()
        needs_dispatch = batch.status == OrderRefundBatch.STATUS_PENDING and batch.dispatched_at is None
        if not (needs_dispatch or can_resume):
            messages.info(request, _('This bulk refund batch has already been queued for processing.'))
        elif dispatch_bulk_refund_batch(request.event, batch, retry_failed=can_resume):
            messages.success(request, _('The bulk refund batch has been queued for processing.'))
        else:
            messages.error(
                request,
                _('The bulk refund batch could not be queued again. It still needs to be queued, please retry later.'),
            )
        return redirect(
            'control:event.orders.refunds.bulk.detail',
            organizer=request.event.organizer.slug,
            event=request.event.slug,
            batch=str(batch.pk),
        )

    def get(self, request, *args, **kwargs):
        if request.GET.get('format') == 'json':
            batch = self.batch
            with scope(organizer=request.organizer, event=request.event):
                items = list(batch.items.only('status', 'requested_amount', 'refunded_amount', 'refund_ids'))
            summary = self._attach_pending_amounts_and_summary(items)
            return JsonResponse(
                {
                    'id': str(batch.pk),
                    'status': batch.status,
                    'status_display': str(batch.get_status_display()),
                    'processed_orders': batch.processed_orders,
                    'total_orders': batch.total_orders,
                    'progress_percent': batch.progress_percent,
                    'succeeded': summary['succeeded'],
                    'pending': summary['pending'],
                    'failed': summary['failed'],
                    'skipped': summary['skipped'],
                    'queued': summary['queued'],
                    'deleted': summary['deleted'],
                }
            )
        return super().get(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        batch = self.batch
        with scope(organizer=self.request.organizer, event=self.request.event):
            items = list(
                batch.items.select_related('order', 'order__invoice_address').order_by('pk')
            )
        summary = self._attach_pending_amounts_and_summary(items)
        needs_dispatch = batch.status == OrderRefundBatch.STATUS_PENDING and batch.dispatched_at is None
        is_in_progress = batch.status == OrderRefundBatch.STATUS_RUNNING or (
            batch.status == OrderRefundBatch.STATUS_PENDING and not needs_dispatch
        )
        ctx['batch'] = batch
        ctx['items'] = items
        ctx['summary'] = summary
        ctx['is_in_progress'] = is_in_progress
        ctx['needs_dispatch'] = needs_dispatch
        ctx['can_resume'] = batch.status == OrderRefundBatch.STATUS_FAILED and summary['queued'] > 0
        ctx['batch_status_label_class'] = _bulk_batch_status_label_class(batch.status)
        ctx['progress_bar_class'] = _bulk_batch_progress_bar_class(batch.status, is_in_progress)
        return ctx


class EventCancel(EventPermissionRequiredMixin, AsyncAction, FormView):
    template_name = 'pretixcontrol/orders/cancel.html'
    permission = 'can_change_orders'
    form_class = EventCancelForm
    task = cancel_event
    known_errortypes = ['OrderError']

    def get(self, request, *args, **kwargs):
        if 'async_id' in request.GET and settings.HAS_CELERY:
            return self.get_result(request)
        return FormView.get(self, request, *args, **kwargs)

    def get_form_kwargs(self):
        k = super().get_form_kwargs()
        k['event'] = self.request.event
        return k

    def form_valid(self, form):
        return self.do(
            self.request.event.pk,
            subevent=form.cleaned_data['subevent'].pk if form.cleaned_data.get('subevent') else None,
            subevents_from=form.cleaned_data.get('subevents_from'),
            subevents_to=form.cleaned_data.get('subevents_to'),
            auto_refund=form.cleaned_data.get('auto_refund'),
            manual_refund=form.cleaned_data.get('manual_refund'),
            refund_as_giftcard=form.cleaned_data.get('refund_as_giftcard'),
            giftcard_expires=form.cleaned_data.get('gift_card_expires'),
            giftcard_conditions=form.cleaned_data.get('gift_card_conditions'),
            keep_fee_fixed=form.cleaned_data.get('keep_fee_fixed'),
            keep_fee_per_ticket=form.cleaned_data.get('keep_fee_per_ticket'),
            keep_fee_percentage=form.cleaned_data.get('keep_fee_percentage'),
            keep_fees=form.cleaned_data.get('keep_fees'),
            send=form.cleaned_data.get('send'),
            send_subject=form.cleaned_data.get('send_subject').data,
            send_message=form.cleaned_data.get('send_message').data,
            send_waitinglist=form.cleaned_data.get('send_waitinglist'),
            send_waitinglist_subject=form.cleaned_data.get('send_waitinglist_subject').data,
            send_waitinglist_message=form.cleaned_data.get('send_waitinglist_message').data,
            user=self.request.user.pk,
        )

    def get_success_message(self, value):
        if value == 0:
            return _('All orders have been canceled.')
        else:
            return _(
                'The orders have been canceled. An error occurred with {count} orders, please '
                'check all uncanceled orders.'
            ).format(count=value)

    def get_success_url(self, value):
        return reverse(
            'control:event.cancel',
            kwargs={
                'organizer': self.request.organizer.slug,
                'event': self.request.event.slug,
            },
        )

    def get_error_url(self):
        return reverse(
            'control:event.cancel',
            kwargs={
                'organizer': self.request.organizer.slug,
                'event': self.request.event.slug,
            },
        )

    def get_error_message(self, exception):
        if isinstance(exception, str):
            return exception
        return super().get_error_message(exception)

    def form_invalid(self, form):
        messages.error(self.request, _('Your input was not valid.'))
        return super().form_invalid(form)
