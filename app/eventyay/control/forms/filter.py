from datetime import datetime, time, timedelta
from decimal import Decimal
from urllib.parse import urlencode
from allauth.account.models import EmailAddress
from django import forms
from django.apps import apps
from django.conf import settings
from django.db.models import (
    Count,
    DateTimeField,
    Exists,
    F,
    Max,
    Model,
    OuterRef,
    Q,
    QuerySet,
    Value,
)
from django.db.models.functions import Coalesce, ExtractWeekDay
from django.urls import reverse, reverse_lazy
from django.utils.formats import date_format, localize
from django.utils.functional import cached_property
from django.utils import timezone
from django.utils.timezone import get_current_timezone, make_aware, now
from django.utils.translation import gettext, pgettext_lazy
from django.utils.translation import gettext_lazy as _
from django_scopes import scopes_disabled

from eventyay.base.channels import get_all_sales_channels
from eventyay.base.forms.widgets import (
    DatePickerWidget,
    SplitDateTimePickerWidget,
)
from eventyay.helpers.timezone import get_browser_timezone, attach_timezone_to_naive_clock_time
from eventyay.base.models import (
    CfP,
    Checkin,
    Event,
    Event_SettingsStore,
    EventMetaProperty,
    EventMetaValue,
    Invoice,
    InvoiceAddress,
    Order,
    OrderPayment,
    OrderPosition,
    OrderRefund,
    Organizer,
    Product,
    Question,
    QuestionAnswer,
    Quota,
    Schedule,
    SubEvent,
    SubmissionType,
    Voucher,
)
from eventyay.base.models.event import evaluate_ticket_availability_for_events
from eventyay.base.signals import register_payment_providers
from eventyay.control.forms.widgets import Select2
from eventyay.control.signals import order_search_filter_q
from eventyay.helpers.countries import CachedCountries
from eventyay.helpers.database import FixedOrderBy, rolledback_transaction
from eventyay.helpers.dicts import move_to_end
from eventyay.helpers.i18n import i18ncomp

PAYMENT_PROVIDERS = []


def searchable_product_select():
    # Product lists can be long, so let organizers type to filter them (see common/js/searchable-select.js).
    return forms.Select(
        attrs={
            'data-searchable-select': '',
            'data-search-placeholder': _('Search'),
            'data-empty-text': _('No results'),
            'data-all-label': _('All products'),
        }
    )


def searchable_country_select():
    return forms.Select(
        attrs={
            'data-searchable-select': '',
            'data-search-placeholder': _('Search'),
            'data-empty-text': _('No results'),
            'data-all-label': _('All countries'),
        }
    )


def get_all_payment_providers():
    global PAYMENT_PROVIDERS

    if PAYMENT_PROVIDERS:
        return PAYMENT_PROVIDERS

    with rolledback_transaction():
        event = Event.objects.create(
            plugins=','.join([app.name for app in apps.get_app_configs()]),
            name='INTERNAL',
            date_from=now(),
            organizer=Organizer.objects.create(name='INTERNAL'),
        )
        provs = register_payment_providers.send(sender=event)
        choices = []
        for recv, prov in provs:
            if isinstance(prov, list):
                for p in prov:
                    p = p(event)
                    if not p.is_meta:
                        choices.append((p.identifier, p.verbose_name))
            else:
                prov = prov(event)
                if not prov.is_meta:
                    choices.append((prov.identifier, prov.verbose_name))
    PAYMENT_PROVIDERS = choices
    return choices


class FilterForm(forms.Form):
    orders = {}

    def filter_qs(self, qs):
        return qs

    @property
    def filtered(self):
        return self.is_valid() and any(self.cleaned_data.values())

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['ordering'] = forms.ChoiceField(
            choices=sum([[(a, a), ('-' + a, '-' + a)] for a in self.orders.keys()], []),
            required=False,
        )

    def get_order_by(self):
        o = self.cleaned_data.get('ordering')
        if o.startswith('-') and o not in self.orders:
            return '-' + self.orders[o[1:]]
        else:
            return self.orders[o]

    def filter_to_strings(self):
        string = []
        for k, f in self.fields.items():
            v = self.cleaned_data.get(k)
            if v is None or (isinstance(v, (list, str, QuerySet)) and len(v) == 0):
                continue
            if k == 'saveas':
                continue

            if isinstance(v, bool):
                val = _('Yes') if v else _('No')
            elif isinstance(v, QuerySet):
                q = ['"' + str(m) + '"' for m in v]
                if not q:
                    continue
                val = ' or '.join(q)
            elif isinstance(v, Model):
                val = '"' + str(v) + '"'
            elif isinstance(f, forms.MultipleChoiceField):
                valdict = dict(f.choices)
                val = ' or '.join([str(valdict.get(m)) for m in v])
            elif isinstance(f, forms.ChoiceField):
                val = str(dict(f.choices).get(v))
            elif isinstance(v, datetime):
                val = date_format(v, 'SHORT_DATETIME_FORMAT')
            elif isinstance(v, Decimal):
                val = localize(v)
            else:
                val = v
            string.append('{}: {}'.format(f.label, val))
        return string


class OrderFilterForm(FilterForm):
    query = forms.CharField(
        label=_('Search orders…'),
        widget=forms.TextInput(attrs={
            'placeholder': _('Search orders…'),
            'autofocus': 'autofocus',
            'aria-label': _('Search orders'),
        }),
        required=False,
    )
    provider = forms.ChoiceField(
        label=_('Payment provider'),
        choices=[
            ('', _('All payment providers')),
        ],
        required=False,
    )
    status = forms.ChoiceField(
        label=_('Order status'),
        choices=(
            ('', _('All orders')),
            (
                _('Valid orders'),
                (
                    (Order.STATUS_PAID, _('Paid (or canceled with paid fee)')),
                    (Order.STATUS_PENDING, _('Pending')),
                    (Order.STATUS_PENDING + Order.STATUS_PAID, _('Pending or paid')),
                ),
            ),
            (
                _('Cancellations'),
                (
                    (Order.STATUS_CANCELED, _('Canceled (fully)')),
                    ('cp', _('Canceled (fully or with paid fee)')),
                    ('rc', _('Cancellation requested')),
                    ('cni', _('Fully canceled but invoice not canceled')),
                ),
            ),
            (
                _('Payment process'),
                (
                    (Order.STATUS_EXPIRED, _('Expired')),
                    (
                        Order.STATUS_PENDING + Order.STATUS_EXPIRED,
                        _('Pending or expired'),
                    ),
                    ('o', _('Pending (overdue)')),
                    ('overpaid', _('Overpaid')),
                    ('partially_paid', _('Partially paid')),
                    ('underpaid', _('Underpaid (but confirmed)')),
                    ('pendingpaid', _('Pending (but fully paid)')),
                ),
            ),
            (
                _('Approval process'),
                (
                    ('na', _('Approved, payment pending')),
                    ('pa', _('Approval pending')),
                ),
            ),
            ('testmode', _('Test mode')),
        ),
        required=False,
    )

    def filter_qs(self, qs):
        fdata = self.cleaned_data

        if fdata.get('query'):
            u = fdata.get('query')

            if '-' in u:
                code = Q(event__slug__icontains=u.rsplit('-', 1)[0]) & Q(
                    code__icontains=Order.normalize_code(u.rsplit('-', 1)[1])
                )
            else:
                code = Q(code__icontains=Order.normalize_code(u))

            matching_invoices = Invoice.objects.filter(
                Q(invoice_no__iexact=u) | Q(invoice_no__iexact=u.zfill(5)) | Q(full_invoice_no__iexact=u)
            ).values_list('order_id', flat=True)
            pos_name_q = Q()
            for part in u.split():
                pos_name_q &= Q(attendee_name_cached__icontains=part)

            matching_positions = OrderPosition.objects.filter(
                Q(
                    pos_name_q
                    | Q(attendee_email__icontains=u)
                    | Q(secret__istartswith=u)
                    | Q(pseudonymization_id__istartswith=u)
                )
            ).values_list('order_id', flat=True)

            ia_name_q = Q()
            for part in u.split():
                ia_name_q &= Q(name_cached__icontains=part)

            matching_invoice_addresses = InvoiceAddress.objects.filter(
                Q(ia_name_q | Q(company__icontains=u))
            ).values_list('order_id', flat=True)
            matching_orders = Order.objects.filter(code | Q(email__icontains=u) | Q(comment__icontains=u)).values_list(
                'id', flat=True
            )

            mainq = (
                Q(pk__in=matching_orders)
                | Q(pk__in=matching_invoices)
                | Q(pk__in=matching_positions)
                | Q(pk__in=matching_invoice_addresses)
                | Q(pk__in=matching_invoices)
            )
            for recv, q in order_search_filter_q.send(sender=getattr(self, 'event', None), query=u):
                mainq = mainq | q
            qs = qs.filter(mainq)

        if fdata.get('status'):
            s = fdata.get('status')
            if s == 'o':
                qs = qs.filter(
                    status=Order.STATUS_PENDING,
                    expires__lt=now().replace(hour=0, minute=0, second=0),
                )
            elif s == 'np':
                qs = qs.filter(status__in=[Order.STATUS_PENDING, Order.STATUS_PAID])
            elif s == 'ne':
                qs = qs.filter(status__in=[Order.STATUS_PENDING, Order.STATUS_EXPIRED])
            elif s in ('p', 'n', 'e', 'c', 'r'):
                qs = qs.filter(status=s)
            elif s == 'overpaid':
                qs = Order.annotate_overpayments(qs, refunds=False, results=False, sums=True)
                qs = qs.filter(
                    Q(~Q(status=Order.STATUS_CANCELED) & Q(pending_sum_t__lt=0))
                    | Q(Q(status=Order.STATUS_CANCELED) & Q(pending_sum_rc__lt=0))
                )
            elif s == 'rc':
                qs = (
                    qs.filter(cancellation_requests__isnull=False)
                    .annotate(cancellation_request_time=Max('cancellation_requests__created'))
                    .order_by('-cancellation_request_time')
                )
            elif s == 'pendingpaid':
                qs = Order.annotate_overpayments(qs, refunds=False, results=False, sums=True)
                qs = qs.filter(
                    Q(status__in=(Order.STATUS_EXPIRED, Order.STATUS_PENDING))
                    & Q(pending_sum_t__lte=0)
                    & Q(require_approval=False)
                )
            elif s == 'partially_paid':
                qs = Order.annotate_overpayments(qs, refunds=False, results=False, sums=True)
                qs = qs.filter(
                    computed_payment_refund_sum__lt=F('total'),
                    computed_payment_refund_sum__gt=Decimal('0.00'),
                ).exclude(status=Order.STATUS_CANCELED)
            elif s == 'underpaid':
                qs = Order.annotate_overpayments(qs, refunds=False, results=False, sums=True)
                qs = qs.filter(status=Order.STATUS_PAID, pending_sum_t__gt=0)
            elif s == 'cni':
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
                qs = qs.annotate(icnt=i).filter(
                    icnt__gt=0,
                    status=Order.STATUS_CANCELED,
                )
            elif s == 'pa':
                qs = qs.filter(status=Order.STATUS_PENDING, require_approval=True)
            elif s == 'na':
                qs = qs.filter(status=Order.STATUS_PENDING, require_approval=False)
            elif s == 'testmode':
                qs = qs.filter(testmode=True)
            elif s == 'cp':
                s = OrderPosition.objects.filter(order=OuterRef('pk'))
                qs = qs.annotate(has_pc=Exists(s)).filter(
                    Q(status=Order.STATUS_PAID, has_pc=False) | Q(status=Order.STATUS_CANCELED)
                )

        if fdata.get('ordering'):
            qs = qs.order_by(self.get_order_by())

        if fdata.get('provider'):
            qs = qs.annotate(
                has_payment_with_provider=Exists(
                    OrderPayment.objects.filter(Q(order=OuterRef('pk')) & Q(provider=fdata.get('provider')))
                )
            )
            qs = qs.filter(has_payment_with_provider=1)

        return qs


