import re
from collections import OrderedDict

from django import forms
from django.apps import apps
from django.core.exceptions import ValidationError
from django.utils.translation import gettext_lazy as _
from django_scopes import scopes_disabled
from django_scopes.forms import SafeModelMultipleChoiceField

from eventyay.base.models.organizer import Team
from eventyay.base.models.track import Track
from eventyay.base.services.team_permissions import (
    SPEAKER_PRIVACY_DENIED,
    SPEAKER_PRIVACY_FIELDS,
    SPEAKER_PRIVACY_SHED_DENIED,
    TEAM_GRANT_DENIED,
    TEAM_MANAGE_DENIED,
    TEAMSHIFTS_GRANT_DENIED,
    actor_belongs_to_team,
    actor_can_grant_teamshifts,
    actor_can_manage_team,
    actor_can_narrow_team_privacy,
    actor_covers_event_scope,
    actor_required_speaker_privacy,
    get_actor_organizer_permissions,
    get_actor_permission_ceiling,
)
from eventyay.control.forms.event import SafeEventMultipleChoiceField


EXHIBITION_PLUGIN_REGEX = r'(^|,)exhibition(,|$)'

EXHIBITION_FIELDS = (
    'can_change_exhibition_proposals',
    'is_exhibition_reviewer',
    'hide_exhibition_applicant_emails',
)

EXHIBITION_PERMISSIONS = (
    'can_change_exhibition_proposals',
    'is_exhibition_reviewer',
)

TEAM_PERMISSION_FIELDS = (
    'can_create_events',
    'can_change_teams',
    'can_change_organizer_settings',
    'can_manage_gift_cards',
    'can_view_event_info',
    'can_change_event_settings',
    'can_change_items',
    'can_view_orders',
    'can_change_orders',
    'can_manage_bank_transfers',
    'can_checkin_orders',
    'can_view_vouchers',
    'can_change_vouchers',
    'can_change_submissions',
    'is_reviewer',
    'can_change_exhibition_proposals',
    'is_exhibition_reviewer',
    'can_manage_social_media',
    'can_change_config',
    'can_video_manage_content',
    'can_video_moderate',
    'can_video_manage_kiosks',
    'can_video_view_analytics',
)


def event_has_exhibition(event):
    return bool(re.search(EXHIBITION_PLUGIN_REGEX, event.plugins or ''))


def event_track_group(event):
    """Header data for one event in the "Restrict access to tracks" list."""
    return {
        'id': event.pk,
        'name': str(event.name),
        'slug': event.slug,
        'date': event.get_date_range_display() if not event.has_subevents else _('Event series'),
        'tracks': [],
    }


