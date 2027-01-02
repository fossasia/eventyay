from __future__ import annotations

from functools import cached_property
from typing import Literal, TypedDict

from allauth.account import app_settings as allauth_settings
from allauth.account.stages import EmailVerificationStage, LoginStageController
from allauth.account.views import ConfirmEmailView as _ConfirmEmailView
from allauth.account.views import SignupView as _SignupView
from django import forms
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.password_validation import (
    MinimumLengthValidator,
    NumericPasswordValidator,
    UserAttributeSimilarityValidator,
    get_default_password_validators,
)
from django.shortcuts import redirect
from django.urls import reverse
from django.utils.html import conditional_escape, format_html
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.safestring import mark_safe
from django.utils.translation import gettext as _

from eventyay.base.auth import SPAM_ACCOUNT_ERROR
from eventyay.base.models import User
from eventyay.base.models.page import Page
from eventyay.base.services.turnstile import (
    TURNSTILE_ERROR_MESSAGE,
    TURNSTILE_FAILED_MESSAGE,
    TURNSTILE_MISCONFIGURED_MESSAGE,
    get_turnstile_settings,
    is_turnstile_enabled_for_action,
    verify_turnstile_token,
)
from eventyay.common.consts import KEY_SIGNUP_KEEP_LOGGED_IN, KEY_SOCIAL_KEEP_LOGGED_IN
from eventyay.eventyay_common.views.auth import process_login, set_cookie_after_logged_in
from eventyay.helpers.http import get_client_ip


class SignupConfirmationForm(forms.Form):
    confirmation_pages_accepted = forms.BooleanField(required=False)

    def __init__(self, *args, has_required_pages: bool = False, **kwargs):
        super().__init__(*args, **kwargs)
        self.has_required_pages = has_required_pages

    def clean(self):
        cleaned_data = super().clean()
        if self.has_required_pages and not cleaned_data.get('confirmation_pages_accepted'):
            raise forms.ValidationError(_('You must agree with the required pages before creating an account.'))
        return cleaned_data


class ConfirmEmailView(_ConfirmEmailView):
    """Custom email confirmation view that separates HTML from translatable strings."""

    # Explicitly use the Jinja template override located in jinja-templates/account/
    template_name = 'account/email_confirm.jinja'

    def post(self, *args, **kwargs):
        self.object = verification = self.get_object()
        email_address = verification.confirm(self.request)
        if not email_address:
            return self.respond(False)
        response = self.login_after_confirmation(email_address)
        if response:
            return response
        self.logout_other_user(self.object)
        return self.respond(True)

    def login_after_confirmation(self, email_address):
        """Sign in the user who signed up in this browser, through the same flow as the login form.

        allauth's own login on confirmation skips ``process_login``, so it would not ask for a
        required second factor, set the ``sso_token`` cookie or reject suspended accounts.
        Like allauth, this only signs in when the pending signup in this session belongs to the
        confirmed address, so a confirmation link opened in another browser never signs anyone in.
        """
        request = self.request
        stage = LoginStageController.enter(request, EmailVerificationStage.key)
        if (
            not allauth_settings.LOGIN_ON_EMAIL_CONFIRMATION
            or request.user.is_authenticated
            or not stage
            or not stage.login.user
            or stage.login.user.pk != email_address.user_id
        ):
            if stage:
                stage.abort()
            return None
        next_url = stage.login.redirect_url
        # The pending signup has done its job; clear it so it cannot be resumed.
        stage.abort()
        # Fetch the user again: the copy stored at signup may be out of date.
        user = User.objects.filter(pk=email_address.user_id).first()
        if user is None or not user.is_active:
            return None
        keep_logged_in = bool(request.session.pop(KEY_SIGNUP_KEEP_LOGGED_IN, False))
        # Values left by an abandoned social login in this session must not decide where a
        # new signup lands or how long its session lasts, whatever happens next.
        request.session.pop('socialauth_next_url', None)
        request.session.pop('oauth2_params', None)
        request.session.pop(KEY_SOCIAL_KEEP_LOGGED_IN, None)
        if user.is_spam:
            messages.error(request, SPAM_ACCOUNT_ERROR)
            return redirect('auth.login')
        if not (next_url and url_has_allowed_host_and_scheme(next_url, allowed_hosts=None)):
            next_url = ''
        response = process_login(request, user, keep_logged_in, next_url=next_url)
        return set_cookie_after_logged_in(request, response)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)

        # Build message components separately for better translation
        if context.get('confirmation'):
            confirmation = context['confirmation']
            email = confirmation.email_address.email
            user_display = confirmation.email_address.user.get_full_name() or confirmation.email_address.user.email

            # Store components separately for the template
            context['confirmation_email'] = email
            context['confirmation_user'] = user_display
            email_link = format_html('<a href="mailto:{0}">{0}</a>', email)
            context['confirmation_message'] = mark_safe(
                _('Please confirm that %(email)s is an email address for user %(user)s.')
                % {'email': email_link, 'user': conditional_escape(user_display)}
            )
            context['already_confirmed_message'] = _(
                'Unable to confirm %(email)s because it is already confirmed by a different account.'
            ) % {'email': email}

        email_url = reverse('eventyay_common:account.email')
        context['email_url'] = email_url

        # Build invalid/expired link message without embedding HTML in translatable strings
        if not context.get('confirmation'):
            action_text = _('issue a new email confirmation request')
            link_html = f'<a href="{email_url}">{action_text}</a>'
            message = _(
                'This email confirmation link expired or is invalid. Please %(email_action_link)s.'
            ) % {'email_action_link': link_html}
            context['invalid_confirmation_message'] = mark_safe(message)

        return context