class EventOrderFilterForm(OrderFilterForm):
    orders = {
        'code': 'code',
        'email': 'email',
        'name': 'display_name',
        'total': 'total',
        'datetime': 'datetime',
        'status': 'status',
        'products': 'first_product_name',
    }

    product = forms.ChoiceField(
        label=_('Products'),
        required=False,
        widget=searchable_product_select(),
    )
    subevent = forms.ModelChoiceField(
        label=pgettext_lazy('subevent', 'Date'),
        queryset=SubEvent.objects.none(),
        required=False,
        empty_label=pgettext_lazy('subevent', 'All dates'),
    )
    created_from = forms.SplitDateTimeField(
        widget=SplitDateTimePickerWidget(attrs={}),
        label=_('Order placed at or after'),
        required=False,
    )
    created_to = forms.SplitDateTimeField(
        widget=SplitDateTimePickerWidget(attrs={}),
        label=_('Order placed before'),
        required=False,
    )
    browser_timezone = forms.CharField(
        widget=forms.HiddenInput(attrs={'class': 'browser-timezone-field'}),
        required=False,
        initial='UTC',
        label=_('Timezone'),
    )
    question = forms.ModelChoiceField(
        queryset=Question.objects.none(),
        required=False,
    )
    answer = forms.CharField(required=False)

    def __init__(self, *args, **kwargs):
        self.event = kwargs.pop('event')
        super().__init__(*args, **kwargs)
        self.fields['product'].queryset = self.event.products.all()
        self.fields['question'].queryset = self.event.questions.all()
        self.fields['provider'].choices += [(k, v.verbose_name) for k, v in self.event.get_payment_providers().items()]

        if self.event.has_subevents:
            self.fields['subevent'].queryset = self.event.subevents.all()
            self.fields['subevent'].widget = Select2(
                attrs={
                    'data-model-select2': 'event',
                    'data-select2-url': reverse(
                        'control:event.subevents.select2',
                        kwargs={
                            'event': self.event.slug,
                            'organizer': self.event.organizer.slug,
                        },
                    ),
                    'data-placeholder': pgettext_lazy('subevent', 'All dates'),
                }
            )
            self.fields['subevent'].widget.choices = self.fields['subevent'].choices
        elif 'subevent':
            del self.fields['subevent']

        choices = [('', _('All products'))]
        for i in self.event.products.prefetch_related('variations').all():
            variations = list(i.variations.all())
            if variations:
                choices.append((str(i.pk), _('{product} – Any variation').format(product=str(i))))
                for v in variations:
                    choices.append(('%d-%d' % (i.pk, v.pk), '%s – %s' % (str(i), v.value)))
            else:
                choices.append((str(i.pk), str(i)))
        self.fields['product'].choices = choices

    def filter_qs(self, qs):
        fdata = self.cleaned_data
        from django.db.models import Subquery, Case, When, F, Value
        from django.db.models.functions import Coalesce

        first_product_name_subquery = OrderPosition.objects.filter(
            order=OuterRef('pk'),
            canceled=False
        ).order_by('positionid').values('product__name')[:1]

        first_attendee_name_subquery = OrderPosition.objects.filter(
            order=OuterRef('pk'),
            canceled=False
        ).order_by('positionid').values('attendee_name_cached')[:1]

        qs = qs.annotate(
            first_product_name=Subquery(first_product_name_subquery),
            first_attendee_name=Subquery(first_attendee_name_subquery)
        ).annotate(
            display_name=Case(
                When(
                    invoice_address__name_cached__isnull=False,
                    invoice_address__name_cached__gt='',
                    then=F('invoice_address__name_cached')
                ),
                default=Coalesce('first_attendee_name', Value(''))
            )
        )
        qs = super().filter_qs(qs)

        product = fdata.get('product')
        if product:
            # Fully canceled orders only have canceled positions
            position_filter = {} if fdata.get('status') == Order.STATUS_CANCELED else {'all_positions__canceled': False}
            if '-' in product:
                var = product.split('-')[1]
                qs = qs.filter(all_positions__variation_id=var, **position_filter).distinct()
            else:
                qs = qs.filter(
                    all_positions__product_id=fdata.get('product'),
                    **position_filter,
                ).distinct()

        if fdata.get('subevent'):
            qs = qs.filter(
                all_positions__subevent=fdata.get('subevent'),
                all_positions__canceled=False,
            ).distinct()

        if fdata.get('question') and fdata.get('answer') is not None:
            q = fdata.get('question')

            if q.type == Question.TYPE_FILE:
                answers = QuestionAnswer.objects.filter(
                    orderposition__order_id=OuterRef('pk'),
                    question_id=q.pk,
                    file__isnull=False,
                )
                qs = qs.annotate(has_answer=Exists(answers)).filter(has_answer=True)
            elif q.type in Question.OPTION_TYPES:
                answers = QuestionAnswer.objects.filter(
                    question_id=q.pk,
                    orderposition__order_id=OuterRef('pk'),
                    options__pk=fdata.get('answer'),
                )
                qs = qs.annotate(has_answer=Exists(answers)).filter(has_answer=True)
            else:
                answers = QuestionAnswer.objects.filter(
                    question_id=q.pk,
                    orderposition__order_id=OuterRef('pk'),
                    answer__exact=fdata.get('answer'),
                )
                qs = qs.annotate(has_answer=Exists(answers)).filter(has_answer=True)

        if fdata.get('created_from') or fdata.get('created_to'):
            browser_tz = get_browser_timezone(fdata.get('browser_timezone'))

            def attach_timezone(dt_value):
                return attach_timezone_to_naive_clock_time(dt_value, browser_tz)

            if fdata.get('created_from'):
                qs = qs.filter(datetime__gte=attach_timezone(fdata['created_from']))
            if fdata.get('created_to'):
                qs = qs.filter(datetime__lt=attach_timezone(fdata['created_to']))

        return qs

FILTER_COUNT_IGNORED_FIELDS = ('query', 'search', 'ordering', 'browser_timezone')

def advanced_filters_open_from_get(filter_form) -> bool:
    """Return True when the advanced filter panel should start expanded."""
    if not filter_form:
        return False

    if filter_form.data.get('filters') == '1':
        return True

    if not filter_form.is_valid():
        return False

    for key in filter_form.fields.keys():
        if key in FILTER_COUNT_IGNORED_FIELDS:
            continue
        if filter_form.cleaned_data.get(key):
            return True
    return False


