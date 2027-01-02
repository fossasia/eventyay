from pathlib import Path

from django.db import transaction
from django_scopes import scope
from drf_spectacular.utils import extend_schema_field
from rest_flex_fields.serializers import FlexFieldsSerializerMixin
from rest_framework import exceptions, serializers
from rest_framework.serializers import ModelSerializer, SerializerMethodField

from eventyay.api.mixins import PretalxSerializer
from eventyay.api.serializers.fields import UploadedFileField
from eventyay.api.versions import CURRENT_VERSIONS, register_serializer
from eventyay.base.models.auth import User
from eventyay.base.models.profile import SpeakerProfile
from eventyay.base.models.question import TalkQuestionTarget
from eventyay.base.models.resource import Resource
from eventyay.base.models.submission import Submission
from eventyay.base.models.tag import Tag
from eventyay.base.models.track import Track
from eventyay.base.models.type import SubmissionType
from eventyay.talk_rules.agenda import early_public_speaker_profiles
from eventyay.talk_rules.orga import can_view_speaker_names, is_reviewer_only_for_event
from eventyay.talk_rules.submission import (
    are_featured_submissions_visible,
    can_list_submissions,
    get_request_team,
)


@register_serializer()
class ResourceSerializer(ModelSerializer):
    resource = SerializerMethodField()

    @staticmethod
    def get_resource(obj):
        return obj.url

    class Meta:
        model = Resource
        fields = ('id', 'kind', 'resource', 'description')


@register_serializer(versions=CURRENT_VERSIONS)
class TagSerializer(PretalxSerializer):
    class Meta:
        model = Tag
        fields = ('id', 'tag', 'description', 'color', 'is_public')

    def create(self, validated_data):
        validated_data['event'] = self.event
        return super().create(validated_data)

    def validate_tag(self, value):
        existing_tags = self.event.tags.all()
        if self.instance and self.instance.pk:
            existing_tags = existing_tags.exclude(pk=self.instance.pk)
        if existing_tags.filter(tag=value).exists():
            raise exceptions.ValidationError('Tag already exists in event.')
        return value


@register_serializer()
class SubmissionTypeSerializer(PretalxSerializer):
    class Meta:
        model = SubmissionType
        fields = (
            'id',
            'name',
            'default_duration',
            'deadline',
            'requires_access_code',
        )

    def create(self, validated_data):
        validated_data['event'] = self.event
        return super().create(validated_data)

    def validate_name(self, value):
        existing_types = self.event.submission_types.all()
        if self.instance and self.instance.pk:
            existing_types = existing_types.exclude(pk=self.instance.pk)
        if any(str(stype.name) == str(value) for stype in existing_types):
            raise exceptions.ValidationError('Submission type name already exists in event.')
        return value

    def update(self, instance, validated_data):
        duration_changed = 'duration' in validated_data and validated_data['duration'] != instance.duration
        result = super().update(instance, validated_data)
        if duration_changed:
            instance.update_duration()
        return result


@register_serializer()
class TrackSerializer(PretalxSerializer):
    class Meta:
        model = Track
        fields = (
            'id',
            'name',
            'description',
            'color',
            'position',
            'requires_access_code',
        )

    def create(self, validated_data):
        validated_data['event'] = self.event
        return super().create(validated_data)

    def validate_name(self, value):
        existing_types = self.event.tracks.all()
        if self.instance and self.instance.pk:
            existing_types = existing_types.exclude(pk=self.instance.pk)
        if any(str(track.name) == str(value) for track in existing_types):
            raise exceptions.ValidationError('Track name already exists in event.')
        return value


