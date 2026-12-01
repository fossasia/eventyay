from django_scopes import scopes_disabled
from rest_flex_fields.serializers import FlexFieldsSerializerMixin
from rest_framework import exceptions, serializers

from eventyay.api.auth.team_members import validate_team_ceiling_for_serializer
from eventyay.api.mixins import PretalxSerializer
from eventyay.api.versions import CURRENT_VERSIONS, register_serializer
from eventyay.base.models.auth import User
from eventyay.base.models.event import Event
from eventyay.base.models.organizer import Team, TeamInvite
from eventyay.base.models.track import Track


@register_serializer(versions=CURRENT_VERSIONS)
class TeamMemberSerializer(FlexFieldsSerializerMixin, PretalxSerializer):
    class Meta:
        model = User
        fields = (
            "code",
            "name",
            "email",
        )


@register_serializer(versions=CURRENT_VERSIONS)
class TeamInviteSerializer(FlexFieldsSerializerMixin, PretalxSerializer):
    class Meta:
        model = TeamInvite
        fields = (
            "id",
            "email",
            "token",
        )


@register_serializer(versions=CURRENT_VERSIONS)
class TeamSerializer(FlexFieldsSerializerMixin, PretalxSerializer):
    limit_events = serializers.SlugRelatedField(
        slug_field="slug", many=True, queryset=Event.objects.none(), required=False
    )
    limit_tracks = serializers.PrimaryKeyRelatedField(
        many=True, queryset=Track.objects.none(), required=False
    )
    members = serializers.SlugRelatedField(
        slug_field="code", many=True, required=False, queryset=User.objects.none()
    )
    invites = serializers.PrimaryKeyRelatedField(
        many=True, required=False, queryset=TeamInvite.objects.none()
    )

    class Meta:
        model = Team
        fields = (
            "id",
            "name",
            "members",
            "invites",
            "all_events",
            "limit_events",
            "limit_tracks",
            "can_create_events",
            "can_change_teams",
            "can_change_organiser_settings",
            "can_change_event_settings",
            "can_change_submissions",
            "is_reviewer",
            "force_hide_speaker_names",
            "can_change_exhibition_proposals",
            "is_exhibition_reviewer",
            "hide_exhibition_applicant_emails",
            "can_manage_social_media",
            "force_hide_speaker_emails",
        )
        expandable_fields = {
            "limit_tracks": (
                "eventyay.api.serializers.submission.TrackSerializer",
                {"many": True},
            ),
            "members": (TeamMemberSerializer, {"many": True, "required": False}),
            "invites": (TeamInviteSerializer, {"many": True, "required": False}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        request = kwargs.get("context", {}).get("request")
        organiser = getattr(request, "organiser", None) or getattr(request, "organizer", None)
        if not organiser and self.instance and not isinstance(self.instance, list):
            organiser = self.instance.organizer
        if organiser is not None:
            with scopes_disabled():
                for name, queryset in (
                    ("limit_events", organiser.events.all()),
                    ("limit_tracks", Track.objects.filter(event__organizer=organiser)),
                    ("invites", TeamInvite.objects.filter(team__organizer=organiser)),
                ):
                    field = self.fields.get(name)
                    if hasattr(field, "child_relation"):
                        field.child_relation.queryset = queryset
        if self.instance and not isinstance(self.instance, list) and self.instance.pk:
            with scopes_disabled():
                field = self.fields.get("members")
                if hasattr(field, "child_relation"):
                    field.child_relation.queryset = self.instance.members.all()

    def validate(self, data):
        all_events = self.get_with_fallback(data, "all_events")
        limit_events = self.get_with_fallback(data, "limit_events")
        if not all_events and not limit_events:
            raise exceptions.ValidationError(
                "Please either pick some events for this team, or grant access to all your events!"
            )
        permissions = (
            "can_create_events",
            "can_change_teams",
            "can_change_organiser_settings",
            "can_change_event_settings",
            "can_change_submissions",
            "is_reviewer",
        )
        if not any(
            self.get_with_fallback(data, permission) for permission in permissions
        ):
            raise exceptions.ValidationError(
                "Please pick at least one permission for this team!"
            )

        request = self.context.get("request")
        organizer = getattr(request, "organizer", None) or getattr(request, "organiser", None)
        if hasattr(limit_events, "all"):
            limit_event_ids = list(limit_events.values_list("pk", flat=True))
        else:
            limit_event_ids = [event.pk for event in (limit_events or [])]
        limit_tracks = self.get_with_fallback(data, "limit_tracks")
        if hasattr(limit_tracks, "all"):
            limit_track_ids = list(limit_tracks.values_list("pk", flat=True))
        else:
            limit_track_ids = [track.pk for track in (limit_tracks or [])]
        permission_fields = (
            "can_create_events",
            "can_change_teams",
            "can_change_organiser_settings",
            "can_change_event_settings",
            "can_change_submissions",
            "is_reviewer",
            "can_change_exhibition_proposals",
            "is_exhibition_reviewer",
            "can_manage_social_media",
        )
        validate_team_ceiling_for_serializer(
            request=request,
            organizer=organizer,
            instance=self.instance,
            target_all_events=bool(all_events),
            target_limit_event_ids=limit_event_ids,
            target_limit_track_ids=limit_track_ids,
            target_permissions={perm: bool(self.get_with_fallback(data, perm)) for perm in permission_fields},
            target_speaker_privacy={
                field: bool(self.get_with_fallback(data, field))
                for field in ("force_hide_speaker_names", "force_hide_speaker_emails")
            },
        )
        return data

    def create(self, validated_data):
        validated_data["organiser"] = getattr(
            self.context.get("request"), "organiser", None
        )
        return super().create(validated_data)
