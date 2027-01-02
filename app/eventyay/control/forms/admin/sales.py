from django import forms
from django.utils.translation import gettext_lazy as _

from eventyay.base.models import BillingInvoice


EVENT_STATUSES = (
    ('active', _('Active')),
    ('completed', _('Completed')),
    ('draft', _('Draft')),
)
INVOICE_STATUSES = (
    *BillingInvoice.MANUAL_STATUSES,
    (BillingInvoice.STATUS_EXPIRED, _('Expired')),
    (BillingInvoice.STATUS_CANCELED, _('Canceled')),
)


class SalesFilterForm(forms.Form):
    query = forms.CharField(label=_('Search'), required=False, max_length=255)
    status = forms.ChoiceField(label=_('Status'), required=False)

    def __init__(self, *args, statuses, placeholder, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['status'].choices = [('', _('All statuses')), *statuses]
        self.fields['query'].widget.attrs['placeholder'] = placeholder


class InvoiceStatusForm(forms.Form):
    status = forms.ChoiceField(choices=BillingInvoice.MANUAL_STATUSES)
    previous_status = forms.ChoiceField(choices=BillingInvoice.STATUS_CHOICES)
