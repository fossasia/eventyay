from allauth.account.forms import AddEmailForm
from django.core.exceptions import ValidationError

from eventyay.eventyay_common.services.email import EMAIL_UNAVAILABLE, is_email_claimed_elsewhere


class AddAccountEmailForm(AddEmailForm):
    def clean_email(self) -> str:
        email = super().clean_email()
        if is_email_claimed_elsewhere(email, self.user.pk):
            raise ValidationError(EMAIL_UNAVAILABLE, code='email_taken')
        return email