class TeamForm(forms.ModelForm):
    all_tracks = forms.BooleanField(
        label=_('All tracks (including newly created ones)'),
        required=False,
    )

    @scopes_disabled()
    def __init__(self, *args, **kwargs):
        organizer = kwargs.pop('organizer')
        self.organizer = organizer
        self.user = kwargs.pop('user', None)
        self.request = kwargs.pop('request', None)
        self._actor_scopes = kwargs.pop('actor_scopes', None)
        self._can_manage_instance_override = kwargs.pop('can_manage_instance', None)
        if self.user is None and self.request is not None:
            self.user = getattr(self.request, 'user', None)
        super().__init__(*args, **kwargs)
        # An empty track selection means access to all tracks, so the toggle mirrors that.
        self.fields['all_tracks'].initial = not (self.instance.pk and self.instance.limit_tracks.exists())
        self.fields['limit_events'].queryset = organizer.events.all().order_by('-has_subevents', '-date_from')
        tracks_qs = (
            Track.objects.filter(event__organizer=organizer)
            .select_related('event')
            .order_by('-event__date_from', 'name')
        )
        self.fields['limit_tracks'].queryset = tracks_qs

        events_qs = organizer.events.all().order_by('-date_from', 'name')
        self._events_with_tracks = self._build_events_with_tracks(events_qs, tracks_qs, with_color=True)

        ceiling = self.user_permission_ceiling
        if ceiling is not None:
            for perm in Team._permission_field_names():
                if perm in self.fields and perm not in ceiling:
                    self.fields[perm].disabled = True
                    self.fields[perm].help_text = _(
                        'You cannot grant or change this permission because you do not hold it yourself.'
                    )

        # Cache selected track IDs now (inside scopes_disabled context)
        # so the template can use them without scope issues
        if self.instance and self.instance.pk:
            self._selected_track_ids = set(self.instance.limit_tracks.values_list('pk', flat=True))
        else:
            self._selected_track_ids = set()

        if not apps.is_installed("socialmedia"):
            if "can_manage_social_media" in self.fields:
                del self.fields["can_manage_social_media"]

        self.exhibition_event_ids = []
        if apps.is_installed('exhibition'):
            self.exhibition_event_ids = list(
                organizer.events.filter(plugins__regex=EXHIBITION_PLUGIN_REGEX).values_list('pk', flat=True)
            )

        has_exhibition = bool(self.exhibition_event_ids)
        self.exhibition_plugin_enabled = has_exhibition
        if not has_exhibition:
            for f in EXHIBITION_FIELDS:
                if f in self.fields:
                    del self.fields[f]

        has_teamshifts = False
        if apps.is_installed('teamshifts'):
            has_teamshifts = organizer.events.filter(
                plugins__regex=r'(^|,)teamshifts(,|$)'
            ).exists()

        self.teamshifts_plugin_enabled = has_teamshifts
        if has_teamshifts:
            with scopes_disabled():
                TeamRole = apps.get_model('teamshifts', 'TeamRole')
                roles_qs = (
                    TeamRole.objects.filter(event__organizer=organizer)
                    .select_related('event')
                    .order_by('-event__date_from', 'name')
                )
            self.fields['limit_teamshifts_roles'] = SafeModelMultipleChoiceField(
                queryset=roles_qs,
                required=False,
                widget=forms.CheckboxSelectMultiple(
                    attrs={'class': 'scrolling-multiple-choice scrolling-multiple-choice-large'}
                ),
            )
            self.fields['limit_teamshifts_roles'].queryset = roles_qs
            self._events_with_teamshifts_roles = self._build_events_with_tracks(organizer.events.all(), roles_qs)

            if self.instance and self.instance.pk:
                self.initial['limit_teamshifts_roles'] = self.instance.limit_teamshifts_roles
        else:
            self._events_with_teamshifts_roles = []
            teamshifts_fields = [
                'teamshifts_role',
                'all_teamshifts_roles',
                'hide_teamshifts_emails',
            ]
            for f in teamshifts_fields:
                if f in self.fields:
                    del self.fields[f]

        if self.instance.is_core_team:
            for name, field in self.fields.items():
                if name != 'name':
                    field.disabled = True
        if not self.actor_can_manage_instance:
            for field in self.fields.values():
                field.disabled = True

    def _exhibition_applies_to_team(self, data):
        """Whether any event this team covers actually has the exhibition plugin enabled."""
        if not getattr(self, 'exhibition_plugin_enabled', False):
            return False
        if data.get('all_events'):
            return True
        return any(event_has_exhibition(event) for event in data.get('limit_events') or [])

    @staticmethod
    def _build_events_with_tracks(events_qs, tracks_qs, with_color=False):
        """Build per-event track groups for the organiser team permissions UI.

        Includes every organiser event so the UI can show an empty state when
        an event has no tracks. Tracks are grouped using select_related data
        from ``tracks_qs`` to avoid N+1 queries. Also used for TeamShifts roles,
        which have no colour, so ``with_color`` is only set for tracks.
        """
        events = OrderedDict()
        for event in events_qs:
            events[event.pk] = event_track_group(event)
        for track in tracks_qs:
            evt_pk = track.event_id
            if evt_pk not in events:
                events[evt_pk] = event_track_group(track.event)
            item = {'id': track.pk, 'name': str(track.name)}
            if with_color:
                item['color'] = track.color
            events[evt_pk]['tracks'].append(item)
        return list(events.values())

    @property
    def changed_data(self):
        # ``all_tracks`` is not a model field; callers map changed_data to model fields for the audit log.
        # Toggling it changes the saved track limits, so report that as a ``limit_tracks`` change.
        changed = super().changed_data
        if 'all_tracks' not in changed:
            return changed
        changed = [name for name in changed if name != 'all_tracks']
        if 'limit_tracks' not in changed:
            changed.append('limit_tracks')
        return changed

    @property
    def events_with_tracks(self):
        """Return events with their tracks for use in templates."""
        return self._events_with_tracks

    @property
    def events_with_teamshifts_roles(self):
        """Return events with their teamshifts roles for use in templates."""
        return self._events_with_teamshifts_roles

    @property
    def selected_track_ids(self):
        """Return a set of currently selected track PKs for pre-checking checkboxes."""
        if self.is_bound:
            # Form was submitted — get from POST data (uses prefixed field name)
            field_name = self.add_prefix('limit_tracks')
            if hasattr(self.data, 'getlist'):
                values = self.data.getlist(field_name)
            else:
                raw = self.data.get(field_name, [])
                values = raw if isinstance(raw, (list, tuple)) else [raw]
            try:
                return {int(v) for v in values if v not in (None, '')}
            except (ValueError, TypeError):
                return set()
        # On GET (page load) — return cached DB values
        return self._selected_track_ids

    @property
    def has_any_tracks(self):
        """Whether any organiser event currently has tracks configured."""
        return any(event_data['tracks'] for event_data in self._events_with_tracks)

    @property
    def selected_teamshifts_role_ids(self):
        """Return a set of currently selected teamshifts role PKs for pre-checking checkboxes."""
        if self.is_bound:
            field_name = self.add_prefix('limit_teamshifts_roles')
            if hasattr(self.data, 'getlist'):
                values = self.data.getlist(field_name)
            else:
                values = self.data.get(field_name, [])
                if not isinstance(values, list):
                    values = [values] if values else []
            try:
                return {int(v) for v in values}
            except (ValueError, TypeError):
                return set()
        if self.instance and self.instance.pk:
            return set(self.instance.limit_teamshifts_roles)
        return set()

    class Meta:
        model = Team
        fields = [
            'name',
            'all_events',
            'limit_events',
            'can_create_events',
            'can_change_teams',
            'can_change_organizer_settings',
            'can_manage_gift_cards',
            'can_view_event_info',
            'can_change_event_settings',
            'can_change_items',
            'can_view_orders',
            'can_change_orders',
            'can_manage_bank_transfers',
            'can_checkin_orders',
            'can_view_vouchers',
            'can_change_vouchers',
            'can_change_submissions',
            'is_reviewer',
            'force_hide_speaker_names',
            'force_hide_speaker_emails',
            'limit_tracks',
            'can_change_exhibition_proposals',
            'is_exhibition_reviewer',
            'hide_exhibition_applicant_emails',
            'can_manage_social_media',
            'can_change_config',
            'can_video_manage_content',
            'can_video_moderate',
            'can_video_manage_kiosks',
            'can_video_view_analytics',
            'teamshifts_role',
            'all_teamshifts_roles',
            'hide_teamshifts_emails',
        ]
        widgets = {
            'limit_events': forms.CheckboxSelectMultiple(
                attrs={
                    'data-inverse-dependency': '#id_all_events',
                    'class': 'scrolling-multiple-choice scrolling-multiple-choice-large',
                }
            ),
            'limit_tracks': forms.CheckboxSelectMultiple(
                attrs={
                    'class': 'scrolling-multiple-choice scrolling-multiple-choice-large',
                }
            ),
        }
        field_classes = {
            'limit_events': SafeEventMultipleChoiceField,
            'limit_tracks': SafeModelMultipleChoiceField,
        }

    @scopes_disabled()
    def save(self, *args, **kwargs):
        if 'limit_teamshifts_roles' in self.cleaned_data:
            self.instance.limit_teamshifts_roles = self.cleaned_data['limit_teamshifts_roles']
        limit_field = self.fields.pop('limit_teamshifts_roles', None)
        try:
            instance = super().save(*args, **kwargs)
        finally:
            if limit_field is not None:
                self.fields['limit_teamshifts_roles'] = limit_field
        return instance

    def _clean_track_limits(self, data):
        if data.get('all_tracks'):
            data['limit_tracks'] = []
            return
        event_ids = None
        if not data.get('all_events'):
            event_ids = {event.pk for event in data.get('limit_events') or []}
            # Drop tracks of events the team cannot access, so they don't apply if the event is added later.
            with scopes_disabled():
                data['limit_tracks'] = [
                    track for track in data.get('limit_tracks') or [] if track.event_id in event_ids
                ]
        scope_has_tracks = any(
            event_data['tracks'] and (event_ids is None or event_data['id'] in event_ids)
            for event_data in self._events_with_tracks
        )
        has_talk_permission = data.get('is_reviewer') or data.get('can_change_submissions')
        if has_talk_permission and scope_has_tracks and not data.get('limit_tracks'):
            self.add_error(
                'limit_tracks',
                forms.ValidationError(_('Please select at least one track, or grant access to all tracks.')),
            )

    def _actor_session_key(self) -> str | None:
        if self.request is None:
            return None
        auth = getattr(self.request, 'auth', None)
        session = getattr(self.request, 'session', None)
        return session.session_key if (session is not None and auth is None) else None

    @property
    def user_permission_ceiling(self):
        if not self.user:
            return None
        return get_actor_organizer_permissions(
            self.organizer,
            user=self.user,
            session_key=self._actor_session_key(),
            actor_scopes=self._actor_scopes,
        )

    @property
    def actor_can_manage_instance(self) -> bool:
        if self._can_manage_instance_override is not None:
            return self._can_manage_instance_override
        if not self.user or not (self.instance and self.instance.pk):
            return True
        return actor_can_manage_team(
            self.organizer,
            self.instance,
            user=self.user,
            session_key=self._actor_session_key(),
            actor_scopes=self._actor_scopes,
        )

    def _is_permission_requested(self, perm: str, data: dict) -> bool:
        if data.get(perm):
            return True
        if not self.is_bound:
            return False
        field_key = self.add_prefix(perm)
        if field_key in self.data:
            raw_val = self.data.get(field_key)
        elif perm in self.data:
            raw_val = self.data.get(perm)
        else:
            return False
        if isinstance(raw_val, str):
            return raw_val.strip().lower() not in ('', '0', 'false', 'off', 'no')
        return bool(raw_val)

    def clean(self):
        data = super().clean()
        all_events = data.get('all_events')
        limit_events = data.get('limit_events')
        if not all_events and not limit_events:
            error = forms.ValidationError(
                _('Please either pick some events for this team, or grant access to all your events!')
            )
            self.add_error('limit_events', error)

        self._clean_track_limits(data)

        all_teamshifts_roles = data.get('all_teamshifts_roles')
        if isinstance(all_teamshifts_roles, str):
            all_teamshifts_roles = all_teamshifts_roles == 'True'
        limit_teamshifts_roles = data.get('limit_teamshifts_roles')
        if getattr(self, 'teamshifts_plugin_enabled', False):
            teamshifts_role = data.get('teamshifts_role', '')
            # Role access scoping only applies to Team Lead
            if teamshifts_role == 'lead' and not all_teamshifts_roles and not limit_teamshifts_roles:
                self.add_error(
                    'limit_teamshifts_roles',
                    forms.ValidationError(_('Please select at least one role if not granting access to all roles.')),
                )

            # SafeModelMultipleChoiceField validates submitted PKs against roles_qs
            # (scoped to organizer), rejecting cross-organizer role IDs at field level.
            # Convert the validated queryset to a list of PKs for the JSONField.
            if 'limit_teamshifts_roles' in data and hasattr(data['limit_teamshifts_roles'], 'values_list'):
                data['limit_teamshifts_roles'] = list(data['limit_teamshifts_roles'].values_list('pk', flat=True))

            if not teamshifts_role:
                # Access removed: drop role scoping; stale role ids must not block it.
                self.errors.pop('limit_teamshifts_roles', None)
                data['all_teamshifts_roles'] = False
                data['limit_teamshifts_roles'] = []
                data['hide_teamshifts_emails'] = False

        permissions = Team._permission_field_names()
        effective_permissions = permissions
        if not self._exhibition_applies_to_team(data):
            effective_permissions = tuple(p for p in permissions if p not in EXHIBITION_PERMISSIONS)

        if self.user and not self.actor_can_manage_instance:
            self.add_error(None, forms.ValidationError(TEAM_MANAGE_DENIED))

        limit_event_ids = [event.pk for event in (limit_events or [])]
        limit_track_ids = [track.pk for track in (data.get('limit_tracks') or [])]
        target_ceiling = (
            get_actor_permission_ceiling(
                self.organizer,
                all_events=bool(all_events),
                limit_event_ids=limit_event_ids,
                limit_track_ids=limit_track_ids,
                user=self.user,
                session_key=self._actor_session_key(),
                actor_scopes=self._actor_scopes,
            )
            if self.user
            else None
        )
        if target_ceiling is not None:
            if not actor_covers_event_scope(
                self.organizer,
                all_events=bool(all_events),
                limit_event_ids=limit_event_ids,
                user=self.user,
                session_key=self._actor_session_key(),
                actor_scopes=self._actor_scopes,
            ):
                scope_field = 'all_events' if all_events else 'limit_events'
                target_field = scope_field if scope_field in self.fields else None
                self.add_error(target_field, forms.ValidationError(TEAM_GRANT_DENIED))

            for perm in permissions:
                if self._is_permission_requested(perm, data):
                    implied = Team.PERMISSION_IMPLICATIONS.get(perm, ())
                    if perm not in target_ceiling or any(p not in target_ceiling for p in implied):
                        target_field = perm if perm in self.fields else None
                        self.add_error(
                            target_field,
                            forms.ValidationError(TEAM_GRANT_DENIED),
                        )

            if 'teamshifts_role' in self.fields:
                effective_role = data.get('teamshifts_role', '')
                effective_all_roles = bool(all_teamshifts_roles)
                raw_role_ids = data.get('limit_teamshifts_roles') or []
                if hasattr(raw_role_ids, 'values_list'):
                    effective_role_ids = list(raw_role_ids.values_list('pk', flat=True))
                else:
                    effective_role_ids = list(raw_role_ids)
            elif self.instance and self.instance.pk:
                effective_role = getattr(self.instance, 'teamshifts_role', '') or ''
                effective_all_roles = bool(getattr(self.instance, 'all_teamshifts_roles', False))
                effective_role_ids = list(getattr(self.instance, 'limit_teamshifts_roles', None) or ())
            else:
                effective_role = ''
                effective_all_roles = False
                effective_role_ids = []

            if effective_role:
                if not actor_can_grant_teamshifts(
                    self.organizer,
                    teamshifts_role=effective_role,
                    all_teamshifts_roles=effective_all_roles,
                    limit_teamshifts_roles=effective_role_ids,
                    all_events=bool(all_events),
                    limit_event_ids=limit_event_ids,
                    user=self.user,
                    session_key=self._actor_session_key(),
                    actor_scopes=self._actor_scopes,
                ):
                    if 'teamshifts_role' in self.fields:
                        target_field = 'teamshifts_role'
                    else:
                        scope_field = 'all_events' if all_events else 'limit_events'
                        target_field = scope_field if scope_field in self.fields else None
                    self.add_error(target_field, forms.ValidationError(TEAMSHIFTS_GRANT_DENIED))

            if self.instance and self.instance.pk and actor_belongs_to_team(self.instance, user=self.user):
                for privacy_field in SPEAKER_PRIVACY_FIELDS:
                    if (
                        privacy_field in self.fields
                        and getattr(self.instance, privacy_field, False)
                        and not data.get(privacy_field)
                    ):
                        self.add_error(
                            privacy_field,
                            forms.ValidationError(SPEAKER_PRIVACY_DENIED),
                        )

            if (
                self.instance
                and self.instance.pk
                and not actor_can_narrow_team_privacy(
                    self.organizer,
                    self.instance,
                    target_all_events=bool(all_events),
                    target_limit_event_ids=limit_event_ids,
                    user=self.user,
                    session_key=self._actor_session_key(),
                )
            ):
                target_field = 'limit_events' if 'limit_events' in self.fields else None
                self.add_error(target_field, forms.ValidationError(SPEAKER_PRIVACY_SHED_DENIED))

            grants_talk_access = bool(
                self._is_permission_requested('is_reviewer', data)
                or self._is_permission_requested('can_change_submissions', data)
            )
            if grants_talk_access and (
                not (self.instance and self.instance.pk)
                or actor_belongs_to_team(self.instance, user=self.user)
            ):
                required_privacy = actor_required_speaker_privacy(
                    self.organizer,
                    all_events=bool(all_events),
                    limit_event_ids=limit_event_ids,
                    user=self.user,
                    session_key=self._actor_session_key(),
                )
                for privacy_field in required_privacy:
                    if (
                        (privacy_field in self.fields or not (self.instance and self.instance.pk))
                        and not data.get(privacy_field)
                    ):
                        target_field = privacy_field if privacy_field in self.fields else None
                        self.add_error(target_field, forms.ValidationError(SPEAKER_PRIVACY_SHED_DENIED))

        has_any_permission = any(data.get(permission) for permission in effective_permissions)
        if not has_any_permission and not data.get('teamshifts_role'):
            if any(data.get(permission) for permission in EXHIBITION_PERMISSIONS):
                error = forms.ValidationError(
                    _(
                        'None of the events selected for this team have the exhibition plugin enabled, '
                        'so the exhibition permissions would grant no access. Enable the plugin for one '
                        'of these events, or pick another permission.'
                    )
                )
            else:
                error = forms.ValidationError(_('Please pick at least one permission for this team!'))
            self.add_error(None, error)

        if data.get('can_change_orders'):
            data['can_view_orders'] = True
        if data.get('can_change_vouchers'):
            data['can_view_vouchers'] = True
        if data.get('can_manage_bank_transfers'):
            data['can_view_orders'] = True
        if self.instance.pk and not data['can_change_teams']:
            if (
                not self.instance.organizer.teams.exclude(pk=self.instance.pk)
                .filter(can_change_teams=True, members__isnull=False)
                .exists()
            ):
                raise ValidationError(
                    _(
                        'The changes could not be saved because there would be no remaining team with '
                        'the permission to change teams and permissions.'
                    )
                )

        return data
