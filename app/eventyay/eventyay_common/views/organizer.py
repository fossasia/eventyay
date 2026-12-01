import logging
from urllib.parse import urlencode

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Count, ManyToManyField, Prefetch, Q
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils.functional import cached_property
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.timezone import now
from django.utils.translation import gettext_lazy as _
from django.views.generic import ListView
from django_scopes import scopes_disabled

from eventyay.base.models import Organizer, Team
from eventyay.base.models.auth import User
from eventyay.base.models.organizer import TeamAPIToken, TeamInvite
from eventyay.base.services.organizer_creation import (
    CORE_TEAM_LAST_MEMBER,
    CORE_TEAM_MEMBERS_DENIED,
    can_manage_team_members,
    create_core_team,
    lock_core_team_memberships,
    removes_last_active_core_member,
)
from eventyay.base.services.team_permissions import (
    SPEAKER_PRIVACY_SHED_DENIED,
    TEAM_MANAGE_DENIED,
    TEAM_MEMBERSHIP_DENIED,
    actor_can_delete_team,
    actor_can_invite_to_team,
    actor_can_manage_team,
    actor_can_mint_team_token,
    actor_can_remove_team_member,
    get_actor_team_scopes,
)
from eventyay.base.services.teams import TeamInviteError, invite_to_team, resend_team_invite
from eventyay.control.forms.filter import OrganizerFilterForm
from eventyay.control.permissions import (
    OrganizerCreationPermissionMixin,
    OrganizerPermissionRequiredMixin,
)
from eventyay.control.views import CreateView, PaginationMixin, UpdateView
from eventyay.control.views.organizer import InviteForm, TokenForm
from eventyay.eventyay_common.utils import api_token_created_message

from ...control.forms.organizer_forms import OrganizerForm, OrganizerUpdateForm, TeamForm
from ..video.traits_sync import sync_video_traits_for_team


logger = logging.getLogger(__name__)


class OrganizerList(OrganizerCreationPermissionMixin, PaginationMixin, ListView):
    model = Organizer
    context_object_name = 'organizers'
    template_name = 'eventyay_common/organizers/index.html'

    def get_queryset(self):
        qs = Organizer.objects.all()
        if self.filter_form.is_valid():
            qs = self.filter_form.filter_qs(qs)
        if not self.request.user.has_active_staff_session(self.request.session.session_key):
            qs = qs.filter(pk__in=self.request.user.teams.values_list('organizer', flat=True))
        return qs

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx['filter_form'] = self.filter_form
        ctx['can_create_organizer'] = self._can_create_organizer(self.request.user)
        ctx['default_organizer'] = (
            self.request.user.get_default_organizer() if self.request.user.is_authenticated else None
        )
        return ctx

    @cached_property
    def filter_form(self):
        return OrganizerFilterForm(data=self.request.GET, request=self.request)


class OrganizerCreate(OrganizerCreationPermissionMixin, CreateView):
    model = Organizer
    form_class = OrganizerForm
    template_name = 'eventyay_common/organizers/create.html'
    context_object_name = 'organizer'

    def dispatch(self, request, *args, **kwargs):
        # Check if user has permission to create organizers
        if not self._can_create_organizer(request.user):
            raise PermissionDenied(
                _('You do not have permission to create organizers. Please contact an administrator.')
            )
        return super().dispatch(request, *args, **kwargs)

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs['user'] = self.request.user
        kwargs['request'] = self.request
        return kwargs

    @transaction.atomic
    def form_valid(self, form):
        messages.success(self.request, _('New organizer is created.'))
        had_default = bool(self.request.user.get_default_organizer())
        response = super().form_valid(form)
        create_core_team(form.instance, self.request.user)
        if form.cleaned_data.get('set_as_default') or not had_default:
            self.request.user.default_organizer = self.object
            self.request.user.save(update_fields=['default_organizer'])
        return response

    def get_success_url(self) -> str:
        return reverse('eventyay_common:organizers')


