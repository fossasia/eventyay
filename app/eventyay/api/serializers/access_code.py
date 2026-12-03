from collections.abc import Mapping

from django.db import transaction
from django.http import QueryDict
from rest_flex_fields.serializers import FlexFieldsSerializerMixin
from rest_framework import serializers

from eventyay.api.mixins import PretalxSerializer
from eventyay.api.versions import CURRENT_VERSIONS, register_serializer
from eventyay.base.models.access_code import SubmitterAccessCode
from eventyay.base.models.track import Track
from eventyay.base.models.type import SubmissionType


def _as_scalar(value):
    """Unwrap QueryDict.pop() lists to a single form value."""
    if isinstance(value, (list, tuple)):
        return value[0] if value else None
    return value


def _assign_list(data, key, values):
    """Assign a list field without QueryDict treating the list as one value."""
    if hasattr(data, 'setlist'):
        data.setlist(key, [str(v) for v in values])
    else:
        data[key] = values


def submitted_mapping(data):
    """Return only keys the client actually sent.

    A form-encoded QueryDict reports every missing HTML field as an empty list.
    Passing that through would clear tracks and session types on an update that
    never mentioned them. A plain mapping of submitted keys leaves omitted
    relations out of validated_data.
    """
    if isinstance(data, QueryDict):
        plain = {}
        for key, values in data.lists():
            if key in ('tracks', 'submission_types'):
                plain[key] = [value for value in values if value not in (None, '')]
            elif len(values) == 1:
                plain[key] = values[0]
            else:
                plain[key] = list(values)
        return plain
    if hasattr(data, 'copy'):
        return data.copy()
    return dict(data)


def requested_field_names(serializer):
    """Comma-separated ``fields`` query values, or None when the client asked for the full object."""
    request = serializer.context.get('request') if serializer.context else None
    if request is None:
        return None
    raw = None
    if hasattr(request, 'query_params'):
        raw = request.query_params.get('fields')
    elif hasattr(request, 'GET'):
        raw = request.GET.get('fields')
    if not raw:
        return None
    names = {part.strip() for part in str(raw).split(',') if part.strip()}
    return names or None


def single_restriction_pk(relation):
    """Primary key when exactly one track or session type is allowed, otherwise None."""
    pks = list(relation.values_list('pk', flat=True)[:2])
    if len(pks) == 1:
        return pks[0]
    return None


@register_serializer(versions=CURRENT_VERSIONS)
class SubmitterAccessCodeSerializer(FlexFieldsSerializerMixin, PretalxSerializer):
    tracks = serializers.PrimaryKeyRelatedField(
        many=True, queryset=Track.objects.none(), required=False
    )
    submission_types = serializers.PrimaryKeyRelatedField(
        many=True, queryset=SubmissionType.objects.none(), required=False
    )

    class Meta:
        model = SubmitterAccessCode
        fields = (
            "id",
            "code",
            "tracks",
            "submission_types",
            "valid_until",
            "maximum_uses",
            "redeemed",
        )
        expandable_fields = {
            "tracks": (
                "eventyay.api.serializers.submission.TrackSerializer",
                {"many": True, "read_only": True},
            ),
            "submission_types": (
                "eventyay.api.serializers.submission.SubmissionTypeSerializer",
                {"many": True, "read_only": True},
            ),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        request = kwargs.get("context", {}).get("request")
        if request and hasattr(request, "event"):
            tracks_qs = request.event.tracks.all()
            types_qs = request.event.submission_types.all()
            for name, qs in (("tracks", tracks_qs), ("submission_types", types_qs)):
                field = self.fields[name]
                field.queryset = qs
                child = getattr(field, "child_relation", None)
                if child is not None:
                    child.queryset = qs

    def to_internal_value(self, data):
        # Accept legacy singular track/submission_type from existing API clients.
        if not isinstance(data, Mapping):
            return super().to_internal_value(data)

        data = submitted_mapping(data)

        if "tracks" not in data and "track" in data:
            track = _as_scalar(data.pop("track"))
            # GET returns track: null when more than one track is allowed.
            # Sending that null back must not clear the list. Only tracks: [] does.
            if track not in (None, ""):
                _assign_list(data, "tracks", [track])
        else:
            data.pop("track", None)

        if "submission_types" not in data and "submission_type" in data:
            submission_type = _as_scalar(data.pop("submission_type"))
            if submission_type not in (None, ""):
                _assign_list(data, "submission_types", [submission_type])
        else:
            data.pop("submission_type", None)

        return super().to_internal_value(data)

    def to_representation(self, instance):
        data = super().to_representation(instance)
        # Legacy singular aliases come from the instance, not the already-filtered
        # payload, so ``?fields=track`` still returns the single allowed track.
        requested = requested_field_names(self)
        if requested is None or 'track' in requested:
            data['track'] = single_restriction_pk(instance.tracks)
        if requested is None or 'submission_type' in requested:
            data['submission_type'] = single_restriction_pk(instance.submission_types)
        return data

    @transaction.atomic
    def create(self, validated_data):
        tracks = validated_data.pop("tracks", [])
        submission_types = validated_data.pop("submission_types", [])
        validated_data["event"] = getattr(self.context.get("request"), "event", None)
        instance = super().create(validated_data)
        if tracks:
            instance.tracks.set(tracks)
        if submission_types:
            instance.submission_types.set(submission_types)
        return instance

    @transaction.atomic
    def update(self, instance, validated_data):
        tracks = validated_data.pop("tracks", None)
        submission_types = validated_data.pop("submission_types", None)
        instance = super().update(instance, validated_data)
        if tracks is not None:
            instance.tracks.set(tracks)
        if submission_types is not None:
            instance.submission_types.set(submission_types)
        return instance
