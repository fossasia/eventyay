import hashlib
import ipaddress

from django import forms
from django.conf import settings
from django.contrib.auth.password_validation import (
    password_validators_help_texts,
    validate_password,
)
from django.utils.functional import cached_property
from django.utils.translation import gettext_lazy as _

from eventyay.base.auth import SPAM_ACCOUNT_ERROR
from eventyay.base.models import User
from eventyay.base.services.turnstile import (
    TurnstileValidationMixin,
    record_failed_login_attempt,
    reset_failed_login_attempts,
)
from eventyay.helpers.dicts import move_to_end
from eventyay.helpers.http import get_client_ip


PASSWORD_COMPLEXITY_ERROR = _('Password must be at least 8 characters and include a letter, a number, and a special character.')


def validate_password_complexity(password):
    """
    Validate password complexity with explicit checks
    Requirements:
    - At least 8 characters
    - Contains at least one letter, one digit, and one special character
    """
    if not isinstance(password, str) or not password:
        raise forms.ValidationError(PASSWORD_COMPLEXITY_ERROR, code='password_complexity')

    has_letter = any(ch.isalpha() for ch in password)
    has_digit = any(ch.isdigit() for ch in password)
    has_special = any(not ch.isalnum() for ch in password)
    if len(password) < 8 or not (has_letter and has_digit and has_special):
        raise forms.ValidationError(PASSWORD_COMPLEXITY_ERROR, code='password_complexity')


class LoginForm(TurnstileValidationMixin, forms.Form):
    """
    Base class for authenticating users. Extend this to get a form that accepts
    username/password logins.
    """

    turnstile_action = 'login'
    keep_logged_in = forms.BooleanField(label=_('Keep me logged in'), required=False)

    error_messages = {
        'invalid_login': _('This combination of credentials is not known to our system.'),
        'rate_limit': _('For security reasons, please wait 5 minutes before you try again.'),
        'inactive': _('This account is inactive.'),
        'spam': SPAM_ACCOUNT_ERROR,
    }

    def __init__(self, backend, request=None, *args, **kwargs):
        """
        The 'request' parameter is set for custom auth use by subclasses.
        The form data comes in via the standard 'data' kwarg.
        """
        self.request = request
        self.user_cache = None
        self.backend = backend
        super().__init__(*args, **kwargs)
        if backend is None:
            return
        for k, f in backend.login_form_fields.items():
            self.fields[k] = f

        # Authentication backends which use urls cannot have long sessions.
        if not settings.EVENTYAY_LONG_SESSIONS or backend.url:
            self.fields.pop('keep_logged_in', None)
        else:
            move_to_end(self.fields, 'keep_logged_in')

    @cached_property
    def ratelimit_key(self):
        if not settings.HAS_REDIS:
            return None
        client_ip = get_client_ip(self.request)
        if not client_ip:
            return None
        try:
            client_ip = ipaddress.ip_address(client_ip)
        except ValueError:
            # Web server not set up correctly
            return None
        if client_ip.is_private:
            # This is the private IP of the server, web server not set up correctly
            return None
        return f'pretix_login_{hashlib.sha1(str(client_ip).encode()).hexdigest()}'

    def clean(self):
        self.clean_turnstile()
        if all(k in self.cleaned_data for k, f in self.fields.items() if f.required):
            if self.ratelimit_key:
                from django_redis import get_redis_connection

                rc = get_redis_connection('redis')
                cnt = rc.get(self.ratelimit_key)
                if cnt and int(cnt) > 10:
                    raise forms.ValidationError(self.error_messages['rate_limit'], code='rate_limit')
            self.user_cache = self.backend.form_authenticate(self.request, self.cleaned_data)
            if self.user_cache is None:
                if self.ratelimit_key:
                    rc.incr(self.ratelimit_key)
                    rc.expire(self.ratelimit_key, 300)
                record_failed_login_attempt(self.request)
                raise forms.ValidationError(self.error_messages['invalid_login'], code='invalid_login')
            else:
                self.confirm_login_allowed(self.user_cache)
                reset_failed_login_attempts(self.request)

        return self.cleaned_data

    def confirm_login_allowed(self, user: User):
        """
        Controls whether the given User may log in. This is a policy setting,
        independent of end-user authentication. This default behavior is to
        allow login by active users, and reject login by inactive users.

        If the given user cannot log in, this method should raise a
        ``forms.ValidationError``.

        If the given user may log in, this method should return None.
        """
        if not user.is_active:
            raise forms.ValidationError(
                self.error_messages['inactive'],
                code='inactive',
            )
        if user.is_spam:
            raise forms.ValidationError(
                self.error_messages['spam'],
                code='spam',
            )

    def get_user(self):
        return self.user_cache


