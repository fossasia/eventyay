import time
from urllib.parse import urlencode

from allauth.account.adapter import DefaultAccountAdapter
from allauth.account.models import EmailAddress
from allauth.core import context
from allauth.core.exceptions import ImmediateHttpResponse
from django.conf import settings
from django.contrib import messages
from django.db import IntegrityError, transaction
from django.http import HttpRequest, HttpResponseRedirect
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from pydantic import ValidationError

from eventyay.base.auth import SPAM_ACCOUNT_ERROR, get_auth_backends
from eventyay.base.models import User
from eventyay.base.services.email_claims import (
    acquire_email_claim_lock,
    is_email_claimed_by_other_user,
    is_email_uniqueness_integrity_error,
)
from eventyay.common.consts import KEY_LAST_FORCE_LOGIN, KEY_LONG_SESSION, KEY_SOCIAL_KEEP_LOGGED_IN
from eventyay.plugins.socialauth.schemas.oauth2_params import OAuth2Params


class CustomAccountAdapter(DefaultAccountAdapter):
    def is_open_for_signup(self, request: HttpRequest) -> bool:
        pretix_auth_backends = get_auth_backends()
        return settings.EVENTYAY_REGISTRATION and 'native' in pretix_auth_backends

    def get_login_redirect_url(self, request):
        # Social login → OAuth2 handoff for Talk module.
        oauth2_params = request.session.pop('oauth2_params', None)
        if oauth2_params:
            try:
                validated_oauth2_params = OAuth2Params.model_validate(oauth2_params)
            except ValidationError:
                validated_oauth2_params = None

        else:
            validated_oauth2_params = None

        if validated_oauth2_params:
            request.session.pop('socialauth_next_url', None)
            auth_url = reverse('eventyay_common:oauth2_provider.authorize')
            return f'{auth_url}?{urlencode(validated_oauth2_params.model_dump())}'

        next_url = request.session.pop('socialauth_next_url', None)
        if next_url and url_has_allowed_host_and_scheme(next_url, allowed_hosts=None):
            return next_url

        return super().get_login_redirect_url(request)

    def pre_login(
        self,
        request: HttpRequest,
        user,
        *,
        email_verification,
        signal_kwargs,
        email,
        signup,
        redirect_url,
    ):
        # Reject login for accounts marked as spam.
        if user.is_spam:
            messages.error(request, SPAM_ACCOUNT_ERROR)
            raise ImmediateHttpResponse(
                HttpResponseRedirect(reverse('auth.login'))
            )
        return super().pre_login(
            request,
            user,
            email_verification=email_verification,
            signal_kwargs=signal_kwargs,
            email=email,
            signup=signup,
            redirect_url=redirect_url,
        )

    def post_login(
        self,
        request: HttpRequest,
        user,
        *,
        email_verification,
        signal_kwargs,
        email,
        signup,
        redirect_url,
    ):
        request.session[KEY_LAST_FORCE_LOGIN] = int(time.time())
        social_keep = request.session.pop(KEY_SOCIAL_KEEP_LOGGED_IN, False)
        keep_logged_in = settings.EVENTYAY_LONG_SESSIONS and (
            bool(request.POST.get('keep_logged_in')) or bool(social_keep)
        )
        request.session[KEY_LONG_SESSION] = keep_logged_in

        return super().post_login(
            request,
            user,
            email_verification=email_verification,
            signal_kwargs=signal_kwargs,
            email=email,
            signup=signup,
            redirect_url=redirect_url,
        )

    def save_user(self, request: HttpRequest, user, form, commit: bool = True):
        email = form.cleaned_data.get('email') if hasattr(form, 'cleaned_data') else None
        if commit and email:
            with transaction.atomic():
                acquire_email_claim_lock(email)
                if is_email_claimed_by_other_user(email, getattr(user, 'pk', None)):
                    raise self.validation_error('email_taken')
                return super().save_user(request, user, form, commit=commit)
        return super().save_user(request, user, form, commit=commit)

    def _add_confirmation_failed_message(self, request: HttpRequest | None, email: str) -> None:
        if request is not None:
            self.add_message(
                request,
                messages.ERROR,
                'account/messages/email_confirmation_failed.txt',
                {'email': email},
            )

    def confirm_email(self, request: HttpRequest, email_address: EmailAddress) -> bool:
        with transaction.atomic():
            if email_address.user_id is not None:
                User.objects.select_for_update().only('pk').filter(pk=email_address.user_id).first()
            acquire_email_claim_lock(email_address.email)
            if email_address.pk is not None:
                locked = (
                    EmailAddress.objects.select_for_update()
                    .only('pk', 'verified')
                    .filter(pk=email_address.pk)
                    .first()
                )
                if locked is None or locked.verified:
                    return False
            if email_address.user_id is not None and is_email_claimed_by_other_user(
                email_address.email, email_address.user_id
            ):
                self._add_confirmation_failed_message(request, email_address.email)
                return False
            try:
                with transaction.atomic():
                    return super().confirm_email(request, email_address)
            except IntegrityError as exc:
                if not is_email_uniqueness_integrity_error(exc):
                    raise
                self._add_confirmation_failed_message(request, email_address.email)
                return False

    def send_account_already_exists_mail(self, email: str) -> None:
        request = context.request
        ctx = {
            'signup_url': request.build_absolute_uri(reverse('account_signup')),
            'password_reset_url': request.build_absolute_uri(reverse('eventyay_common:auth.forgot')),
        }
        self.send_mail('account/email/account_already_exists', email, ctx)
