from django import forms
from django.contrib.auth.hashers import check_password
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils.translation import gettext_lazy as _

from eventyay.base.models import User
from eventyay.common.forms.fields import NewPasswordConfirmationField, NewPasswordField
from eventyay.common.text.phrases import phrases
from eventyay.eventyay_common.services.email import (
    EMAIL_UNAVAILABLE,
    is_email_claimed_elsewhere,
    is_email_conflict_error,
    lock_email,
)


class LoginInfoForm(forms.ModelForm):
    error_messages = {'pw_current_wrong': _('The current password you entered was not correct.')}

    old_password = forms.CharField(widget=forms.PasswordInput, label=_('Password (current)'), required=True)
    password = NewPasswordField(label=phrases.base.new_password, required=False)
    password_repeat = NewPasswordConfirmationField(
        label=phrases.base.password_repeat, required=False, confirm_with='password'
    )

    def clean_old_password(self):
        old_pw = self.cleaned_data.get('old_password')
        if not check_password(old_pw, self.user.password):
            raise forms.ValidationError(self.error_messages['pw_current_wrong'], code='pw_current_wrong')
        return old_pw

    @property
    def email_changed(self) -> bool:
        return (self.cleaned_data['email'] or '').lower() != (self.initial['email'] or '').lower()

    def clean_email(self) -> str | None:
        email = self.cleaned_data['email']
        if email and self.email_changed and is_email_claimed_elsewhere(email, self.user.pk):
            raise ValidationError(EMAIL_UNAVAILABLE, code='email_taken')
        return email

    def clean(self):
        data = super().clean()
        password = self.cleaned_data.get('password')
        if password and password != self.cleaned_data.get('password_repeat'):
            self.add_error('password_repeat', ValidationError(phrases.base.passwords_differ))
        return data

    def __init__(self, user, *args, **kwargs):
        self.user = user
        kwargs['instance'] = user
        super().__init__(*args, **kwargs)

    def save(self) -> bool:
        email = self.cleaned_data['email']
        try:
            with transaction.atomic():
                if self.email_changed and email:
                    lock_email(email)
                # A password-only save must not restore an address changed by another request.
                self.user.refresh_from_db(from_queryset=User.objects.select_for_update())
                if self.email_changed:
                    if email and is_email_claimed_elsewhere(email, self.user.pk):
                        self.add_error('email', ValidationError(EMAIL_UNAVAILABLE, code='email_taken'))
                        return False
                    self.user.email = email
                    self.user.save(update_fields=['email'])
                if password := self.cleaned_data.get('password'):
                    self.user.change_password(password)
                return True
        except IntegrityError as exc:
            if not is_email_conflict_error(exc):
                raise
            self.user.refresh_from_db()
            self.add_error('email', ValidationError(EMAIL_UNAVAILABLE, code='email_taken'))
            return False

    class Meta:
        model = User
        fields = ('email',)