@register_serializer(versions=CURRENT_VERSIONS)
class SubmissionSerializer(FlexFieldsSerializerMixin, PretalxSerializer):
    submission_type = serializers.PrimaryKeyRelatedField(
        queryset=SubmissionType.objects.none(),
        required=True,
    )
    track = serializers.PrimaryKeyRelatedField(queryset=Track.objects.none(), required=False, allow_null=True)
    tags = serializers.PrimaryKeyRelatedField(queryset=Tag.objects.none(), many=True, required=False)
    image = UploadedFileField(required=False)
    resources = serializers.PrimaryKeyRelatedField(many=True, read_only=True)
    duration = serializers.IntegerField(
        source='get_duration',
        required=False,
        help_text='Effective duration. Legacy writes are supported; use duration_override to preserve inheritance.',
    )
    duration_override = serializers.IntegerField(
        source='duration',
        required=False,
        allow_null=True,
        min_value=0,
        help_text='Explicit duration in minutes, or null to inherit the submission type’s duration.',
    )

    # These fields are SerializerMethodFields rather than direct querysets in order
    # to dynamically filter the shown objects (e.g. only answers to public questions
    # for non-authenticated users, only the slots in the current schedule, etc.)
    # This would not be possible by just setting e.g. self.fields["speakers"].queryset:
    # the .queryset attribute serves to validate write actions, but not to limit read
    # actions!
    speakers = serializers.SerializerMethodField()
    answers = serializers.SerializerMethodField()
    slots = serializers.SerializerMethodField()
    is_featured = serializers.SerializerMethodField()

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._featured_sessions_visible: bool | None = None
        if not self.event:
            return
        self.fields['submission_type'].queryset = self.event.submission_types.all()
        self.fields['track'].queryset = self.event.tracks.all()
        # many=True fields are wrapped in ManyRelatedField; the live queryset lives on child_relation.
        self.fields['tags'].child_relation.queryset = self.event.tags.all()

        has_tracks = False
        if self.event:
            with scope(event=self.event):
                has_tracks = self.event.tracks.exists()
        if not has_tracks:
            self.fields.pop('track', None)
        request_require_fields = [
            'title',
            'abstract',
            'description',
            'notes',
            'image',
            'do_not_record',
            'content_locale',
        ]
        for field in request_require_fields:
            if field not in self.fields:
                continue
            if not getattr(self.event.cfp, f'request_{field}'):
                self.fields.pop(field, None)
            else:
                self.fields[field].required = getattr(self.event.cfp, f'require_{field}')

        request = self.context.get('request')
        is_public_view = bool(request and not can_list_submissions(request, self.event))
        if is_public_view:
            if not self.event.cfp.public_abstract:
                self.fields.pop('abstract', None)
            if not self.event.cfp.public_description:
                self.fields.pop('description', None)
            if not self.event.cfp.public_image:
                self.fields.pop('image', None)
            if not self.event.cfp.public_content_locale:
                self.fields.pop('content_locale', None)

    @extend_schema_field(list[str])
    def get_speakers(self, obj):
        if not self.event:
            return []
        request = self.context.get('request')
        from eventyay.talk_rules.orga import enforces_hide_speaker_names

        team = get_request_team(request) if request else None
        if request and (
            (team is not None and team.force_hide_speaker_names)
            or enforces_hide_speaker_names(request.user, self.event)
            or (
                is_reviewer_only_for_event(request.user, self.event)
                and not can_view_speaker_names(request.user, self.event)
            )
        ):
            return []
        if self.context.get('early_public_read'):
            profiles = early_public_speaker_profiles(self.event).filter(user__in=obj.speakers.all())
        else:
            profiles = SpeakerProfile.objects.filter(event=self.event, user__in=obj.speakers.all()).distinct()
        if serializer := self.get_extra_flex_field('speakers', profiles):
            return serializer.data
        speakers = getattr(obj, 'api_speakers', None)
        if speakers is not None:
            return [speaker.code for speaker in speakers]
        return obj.speakers.values_list('code', flat=True)

    @extend_schema_field(list[int])
    def get_answers(self, obj):
        request = self.context.get('request')
        if self.event and request and not can_list_submissions(request, self.event):
            qs = obj.answers.filter(
                question__event=self.event,
                question__target=TalkQuestionTarget.SUBMISSION,
                question__is_public=True,
            )
            if serializer := self.get_extra_flex_field('answers', qs):
                return serializer.data
            return qs.values_list('pk', flat=True)

        questions = self.context.get('questions', [])
        qs = obj.answers.filter(
            question__in=questions,
            question__event=self.event,
            question__target=TalkQuestionTarget.SUBMISSION,
        )
        if serializer := self.get_extra_flex_field('answers', qs):
            return serializer.data
        return qs.values_list('pk', flat=True)

    @extend_schema_field(list[int])
    def get_slots(self, obj):
        schedule = self.context.get('schedule')
        if not schedule:
            return []
        public_slots = self.context.get('public_slots', True)
        qs = obj.slots.filter(schedule=schedule)
        if public_slots:
            qs = qs.filter(is_visible=True)
        if serializer := self.get_extra_flex_field('slots', qs):
            return serializer.data
        return qs.values_list('pk', flat=True)

    def public_featured_sessions_visible(self) -> bool:
        if self._featured_sessions_visible is None:
            request = self.context.get('request')
            user = getattr(request, 'user', None)
            self._featured_sessions_visible = bool(self.event) and are_featured_submissions_visible(user, self.event)
        return self._featured_sessions_visible

    @extend_schema_field(bool)
    def get_is_featured(self, obj):
        request = self.context.get('request')
        if self.event and request and can_list_submissions(request, self.event):
            return bool(obj.is_featured)
        if not self.public_featured_sessions_visible():
            return False
        return bool(obj.is_featured)

    def to_representation(self, instance):
        data = super().to_representation(instance)
        request = self.context.get('request')
        if not self.event or not request or can_list_submissions(request, self.event):
            return data

        if 'resources' in data:
            public_resource_ids = {
                resource.pk for resource in instance.resources.all() if self.event.cfp.is_resource_public(resource)
            }
            resources = data.get('resources') or []
            if resources and isinstance(resources[0], dict):
                data['resources'] = [resource for resource in resources if resource.get('id') in public_resource_ids]
            else:
                data['resources'] = [resource_id for resource_id in resources if resource_id in public_resource_ids]
        return data

    def create(self, validated_data):
        if not self.event:
            raise serializers.ValidationError('Event is required for submissions.')
        tags_provided = 'tags' in validated_data
        tags_data = validated_data.pop('tags', [])
        image = validated_data.pop('image', None)
        validated_data['event'] = self.event
        if 'get_duration' in validated_data:
            validated_data.setdefault('duration', validated_data.pop('get_duration'))
        if not validated_data.get('content_locale'):
            validated_data['content_locale'] = self.event.locale

        submission = super().create(validated_data)

        if tags_provided:
            submission.tags.set(tags_data)
        if image:
            submission.image.save(Path(image.name).name, image, save=True)
            submission.save(update_fields=('image',))
            submission.process_image('image', generate_thumbnail=True)
        return submission

    @transaction.atomic
    def update(self, instance, validated_data):
        """Keep submission edits and their derived draft slots consistent."""
        if not self.event:
            raise serializers.ValidationError('Event is required for submissions.')
        if 'get_duration' in validated_data:
            validated_data.setdefault('duration', validated_data.pop('get_duration'))
        with scope(event=self.event):
            if {'duration', 'submission_type', 'slot_count'}.intersection(validated_data):
                type(self.event).objects.select_for_update(no_key=True).get(pk=self.event.pk)
            instance.refresh_from_db(from_queryset=Submission.all_objects.select_for_update())
        validated_data = {
            key: value
            for key, value in validated_data.items()
            if key in ('tags', 'image') or value != getattr(instance, key, None)
        }
        tags_provided = 'tags' in validated_data
        tags_data = validated_data.pop('tags', [])
        image = validated_data.pop('image', None)
        validated_data['event'] = self.event
        duration_changed = 'duration' in validated_data and validated_data['duration'] != instance.duration
        duration_changed = duration_changed or (
            'submission_type' in validated_data
            and validated_data['submission_type'].pk != instance.submission_type_id
            and validated_data.get('duration', instance.duration) is None
        )
        slot_count_changed = 'slot_count' in validated_data and validated_data['slot_count'] != instance.slot_count
        track_changed = 'track' in validated_data and validated_data['track'] != instance.track

        submission = super().update(instance, validated_data)

        if tags_provided:
            submission.tags.set(tags_data)
        if image:
            submission.image.save(Path(image.name).name, image)
            submission.process_image('image', generate_thumbnail=True)
        if duration_changed:
            submission.update_duration()
        if slot_count_changed:
            submission.update_talk_slots()
        if track_changed:
            submission.update_review_scores()
        return submission

    class Meta:
        model = Submission
        fields = [
            'code',
            'title',
            'speakers',
            'submission_type',
            'track',
            'tags',
            'state',
            'abstract',
            'description',
            'duration',
            'duration_override',
            'slot_count',
            'content_locale',
            'do_not_record',
            'is_featured',
            'image',
            'resources',
            'slots',
            'answers',
        ]
        read_only_fields = ('code', 'state')
        expandable_fields = {
            'submission_type': (
                'eventyay.api.serializers.submission.SubmissionTypeSerializer',
                {'read_only': True},
            ),
            'tags': (
                'eventyay.api.serializers.submission.TagSerializer',
                {'many': True, 'read_only': True},
            ),
            'track': (
                'eventyay.api.serializers.submission.TrackSerializer',
                {'read_only': True},
            ),
            'resources': (
                'eventyay.api.serializers.submission.ResourceSerializer',
                {'many': True, 'read_only': True},
            ),
        }
        extra_expandable_fields = {
            'slots': (
                'eventyay.api.serializers.schedule.TalkSlotSerializer',
                {'many': True, 'read_only': True, 'omit': ('submission', 'schedule')},
            ),
            'answers': (
                'eventyay.api.serializers.question.AnswerSerializer',
                {'many': True, 'read_only': True},
            ),
            'speakers': (
                'eventyay.api.serializers.speaker.SpeakerSerializer',
                {'many': True, 'read_only': True},
            ),
        }


