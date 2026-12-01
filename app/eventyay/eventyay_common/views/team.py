from urllib.parse import urlencode

from django.conf import settings
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import ManyToManyField
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils.functional import cached_property
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext_lazy as _
from django.views.generic import CreateView, DeleteView, DetailView, ListView, UpdateView
from django_scopes import scopes_disabled

from eventyay.base.models.auth import User
from eventyay.base.models.organizer import Team, TeamAPIToken, TeamInvite
from eventyay.base.services.organizer_creation import CORE_TEAM_MEMBERS_DENIED, can_manage_team_members
from eventyay.base.services.team_permissions import (
    SPEAKER_PRIVACY_SHED_DENIED,
    TEAM_MANAGE_DENIED,
    TEAM_MEMBERSHIP_DENIED,
    actor_can_delete_team,
    actor_can_invite_to_team,
    actor_can_manage_team,
    actor_can_mint_team_token,
    actor_can_remove_team_member,
)
from eventyay.base.services.teams import TeamInviteError, invite_to_team, resend_team_invite
from eventyay.control.views.organizer import OrganizerDetailViewMixin
from eventyay.eventyay_common.utils import api_token_created_message

from ...control.forms.organizer_forms import TeamForm
from ...control.permissions import OrganizerPermissionRequiredMixin
from ..video.traits_sync import (
    sync_video_traits_for_platform_users,
    sync_video_traits_for_team,
)


class UnifiedTeamManagementRedirectMixin:
    """Redirect legacy team URLs to the unified organizer management surface."""

    def dispatch(self, request, *args, **kwargs):
        team_id = kwargs.get('team')
        query_params = {'section': 'permissions'}
        if team_id:
            query_params['team'] = team_id
        target = reverse(
            'eventyay_common:organizer.teams',
            kwargs={'organizer': request.organizer.slug},
        )
        messages.info(
            request,
            _('Team management has moved into the unified organizer page.'),
        )
        return redirect(f'{target}?{urlencode(query_params)}')


class TeamListView(UnifiedTeamManagementRedirectMixin, OrganizerDetailViewMixin, OrganizerPermissionRequiredMixin, ListView):
    model = Team
    template_name = 'eventyay_common/organizers/teams/teams.html'
    context_object_name = 'teams'
    permission = 'can_change_teams'

    def get_queryset(self):
        return self.request.organizer.teams.all().order_by('name')