def advanced_filter_count(filter_form) -> int:
    """Count active advanced filters for the Filters button badge."""
    if not filter_form or not filter_form.is_valid():
        return 0
    count = 0
    for key in filter_form.fields.keys():
        if key in FILTER_COUNT_IGNORED_FIELDS:
            continue
        if filter_form.cleaned_data.get(key):
            count += 1
    return count


class FilterNullBooleanSelect(forms.NullBooleanSelect):
    def __init__(self, attrs=None):
        choices = (
            ('unknown', _('All')),
            ('true', _('Yes')),
            ('false', _('No')),
        )
        super(forms.NullBooleanSelect, self).__init__(attrs, choices)


class EventOrderExpertFilterForm(EventOrderFilterForm):
    subevents_from = forms.SplitDateTimeField(
        widget=SplitDateTimePickerWidget(attrs={}),
        label=pgettext_lazy('subevent', 'All dates starting at or after'),
        required=False,
    )
    subevents_to = forms.SplitDateTimeField(
        widget=SplitDateTimePickerWidget(attrs={}),
        label=pgettext_lazy('subevent', 'All dates starting before'),
        required=False,
    )
    email = forms.CharField(required=False, label=_('E-mail address'))
    comment = forms.CharField(required=False, label=_('Comment'))
    locale = forms.ChoiceField(required=False, label=_('Locale'), choices=settings.LANGUAGES)
    email_known_to_work = forms.NullBooleanField(
        required=False,
        widget=FilterNullBooleanSelect,
        label=_('E-mail address verified'),
    )
    total = forms.DecimalField(
        localize=True,
        required=False,
        label=_('Total amount'),
    )
    payment_sum_min = forms.DecimalField(
        localize=True,
        required=False,
        label=_('Minimal sum of payments and refunds'),
    )
    payment_sum_max = forms.DecimalField(
        localize=True,
        required=False,
        label=_('Maximal sum of payments and refunds'),
    )
    sales_channel = forms.ChoiceField(
        label=_('Sales channel'),
        required=False,
    )

    def __init__(self, *args, **kwargs):
        """Initialize expert filter form with dynamic fields, choices, and searchable dropdowns."""
        super().__init__(*args, **kwargs)
        del self.fields['query']
        del self.fields['question']
        del self.fields['answer']
        del self.fields['ordering']
        if not self.event.has_subevents:
            del self.fields['subevents_from']
            del self.fields['subevents_to']

        self.fields['sales_channel'].choices = [('', '')] + [
            (k, v.verbose_name) for k, v in get_all_sales_channels().items()
        ]

        locale_names = dict(settings.LANGUAGES)
        self.fields['locale'].choices = [('', '')] + [(a, locale_names[a]) for a in self.event.settings.locales]

        move_to_end(self.fields, 'product')
        move_to_end(self.fields, 'provider')

        self.fields['invoice_address_company'] = forms.CharField(
            required=False, label=gettext('Invoice address') + ': ' + gettext('Company')
        )
        self.fields['invoice_address_name'] = forms.CharField(
            required=False, label=gettext('Invoice address') + ': ' + gettext('Name')
        )
        self.fields['invoice_address_street'] = forms.CharField(
            required=False, label=gettext('Invoice address') + ': ' + gettext('Address')
        )
        self.fields['invoice_address_zipcode'] = forms.CharField(
            required=False,
            label=gettext('Invoice address') + ': ' + gettext('ZIP code'),
            help_text=_('Exact matches only'),
        )
        self.fields['invoice_address_city'] = forms.CharField(
            required=False,
            label=gettext('Invoice address') + ': ' + gettext('City'),
            help_text=_('Exact matches only'),
        )
        self.fields['invoice_address_country'] = forms.ChoiceField(
            required=False,
            label=gettext('Invoice address') + ': ' + gettext('Country'),
            choices=[('', _('All countries'))] + list(CachedCountries()),
            widget=searchable_country_select(),
        )
        self.fields['attendee_name'] = forms.CharField(required=False, label=_('Attendee name'))
        self.fields['attendee_email'] = forms.CharField(required=False, label=_('Attendee e-mail address'))
        self.fields['attendee_address_company'] = forms.CharField(
            required=False,
            label=gettext('Attendee address') + ': ' + gettext('Company'),
        )
        self.fields['attendee_address_street'] = forms.CharField(
            required=False,
            label=gettext('Attendee address') + ': ' + gettext('Address'),
        )
        self.fields['attendee_address_zipcode'] = forms.CharField(
            required=False,
            label=gettext('Attendee address') + ': ' + gettext('ZIP code'),
            help_text=_('Exact matches only'),
        )
        self.fields['attendee_address_city'] = forms.CharField(
            required=False,
            label=gettext('Attendee address') + ': ' + gettext('City'),
            help_text=_('Exact matches only'),
        )
        self.fields['attendee_address_country'] = forms.ChoiceField(
            required=False,
            label=gettext('Attendee address') + ': ' + gettext('Country'),
            choices=[('', _('All countries'))] + list(CachedCountries()),
            widget=searchable_country_select(),
        )
        self.fields['ticket_secret'] = forms.CharField(label=_('Ticket secret'), required=False)
        for q in self.event.questions.all():
            self.fields['question_{}'.format(q.pk)] = forms.CharField(
                label=q.question, required=False, help_text=_('Exact matches only')
            )

    def filter_qs(self, qs):
        fdata = self.cleaned_data
        qs = super().filter_qs(qs)

        if fdata.get('subevents_from'):
            qs = qs.filter(
                all_positions__subevent__date_from__gte=fdata.get('subevents_from'),
                all_positions__canceled=False,
            ).distinct()
        if fdata.get('subevents_to'):
            qs = qs.filter(
                all_positions__subevent__date_from__lt=fdata.get('subevents_to'),
                all_positions__canceled=False,
            ).distinct()
        if fdata.get('email'):
            qs = qs.filter(email__icontains=fdata.get('email'))
        if fdata.get('comment'):
            qs = qs.filter(comment__icontains=fdata.get('comment'))
        if fdata.get('sales_channel'):
            qs = qs.filter(sales_channel=fdata.get('sales_channel'))
        if fdata.get('total'):
            qs = qs.filter(total=fdata.get('total'))
        if fdata.get('email_known_to_work') is not None:
            qs = qs.filter(email_known_to_work=fdata.get('email_known_to_work'))
        if fdata.get('locale'):
            qs = qs.filter(locale=fdata.get('locale'))
        if fdata.get('payment_sum_min') is not None:
            qs = Order.annotate_overpayments(qs, refunds=False, results=False, sums=True)
            qs = qs.filter(
                computed_payment_refund_sum__gte=fdata['payment_sum_min'],
            )
        if fdata.get('payment_sum_max') is not None:
            qs = Order.annotate_overpayments(qs, refunds=False, results=False, sums=True)
            qs = qs.filter(
                computed_payment_refund_sum__lte=fdata['payment_sum_max'],
            )
        if fdata.get('invoice_address_company'):
            qs = qs.filter(invoice_address__company__icontains=fdata.get('invoice_address_company'))
        if fdata.get('invoice_address_name'):
            q = Q()
            for part in fdata.get('invoice_address_name').split():
                q &= Q(invoice_address__name_cached__icontains=part)
            qs = qs.filter(q)
        if fdata.get('invoice_address_street'):
            qs = qs.filter(invoice_address__street__icontains=fdata.get('invoice_address_street'))
        if fdata.get('invoice_address_zipcode'):
            qs = qs.filter(invoice_address__zipcode__iexact=fdata.get('invoice_address_zipcode'))
        if fdata.get('invoice_address_city'):
            qs = qs.filter(invoice_address__city__iexact=fdata.get('invoice_address_city'))
        if fdata.get('invoice_address_country'):
            qs = qs.filter(invoice_address__country=fdata.get('invoice_address_country'))
        if fdata.get('attendee_name'):
            q = Q()
            for part in fdata.get('attendee_name').split():
                q &= Q(all_positions__attendee_name_cached__icontains=part)
            qs = qs.filter(q)
        if fdata.get('attendee_address_company'):
            qs = qs.filter(all_positions__company__icontains=fdata.get('attendee_address_company')).distinct()
        if fdata.get('attendee_address_street'):
            qs = qs.filter(all_positions__street__icontains=fdata.get('attendee_address_street')).distinct()
        if fdata.get('attendee_address_city'):
            qs = qs.filter(all_positions__city__iexact=fdata.get('attendee_address_city')).distinct()
        if fdata.get('attendee_address_country'):
            qs = qs.filter(all_positions__country=fdata.get('attendee_address_country')).distinct()
        if fdata.get('ticket_secret'):
            qs = qs.filter(all_positions__secret__icontains=fdata.get('ticket_secret')).distinct()
        for q in self.event.questions.all():
            if fdata.get(f'question_{q.pk}'):
                answers = QuestionAnswer.objects.filter(
                    question_id=q.pk,
                    orderposition__order_id=OuterRef('pk'),
                    answer__iexact=fdata.get(f'question_{q.pk}'),
                )
                qs = qs.annotate(**{f'q_{q.pk}': Exists(answers)}).filter(**{f'q_{q.pk}': True})

        return qs