@register_serializer()
class SubmissionOrgaSerializer(SubmissionSerializer):
    assigned_reviewers = serializers.SlugRelatedField(
        slug_field='code',
        queryset=User.objects.none(),
        required=False,
        many=True,
    )
    is_featured = serializers.BooleanField(required=False)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['reviews'].required = False
        if self.event:
            # many=True → update child_relation queryset
            self.fields['assigned_reviewers'].child_relation.queryset = self.event.reviewers

    def validate_content_locale(self, value):
        if self.event and value not in self.event.content_locales:
            raise serializers.ValidationError(
                f'Invalid locale. Valid choices are: {", ".join(self.event.content_locales)}'
            )
        return value

    def validate_slot_count(self, value):
        if value and value != 1 and not self.event.get_feature_flag('present_multiple_times'):
            raise serializers.ValidationError('Slot count may only be 1 in this event.')
        return value

    class Meta(SubmissionSerializer.Meta):
        fields = SubmissionSerializer.Meta.fields + [
            'pending_state',
            'notes',
            'internal_notes',
            'invitation_token',
            'access_code',
            'review_code',
            'anonymised_data',
            'reviews',
            'assigned_reviewers',
            'is_anonymised',
            'median_score',
            'mean_score',
        ]
        # Reviews and assigned reviewers are currently not expandable because
        # reviewers are also receiving the ReviewerOrgaSerializer, but may
        # not be cleared to see all reviews or who is assigned to which review.