class TeamMemberView(
    UnifiedTeamManagementRedirectMixin,
    OrganizerDetailViewMixin,
    OrganizerPermissionRequiredMixin,
    DetailView,
):
    template_name = 'eventyay_common/organizers/teams/team_members.html'
    context_object_name = 'team'
    permission = 'can_change_teams'
    model = Team

    def get_object(self, queryset=None):
        return get_object_or_404(Team, organizer=self.request.organizer, pk=self.kwargs.get('team'))

    def _user_can_manage_team_membership(self, team: Team) -> bool:
        """Check if acting user's permission ceiling covers all permissions and event scope of ``team``."""
        session = getattr(self.request, 'session', None)
        session_key = session.session_key if session is not None else None
        return actor_can_manage_team(
            self.request.organizer,
            team,
            user=self.request.user,
            session_key=session_key,
        )

    @cached_property
    def add_form(self):
        from eventyay.control.views.organizer import InviteForm

        return InviteForm(
            data=(self.request.POST if self.request.method == 'POST' and 'user' in self.request.POST else None)
        )

    @cached_property
    def add_token_form(self):
        from eventyay.control.views.organizer import TokenForm

        return TokenForm(
            data=(self.request.POST if self.request.method == 'POST' and 'name' in self.request.POST else None)
        )

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx['add_form'] = self.add_form
        ctx['add_token_form'] = self.add_token_form
        return ctx

    @transaction.atomic
    def post(self, request, *args, **kwargs):
        self.object = self.get_object()
        session = getattr(request, 'session', None)
        session_key = session.session_key if session is not None else None
        if not can_manage_team_members(self.object, user=request.user, session_key=session_key):
            messages.error(self.request, CORE_TEAM_MEMBERS_DENIED)
            return redirect(self.get_success_url())
        if not self._user_can_manage_team_membership(self.object):
            raise PermissionDenied(TEAM_MEMBERSHIP_DENIED)

        if 'remove-member' in request.POST:
            try:
                user = self.object.members.get(pk=request.POST.get('remove-member'))
            except (User.DoesNotExist, ValueError):
                return redirect(self.get_success_url())
            else:
                other_admin_teams = (
                    self.request.organizer.teams.exclude(pk=self.object.pk)
                    .filter(can_change_teams=True, members__isnull=False)
                    .exists()
                )
                if not other_admin_teams and self.object.can_change_teams and self.object.members.count() == 1:
                    messages.error(
                        self.request,
                        _(
                            'You cannot remove the last member from this team as no one would '
                            'be left with the permission to change teams.'
                        ),
                    )
                    return redirect(self.get_success_url())
                elif not actor_can_remove_team_member(
                    self.request.organizer,
                    self.object,
                    user,
                    acting_user=self.request.user,
                    session_key=session_key,
                ):
                    raise PermissionDenied(SPEAKER_PRIVACY_SHED_DENIED)
                else:
                    self.object.members.remove(user)
                    self.object.log_action(
                        'eventyay.team.member.removed',
                        user=self.request.user,
                        data={'email': user.email, 'user': user.pk},
                    )
                    sync_video_traits_for_team(self.object, members=[user])
                    messages.success(self.request, _('The member has been removed from the team.'))
                    return redirect(self.get_success_url())

        elif 'remove-invite' in request.POST:
            try:
                invite = self.object.invites.get(pk=request.POST.get('remove-invite'))
            except (TeamInvite.DoesNotExist, ValueError):
                messages.error(self.request, _('Invalid invite selected.'))
                return redirect(self.get_success_url())
            else:
                invite.delete()
                self.object.log_action(
                    'eventyay.team.invite.deleted',
                    user=self.request.user,
                    data={'email': invite.email},
                )
                messages.success(self.request, _('The invite has been revoked.'))
                return redirect(self.get_success_url())

        elif 'resend-invite' in request.POST:
            try:
                invite = self.object.invites.get(pk=request.POST.get('resend-invite'))
            except (TeamInvite.DoesNotExist, ValueError):
                messages.error(self.request, _('Invalid invite selected.'))
                return redirect(self.get_success_url())
            try:
                resend_team_invite(invite, locale=self.request.LANGUAGE_CODE, log_kwargs={'user': self.request.user})
            except TeamInviteError as e:
                messages.error(self.request, str(e))
                return redirect(self.get_success_url())
            messages.success(self.request, _('The invite has been resent.'))
            return redirect(self.get_success_url())

        elif 'remove-token' in request.POST:
            try:
                token = self.object.tokens.get(pk=request.POST.get('remove-token'))
            except (TeamAPIToken.DoesNotExist, ValueError):
                messages.error(self.request, _('Invalid token selected.'))
                return redirect(self.get_success_url())
            else:
                token.active = False
                token.save()
                self.object.log_action(
                    'eventyay.team.token.deleted',
                    user=self.request.user,
                    data={'name': token.name},
                )
                messages.success(self.request, _('The token has been revoked.'))
                return redirect(self.get_success_url())

        elif 'user' in self.request.POST and self.add_form.is_valid() and self.add_form.has_changed():
            if not actor_can_invite_to_team(
                self.request.organizer,
                self.object,
                self.add_form.cleaned_data['user'],
                acting_user=self.request.user,
                session_key=session_key,
            ):
                raise PermissionDenied(SPEAKER_PRIVACY_SHED_DENIED)
            try:
                invite_to_team(
                    self.object,
                    self.add_form.cleaned_data['user'],
                    invited_by=self.request.user,
                    locale=self.request.LANGUAGE_CODE,
                    log_kwargs={'user': self.request.user},
                )
            except TeamInviteError as e:
                messages.error(self.request, str(e))
                return self.get(request, *args, **kwargs)
            messages.success(self.request, _('The new member has been invited to the team.'))
            return redirect(self.get_success_url())

        elif 'name' in self.request.POST and self.add_token_form.is_valid() and self.add_token_form.has_changed():
            with transaction.atomic():
                locked_team = get_object_or_404(
                    Team.objects.select_for_update(),
                    organizer=self.request.organizer,
                    pk=self.object.pk,
                )
                if not can_manage_team_members(locked_team, user=self.request.user, session_key=session_key):
                    messages.error(self.request, CORE_TEAM_MEMBERS_DENIED)
                    return redirect(self.get_success_url())
                if not actor_can_manage_team(
                    self.request.organizer,
                    locked_team,
                    user=self.request.user,
                    session_key=session_key,
                ):
                    raise PermissionDenied(TEAM_MEMBERSHIP_DENIED)
                if not actor_can_mint_team_token(
                    self.request.organizer,
                    locked_team,
                    user=self.request.user,
                    session_key=session_key,
                ):
                    raise PermissionDenied(SPEAKER_PRIVACY_SHED_DENIED)
                token = locked_team.tokens.create(name=self.add_token_form.cleaned_data['name'])
                locked_team.log_action(
                    'eventyay.team.token.created',
                    user=self.request.user,
                    data={'name': self.add_token_form.cleaned_data['name'], 'id': token.pk},
                )
            messages.success(self.request, api_token_created_message(token))
            return redirect(self.get_success_url())
        else:
            messages.error(self.request, _('Your changes could not be saved.'))
            return self.get(request, *args, **kwargs)

    def get_success_url(self) -> str:
        return reverse(
            'eventyay_common:organizer.team',
            kwargs={'organizer': self.request.organizer.slug, 'team': self.object.pk},
        )