class RegistrationForm(TurnstileValidationMixin, forms.Form):
    turnstile_action = 'registration'
    error_messages = {
        'duplicate_email': _('You already registered with that email address, please use the login form.'),
        'pw_mismatch': _('Please enter the same password twice'),
    }
    email = forms.EmailField(label=_('Email address'), required=True)
    password = forms.CharField(
        label=_('Password'),
        widget=forms.PasswordInput(
            attrs={
                'autocomplete': 'new-password'  # see https://bugs.chromium.org/p/chromium/issues/detail?id=370363#c7
            }
        ),
        required=True,
    )
    password_repeat = forms.CharField(
        label=_('Repeat password'),
        widget=forms.PasswordInput(
            attrs={
                'autocomplete': 'new-password'  # see https://bugs.chromium.org/p/chromium/issues/detail?id=370363#c7
            }
        ),
        required=True,
    )
    keep_logged_in = forms.BooleanField(label=_('Keep me logged in'), required=False)

    def __init__(self, *args, request=None, **kwargs):
        self.request = request
        super().__init__(*args, **kwargs)
        if not settings.EVENTYAY_LONG_SESSIONS:
            self.fields.pop('keep_logged_in', None)

    def clean(self):
        self.clean_turnstile()
        password1 = self.cleaned_data.get('password', '')
        password2 = self.cleaned_data.get('password_repeat')

        if password1 and password1 != password2:
            raise forms.ValidationError(
                {
                    'password_repeat': self.error_messages['pw_mismatch'],
                },
                code='pw_mismatch',
            )
        return self.cleaned_data

    def clean_password(self):
        password1 = self.cleaned_data.get('password', '')
        user = User(email=self.cleaned_data.get('email'))
        validate_password_complexity(password1)
        if validate_password(password1, user=user) is not None:
            raise forms.ValidationError(_(password_validators_help_texts()), code='pw_invalid')
        return password1

    def clean_email(self):
        email = self.cleaned_data['email']
        if User.objects.filter(email__iexact=email).exists():
            raise forms.ValidationError(self.error_messages['duplicate_email'], code='duplicate_email')
        return email


class PasswordRecoverForm(forms.Form):
    error_messages = {
        'pw_mismatch': _('Please enter the same password twice'),
    }
    password = forms.CharField(label=_('Password'), widget=forms.PasswordInput, required=True)
    password_repeat = forms.CharField(label=_('Repeat password'), widget=forms.PasswordInput)

    def __init__(self, user_id=None, *args, **kwargs):
        self.user_id = user_id
        super().__init__(*args, **kwargs)

    def clean(self):
        password1 = self.cleaned_data.get('password', '')
        password2 = self.cleaned_data.get('password_repeat')

        if password1 and password1 != password2:
            raise forms.ValidationError(
                {
                    'password_repeat': self.error_messages['pw_mismatch'],
                },
                code='pw_mismatch',
            )

        return self.cleaned_data

    def clean_password(self):
        password1 = self.cleaned_data.get('password', '')
        try:
            user = User.objects.get(id=self.user_id)
        except (User.DoesNotExist, ValueError):
            user = None
        validate_password_complexity(password1)
        if validate_password(password1, user=user) is not None:
            raise forms.ValidationError(_(password_validators_help_texts()), code='pw_invalid')
        return password1


class PasswordForgotForm(TurnstileValidationMixin, forms.Form):
    turnstile_action = 'password_reset'
    email = forms.EmailField(
        label=_('E-mail'),
    )

    def __init__(self, *args, request=None, **kwargs):
        if 'event' in kwargs:
            # Backwards compatibility
            del kwargs['event']
        self.request = request
        super().__init__(*args, **kwargs)

    def clean(self):
        self.clean_turnstile()
        return super().clean()

    def clean_email(self):
        return self.cleaned_data['email'].lower()


class ReauthForm(forms.Form):
    error_messages = {
        'invalid_login': _('This combination of credentials is not known to our system.'),
        # Email is disabled on this form, so when password is the only editable input, failure means wrong password.
        'invalid_password': _('The password you entered was invalid, please try again.'),
        'inactive': _('This account is inactive.'),
        'spam': SPAM_ACCOUNT_ERROR,
    }

    def __init__(self, backend, user, request=None, *args, **kwargs):
        """
        The 'request' parameter is set for custom auth use by subclasses.
        The form data comes in via the standard 'data' kwarg.
        """
        self.request = request
        self.user = user
        self.backend = backend
        self.backend.url = backend.authentication_url(self.request)
        super().__init__(*args, **kwargs)
        for k, f in backend.login_form_fields.items():
            self.fields[k] = f
        if 'email' in self.fields:
            self.fields['email'].disabled = True

    def clean(self):
        self.cleaned_data['email'] = self.user.email
        if not all(k in self.cleaned_data for k, f in self.fields.items() if f.required):
            return self.cleaned_data

        if str(self.data.get('webauthn', '')).strip():
            raise forms.ValidationError(self.error_messages['invalid_login'], code='invalid_login')
        user_cache = self.backend.form_authenticate(self.request, self.cleaned_data)
        if user_cache != self.user:
            has_only_password_input = (
                'password' in self.fields
                and not self.fields['password'].disabled
                and all(field.disabled for name, field in self.fields.items() if name != 'password')
            )
            code = 'invalid_password' if has_only_password_input else 'invalid_login'
            raise forms.ValidationError(self.error_messages[code], code=code)
        else:
            self.confirm_login_allowed(user_cache)

        return self.cleaned_data

    def confirm_login_allowed(self, user: User):
        if not user.is_active:
            raise forms.ValidationError(
                self.error_messages['inactive'],
                code='inactive',
            )
        if user.is_spam:
            raise forms.ValidationError(
                self.error_messages['spam'],
                code='spam',
            )
