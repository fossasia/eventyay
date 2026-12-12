from rest_framework.permissions import SAFE_METHODS, BasePermission

from eventyay.api.models import OAuthAccessToken
from eventyay.base.entitlements import check_entitlement
from eventyay.base.models import Device, Event, Organizer, User
from eventyay.base.models.auth import SuperuserPermissionSet
from eventyay.base.models.auth_token import UserApiToken
from eventyay.base.models.organizer import TeamAPIToken
from eventyay.helpers.security import (
    SessionInvalid,
    SessionReauthRequired,
    assert_session_valid,
)


_TOKEN_AUTH_TYPES = (Device, TeamAPIToken, UserApiToken)


class EventPermission(BasePermission):
    @staticmethod
    def _get_required_permission(request, view):
        if request.method not in SAFE_METHODS and hasattr(view, 'write_permission'):
            return getattr(view, 'write_permission')
        if hasattr(view, 'permission'):
            return getattr(view, 'permission')
        return None

    @staticmethod
    def _has_required_permission(required_permission, permission_set):
        if isinstance(required_permission, (list, tuple)):
            return any(permission in permission_set for permission in required_permission)
        return not required_permission or required_permission in permission_set

    @staticmethod
    def _resolve_event(event_slug, organizer_slug=None):
        lookup = {'slug__iexact': event_slug}
        if organizer_slug:
            lookup['organizer__slug__iexact'] = organizer_slug

        event = Event.objects.filter(**lookup).select_related('organizer').first()
        if event or not str(event_slug).isdigit():
            return event

        lookup = {'pk': int(event_slug)}
        if organizer_slug:
            lookup['organizer__slug__iexact'] = organizer_slug
        return Event.objects.filter(**lookup).select_related('organizer').first()

    @staticmethod
    def _set_eventpermset(request, perm_holder):
        if isinstance(perm_holder, User) and perm_holder.has_active_staff_session(
            request.session.session_key
        ):
            request.eventpermset = SuperuserPermissionSet()
        else:
            request.eventpermset = perm_holder.get_event_permission_set(
                request.organizer, request.event
            )

    def _has_event_permission(
        self, request, perm_holder, required_permission, event_slug, organizer_slug=None, *, allow_public_read=False
    ):
        request.event = self._resolve_event(event_slug, organizer_slug=organizer_slug)
        if not request.event:
            return False

        request.organizer = request.event.organizer

        # Allow public read-only access only for endpoints that explicitly opt in.
        if allow_public_read and request.method in SAFE_METHODS and not required_permission:
            # Team tokens authenticate as AnonymousUser, so the views can only recognise their
            # team's rights through eventpermset. Keep it for tokens that have access to this event.
            if isinstance(perm_holder, TeamAPIToken) and perm_holder.has_event_permission(
                request.event.organizer, request.event, request=request
            ):
                self._set_eventpermset(request, perm_holder)
            else:
                request.eventpermset = set()
            return True

        if not perm_holder.has_event_permission(
            request.event.organizer, request.event, request=request
        ):
            return False

        self._set_eventpermset(request, perm_holder)
        return self._has_required_permission(required_permission, request.eventpermset)

    @staticmethod
    def _has_user_api_token_scope(request, view):
        """Enforce /orga/me token event + endpoint scopes without affecting team/device auth."""
        token = request.auth
        if not isinstance(token, UserApiToken):
            return True

        event = getattr(request, 'event', None)
        if event is not None and event not in token.events.all():
            return False

        endpoint = getattr(view, 'endpoint', None)
        action = getattr(view, 'action', None)
        if action is None and request.method not in SAFE_METHODS:
            # Plain APIViews have no ViewSet action, so the check below never ran for them and
            # a read-only token could write through them. Treat such writes as "actions" on the
            # view's endpoint, and refuse them when the view declares no endpoint to scope to.
            return bool(endpoint) and token.has_endpoint_permission(endpoint, 'actions')
        if endpoint and action and not token.has_endpoint_permission(endpoint, action):
            return False
        return True

    def has_permission(self, request, view):
        """Check token scope and commercial API entitlements for the request."""
        required_permission = self._get_required_permission(request, view)
        allow_public_read = getattr(view, 'allow_public_read', False)

        if not request.user.is_authenticated and not isinstance(request.auth, _TOKEN_AUTH_TYPES):
            if request.method not in SAFE_METHODS or required_permission or not allow_public_read:
                return False

        # Browser sessions need validity checks; API tokens must not depend on a session.
        if request.user.is_authenticated and not isinstance(request.auth, UserApiToken):
            try:
                # If this logic is updated, make sure to also update the logic in eventyay/control/middleware.py
                assert_session_valid(request)
            except SessionInvalid:
                return False
            except SessionReauthRequired:
                return False

        perm_holder = request.auth if isinstance(request.auth, (Device, TeamAPIToken)) else request.user
        kwargs = request.resolver_match.kwargs
        if 'event' in kwargs:
            if not self._has_event_permission(
                request,
                perm_holder,
                required_permission,
                event_slug=kwargs['event'],
                organizer_slug=kwargs.get('organizer'),
                allow_public_read=allow_public_read,
            ):
                return False
        elif 'organizer' in kwargs:
            if not request.user.is_authenticated and not isinstance(request.auth, _TOKEN_AUTH_TYPES):
                return False
            if not request.organizer or not perm_holder.has_organizer_permission(request.organizer, request=request):
                return False
            if isinstance(perm_holder, User) and perm_holder.has_active_staff_session(request.session.session_key):
                request.orgapermset = SuperuserPermissionSet()
            else:
                request.orgapermset = perm_holder.get_organizer_permission_set(request.organizer)
            if not self._has_required_permission(required_permission, request.orgapermset):
                return False

        if not self._has_user_api_token_scope(request, view):
            return False

        if isinstance(request.auth, OAuthAccessToken):
            if not getattr(request.user, 'is_active', True):
                return False
            if not request.auth.allow_scopes(['write']) and request.method not in SAFE_METHODS:
                return False
            if not request.auth.allow_scopes(['read']) and request.method in SAFE_METHODS:
                return False
        if isinstance(request.auth, OAuthAccessToken) and hasattr(request, 'organizer'):
            if not request.auth.organizers.filter(pk=request.organizer.pk).exists():
                return False
        # Commercial API access applies to integrations, not the browser UI or public reads.
        if isinstance(request.auth, (*_TOKEN_AUTH_TYPES, OAuthAccessToken)):
            organizer = getattr(request, 'organizer', None)
            if organizer is None:
                if isinstance(request.auth, Device):
                    organizer = getattr(request.auth, 'organizer', None)
                elif isinstance(request.auth, TeamAPIToken):
                    organizer = getattr(getattr(request.auth, 'team', None), 'organizer', None)
            if organizer is not None:
                capability = 'api.read' if request.method in SAFE_METHODS else 'api.write'
                return check_entitlement(
                    organizer, capability, event=getattr(request, 'event', None)
                ).allowed
        return True

    def has_object_permission(self, request, view, obj):
        """Check commercial API entitlements against the resolved target object."""
        if isinstance(request.auth, (*_TOKEN_AUTH_TYPES, OAuthAccessToken)):
            if isinstance(obj, Organizer):
                organizer = obj
            elif isinstance(obj, User):
                # User.event is the user's video event, not the target of this request.
                organizer = getattr(request, 'organizer', None)
            else:
                organizer = getattr(obj, 'organizer', None) or getattr(getattr(obj, 'event', None), 'organizer', None)
            if organizer is not None:
                capability = 'api.read' if request.method in SAFE_METHODS else 'api.write'
                return check_entitlement(
                    organizer, capability, event=getattr(request, 'event', getattr(obj, 'event', None))
                ).allowed
        return True


