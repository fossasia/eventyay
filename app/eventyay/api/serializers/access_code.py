from rest_flex_fields.serializers import FlexFieldsSerializerMixin
from rest_framework import serializers

from eventyay.api.mixins import PretalxSerializer
from eventyay.api.versions import CURRENT_VERSIONS, register_serializer
from eventyay.base.models.access_code import SubmitterAccessCode
from eventyay.base.models.track import Track
from eventyay.base.models.type import SubmissionType


@register_serializer(versions=CURRENT_VERSIONS)
class SubmitterAccessCodeSerializer(FlexFieldsSerializerMixin, PretalxSerializer):
    # API docs (talk-schema.yml / talk-changelog.rst) for tracks/submission_types
    # will be updated in a follow-up.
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
            self.fields["tracks"].queryset = request.event.tracks.all()
            self.fields["submission_types"].queryset = (
                request.event.submission_types.all()
            )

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

    def update(self, instance, validated_data):
        tracks = validated_data.pop("tracks", None)
        submission_types = validated_data.pop("submission_types", None)
        instance = super().update(instance, validated_data)
        if tracks is not None:
            instance.tracks.set(tracks)
        if submission_types is not None:
            instance.submission_types.set(submission_types)
        return instance