class OrderSearchFilterForm(OrderFilterForm):
    orders = {
        'code': 'code',
        'email': 'email',
        'total': 'total',
        'datetime': 'datetime',
        'status': 'status',
        'event': 'event',
    }

    organizer = forms.ModelChoiceField(
        label=_('Organizer'),
        queryset=Organizer.objects.none(),
        required=False,
        empty_label=_('All organizers'),
        widget=Select2(
            attrs={
                'data-model-select2': 'generic',
                'data-select2-url': reverse_lazy('control:organizers.select2'),
                'data-placeholder': _('All organizers'),
            }
        ),
    )

    def __init__(self, *args, **kwargs):
        self.request = kwargs.pop('request')
        super().__init__(*args, **kwargs)
        if self.request.user.has_active_staff_session(self.request.session.session_key):
            self.fields['organizer'].queryset = Organizer.objects.all()
        else:
            self.fields['organizer'].queryset = Organizer.objects.filter(
                pk__in=self.request.user.teams.values_list('organizer', flat=True)
            )
        self.fields['provider'].choices += get_all_payment_providers()

        seen = set()
        for p in self.meta_properties.all():
            if p.name in seen:
                continue
            seen.add(p.name)
            self.fields['meta_{}'.format(p.name)] = forms.CharField(
                label=p.name,
                required=False,
                widget=forms.TextInput(
                    attrs={
                        'data-typeahead-url': reverse('control:events.meta.typeahead')
                        + '?'
                        + urlencode({'property': p.name, 'organizer': ''})
                    }
                ),
            )

    def filter_qs(self, qs):
        fdata = self.cleaned_data
        qs = super().filter_qs(qs)

        if fdata.get('organizer'):
            qs = qs.filter(event__organizer=fdata.get('organizer'))

        filters_by_property_name = {}
        for i, p in enumerate(self.meta_properties):
            d = fdata.get('meta_{}'.format(p.name))
            if d:
                emv_with_value = EventMetaValue.objects.filter(event=OuterRef('event_id'), property__pk=p.pk, value=d)
                emv_with_any_value = EventMetaValue.objects.filter(
                    event=OuterRef('event_id'),
                    property__pk=p.pk,
                )
                qs = qs.annotate(**{'attr_{}'.format(i): Exists(emv_with_value)})
                if p.name in filters_by_property_name:
                    filters_by_property_name[p.name] |= Q(**{'attr_{}'.format(i): True})
                else:
                    filters_by_property_name[p.name] = Q(**{'attr_{}'.format(i): True})
                if p.default == d:
                    qs = qs.annotate(**{'attr_{}_any'.format(i): Exists(emv_with_any_value)})
                    filters_by_property_name[p.name] |= Q(
                        **{
                            'attr_{}_any'.format(i): False,
                            'event__organizer_id': p.organizer_id,
                        }
                    )
        for f in filters_by_property_name.values():
            qs = qs.filter(f)

        return qs

    @cached_property
    def meta_properties(self):
        # We ignore superuser permissions here. This is intentional – we do not want to show super
        # users a form with all meta properties ever assigned.
        return EventMetaProperty.objects.filter(
            organizer_id__in=self.request.user.teams.values_list('organizer', flat=True)
        )