class TeamCreateView(
    UnifiedTeamManagementRedirectMixin,
    OrganizerDetailViewMixin,
    CreateView,
    OrganizerPermissionRequiredMixin,
):
    model = Team
    template_name = 'eventyay_common/organizers/teams/team_edit.html'
    form_class = TeamForm
    permission = 'can_change_teams'

    def dispatch(self, request, *args, **kwargs):
        if 'next' in request.GET:
            return super(UnifiedTeamManagementRedirectMixin, self).dispatch(request, *args, **kwargs)
        return super().dispatch(request, *args, **kwargs)

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs['organizer'] = self.request.organizer
        kwargs['user'] = self.request.user
        kwargs['request'] = self.request
        return kwargs

    def get_object(self, queryset=None):
        return get_object_or_404(Team, organizer=self.request.organizer, pk=self.kwargs.get('team'))

    @transaction.atomic
    @scopes_disabled()
    def form_valid(self, form):
        messages.success(
            self.request,
            _('The team has been created. You can now add members to the team.'),
        )
        form.instance.organizer = self.request.organizer
        response = super().form_valid(form)
        form.instance.members.add(self.request.user)
        form.instance.log_action(
            'eventyay.team.created',
            user=self.request.user,
            data=self._build_changed_data_dict(form, self.object),
        )
        return response

    def _build_changed_data_dict(self, form, obj):
        data = {}
        for k in form.changed_data:
            field = self.model._meta.get_field(k)
            if isinstance(field, ManyToManyField):
                data[k] = [e.id for e in getattr(obj, k).all()]
            else:
                data[k] = getattr(obj, k)
        return data

    def form_invalid(self, form):
        messages.error(
            self.request,
            _('Something went wrong, your changes could not be saved. Please see below for details'),
        )
        return super().form_invalid(form)

    def get_success_url(self):
        next_url = self.request.GET.get('next')
        if next_url and url_has_allowed_host_and_scheme(next_url, allowed_hosts={self.request.get_host()}):
            return next_url
        return reverse(
            'eventyay_common:organizer.teams',
            kwargs={'organizer': self.request.organizer.slug},
        )


