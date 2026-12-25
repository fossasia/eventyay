from allauth.account.forms import AddEmailForm, SignupForm
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import HttpRequest, HttpResponse

from eventyay.base.models import User
from eventyay.eventyay_common.services.email import EMAIL_UNAVAILABLE, is_email_claimed_elsewhere, lock_email


class AddAccountEmailForm(AddEmailForm):
    def clean_email(self) -> str:
        email = super().clean_email()
        if is_email_claimed_elsewhere(email, self.user.pk):
            raise ValidationError(EMAIL_UNAVAILABLE, code='email_taken')
        return email


class AccountSignupForm(SignupForm):
    def try_save(self, request: HttpRequest) -> tuple[User | None, HttpResponse | None]:
        email = self.cleaned_data.get('email')
        if email and not self.account_already_exists:
            with transaction.atomic():
                lock_email(email)
                self.account_already_exists = is_email_claimed_elsewhere(email, None)
                if not self.account_already_exists:
                    return super().try_save(request)

        # Let allauth send any existing-account notification after releasing the lock.
        return super().try_save(request)
