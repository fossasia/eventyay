from allauth.account.views import EmailView
from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.db import IntegrityError, transaction
from django.http import HttpResponse
from django.shortcuts import redirect
from django.urls import reverse
from django.utils.translation import gettext_lazy as _

from eventyay.base.models import User
from eventyay.eventyay_common.forms.email import AddAccountEmailForm, EmailAlreadyClaimed
from eventyay.eventyay_common.services.email import (
    EMAIL_UNAVAILABLE,
    is_email_claimed_elsewhere,
    is_email_conflict_error,
    lock_email,
)

from .common import AccountMenuMixIn


# Override allauth's EmailView to add our menu and customize the success URL.
# The removal of email addresses is still handled by allauth's internal flows.
class EmailAddressManagementView(LoginRequiredMixin, AccountMenuMixIn, EmailView):
    template_name = 'eventyay_common/account/email-management.html'
    form_class = AddAccountEmailForm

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

    def form_valid(self, form: AddAccountEmailForm) -> HttpResponse:
        try:
            return super().form_valid(form)
        except EmailAlreadyClaimed as exc:
            form.add_error('email', exc)
            return self.form_invalid(form)

    def _action_send(self, request, *args, **kwargs):
        address = self._get_email_address(request)
        if address is None:
            return None
        if is_email_claimed_elsewhere(address.email, address.user_id):
            messages.error(request, EMAIL_UNAVAILABLE)
            return redirect(self.get_success_url())
        return super()._action_send(request, *args, **kwargs)

    def _action_primary(self, request, *args, **kwargs):
        address = self._get_email_address(request)
        if address is None:
            return None
        try:
            with transaction.atomic():
                lock_email(address.email)
                User.objects.select_for_update().only('pk').get(pk=request.user.pk)
                if not is_email_claimed_elsewhere(address.email, address.user_id):
                    return super()._action_primary(request, *args, **kwargs)
        except IntegrityError as exc:
            if not is_email_conflict_error(exc):
                raise
            # Allauth also changed the in-memory user before the failed save.
            request.user.refresh_from_db()

        messages.error(request, EMAIL_UNAVAILABLE)
        return redirect(self.get_success_url())

    def get_success_url(self):
        # Override the success URL to use our custom URL instead of allauth's default
        return reverse('eventyay_common:account.email')