class SubEventFilterForm(FilterForm):
    orders = {
        'date_from': 'date_from',
        'active': 'active',
        'sum_quota_available': 'sum_quota_available',
    }
    status = forms.ChoiceField(
        label=_('Status'),
        choices=(
            ('', _('All')),
            ('active', _('Active')),
            ('running', _('Shop live and presale running')),
            ('inactive', _('Inactive')),
            ('future', _('Presale not started')),
            ('past', _('Presale over')),
        ),
        required=False,
    )
    date_from = forms.DateField(
        label=_('Date from'),
        required=False,
        widget=DatePickerWidget,
    )
    date_until = forms.DateField(
        label=_('Date until'),
        required=False,
        widget=DatePickerWidget,
    )
    weekday = forms.ChoiceField(
        label=_('Weekday'),
        choices=(
            ('', _('All days')),
            ('2', _('Monday')),
            ('3', _('Tuesday')),
            ('4', _('Wednesday')),
            ('5', _('Thursday')),
            ('6', _('Friday')),
            ('7', _('Saturday')),
            ('1', _('Sunday')),
        ),
        required=False,
    )
    query = forms.CharField(
        label=_('Event name'),
        widget=forms.TextInput(attrs={'placeholder': _('Event name'), 'autofocus': 'autofocus'}),
        required=False,
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['date_from'].widget = DatePickerWidget()
        self.fields['date_until'].widget = DatePickerWidget()

    def filter_qs(self, qs):
        fdata = self.cleaned_data

        if fdata.get('status') == 'active':
            qs = qs.filter(active=True)
        elif fdata.get('status') == 'running':
            qs = (
                qs.filter(active=True)
                .filter(Q(presale_start__isnull=True) | Q(presale_start__lte=now()))
                .filter(
                    Q(
                        Q(presale_end__isnull=True)
                        & Q(Q(date_to__gte=now()) | Q(date_to__isnull=True, date_from__gte=now()))
                    )
                    | Q(presale_end__gte=now())
                )
            )
        elif fdata.get('status') == 'inactive':
            qs = qs.filter(active=False)
        elif fdata.get('status') == 'future':
            qs = qs.filter(presale_start__gte=now())
        elif fdata.get('status') == 'past':
            qs = qs.filter(
                Q(presale_end__lte=now())
                | Q(
                    Q(presale_end__isnull=True)
                    & Q(Q(date_to__lte=now()) | Q(date_to__isnull=True, date_from__gte=now()))
                )
            )

        if fdata.get('weekday'):
            qs = qs.annotate(wday=ExtractWeekDay('date_from')).filter(wday=fdata.get('weekday'))

        if fdata.get('query'):
            query = fdata.get('query')
            qs = qs.filter(Q(name__icontains=i18ncomp(query)) | Q(location__icontains=query))

        if fdata.get('date_until'):
            date_end = make_aware(
                datetime.combine(
                    fdata.get('date_until') + timedelta(days=1),
                    time(hour=0, minute=0, second=0, microsecond=0),
                ),
                get_current_timezone(),
            )
            qs = qs.filter(
                Q(date_to__isnull=True, date_from__lt=date_end) | Q(date_to__isnull=False, date_to__lt=date_end)
            )
        if fdata.get('date_from'):
            date_start = make_aware(
                datetime.combine(
                    fdata.get('date_from'),
                    time(hour=0, minute=0, second=0, microsecond=0),
                ),
                get_current_timezone(),
            )
            qs = qs.filter(date_from__gte=date_start)

        if fdata.get('ordering'):
            qs = qs.order_by(self.get_order_by())
        else:
            qs = qs.order_by('-date_from')

        return qs


class OrganizerFilterForm(FilterForm):
    orders = {
        'slug': 'slug',
        'name': 'name',
    }
    query = forms.CharField(
        label=_('Organizer name'),
        widget=forms.TextInput(attrs={'placeholder': _('Organizer name'), 'autofocus': 'autofocus'}),
        required=False,
    )

    def __init__(self, *args, **kwargs):
        kwargs.pop('request')
        super().__init__(*args, **kwargs)

    def filter_qs(self, qs):
        fdata = self.cleaned_data

        if fdata.get('query'):
            query = fdata.get('query')
            qs = qs.filter(Q(name__icontains=query) | Q(slug__icontains=query))

        if fdata.get('ordering'):
            qs = qs.order_by(self.get_order_by())

        return qs


class AttendeeFilterForm(FilterForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._checkin_status = None

    query = forms.CharField(
        label=_('Name or email'),
        required=False,
        widget=forms.TextInput(attrs={'placeholder': _('Name or email')}),
    )

    event_query = forms.CharField(
        label=_('Event name'),
        required=False,
        widget=forms.TextInput(attrs={'placeholder': _('Event name')}),
    )

    event_status = forms.ChoiceField(
        label=_('Event filter'),
        choices=(
            ('', _('All events')),
            ('ongoing', _('Ongoing events')),
            ('recent', _('Recent events')),
        ),
        required=False,
    )

    checkin_status = forms.ChoiceField(
        label=_('Check-in status'),
        choices=(
            ('', _('All attendees')),
            ('present', _('Present')),
            ('left', _('Checked in but left')),
            ('checked_in', _('Checked in')),
            ('not_checked_in', _('Not checked in')),
        ),
        required=False,
    )

    ordering = forms.CharField(required=False, widget=forms.HiddenInput())

    def filter_qs(self, qs):
        fdata = self.cleaned_data

        # Search by attendee name or email
        if fdata.get('query'):
            qs = qs.filter(
                Q(attendee_name_cached__icontains=fdata['query'])
                | Q(order__email__icontains=fdata['query'])
                | Q(attendee_email__icontains=fdata['query'])
            )

        # Search by event name
        if fdata.get('event_query'):
            qs = qs.filter(
                Q(order__event__name__icontains=fdata['event_query'])
                | Q(order__event__slug__icontains=fdata['event_query'])
            )

        # Event status filter
        if fdata.get('event_status'):
            now_ = now()
            if fdata['event_status'] == 'ongoing':
                qs = qs.filter(
                    Q(order__event__date_from__lte=now_)
                    & (Q(order__event__date_to__gte=now_) | Q(order__event__date_to__isnull=True))
                )
            elif fdata['event_status'] == 'recent':
                qs = qs.filter(
                    Q(order__event__date_to__lt=now_)
                    | (Q(order__event__date_to__isnull=True) & Q(order__event__date_from__lt=now_))
                )

        # Check-in status filter
        checkin_status = fdata.get('checkin_status')
        if checkin_status:
            qs = qs.annotate(
                entry_time=Max('checkins__datetime', filter=Q(checkins__type=Checkin.TYPE_ENTRY)),
                exit_time=Max('checkins__datetime', filter=Q(checkins__type=Checkin.TYPE_EXIT)),
            )
            if checkin_status == 'present':
                qs = qs.filter(entry_time__isnull=False).filter(
                    Q(exit_time__isnull=True) | Q(exit_time__lt=F('entry_time'))
                )
            elif checkin_status == 'left':
                qs = qs.filter(exit_time__isnull=False, exit_time__gt=F('entry_time'))
            elif checkin_status == 'checked_in':
                qs = qs.filter(entry_time__isnull=False)
            elif checkin_status == 'not_checked_in':
                qs = qs.filter(entry_time__isnull=True)

        return qs


class SubmissionFilterForm(forms.Form):
    query = forms.CharField(
        label=_('Title or speaker'),
        required=False,
        widget=forms.TextInput(attrs={'placeholder': _('Title, speaker name or email')}),
    )

    event_query = forms.CharField(
        label=_('Event name'),
        required=False,
        widget=forms.TextInput(attrs={'placeholder': _('Event name')}),
    )

    proposal_state = forms.ChoiceField(
        label=_('Proposal state'),
        choices=(
            ('', _('All proposals')),
            ('submitted', _('Submitted')),
            ('accepted', _('Accepted')),
            ('rejected', _('Rejected')),
            ('confirmed', _('Confirmed')),
            ('withdrawn', _('Withdrawn')),
        ),
        required=False,
    )

    submission_type = forms.CharField(
        label=_('Session Type'),
        required=False,
        widget=forms.TextInput(attrs={'placeholder': _('Session Type')}),
    )

    track = forms.CharField(
        label=_('Track'),
        required=False,
        widget=forms.TextInput(attrs={'placeholder': _('Track')}),
    )

    tags = forms.CharField(
        label=_('Tags'),
        required=False,
        widget=forms.TextInput(attrs={'placeholder': _('Tags')}),
    )

    ordering = forms.CharField(required=False, widget=forms.HiddenInput())

    def filter_qs(self, qs):
        fdata = self.cleaned_data

        # Search by title, speaker, or code
        if fdata.get('query'):
            qs = qs.filter(
                Q(code__icontains=fdata['query'])
                | Q(title__icontains=fdata['query'])
                | Q(speakers__fullname__icontains=fdata['query'])
                | Q(speakers__email__icontains=fdata['query'])
            ).distinct()

        # Search by event name
        if fdata.get('event_query'):
            qs = qs.filter(
                Q(event__name__icontains=fdata['event_query']) | Q(event__slug__icontains=fdata['event_query'])
            )

        # Filter by proposal state
        if fdata.get('proposal_state'):
            qs = qs.filter(state=fdata['proposal_state'])

        # Filter by session type
        if fdata.get('submission_type'):
            qs = qs.filter(Q(submission_type__name__icontains=fdata['submission_type']))

        # Filter by track
        if fdata.get('track'):
            qs = qs.filter(Q(track__name__icontains=fdata['track']))

        # Filter by tags
        if fdata.get('tags'):
            qs = qs.filter(Q(tags__tag__icontains=fdata['tags']))

        return qs


class GiftCardFilterForm(FilterForm):
    orders = {
        'issuance': 'issuance',
        'expires': F('expires').asc(nulls_last=True),
        '-expires': F('expires').desc(nulls_first=True),
        'code': 'secret',
        'secret': 'secret',
        'value': 'cached_value',
    }
    testmode = forms.ChoiceField(
        label=_('Test mode'),
        choices=(
            ('', _('All')),
            ('yes', _('Test mode')),
            ('no', _('Live')),
        ),
        required=False,
    )
    state = forms.ChoiceField(
        label=_('Empty'),
        choices=(
            ('', _('All')),
            ('empty', _('Empty')),
            ('valid_value', _('Valid and with value')),
            ('expired_value', _('Expired and with value')),
            ('expired', _('Expired')),
        ),
        required=False,
    )
    query = forms.CharField(
        label=_('Search query'),
        widget=forms.TextInput(attrs={'placeholder': _('Search query'), 'autofocus': 'autofocus'}),
        required=False,
    )

    def __init__(self, *args, **kwargs):
        request = kwargs.pop('request', None)
        super().__init__(*args, **kwargs)
        self.fields['query'].widget.attrs.update({
            'placeholder': _('Search by gift card code...'),
            'class': 'form-control gc-filter-input',
        })
        self.fields['state'].choices = [
            ('', _('Filter by Status')),
            ('empty', _('Empty (no remaining value)')),
            ('valid_value', _('Valid and with value')),
            ('expired_value', _('Expired and with value')),
            ('expired', _('Expired')),
        ]
        self.fields['state'].widget.attrs['class'] = 'form-control gc-filter-select'
        self.fields['testmode'].choices = [
            ('', _('Filter by Mode')),
            ('yes', _('Test mode')),
            ('no', _('Live')),
        ]
        self.fields['testmode'].widget.attrs['class'] = 'form-control gc-filter-select'
        self.currencies = []
        if request and hasattr(request, 'organizer'):
            self.currencies = list(
                request.organizer.issued_gift_cards.order_by('currency')
                .values_list('currency', flat=True)
                .distinct()
            )
            if len(self.currencies) > 1:
                self.fields['currency'] = forms.ChoiceField(
                    label=_('Currency'),
                    choices=[('', _('Filter by Currency'))] + [(c, c) for c in self.currencies],
                    required=False,
                    widget=forms.Select(attrs={'class': 'form-control gc-filter-select'}),
                )

    def filter_qs(self, qs):
        fdata = self.cleaned_data

        if fdata.get('query'):
            query = fdata.get('query')
            qs = qs.filter(
                Q(secret__icontains=query)
                | Q(transactions__text__icontains=query)
                | Q(transactions__order__code__icontains=query)
            )
        if fdata.get('currency'):
            qs = qs.filter(currency=fdata.get('currency'))
        if fdata.get('testmode') == 'yes':
            qs = qs.filter(testmode=True)
        elif fdata.get('testmode') == 'no':
            qs = qs.filter(testmode=False)
        if fdata.get('state') == 'empty':
            qs = qs.filter(cached_value=0)
        elif fdata.get('state') == 'valid_value':
            qs = qs.exclude(cached_value=0).filter(Q(expires__isnull=True) | Q(expires__gte=now()))
        elif fdata.get('state') == 'expired_value':
            qs = qs.exclude(cached_value=0).filter(expires__lt=now())
        elif fdata.get('state') == 'expired':
            qs = qs.filter(expires__lt=now())

        if fdata.get('ordering'):
            qs = qs.order_by(self.get_order_by())
        else:
            qs = qs.order_by('-issuance')

        return qs.distinct()


class EventFilterForm(FilterForm):
    orders = {
        'name': 'name',
        'slug': 'slug',
        'organizer': 'organizer__name',
        'date_from': 'order_from',
        'date_to': 'order_to',
        'live': 'live',
    }
    status = forms.MultipleChoiceField(
        label=_('Status'),
        choices=(
            ('live', _('Live')),
            ('draft', _('Draft')),
            ('past', _('Past')),
            ('published', _('Published')),
            ('testmode', _('Test mode')),
            ('on_sale', _('Tickets on sale')),
            ('presale_not_started', _('Presale not started')),
            ('presale_over', _('Presale over')),
            ('cfp_open', _('Call for proposals open')),
            ('schedule_published', _('Schedule published')),
            ('video_available', _('Online event available')),
        ),
        widget=forms.SelectMultiple(attrs={
            'data-model-select2': 'tags',
            'data-placeholder': _('Status'),
            'class': 'form-control select2-static',
        }),
        required=False,
        initial=['live', 'draft', 'past'],
    )
    organizer = forms.ModelChoiceField(
        label=_('Organizer'),
        queryset=Organizer.objects.none(),
        required=False,
        empty_label=_('All organizers'),
        widget=Select2(
            attrs={
                'data-model-select2': 'generic',
                'data-select2-url': reverse_lazy('control:organizers.select2'),
                'data-placeholder': _('All organizers'),
            }
        ),
    )
    query = forms.CharField(
        label=_('Event name'),
        widget=forms.TextInput(attrs={'placeholder': _('Event name'), 'autofocus': 'autofocus'}),
        required=False,
    )

    def __init__(self, *args, **kwargs):
        self.request = kwargs.pop('request')
        self.organizer = kwargs.pop('organizer', None)
        super().__init__(*args, **kwargs)
        seen = set()
        for p in self.meta_properties.all():
            if p.name in seen:
                continue
            seen.add(p.name)
            self.fields['meta_{}'.format(p.name)] = forms.CharField(
                label=p.name,
                required=False,
                widget=forms.TextInput(
                    attrs={
                        'data-typeahead-url': reverse('control:events.meta.typeahead')
                        + '?'
                        + urlencode(
                            {
                                'property': p.name,
                                'organizer': self.organizer.slug if self.organizer else '',
                            }
                        )
                    }
                ),
            )
        if self.organizer:
            del self.fields['organizer']
        else:
            if self.request.user.has_active_staff_session(self.request.session.session_key):
                self.fields['organizer'].queryset = Organizer.objects.all()
            else:
                self.fields['organizer'].queryset = Organizer.objects.filter(
                    pk__in=self.request.user.teams.values_list('organizer', flat=True)
                )

    def filter_qs(self, qs):
        fdata = self.cleaned_data

        if fdata.get('organizer'):
            qs = qs.filter(organizer=fdata.get('organizer'))

        if fdata.get('query'):
            query = fdata.get('query')
            qs = qs.filter(Q(name__icontains=i18ncomp(query)) | Q(slug__icontains=query))

        filters_by_property_name = {}
        for i, p in enumerate(self.meta_properties):
            d = fdata.get('meta_{}'.format(p.name))
            if d:
                emv_with_value = EventMetaValue.objects.filter(event=OuterRef('pk'), property__pk=p.pk, value=d)
                emv_with_any_value = EventMetaValue.objects.filter(
                    event=OuterRef('pk'),
                    property__pk=p.pk,
                )
                qs = qs.annotate(**{'attr_{}'.format(i): Exists(emv_with_value)})
                if p.name in filters_by_property_name:
                    filters_by_property_name[p.name] |= Q(**{'attr_{}'.format(i): True})
                else:
                    filters_by_property_name[p.name] = Q(**{'attr_{}'.format(i): True})
                if p.default == d:
                    qs = qs.annotate(**{'attr_{}_any'.format(i): Exists(emv_with_any_value)})
                    filters_by_property_name[p.name] |= Q(
                        **{
                            'attr_{}_any'.format(i): False,
                            'organizer_id': p.organizer_id,
                        }
                    )
        for f in filters_by_property_name.values():
            qs = qs.filter(f)

        statuses = fdata.get('status')
        if statuses:
            now_dt = now()
            with scopes_disabled():
                q_past = Q(
                    Q(has_subevents=False)
                    & Q(
                        Q(Q(date_to__isnull=True) & Q(date_from__lt=now_dt))
                        | Q(Q(date_to__isnull=False) & Q(date_to__lt=now_dt))
                    )
                )
                q_live = Q(live=True) & ~q_past
                q_draft = Q(live=False) & ~q_past

                ticket_statuses = {'on_sale', 'presale_not_started', 'presale_over'}
                requested_ticket_statuses = ticket_statuses.intersection(statuses)
                if requested_ticket_statuses:
                    available_products = Product.objects.filter_available(channel='web', now_dt=now_dt)
                    q_ticket_prefilter = (
                        Q(live=True, tickets_published=True, sales_channels__contains='web')
                        & Exists(
                            Quota.objects.filter(event=OuterRef('pk'), closed=False)
                            .filter(Q(size__isnull=True) | Q(size__gt=0))
                            .filter(
                                Q(products__in=available_products)
                                | Q(variations__active=True, variations__product__in=available_products)
                            )
                        )
                    )
                    if requested_ticket_statuses == {'on_sale'}:
                        q_ticket_prefilter &= (
                            Q(Q(presale_start__isnull=True) | Q(presale_start__lte=now_dt))
                            & Q(Q(presale_end__isnull=True) | Q(presale_end__gte=now_dt))
                        )
                    candidates = list(
                        qs.filter(q_ticket_prefilter)
                        .select_related('organizer')
                        .prefetch_related('_settings_objects', 'organizer___settings_objects')
                    )
                    availability_map = evaluate_ticket_availability_for_events(candidates, now_dt=now_dt)
                    q_on_sale = Q(pk__in=[eid for eid, state in availability_map.items() if state == 'on_sale'])
                    q_presale_not_started = Q(
                        pk__in=[eid for eid, state in availability_map.items() if state == 'presale_not_started']
                    )
                    q_presale_over = Q(
                        pk__in=[eid for eid, state in availability_map.items() if state == 'presale_over']
                    )
                else:
                    q_on_sale = Q(pk__in=())
                    q_presale_not_started = Q(pk__in=())
                    q_presale_over = Q(pk__in=())

                if 'cfp_open' in statuses:
                    cfp_candidates = list(
                        qs.filter(
                            Q(live=True)
                            & (Q(talks_published=True) | Q(private_testmode=True))
                            & Exists(
                                CfP.objects.filter(event=OuterRef('pk')).filter(
                                    Q(deadline__isnull=True)
                                    | Q(deadline__gte=now_dt)
                                    | Exists(SubmissionType.objects.filter(event=OuterRef('event_id'), deadline__gte=now_dt))
                                )
                            )
                        )
                        .select_related('organizer')
                        .prefetch_related('_settings_objects', 'organizer___settings_objects')
                        .annotate(
                            _has_open_cfp=Value(True),
                            _overview_cfp_now_dt=Value(now_dt, output_field=DateTimeField()),
                        )
                    )
                    q_cfp_open = Q(
                        pk__in=[ev.pk for ev in cfp_candidates if ev._cfp_overview_status(now_dt, explicit_now=True) is not None]
                    )
                else:
                    q_cfp_open = Q(pk__in=())

                if 'schedule_published' in statuses:
                    schedule_candidates = list(
                        qs.filter(
                            Q(live=True, talks_published=True)
                            & Exists(Schedule.objects.filter(event=OuterRef('pk'), published__isnull=False))
                        )
                        .select_related('organizer')
                        .prefetch_related('_settings_objects', 'organizer___settings_objects')
                        .annotate(_has_published_schedule=Value(True))
                    )
                    q_schedule_published = Q(
                        pk__in=[ev.pk for ev in schedule_candidates if ev._schedule_overview_status() is not None]
                    )
                else:
                    q_schedule_published = Q(pk__in=())

                q_testmode = (
                    Q(testmode=True)
                    | Q(private_testmode=True)
                    | Exists(
                        Event_SettingsStore.objects.filter(
                            object_id=OuterRef('pk'),
                            key='talks_testmode',
                            value='True',
                        )
                    )
                )

                if 'video_available' in statuses:
                    video_candidates = list(
                        qs.filter(
                            Q(live=True)
                            & Exists(
                                Event_SettingsStore.objects.filter(
                                    object_id=OuterRef('pk'),
                                    key='venueless_show_public_link',
                                    value='True',
                                )
                            )
                            & Exists(
                                Event_SettingsStore.objects.filter(
                                    object_id=OuterRef('pk'),
                                    key='venueless_url',
                                ).exclude(value='')
                            )
                        )
                        .select_related('organizer')
                        .prefetch_related('_settings_objects', 'organizer___settings_objects')
                    )
                    q_video_available = Q(
                        pk__in=[ev.pk for ev in video_candidates if ev._video_overview_status() is not None]
                    )
                else:
                    q_video_available = Q(pk__in=())

                status_q_map = {
                    'live': q_live,
                    'draft': q_draft,
                    'past': q_past,
                    'published': Q(live=True),
                    'testmode': q_testmode,
                    'on_sale': q_on_sale,
                    'presale_not_started': q_presale_not_started,
                    'presale_over': q_presale_over,
                    'cfp_open': q_cfp_open,
                    'schedule_published': q_schedule_published,
                    'video_available': q_video_available,
                }
                q_status = Q()
                for status_key in statuses:
                    if status_key in status_q_map:
                        q_status |= status_q_map[status_key]

                if q_status:
                    qs = qs.filter(q_status)

        if fdata.get('ordering'):
            qs = qs.order_by(self.get_order_by())

        return qs

    @cached_property
    def meta_properties(self):
        if self.organizer:
            return self.organizer.meta_properties.all()
        else:
            # We ignore superuser permissions here. This is intentional – we do not want to show super
            # users a form with all meta properties ever assigned.
            return EventMetaProperty.objects.filter(
                organizer_id__in=self.request.user.teams.values_list('organizer', flat=True)
            )


class CheckInFilterForm(FilterForm):
    orders = {
        'code': ('order__code', 'product__name'),
        '-code': ('-order__code', '-product__name'),
        'email': ('order__email', 'product__name'),
        '-email': ('-order__email', '-product__name'),
        'status': (
            FixedOrderBy(F('last_entry'), nulls_first=True, descending=True),
            'order__code',
        ),
        '-status': (FixedOrderBy(F('last_entry'), nulls_last=True), '-order__code'),
        'timestamp': (FixedOrderBy(F('last_entry'), nulls_first=True), 'order__code'),
        '-timestamp': (
            FixedOrderBy(F('last_entry'), nulls_last=True, descending=True),
            '-order__code',
        ),
        'product': ('product__name', 'variation__value', 'order__code'),
        '-product': ('-product__name', '-variation__value', '-order__code'),
        'seat': ('seat__sorting_rank', 'seat__guid'),
        '-seat': ('-seat__sorting_rank', '-seat__guid'),
        'date': ('subevent__date_from', 'subevent__id', 'order__code'),
        '-date': ('-subevent__date_from', 'subevent__id', '-order__code'),
        'name': {
            '_order': F('display_name').asc(nulls_first=True),
            'display_name': Coalesce('attendee_name_cached', 'addon_to__attendee_name_cached'),
        },
        '-name': {
            '_order': F('display_name').desc(nulls_last=True),
            'display_name': Coalesce('attendee_name_cached', 'addon_to__attendee_name_cached'),
        },
    }

    user = forms.CharField(
        label=_('Search attendee…'),
        widget=forms.TextInput(attrs={'placeholder': _('Search attendee…'), 'autofocus': 'autofocus'}),
        required=False,
    )
    status = forms.ChoiceField(
        label=_('Check-in status'),
        choices=(
            ('', _('All attendees')),
            ('3', pgettext_lazy('checkin state', 'Checked in but left')),
            ('2', pgettext_lazy('checkin state', 'Present')),
            ('1', _('Checked in')),
            ('0', _('Not checked in')),
        ),
        required=False,
    )
    product = forms.ModelChoiceField(
        label=_('Products'),
        queryset=Product.objects.none(),
        required=False,
        empty_label=_('All products'),
        widget=searchable_product_select(),
    )

    def __init__(self, *args, **kwargs):
        self.event = kwargs.pop('event')
        self.list = kwargs.pop('list')
        super().__init__(*args, **kwargs)
        if self.list.all_products:
            self.fields['product'].queryset = self.event.products.all()
        else:
            self.fields['product'].queryset = self.list.limit_products.all()

    def filter_qs(self, qs):
        fdata = self.cleaned_data

        if fdata.get('user'):
            u = fdata.get('user')
            qs = qs.filter(
                Q(order__code__istartswith=u)
                | Q(secret__istartswith=u)
                | Q(pseudonymization_id__istartswith=u)
                | Q(order__email__icontains=u)
                | Q(attendee_name_cached__icontains=u)
                | Q(attendee_email__icontains=u)
                | Q(voucher__code__istartswith=u)
                | Q(order__invoice_address__name_cached__icontains=u)
                | Q(order__invoice_address__company__icontains=u)
            )

        if fdata.get('status'):
            s = fdata.get('status')
            if s == '1':
                qs = qs.filter(last_entry__isnull=False)
            elif s == '2':
                qs = qs.filter(last_entry__isnull=False).filter(
                    Q(last_exit__isnull=True) | Q(last_exit__lt=F('last_entry'))
                )
            elif s == '3':
                qs = qs.filter(last_entry__isnull=False).filter(
                    Q(last_exit__isnull=False) & Q(last_exit__gte=F('last_entry'))
                )
            elif s == '0':
                qs = qs.filter(last_entry__isnull=True)

        if fdata.get('ordering'):
            ob = self.orders[fdata.get('ordering')]
            if isinstance(ob, dict):
                ob = dict(ob)
                o = ob.pop('_order')
                qs = qs.annotate(**ob).order_by(o)
            elif isinstance(ob, (list, tuple)):
                qs = qs.order_by(*ob)
            else:
                qs = qs.order_by(ob)

        if fdata.get('product'):
            qs = qs.filter(product=fdata.get('product'))

        return qs


class UserFilterForm(FilterForm):
    orders = {
        'fullname': 'fullname',
        'email': 'email',
        'active': 'is_active',
        'verified': 'is_email_verified',
        'admin': 'is_staff',
        'spam': 'is_spam',
        'date_joined': 'date_joined',
        'last_login': 'last_login',
    }
    status = forms.ChoiceField(
        label=_('Status'),
        choices=(
            ('', _('All statuses')),
            ('active', _('Active')),
            ('inactive', _('Inactive')),
        ),
        required=False,
    )
    superuser = forms.ChoiceField(
        label=_('Administrator'),
        choices=(
            ('', _('All admin statuses')),
            ('yes', _('Administrator')),
            ('no', _('No administrator')),
        ),
        required=False,
    )
    verified = forms.ChoiceField(
        label=_('Verified'),
        choices=(
            ('', _('All verification statuses')),
            ('yes', _('Verified')),
            ('no', _('Unverified')),
        ),
        required=False,
    )
    spam = forms.ChoiceField(
        label=_('Spam'),
        choices=(
            ('', _('All spam statuses')),
            ('yes', _('Spam')),
            ('no', _('Not spam')),
        ),
        required=False,
    )
    query = forms.CharField(
        label=_('Search query'),
        widget=forms.TextInput(attrs={'placeholder': _('Search query'), 'autofocus': 'autofocus'}),
        required=False,
    )

    def filter_qs(self, qs):
        fdata = self.cleaned_data

        if fdata.get('status') == 'active':
            qs = qs.filter(is_active=True)
        elif fdata.get('status') == 'inactive':
            qs = qs.filter(is_active=False)

        if fdata.get('superuser') == 'yes':
            qs = qs.filter(is_staff=True)
        elif fdata.get('superuser') == 'no':
            qs = qs.filter(is_staff=False)

        if fdata.get('verified') == 'yes':
            qs = qs.filter(is_email_verified=True)
        elif fdata.get('verified') == 'no':
            qs = qs.filter(is_email_verified=False)

        if fdata.get('spam') == 'yes':
            qs = qs.filter(is_spam=True)
        elif fdata.get('spam') == 'no':
            qs = qs.filter(is_spam=False)

        if fdata.get('query'):
            query = fdata.get('query')
            qs = qs.filter(
                Q(email__icontains=query)
                | Q(profile__contact_email__icontains=query)
                | Q(fullname__icontains=query)
                | Q(profile__display_name__icontains=query)
                | Q(wikimedia_username__icontains=query)
                | Q(nick__icontains=query)
            )

        if fdata.get('ordering'):
            ordering = self.get_order_by()
            if 'admin_list_email' in qs.query.annotations:
                if ordering == 'email':
                    ordering = 'admin_list_email'
                elif ordering == '-email':
                    ordering = '-admin_list_email'
                elif ordering == 'fullname':
                    ordering = 'admin_list_fullname'
                elif ordering == '-fullname':
                    ordering = '-admin_list_fullname'
            if ordering == 'last_login':
                qs = qs.annotate(admin_last_accessed=Coalesce('last_login', 'date_joined')).order_by(
                    F('admin_last_accessed').asc(nulls_last=True), '-pk'
                )
            elif ordering == '-last_login':
                qs = qs.annotate(admin_last_accessed=Coalesce('last_login', 'date_joined')).order_by(
                    F('admin_last_accessed').desc(nulls_last=True), '-pk'
                )
            elif ordering in ('date_joined', '-date_joined'):
                qs = qs.order_by(ordering, '-pk')
            else:
                qs = qs.order_by(ordering)

        return qs


class VoucherFilterForm(FilterForm):
    orders = {
        'code': 'code',
        '-code': '-code',
        'redeemed': 'redeemed',
        '-redeemed': '-redeemed',
        'valid_until': 'valid_until',
        '-valid_until': '-valid_until',
        'tag': 'tag',
        '-tag': '-tag',
        'product': (
            'seat__sorting_rank',
            'product__category__position',
            'product__category',
            'product__position',
            'product__variation__position',
            'quota__name',
        ),
        'subevent': 'subevent__date_from',
        '-subevent': '-subevent__date_from',
        '-product': (
            '-seat__sorting_rank',
            '-product__category__position',
            '-product__category',
            '-product__position',
            '-product__variation__position',
            '-quota__name',
        ),
    }
    status = forms.ChoiceField(
        label=_('Status'),
        choices=(
            ('', _('All')),
            ('v', _('Valid')),
            ('u', _('Unredeemed')),
            ('r', _('Redeemed at least once')),
            ('f', _('Fully redeemed')),
            ('e', _('Expired')),
            ('c', _('Redeemed and checked in with ticket')),
        ),
        required=False,
    )
    qm = forms.ChoiceField(
        label=_('Quota handling'),
        choices=(
            ('', _('All')),
            ('b', _('Reserve ticket from quota')),
            ('i', _('Allow to ignore quota')),
        ),
        required=False,
    )
    tag = forms.CharField(
        label=_('Filter by tag'),
        widget=forms.TextInput(
            attrs={
                'placeholder': _('Filter by tag'),
            }
        ),
        required=False,
    )
    search = forms.CharField(
        label=_('Search voucher'),
        widget=forms.TextInput(attrs={'placeholder': _('Search voucher'), 'autofocus': 'autofocus'}),
        required=False,
    )
    subevent = forms.ModelChoiceField(
        label=pgettext_lazy('subevent', 'Date'),
        queryset=SubEvent.objects.none(),
        required=False,
        empty_label=pgettext_lazy('subevent', 'All dates'),
    )
    productvar = forms.ChoiceField(label=_('Product'), required=False, widget=searchable_product_select())

    def __init__(self, *args, **kwargs):
        self.event = kwargs.pop('event')
        super().__init__(*args, **kwargs)

        if self.event.has_subevents:
            self.fields['subevent'].queryset = self.event.subevents.all()
            self.fields['subevent'].widget = Select2(
                attrs={
                    'data-model-select2': 'event',
                    'data-select2-url': reverse(
                        'control:event.subevents.select2',
                        kwargs={
                            'event': self.event.slug,
                            'organizer': self.event.organizer.slug,
                        },
                    ),
                    'data-placeholder': pgettext_lazy('subevent', 'All dates'),
                }
            )
            self.fields['subevent'].widget.choices = self.fields['subevent'].choices
        elif 'subevent':
            del self.fields['subevent']

        choices = [('', _('All products'))]
        for i in self.event.products.prefetch_related('variations').all():
            variations = list(i.variations.all())
            if variations:
                choices.append((str(i.pk), _('{product} – Any variation').format(product=i.name)))
                for v in variations:
                    choices.append(('%d-%d' % (i.pk, v.pk), '%s – %s' % (i.name, v.value)))
            else:
                choices.append((str(i.pk), i.name))
        for q in self.event.quotas.all():
            choices.append(('q-%d' % q.pk, _('Any product in quota "{quota}"').format(quota=q)))
        self.fields['productvar'].choices = choices

    def filter_qs(self, qs):
        fdata = self.cleaned_data

        if fdata.get('search'):
            s = fdata.get('search').strip()
            qs = qs.filter(Q(code__icontains=s) | Q(tag__icontains=s) | Q(comment__icontains=s))

        if fdata.get('tag'):
            s = fdata.get('tag').strip()
            if s == '<>':
                qs = qs.filter(Q(tag__isnull=True) | Q(tag=''))
            elif s[0] == '"' and s[-1] == '"':
                qs = qs.filter(tag__iexact=s[1:-1])
            else:
                qs = qs.filter(tag__icontains=s)

        if fdata.get('qm'):
            s = fdata.get('qm')
            if s == 'b':
                qs = qs.filter(block_quota=True)
            elif s == 'i':
                qs = qs.filter(allow_ignore_quota=True)

        if fdata.get('status'):
            s = fdata.get('status')
            if s == 'v':
                qs = qs.filter(Q(valid_until__isnull=True) | Q(valid_until__gt=now())).filter(
                    redeemed__lt=F('max_usages')
                )
            elif s == 'r':
                qs = qs.filter(redeemed__gt=0)
            elif s == 'u':
                qs = qs.filter(redeemed=0)
            elif s == 'f':
                qs = qs.filter(redeemed__gte=F('max_usages'))
            elif s == 'e':
                qs = qs.filter(Q(valid_until__isnull=False) & Q(valid_until__lt=now())).filter(redeemed=0)
            elif s == 'c':
                checkins = Checkin.objects.filter(position__voucher=OuterRef('pk'))
                qs = qs.annotate(has_checkin=Exists(checkins)).filter(redeemed__gt=0, has_checkin=True)

        if fdata.get('productvar'):
            if fdata.get('productvar').startswith('q-'):
                qs = qs.filter(quota_id=fdata.get('productvar').split('-')[1])
            elif '-' in fdata.get('productvar'):
                product_id, variation_id = fdata.get('productvar').split('-', 1)
                qs = qs.filter(
                    Q(product_id=product_id, variation_id=variation_id)
                    | Q(limit_variations__pk=variation_id)
                    | (
                        Q(limit_products__pk=product_id)
                        & ~Exists(
                            Voucher.objects.filter(
                                pk=OuterRef('pk'),
                                limit_variations__product_id=product_id,
                            )
                        )
                    )
                )
            else:
                product_id = fdata.get('productvar')
                qs = qs.filter(
                    Q(product_id=product_id)
                    | Q(limit_products__pk=product_id)
                    | Q(limit_variations__product_id=product_id)
                )

        if fdata.get('subevent'):
            qs = qs.filter(subevent_id=fdata.get('subevent').pk)

        if fdata.get('ordering'):
            ob = self.orders[fdata.get('ordering')]
            if isinstance(ob, dict):
                ob = dict(ob)
                o = ob.pop('_order')
                qs = qs.annotate(**ob).order_by(o)
            elif isinstance(ob, (list, tuple)):
                qs = qs.order_by(*ob)
            else:
                qs = qs.order_by(ob)

        return qs


class RefundFilterForm(FilterForm):
    orders = {
        'provider': 'provider',
        'state': 'state',
        'order': 'order__code',
        'source': 'source',
        'amount': 'amount',
        'created': 'created',
    }

    provider = forms.ChoiceField(
        label=_('Payment provider'),
        choices=[
            ('', _('All payment providers')),
        ],
        required=False,
    )
    status = forms.ChoiceField(
        label=_('Refund status'),
        choices=(
            ('', _('All open refunds')),
            ('all', _('All refunds')),
        )
        + OrderRefund.REFUND_STATES,
        required=False,
    )

    def __init__(self, *args, **kwargs):
        self.event = kwargs.pop('event')
        super().__init__(*args, **kwargs)
        self.fields['provider'].choices += [(k, v.verbose_name) for k, v in self.event.get_payment_providers().items()]

    def filter_qs(self, qs):
        fdata = self.cleaned_data
        qs = super().filter_qs(qs)

        if fdata.get('provider'):
            qs = qs.filter(provider=fdata.get('provider'))

        if fdata.get('status'):
            if fdata.get('status') != 'all':
                qs = qs.filter(state=fdata.get('status'))
        else:
            qs = qs.filter(
                state__in=[
                    OrderRefund.REFUND_STATE_CREATED,
                    OrderRefund.REFUND_STATE_TRANSIT,
                    OrderRefund.REFUND_STATE_EXTERNAL,
                ]
            )

        if fdata.get('ordering'):
            qs = qs.order_by(self.get_order_by())
        else:
            qs = qs.order_by('-created')
        return qs


class OverviewFilterForm(FilterForm):
    subevent = forms.ModelChoiceField(
        label=pgettext_lazy('subevent', 'Date'),
        queryset=SubEvent.objects.none(),
        required=False,
        empty_label=pgettext_lazy('subevent', 'All dates'),
    )
    date_axis = forms.ChoiceField(
        label=_('Filter by'),
        choices=(
            ('', _('All products')),
            ('order_date', _('Order date')),
            ('last_payment_date', _('Date of last successful payment')),
        ),
        required=False,
    )
    date_from = forms.DateField(
        label=_('Start date'),
        required=False,
    )
    date_until = forms.DateField(
        label=_('End date'),
        required=False,
    )
    browser_timezone = forms.CharField(
        widget=forms.HiddenInput(attrs={'class': 'browser-timezone-field'}),
        required=False,
        initial='UTC',
        label=_('Timezone'),
    )

    def __init__(self, *args, **kwargs):
        self.event = kwargs.pop('event')
        super().__init__(*args, **kwargs)

        if self.event.has_subevents:
            self.fields['subevent'].queryset = self.event.subevents.all()
            self.fields['subevent'].widget = Select2(
                attrs={
                    'data-model-select2': 'event',
                    'data-select2-url': reverse(
                        'control:event.subevents.select2',
                        kwargs={
                            'event': self.event.slug,
                            'organizer': self.event.organizer.slug,
                        },
                    ),
                    'data-placeholder': pgettext_lazy('subevent', 'All dates'),
                }
            )
            self.fields['subevent'].widget.choices = self.fields['subevent'].choices
        elif 'subevent':
            del self.fields['subevent']

        for field_name, placeholder in (
            ('date_from', _('Start date')),
            ('date_until', _('End date')),
        ):
            self.fields[field_name].widget = DatePickerWidget(
                attrs={
                    'autocomplete': 'off',
                }
            )
            self.fields[field_name].widget.attrs['placeholder'] = placeholder


class TaskFilterForm(forms.Form):
    name = forms.CharField(
        label=_('Task name'),
        required=False,
        widget=forms.TextInput(attrs={'placeholder': _('Search task name')}),
    )
    status = forms.ChoiceField(
        label=_('Status'),
        choices=[
            ('', _('All')),
            ('enabled', _('Enabled')),
            ('disabled', _('Disabled')),
        ],
        required=False,
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

    def filter_qs(self, qs):
        fdata = self.cleaned_data

        if fdata.get('name'):
            qs = qs.filter(name__icontains=fdata.get('name'))

        if fdata.get('status') == 'enabled':
            qs = qs.filter(enabled=True)
        elif fdata.get('status') == 'disabled':
            qs = qs.filter(enabled=False)

        return qs


class AdminOrderFilterForm(forms.Form):
    query = forms.CharField(
        label=_('Search for…'),
        required=False,
        widget=forms.TextInput(attrs={'placeholder': _('Order code or email')}),
    )

    status = forms.ChoiceField(
        label=_('Status'),
        required=False,
        choices=(
            ('', _('All statuses')),
            (Order.STATUS_PENDING, _('Pending')),
            (Order.STATUS_PAID, _('Paid')),
            (Order.STATUS_EXPIRED, _('Expired')),
            (Order.STATUS_CANCELED, _('Canceled')),
        ),
    )

    def filter_qs(self, qs):
        fdata = self.cleaned_data

        if fdata.get('query'):
            q = fdata['query'].strip()
            if q:
                qs = qs.filter(
                    Q(code__icontains=Order.normalize_code(q))
                    | Q(email__icontains=q)
                )

        if fdata.get('status'):
            qs = qs.filter(status=fdata['status'])

        return qs
