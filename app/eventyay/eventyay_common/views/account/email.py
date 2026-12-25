from allauth.account.adapter import get_adapter
from allauth.account.forms import AddEmailForm
from allauth.account.views import EmailView
from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.db import IntegrityError, transaction
from django.shortcuts import redirect
from django.urls import reverse
from django.utils.translation import gettext_lazy as _

from eventyay.base.models import User
from eventyay.eventyay_common.adapter import is_email_claimed_by_other_user

from .common import AccountMenuMixIn


class AccountAddEmailForm(AddEmailForm):
    def clean_email(self) -> str:
        value = super().clean_email()
        assert self.user is not None
        if is_email_claimed_by_other_user(value, self.user.pk):
            raise get_adapter().validation_error('email_taken')
        return value


# Override allauth's EmailView to add our menu and customize the success URL.
# The removal of email addresses is still handled by allauth's internal flows.
class EmailAddressManagementView(LoginRequiredMixin, AccountMenuMixIn, EmailView):
    template_name = 'eventyay_common/account/email-management.html'
    form_class = AccountAddEmailForm

    def post(self, request, *args, **kwargs):
        if (
            any(
                key in request.POST
                for key in (
                    'action_primary',
                    'action_send',
                    'action_remove',
                )
            )
            and not request.POST.get('email')
        ):
            messages.error(request, _('Please select an email address first.'))
            return redirect(self.get_success_url())

        return super().post(request, *args, **kwargs)

    def _reject_claimed_email(self, request):
        email_address = self._get_email_address(request)
        if email_address and is_email_claimed_by_other_user(email_address.email, request.user.pk):
            messages.error(request, get_adapter(request).error_messages['email_taken'])
            return redirect(self.get_success_url())
        return None

    def _action_send(self, request, *args, **kwargs):
        return self._reject_claimed_email(request) or super()._action_send(request, *args, **kwargs)

    @transaction.atomic
    def _action_primary(self, request, *args, **kwargs):
        User.objects.select_for_update().only('pk').get(pk=request.user.pk)
        rejected = self._reject_claimed_email(request)
        if rejected is not None:
            return rejected
        try:
            with transaction.atomic():
                return super()._action_primary(request, *args, **kwargs)
        except IntegrityError:
            messages.error(request, get_adapter(request).error_messages['email_taken'])
            return redirect(self.get_success_url())

    def get_success_url(self):
        # Override the success URL to use our custom URL instead of allauth's default
        return reverse('eventyay_common:account.email')
