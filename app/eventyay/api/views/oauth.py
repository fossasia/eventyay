import logging
import time

from django import forms
from django.conf import settings
from django.contrib.auth import logout
from django.contrib.auth.views import redirect_to_login
from django.urls import reverse
from django.utils.translation import gettext as _
from oauth2_provider.exceptions import FatalClientError, OAuthToolkitError
from oauth2_provider.forms import AllowForm
from oauth2_provider.settings import oauth2_settings
from oauth2_provider.views import (
    AuthorizationView as BaseAuthorizationView,
)
from oauth2_provider.views import (
    RevokeTokenView as BaseRevokeTokenView,
)
from oauth2_provider.views import (
    TokenView as BaseTokenView,
)

from eventyay.api.models import OAuthApplication
from eventyay.base.models import Organizer
from eventyay.common.consts import KEY_LAST_LOGIN_CHECK
from eventyay.helpers.security import SessionInvalid, SessionReauthRequired, assert_session_valid

logger = logging.getLogger(__name__)


class OAuthAllowForm(AllowForm):
    organizers = forms.ModelMultipleChoiceField(queryset=Organizer.objects.none(), widget=forms.CheckboxSelectMultiple)

    def __init__(self, *args, **kwargs):
        user = kwargs.pop('user')
        scope = kwargs.pop('scope')
        super().__init__(*args, **kwargs)
        self.fields['organizers'].queryset = Organizer.objects.filter(
            pk__in=user.teams.values_list('organizer', flat=True)
        )
        if scope == 'profile':
            del self.fields['organizers']


class AuthorizationView(BaseAuthorizationView):
    template_name = 'pretixcontrol/auth/oauth_authorization.html'
    form_class = OAuthAllowForm

    def dispatch(self, request, *args, **kwargs):
        # This view lives outside the paths covered by the control middleware, so check the session here.
        if request.user.is_authenticated:
            try:
                assert_session_valid(request)
            except SessionInvalid:
                logout(request)
                return self.handle_no_permission()
            except SessionReauthRequired:
                request.session[KEY_LAST_LOGIN_CHECK] = int(time.time())
                return redirect_to_login(request.get_full_path(), reverse('control:user.reauth'))
        return super().dispatch(request, *args, **kwargs)

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs['user'] = self.request.user
        kwargs['scope'] = self.request.GET.get('scope')
        return kwargs

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx['settings'] = settings
        return ctx

    def validate_authorization_request(self, request):
        require_approval = request.GET.get('approval_prompt', oauth2_settings.REQUEST_APPROVAL_PROMPT)
        if require_approval != 'force' and request.GET.get('scope') != 'profile':
            raise FatalClientError('Combnination of require_approval and scope values not allowed.')
        return super().validate_authorization_request(request)

    def create_authorization_response(self, request, scopes, credentials, allow, organizers=None):
        credentials['organizers'] = organizers or []
        return super().create_authorization_response(request, scopes, credentials, allow)

    def form_valid(self, form):
        client_id = form.cleaned_data['client_id']
        application = OAuthApplication.objects.get(client_id=client_id)
        credentials = {
            'client_id': form.cleaned_data.get('client_id'),
            'redirect_uri': form.cleaned_data.get('redirect_uri'),
            'response_type': form.cleaned_data.get('response_type', None),
            'state': form.cleaned_data.get('state', None),
        }
        scopes = form.cleaned_data.get('scope')
        allow = form.cleaned_data.get('allow')

        try:
            uri, headers, body, status = self.create_authorization_response(
                request=self.request,
                scopes=scopes,
                credentials=credentials,
                allow=allow,
                organizers=form.cleaned_data.get('organizers'),
            )
        except OAuthToolkitError as error:
            return self.error_response(error, application)

        self.success_url = uri
        logger.debug('Success url for the request: {0}'.format(self.success_url))

        msgs = [
            _('The application "{application_name}" has been authorized to access your account.').format(
                application_name=application.name
            )
        ]
        self.request.user.send_security_notice(msgs)
        self.request.user.log_action(
            'eventyay.user.oauth.authorized',
            user=self.request.user,
            data={
                'application_id': application.pk,
                'application_name': application.name,
            },
        )

        return self.redirect(self.success_url, application)


class TokenView(BaseTokenView):
    pass


class RevokeTokenView(BaseRevokeTokenView):
    pass