class OrganizerTeamsView(UpdateView, OrganizerPermissionRequiredMixin):
    model = Organizer
    form_class = OrganizerUpdateForm
    template_name = 'eventyay_common/organizers/edit.html'
    permission = 'can_change_organizer_settings'
    context_object_name = 'organizer'

    def dispatch(self, request, *args, **kwargs):
        self._team_form_overrides = {}
        self._team_create_form_override = None
        self._forced_section = None
        self._selected_team_override = None
        self._selected_panel_override = None
        return super().dispatch(request, *args, **kwargs)

    @cached_property
    def object(self) -> Organizer:
        return self.request.organizer

    def get_object(self, queryset=None) -> Organizer:
        return self.object

    @cached_property
    def can_edit_general_info(self) -> bool:
        return self.request.user.has_organizer_permission(
            self.request.organizer,
            'can_change_organizer_settings',
            request=self.request,
        )

    @cached_property
    def can_manage_teams(self) -> bool:
        return self.request.user.has_organizer_permission(
            self.request.organizer,
            'can_change_teams',
            request=self.request,
        )

    def post(self, request, *args, **kwargs):
        self.object = self.get_object()
        if action := request.POST.get('team_action'):
            if not self.can_manage_teams:
                raise PermissionDenied()
            handlers = {
                'create': self._handle_team_create,
                'update': self._handle_team_update,
                'members': self._handle_team_members,
                'tokens': self._handle_team_tokens,
            }
            handler = handlers.get(action)
            if handler:
                return handler()
        return super().post(request, *args, **kwargs)

    def _validated_teams_return_next(self, candidate: str | None) -> str | None:
        if candidate and url_has_allowed_host_and_scheme(
            candidate,
            allowed_hosts={self.request.get_host()},
            require_https=self.request.is_secure(),
        ):
            return candidate
        return None

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx['can_manage_teams'] = self.can_manage_teams
        ctx['active_section'] = 'teams'
        ctx['teams_return_next'] = self._validated_teams_return_next(self.request.GET.get('next'))
        selected_team_id = self._selected_team_override or self.request.GET.get('team')
        selected_panel = self._selected_panel_override or self.request.GET.get('panel')
        if selected_team_id and not selected_panel:
            selected_panel = 'permissions'
        ctx['selected_team_id'] = selected_team_id
        ctx['selected_panel'] = selected_panel

        if self.can_manage_teams:
            teams_qs = self._get_team_queryset()
            session = getattr(self.request, 'session', None)
            session_key = session.session_key if session is not None else None
            actor_scopes = get_actor_team_scopes(
                self.request.organizer,
                user=self.request.user,
                session_key=session_key,
            )
            ctx['team_create_form'] = self._get_team_create_form(actor_scopes=actor_scopes)
            # Iterate within scopes_disabled to avoid scope errors when accessing related objects
            with scopes_disabled():
                ctx['teams'] = list(teams_qs)
                accepted_by_team = self._accepted_invite_user_ids_by_team(ctx['teams'])
                admin_team_ids = set(
                    self.request.organizer.teams.filter(
                        can_change_teams=True,
                        members__isnull=False,
                    ).values_list('pk', flat=True)
                )
                ctx['team_panels'] = [
                    self._build_team_panel(
                        team,
                        selected_team_id,
                        selected_panel,
                        accepted_by_team.get(team.pk, frozenset()),
                        actor_scopes=actor_scopes,
                        admin_team_ids=admin_team_ids,
                    )
                    for team in ctx['teams']
                ]
        else:
            ctx['teams'] = []
            ctx['team_panels'] = []
            ctx['team_create_form'] = None

        return ctx

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs['user'] = self.request.user
        return kwargs

    def get_form(self, form_class=None):
        form = super().get_form(form_class)
        if not self.can_edit_general_info:
            form.fields['name'].disabled = True
            form.fields['slug'].disabled = True
        return form

    @transaction.atomic
    def form_valid(self, form):
        if not self.can_edit_general_info:
            form.cleaned_data['name'] = self.object.name
            form.cleaned_data['slug'] = self.object.slug

        if 'set_as_default' in form.cleaned_data:
            if form.cleaned_data['set_as_default']:
                if self.request.user.teams.filter(organizer=self.object).exists():
                    self.request.user.default_organizer = self.object
                    self.request.user.save(update_fields=['default_organizer'])
            else:
                if self.request.user.default_organizer_id == self.object.id:
                    self.request.user.default_organizer = None
                    self.request.user.save(update_fields=['default_organizer'])

        messages.success(self.request, _('Your changes have been saved.'))
        return super().form_valid(form)

    def get_success_url(self) -> str:
        return reverse('eventyay_common:organizers')

    def _get_team_queryset(self):
        if not hasattr(self, '_team_queryset'):
            with scopes_disabled():
                self._team_queryset = (
                    self.request.organizer.teams.annotate(
                        memcount=Count('members', distinct=True),
                        eventcount=Count('limit_events', distinct=True),
                        invcount=Count(
                            'invites',
                            filter=Q(
                                invites__state=TeamInvite.State.PENDING,
                                invites__expires__gt=now(),
                            ),
                            distinct=True,
                        ),
                    )
                    .prefetch_related(
                        'members',
                        Prefetch('invites', queryset=TeamInvite.objects.order_by('pk')),
                        'tokens',
                        'limit_events',
                        'limit_tracks',
                    )
                    .order_by('name')
                )
        return self._team_queryset

    def _user_can_manage_team(self, team: Team, *, actor_scopes=None) -> bool:
        """Check if acting user's permission ceiling covers all permissions and event scope of ``team``."""
        session = getattr(self.request, 'session', None)
        session_key = session.session_key if session is not None else None
        return actor_can_manage_team(
            self.request.organizer,
            team,
            user=self.request.user,
            session_key=session_key,
            actor_scopes=actor_scopes,
        )

    def _user_can_manage_team_membership(
        self,
        team: Team,
        *,
        actor_scopes=None,
        can_manage: bool | None = None,
    ) -> bool:
        if can_manage is None:
            can_manage = self._user_can_manage_team(team, actor_scopes=actor_scopes)
        if not can_manage:
            return False
        session = getattr(self.request, 'session', None)
        session_key = session.session_key if session is not None else None
        return can_manage_team_members(
            team,
            user=self.request.user,
            session_key=session_key,
        )

    def _get_team_create_form(self, *, actor_scopes=None):
        if self._team_create_form_override is not None:
            return self._team_create_form_override
        with scopes_disabled():
            return TeamForm(
                prefix='team-create',
                organizer=self.request.organizer,
                user=self.request.user,
                request=self.request,
                actor_scopes=actor_scopes,
            )

    def _accepted_invite_user_ids_by_team(self, teams) -> dict[int, frozenset[int]]:
        accepted: dict[int, set[int]] = {}
        for team_id, user_id in TeamInvite.all_objects.filter(
            team__in=teams,
            state=TeamInvite.State.ACCEPTED,
            user_id__isnull=False,
        ).values_list('team_id', 'user_id'):
            accepted.setdefault(team_id, set()).add(user_id)
        return {team_id: frozenset(user_ids) for team_id, user_ids in accepted.items()}

    def _build_team_panel(
        self,
        team,
        selected_team_id,
        selected_panel,
        accepted_invite_user_ids: frozenset[int] = frozenset(),
        *,
        actor_scopes=None,
        admin_team_ids: set[int] | None = None,
    ):
        is_selected_team = str(team.pk) == str(selected_team_id) if selected_team_id else False
        open_panel = selected_panel if is_selected_team else None
        open_permissions = open_panel in (None, 'permissions') and is_selected_team
        open_members = open_panel == 'members'
        can_manage_team = self._user_can_manage_team(team, actor_scopes=actor_scopes)
        can_manage_membership = self._user_can_manage_team_membership(
            team,
            actor_scopes=actor_scopes,
            can_manage=can_manage_team,
        )

        override = self._team_form_overrides.get(team.pk, {})
        form = override.get('form')
        if form is None:
            with scopes_disabled():
                form = TeamForm(
                    prefix=self._team_form_prefix(team),
                    organizer=self.request.organizer,
                    instance=team,
                    user=self.request.user,
                    request=self.request,
                    actor_scopes=actor_scopes,
                    can_manage_instance=can_manage_team,
                )
        invite_form = override.get('invite_form') or InviteForm(
            prefix=self._invite_form_prefix(team),
        )
        token_form = override.get('token_form') or TokenForm(
            prefix=self._token_form_prefix(team),
        )

        session = getattr(self.request, 'session', None)
        session_key = session.session_key if session is not None else None
        can_create_team_token = can_manage_membership and actor_can_mint_team_token(
            self.request.organizer,
            team,
            user=self.request.user,
            session_key=session_key,
            actor_scopes=actor_scopes,
        )
        return {
            'team': team,
            'form': form,
            'invite_form': invite_form,
            'token_form': token_form,
            'members': team.members.all(),
            'invites': team.invites.all(),
            'accepted_invite_user_ids': accepted_invite_user_ids,
            'tokens': team.active_tokens,
            'can_delete': self._can_delete_team(team, can_manage=can_manage_team, admin_team_ids=admin_team_ids),
            'can_manage_team': can_manage_team,
            'can_manage_membership': can_manage_membership,
            'can_create_team_token': can_create_team_token,
            'is_permissions_open': open_permissions,
            'is_members_open': open_members,
        }

    def _team_form_prefix(self, team: Team) -> str:
        return f'team-{team.pk}'

    def _invite_form_prefix(self, team: Team) -> str:
        return f'{self._team_form_prefix(team)}-invite'

    def _token_form_prefix(self, team: Team) -> str:
        return f'{self._team_form_prefix(team)}-token'

    def _set_panel_override(self, team_id, panel_key):
        self._selected_team_override = str(team_id)
        self._selected_panel_override = panel_key

    def _set_team_override(self, team_id, *, form=None, invite_form=None, token_form=None):
        override = self._team_form_overrides.setdefault(team_id, {})
        if form is not None:
            override['form'] = form
        if invite_form is not None:
            override['invite_form'] = invite_form
        if token_form is not None:
            override['token_form'] = token_form

    def _teams_tab_url(self, team_id=None, section='teams', panel=None, anchor='organizer-messages'):
        base = reverse('eventyay_common:organizer.teams', kwargs={'organizer': self.request.organizer.slug})
        query = {'section': section}
        if team_id:
            query['team'] = team_id
        if panel:
            query['panel'] = panel
        url = f'{base}?{urlencode(query)}'
        if anchor:
            url = f'{url}#{anchor}'
        return url

    def _build_unbound_organizer_form(self):
        form_class = self.get_form_class()
        kwargs = self.get_form_kwargs()
        kwargs.pop('data', None)
        kwargs.pop('files', None)
        return form_class(**kwargs)

    def _render_with_team_errors(self, section='teams'):
        self._forced_section = section
        form = self._build_unbound_organizer_form()
        return self.render_to_response(self.get_context_data(form=form))

    def _get_team_from_post(self):
        return get_object_or_404(
            Team,
            organizer=self.request.organizer,
            pk=self.request.POST.get('team_id'),
        )

    def _redirect_to_team_members_panel(self, team_id):
        """Helper to redirect to team members panel with error state."""
        self._set_panel_override(team_id, 'members')
        return redirect(self._teams_tab_url(team_id, section='permissions', panel='members'))

    def _redirect_to_team_permissions(self, team_id):
        """Helper to redirect to team permissions section."""
        return redirect(self._teams_tab_url(team_id, section='permissions'))

    def _render_members_error(self, team_id, invite_form=None):
        """Helper to render team members section with errors."""
        self._set_panel_override(team_id, 'members')
        if invite_form is not None:
            self._set_team_override(team_id, invite_form=invite_form)
        return self._render_with_team_errors('permissions')

    def _handle_team_create(self):
        with scopes_disabled():
            form = TeamForm(
                data=self.request.POST,
                organizer=self.request.organizer,
                prefix='team-create',
                user=self.request.user,
                request=self.request,
            )
        if form.is_valid():
            with transaction.atomic():
                with scopes_disabled():
                    team = form.save(commit=False)
                    team.organizer = self.request.organizer
                    team.save()
                    form.save_m2m()
                team.members.add(self.request.user)
                team.log_action(
                    'eventyay.team.created',
                    user=self.request.user,
                    data=self._build_changed_data_dict(form, team),
                )
            messages.success(
                self.request,
                _('The team has been created. You can now add members to the team.'),
            )
            return redirect(self._teams_tab_url(team.pk, anchor=None))

        messages.error(
            self.request,
            _('Something went wrong, your changes could not be saved. Please see below for details.'),
        )
        self._team_create_form_override = form
        return self._render_with_team_errors()

    def _handle_team_update(self):
        team = self._get_team_from_post()
        if not self._user_can_manage_team(team):
            raise PermissionDenied(TEAM_MANAGE_DENIED)
        self._forced_section = 'permissions'
        with transaction.atomic():
            with scopes_disabled():
                team = get_object_or_404(
                    Team.objects.select_for_update(),
                    organizer=self.request.organizer,
                    pk=team.pk,
                )
                if not self._user_can_manage_team(team):
                    raise PermissionDenied(TEAM_MANAGE_DENIED)
                form = TeamForm(
                    data=self.request.POST,
                    organizer=self.request.organizer,
                    instance=team,
                    prefix=self._team_form_prefix(team),
                    user=self.request.user,
                    request=self.request,
                )
                if form.is_valid():
                    form.instance.organizer = self.request.organizer
                    form.save()
                    if form.has_changed():
                        team.log_action(
                            'eventyay.team.changed',
                            user=self.request.user,
                            data=self._collect_team_change_data(team, form),
                        )
                    team_name = team.name
                    messages.success(
                        self.request,
                        _("Changes to the team '%(team_name)s' have been saved.") % {'team_name': team_name},
                    )
                    transaction.on_commit(lambda: sync_video_traits_for_team(team))
                    return_next = self._validated_teams_return_next(self.request.POST.get('next'))
                    if return_next:
                        return redirect(return_next)
                    return redirect(self._teams_tab_url(team.pk, section='permissions'))

        messages.error(
            self.request,
            _('Something went wrong, your changes could not be saved.'),
        )
        self._set_panel_override(team.pk, 'permissions')
        self._set_team_override(team.pk, form=form)
        return self._render_with_team_errors('permissions')

    def _handle_team_members(self):
        team = self._get_team_from_post()
        self._forced_section = 'permissions'
        if not can_manage_team_members(
            team, user=self.request.user, session_key=self.request.session.session_key
        ):
            messages.error(self.request, CORE_TEAM_MEMBERS_DENIED)
            return self._redirect_to_team_permissions(team.pk)
        if not self._user_can_manage_team_membership(team):
            raise PermissionDenied(TEAM_MEMBERSHIP_DENIED)
        invite_form_prefix = self._invite_form_prefix(team)
        prefixed_user_field = f'{invite_form_prefix}-user'
        invite_form = InviteForm(
            data=(self.request.POST if prefixed_user_field in self.request.POST else None),
            prefix=invite_form_prefix,
        )

        post = self.request.POST

        with transaction.atomic():
            with scopes_disabled():
                team = get_object_or_404(
                    Team.objects.select_for_update(),
                    organizer=self.request.organizer,
                    pk=team.pk,
                )
            if not can_manage_team_members(
                team, user=self.request.user, session_key=self.request.session.session_key
            ):
                messages.error(self.request, CORE_TEAM_MEMBERS_DENIED)
                return self._redirect_to_team_permissions(team.pk)
            if not self._user_can_manage_team_membership(team):
                raise PermissionDenied(TEAM_MEMBERSHIP_DENIED)
            if 'remove-member' in post:
                return self._handle_remove_member(team, post)
            elif 'remove-invite' in post:
                return self._handle_remove_invite(team, post)
            elif 'resend-invite' in post:
                return self._handle_resend_invite(team, post)
            elif f'{invite_form_prefix}-user' in post and invite_form.is_valid() and invite_form.has_changed():
                return self._handle_add_member_or_invite(team, invite_form, post)

        messages.error(self.request, _('Your changes could not be saved.'))
        return self._render_members_error(team.pk, invite_form)

    def _handle_remove_member(self, team, post):
        """Handle removing a member from the team."""
        if team.is_core_team:
            lock_core_team_memberships(Team.objects.filter(pk=team.pk))
        try:
            user = team.members.get(pk=post.get('remove-member'))
        except (User.DoesNotExist, ValueError):
            return self._redirect_to_team_permissions(team.pk)

        if removes_last_active_core_member(team, user):
            messages.error(self.request, CORE_TEAM_LAST_MEMBER)
            return self._redirect_to_team_members_panel(team.pk)

        other_admin_teams = (
            self.request.organizer.teams.exclude(pk=team.pk)
            .filter(can_change_teams=True, members__isnull=False)
            .exists()
        )
        if not other_admin_teams and team.can_change_teams and team.members.count() == 1:
            messages.error(
                self.request,
                _(
                    'You cannot remove the last member from this team as no one would '
                    'be left with the permission to change teams.'
                ),
            )
            return self._redirect_to_team_members_panel(team.pk)

        session = getattr(self.request, 'session', None)
        session_key = session.session_key if session is not None else None
        if not actor_can_remove_team_member(
            self.request.organizer,
            team,
            user,
            acting_user=self.request.user,
            session_key=session_key,
        ):
            raise PermissionDenied(SPEAKER_PRIVACY_SHED_DENIED)

        team.members.remove(user)
        team.log_action(
            'eventyay.team.member.removed',
            user=self.request.user,
            data={'email': user.email, 'user': user.pk},
        )
        sync_video_traits_for_team(team, members=[user])
        messages.success(self.request, _('The member has been removed from the team.'))
        return self._redirect_to_team_permissions(team.pk)

    def _handle_remove_invite(self, team, post):
        """Handle removing an invite."""
        try:
            invite = team.invites.get(pk=post.get('remove-invite'))
        except (TeamInvite.DoesNotExist, ValueError):
            messages.error(self.request, _('Invalid invite selected.'))
            return self._redirect_to_team_members_panel(team.pk)

        invite.delete()
        team.log_action(
            'eventyay.team.invite.deleted',
            user=self.request.user,
            data={'email': invite.email},
        )
        messages.success(self.request, _('The invite has been revoked.'))
        return self._redirect_to_team_permissions(team.pk)

    def _handle_resend_invite(self, team, post):
        """Handle resending an invite."""
        try:
            invite = team.invites.get(pk=post.get('resend-invite'))
        except (TeamInvite.DoesNotExist, ValueError):
            messages.error(self.request, _('Invalid invite selected.'))
            return self._redirect_to_team_members_panel(team.pk)

        was_open = invite.is_open
        try:
            resend_team_invite(
                invite,
                locale=self.request.LANGUAGE_CODE,
                log_kwargs={'user': self.request.user},
            )
        except TeamInviteError as e:
            messages.error(self.request, str(e))
            return self._redirect_to_team_members_panel(team.pk)
        if was_open:
            messages.success(self.request, _('The invite has been resent.'))
        else:
            messages.success(self.request, _('A new invitation has been sent. It is valid for 48 hours.'))
        return self._redirect_to_team_permissions(team.pk)

    def _handle_add_member_or_invite(self, team, invite_form, post):
        """Invite someone to the team; they become a member once they accept."""
        session = getattr(self.request, 'session', None)
        session_key = session.session_key if session is not None else None
        if not actor_can_invite_to_team(
            self.request.organizer,
            team,
            invite_form.cleaned_data['user'],
            acting_user=self.request.user,
            session_key=session_key,
        ):
            raise PermissionDenied(SPEAKER_PRIVACY_SHED_DENIED)
        try:
            invite = invite_to_team(
                team,
                invite_form.cleaned_data['user'],
                invited_by=self.request.user,
                locale=self.request.LANGUAGE_CODE,
                log_kwargs={'user': self.request.user},
            )
        except TeamInviteError as e:
            messages.error(self.request, str(e))
            return self._render_members_error(team.pk, invite_form)

        if invite.user_id:
            messages.success(
                self.request,
                _('The invitation has been sent. The user will join the team once they accept it.'),
            )
        else:
            messages.success(self.request, _('The new member has been invited to the team.'))
        return self._redirect_to_team_members_panel(team.pk)

    def _handle_team_tokens(self):
        team = self._get_team_from_post()
        self._forced_section = 'permissions'
        if not can_manage_team_members(
            team, user=self.request.user, session_key=self.request.session.session_key
        ):
            messages.error(self.request, CORE_TEAM_MEMBERS_DENIED)
            return self._redirect_to_team_permissions(team.pk)
        if not self._user_can_manage_team_membership(team):
            raise PermissionDenied(TEAM_MEMBERSHIP_DENIED)
        token_form_prefix = self._token_form_prefix(team)
        prefixed_name_field = f'{token_form_prefix}-name'
        token_form = TokenForm(
            data=(self.request.POST if prefixed_name_field in self.request.POST else None),
            prefix=token_form_prefix,
        )

        post = self.request.POST

        with transaction.atomic():
            team = get_object_or_404(
                Team.objects.select_for_update(),
                organizer=self.request.organizer,
                pk=team.pk,
            )
            if not can_manage_team_members(
                team, user=self.request.user, session_key=self.request.session.session_key
            ):
                messages.error(self.request, CORE_TEAM_MEMBERS_DENIED)
                return self._redirect_to_team_permissions(team.pk)
            if not self._user_can_manage_team_membership(team):
                raise PermissionDenied(TEAM_MEMBERSHIP_DENIED)
            if 'remove-token' in post:
                return self._handle_remove_token(team, post)
            if prefixed_name_field in post and token_form.is_valid() and token_form.has_changed():
                return self._handle_create_token(team, token_form)

        messages.error(self.request, _('Your changes could not be saved.'))
        self._set_panel_override(team.pk, 'members')
        self._set_team_override(team.pk, token_form=token_form)
        return self._render_with_team_errors('permissions')

    def _handle_remove_token(self, team, post):
        """Handle removing a token."""
        try:
            token = team.tokens.get(pk=post.get('remove-token'))
        except (TeamAPIToken.DoesNotExist, ValueError):
            messages.error(self.request, _('Invalid token selected.'))
            return self._redirect_to_team_members_panel(team.pk)

        token.active = False
        token.save()
        team.log_action(
            'eventyay.team.token.deleted',
            user=self.request.user,
            data={'name': token.name},
        )
        messages.success(self.request, _('The token has been revoked.'))
        return self._redirect_to_team_permissions(team.pk)

    def _handle_create_token(self, team, token_form):
        """Handle creating a new token."""
        session = getattr(self.request, 'session', None)
        session_key = session.session_key if session is not None else None
        if not actor_can_mint_team_token(
            self.request.organizer,
            team,
            user=self.request.user,
            session_key=session_key,
        ):
            raise PermissionDenied(SPEAKER_PRIVACY_SHED_DENIED)
        token = team.tokens.create(name=token_form.cleaned_data['name'])
        team.log_action(
            'eventyay.team.token.created',
            user=self.request.user,
            data={'name': token_form.cleaned_data['name'], 'id': token.pk},
        )
        messages.success(self.request, api_token_created_message(token))
        return self._redirect_to_team_permissions(team.pk)

    def _can_delete_team(
        self,
        team: Team,
        *,
        can_manage: bool | None = None,
        admin_team_ids: set[int] | None = None,
    ) -> bool:
        if team.is_core_team:
            return False
        if can_manage is None:
            can_manage = self._user_can_manage_team(team)
        if not can_manage:
            return False
        session = getattr(self.request, 'session', None)
        session_key = session.session_key if session is not None else None
        if not actor_can_delete_team(
            self.request.organizer,
            team,
            acting_user=self.request.user,
            session_key=session_key,
        ):
            return False
        if admin_team_ids is not None:
            return bool(admin_team_ids - {team.pk})
        return (
            self.request.organizer.teams.exclude(pk=team.pk)
            .filter(can_change_teams=True, members__isnull=False)
            .exists()
        )

    def _build_changed_data_dict(self, form, obj):
        data = {}
        model = form._meta.model
        with scopes_disabled():
            for field_name in form.changed_data:
                model_field = model._meta.get_field(field_name)
                field_value = getattr(obj, field_name)
                if isinstance(model_field, ManyToManyField):
                    data[field_name] = [instance.id for instance in field_value.all()]
                else:
                    data[field_name] = field_value
        return data

    def _collect_team_change_data(self, team: Team, form: TeamForm):
        """Collect only changed field data for audit logging.

        Args:
            team: The Team model instance
            form: The TeamForm with changed_data populated

        Returns:
            dict: Dictionary of changed field names to their new values
        """
        data = {}
        model = form._meta.model
        with scopes_disabled():
            for field_name in form.changed_data:
                model_field = model._meta.get_field(field_name)
                field_value = getattr(team, field_name)
                if isinstance(model_field, ManyToManyField):
                    data[field_name] = [instance.id for instance in field_value.all()]
                else:
                    data[field_name] = field_value
        return data