class EventCRUDPermission(EventPermission):
    def has_permission(self, request, view):
        if not super().has_permission(request, view):
            return False
        elif view.action == 'create' and 'can_create_events' not in request.orgapermset:
            return False
        elif view.action == 'destroy' and 'can_change_event_settings' not in request.eventpermset:
            return False
        elif view.action in ['update', 'partial_update'] and 'can_change_event_settings' not in request.eventpermset:
            return False

        return True


class CloneEventPermission(EventPermission):
    def has_permission(self, request, view):
        if not super().has_permission(request, view):
            return False

        if request.method in SAFE_METHODS:
            return True

        perm_holder = request.auth if isinstance(request.auth, (Device, TeamAPIToken)) else request.user
        if isinstance(perm_holder, User) and perm_holder.has_active_staff_session(request.session.session_key):
            request.orgapermset = SuperuserPermissionSet()
        else:
            request.orgapermset = perm_holder.get_organizer_permission_set(request.organizer)

        return 'can_create_events' in request.orgapermset


class ProfilePermission(BasePermission):
    def has_permission(self, request, view):
        if not request.user.is_authenticated and not isinstance(request.auth, _TOKEN_AUTH_TYPES):
            return False

        if request.user.is_authenticated and not isinstance(request.auth, UserApiToken):
            try:
                # If this logic is updated, make sure to also update the logic in eventyay/control/middleware.py
                assert_session_valid(request)
            except SessionInvalid:
                return False
            except SessionReauthRequired:
                return False

        if isinstance(request.auth, OAuthAccessToken):
            if not getattr(request.user, 'is_active', True):
                return False
            if (
                not (request.auth.allow_scopes(['read']) or request.auth.allow_scopes(['profile']))
                and request.method in SAFE_METHODS
            ):
                return False

        return True


class AnyAuthenticatedClientPermission(BasePermission):
    def has_permission(self, request, view):
        if not request.user.is_authenticated and not isinstance(request.auth, _TOKEN_AUTH_TYPES):
            return False

        if request.user.is_authenticated and not isinstance(request.auth, UserApiToken):
            try:
                # If this logic is updated, make sure to also update the logic in eventyay/control/middleware.py
                assert_session_valid(request)
            except SessionInvalid:
                return False
            except SessionReauthRequired:
                return False

        if isinstance(request.auth, OAuthAccessToken) and not getattr(request.user, 'is_active', True):
            return False

        return True