class TeamUpdateView(
    UnifiedTeamManagementRedirectMixin,
    OrganizerDetailViewMixin,
    OrganizerPermissionRequiredMixin,
    UpdateView,
):
    model = Team
    template_name = 'eventyay_common/organizers/teams/team_edit.html'
    context_object_name = 'team'
    form_class = TeamForm
    permission = 'can_change_teams'

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs['organizer'] = self.request.organizer
        kwargs['user'] = self.request.user
        kwargs['request'] = self.request
        return kwargs

    def get_object(self, queryset=None):
        self.object = get_object_or_404(Team, organizer=self.request.organizer, pk=self.kwargs.get('team'))
        self.old_name = self.object.name
        return self.object

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx['talk_edit_url'] = reverse('orga:organizer.dashboard', kwargs={'organizer': self.request.organizer.slug})
        return ctx

    def get_success_url(self):
        return reverse(
            'eventyay_common:organizer.edit',
            kwargs={'organizer': self.request.organizer.slug},
        )

    def post(self, request, *args, **kwargs):
        self.object = self.get_object()
        session = getattr(request, 'session', None)
        session_key = session.session_key if session is not None else None
        if not actor_can_manage_team(
            self.request.organizer,
            self.object,
            user=self.request.user,
            session_key=session_key,
        ):
            raise PermissionDenied(TEAM_MANAGE_DENIED)
        return super().post(request, *args, **kwargs)


    @transaction.atomic
    @scopes_disabled()
    def form_valid(self, form):
        locked_team = Team.objects.select_for_update().get(pk=self.object.pk)
        session = getattr(self.request, 'session', None)
        session_key = session.session_key if session is not None else None
        if not actor_can_manage_team(
            self.request.organizer,
            locked_team,
            user=self.request.user,
            session_key=session_key,
        ):
            raise PermissionDenied(TEAM_MANAGE_DENIED)
        if form.has_changed():
            data = {}

            for field in form.changed_data:
                field_value = getattr(self.object, field)
                if isinstance(self.object._meta.get_field(field), ManyToManyField):
                    data[field] = [obj.id for obj in field_value.all()]
                else:
                    data[field] = field_value

            for field in self.object._meta.many_to_many:
                field_value = getattr(self.object, field.name)
                data[field.name] = [obj.id for obj in field_value.all()]

            self.object.log_action(
                'eventyay.team.changed',
                user=self.request.user,
                data=data,
            )

        team_name = self.object.name
        messages.success(self.request, _("Changes to the team '%(team_name)s' have been saved.") % {"team_name": team_name})
        form.instance.organizer = self.request.organizer
        response = super().form_valid(form)
        # Refresh Video JWT/session traits so revoked team flags take effect immediately.
        sync_video_traits_for_team(self.object)
        return response

    def form_invalid(self, form):
        messages.error(
            self.request,
            _('Something went wrong, your changes could not be saved.'),
        )
        return super().form_invalid(form)