PasswordRuleKey = Literal['similarity', 'min_length', 'numeric']


class SignupPasswordRule(TypedDict):
    key: PasswordRuleKey | None
    help_text: str
    min_length: int | None
    max_similarity: float | None
    user_attributes: tuple[str, ...] | None


def get_signup_password_rules() -> tuple[SignupPasswordRule, ...]:
    rules: list[SignupPasswordRule] = []
    for validator in get_default_password_validators():
        key: PasswordRuleKey | None = None
        min_length: int | None = None
        max_similarity: float | None = None
        user_attributes: tuple[str, ...] | None = None

        if type(validator) is UserAttributeSimilarityValidator:
            key = 'similarity'
            max_similarity = validator.max_similarity
            user_attributes = tuple(validator.user_attributes)
        elif type(validator) is MinimumLengthValidator:
            key = 'min_length'
            min_length = validator.min_length
        elif type(validator) is NumericPasswordValidator:
            key = 'numeric'

        rules.append(
            SignupPasswordRule(
                key=key,
                help_text=validator.get_help_text(),
                min_length=min_length,
                max_similarity=max_similarity,
                user_attributes=user_attributes,
            )
        )
    return tuple(rules)


# Override to provide additional context for the signup page, such as pages that require confirmation.
class SignupView(_SignupView):
    # Explicitly use the Jinja template override located in jinja-templates/account/
    template_name = 'account/signup.jinja'

    @cached_property
    def confirmation_pages(self) -> tuple[Page, ...]:
        return tuple(Page.objects.filter(confirmation_required=True))

    def form_valid(self, form):
        has_required_pages = bool(self.confirmation_pages)
        confirmation_form = SignupConfirmationForm(self.request.POST, has_required_pages=has_required_pages)
        if not confirmation_form.is_valid():
            for error in confirmation_form.non_field_errors():
                form.add_error(None, error)
            return self.form_invalid(form)

        if is_turnstile_enabled_for_action('registration', self.request):
            cfg = get_turnstile_settings()
            if not cfg['site_key'] or not cfg['secret_key']:
                form.add_error(
                    None,
                    forms.ValidationError(TURNSTILE_MISCONFIGURED_MESSAGE, code='turnstile_misconfigured'),
                )
                return self.form_invalid(form)

            token = self.request.POST.get('cf-turnstile-response')
            if not token:
                form.add_error(None, forms.ValidationError(TURNSTILE_ERROR_MESSAGE, code='turnstile_missing'))
                return self.form_invalid(form)
            client_ip = get_client_ip(self.request)
            valid, error_code = verify_turnstile_token(
                token,
                remote_ip=client_ip,
                expected_action='registration',
            )
            if not valid:
                if error_code == 'missing-secret':
                    form.add_error(
                        None,
                        forms.ValidationError(TURNSTILE_MISCONFIGURED_MESSAGE, code='turnstile_misconfigured'),
                    )
                else:
                    form.add_error(None, forms.ValidationError(TURNSTILE_FAILED_MESSAGE, code='turnstile_invalid'))
                return self.form_invalid(form)

        if settings.EVENTYAY_LONG_SESSIONS and self.request.POST.get('keep_logged_in'):
            self.request.session[KEY_SIGNUP_KEEP_LOGGED_IN] = True
        else:
            self.request.session.pop(KEY_SIGNUP_KEEP_LOGGED_IN, None)
        return super().form_valid(form)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx['confirmation_pages'] = self.confirmation_pages
        ctx['password_rules'] = get_signup_password_rules()
        # TODO: django-allauth uses the "remember" field; migrate to that (in both login flow and signup flow)
        # instead of posting "keep_logged_in" directly.
        ctx['show_keep_logged_in'] = settings.EVENTYAY_LONG_SESSIONS
        return ctx