class TeamDeleteView(
    OrganizerDetailViewMixin,
    OrganizerPermissionRequiredMixin,
    DeleteView,
):
    """Central team deletion: GET shows confirmation, POST deletes. Optional ``next`` returns after delete."""

    model = Team
    template_name = 'eventyay_common/organizers/teams/team_delete.html'
    context_object_name = 'team'
    permission = 'can_change_teams'
    http_method_names = ['get', 'head', 'post', 'options']

    def get_object(self, queryset=None):
        return get_object_or_404(Team, organizer=self.request.organizer, pk=self.kwargs.get('team'))

    def get_context_data(self, *args, **kwargs) -> dict:
        context = super().get_context_data(*args, **kwargs)
        context['possible'] = self.can_deleted()
        raw_next = self.request.GET.get('next') or self.request.POST.get('next')
        teams_default = reverse(
            'eventyay_common:organizer.teams',
            kwargs={'organizer': self.request.organizer.slug},
        )
        if raw_next and url_has_allowed_host_and_scheme(
            raw_next,
            allowed_hosts={self.request.get_host()},
            require_https=self.request.is_secure(),
        ):
            context['next_url'] = raw_next
        else:
            context['next_url'] = None
        context['cancel_url'] = context['next_url'] or teams_default
        return context

    def _user_can_manage_target_team(self, team: Team) -> bool:
        session = getattr(self.request, 'session', None)
        session_key = session.session_key if session is not None else None
        return actor_can_manage_team(
            self.request.organizer,
            team,
            user=self.request.user,
            session_key=session_key,
        )

    def _user_can_leave_target_team(self, team: Team) -> bool:
        session = getattr(self.request, 'session', None)
        session_key = session.session_key if session is not None else None
        return actor_can_delete_team(
            self.request.organizer,
            team,
            acting_user=self.request.user,
            session_key=session_key,
        )

    def get(self, request, *args, **kwargs):
        self.object = self.get_object()
        if not self._user_can_manage_target_team(self.object):
            raise PermissionDenied(TEAM_MANAGE_DENIED)
        if not self._user_can_leave_target_team(self.object):
            raise PermissionDenied(SPEAKER_PRIVACY_SHED_DENIED)
        context = self.get_context_data(object=self.object)
        return self.render_to_response(context)

    def post(self, request, *args, **kwargs):
        self.object = self.get_object()
        if not self._user_can_manage_target_team(self.object):
            raise PermissionDenied(TEAM_MANAGE_DENIED)
        if not self._user_can_leave_target_team(self.object):
            raise PermissionDenied(SPEAKER_PRIVACY_SHED_DENIED)
        return super().post(request, *args, **kwargs)

    def can_deleted(self) -> bool:
        if self.object.is_core_team:
            return False
        if not self._user_can_manage_target_team(self.object):
            return False
        if not self._user_can_leave_target_team(self.object):
            return False
        return (
            self.request.organizer.teams.exclude(pk=self.kwargs.get('team'))
            .filter(can_change_teams=True, members__isnull=False)
            .exists()
        )

    @transaction.atomic
    def form_valid(self, form):
        success_url = self.get_success_url()
        self.object = get_object_or_404(
            Team.objects.select_for_update(),
            organizer=self.request.organizer,
            pk=self.kwargs.get('team'),
        )
        if not self._user_can_manage_target_team(self.object):
            raise PermissionDenied(TEAM_MANAGE_DENIED)
        if not self._user_can_leave_target_team(self.object):
            raise PermissionDenied(SPEAKER_PRIVACY_SHED_DENIED)
        if self.can_deleted():
            team_name = self.object.name
            members = list(self.object.members.all())
            organizer = self.object.organizer
            self.object.log_action(
                'eventyay.team.deleted',
                user=self.request.user,
            )
            self.object.delete()
            # Recompute Video traits without this team (after commit).
            transaction.on_commit(
                lambda: sync_video_traits_for_platform_users(organizer, members)
            )
            messages.success(
                self.request,
                _("The team '%(team_name)s' has been deleted.") % {'team_name': team_name},
            )
        else:
            messages.error(
                self.request,
                _("The team '%(team_name)s' cannot be deleted.") % {'team_name': self.object.name},
            )

        return redirect(success_url)

    def get_success_url(self):
        raw_next = self.request.POST.get('next') or self.request.GET.get('next')
        if raw_next and url_has_allowed_host_and_scheme(
            raw_next,
            allowed_hosts={self.request.get_host()},
            require_https=self.request.is_secure(),
        ):
            return raw_next
        return reverse(
            'eventyay_common:organizer.teams',
            kwargs={'organizer': self.request.organizer.slug},
        )
