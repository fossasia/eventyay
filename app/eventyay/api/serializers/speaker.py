from pathlib import Path

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils.functional import cached_property
from django.utils.translation import gettext_lazy as _
from django_scopes import scope
from drf_spectacular.utils import extend_schema_field
from rest_flex_fields.serializers import FlexFieldsSerializerMixin
from rest_framework import exceptions
from rest_framework.serializers import (
    CharField,
    EmailField,
    JSONField,
    SerializerMethodField,
    URLField,
)

from eventyay.api.mixins import PretalxSerializer, filter_public_speaker_answers
from eventyay.api.serializers.availability import (
    AvailabilitiesMixin,
    AvailabilitySerializer,
)
from eventyay.api.serializers.fields import UploadedFileField
from eventyay.api.versions import CURRENT_VERSIONS, register_serializer
from eventyay.base.models.auth import User
from eventyay.base.models.profile import SpeakerProfile, give_account_first_name
from eventyay.base.models.question import TalkQuestionTarget
from eventyay.common.social_links import serialize_social_link
from eventyay.common.text.rich_text import is_empty_rich_text
from eventyay.person.photos import PHOTO_HELP, prepare_speaker_photo
from eventyay.talk_rules.orga import is_reviewer_only_for_event
from eventyay.talk_rules.submission import (
    are_featured_speakers_visible,
    can_list_submissions,
    can_see_stored_featured_speaker_flags,
    get_request_team,
    submissions_for_user,
)


class SpeakerNameField(CharField):
    """The speaker's name for this event; writes go to the event profile only."""

    def get_attribute(self, instance):
        return instance.public_name


@register_serializer(versions=CURRENT_VERSIONS)
class SpeakerSerializer(FlexFieldsSerializerMixin, PretalxSerializer):
    code = CharField(source='user.code', read_only=True)
    fullname = SpeakerNameField(source='display_name')
    avatar_url = URLField(read_only=True)
    avatar_source = SerializerMethodField()
    avatar_license = SerializerMethodField()
    answers = SerializerMethodField()
    submissions = SerializerMethodField()
    social_links = SerializerMethodField()
    is_featured = SerializerMethodField()
    featured_position = SerializerMethodField()

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._featured_speakers_visible: bool | None = None
        if not self.event:
            self.fields.pop('social_links', None)
            return

        request = self.context.get('request')
        is_public_view = bool(request and not request.user.has_perm('base.orga_list_speakerprofile', self.event))

        avatar_hidden = not self.event.cfp.request_avatar or (is_public_view and not self.event.cfp.public_avatar)
        if avatar_hidden:
            self.fields.pop('avatar_url')
        if is_public_view and not self.event.cfp.public_biography:
            self.fields.pop('biography', None)
        if not self.event.cfp.request_job_title or (is_public_view and not self.event.cfp.is_field_public('job_title')):
            self.fields.pop('job_title', None)
        if not self.event.cfp.request_organization or (
            is_public_view and not self.event.cfp.is_field_public('organization')
        ):
            self.fields.pop('organization', None)
        if (
            avatar_hidden
            or not self.event.cfp.request_avatar_source
            or (is_public_view and not self.event.cfp.is_field_public('avatar_source'))
        ):
            self.fields.pop('avatar_source', None)
        if (
            avatar_hidden
            or not self.event.cfp.request_avatar_license
            or (is_public_view and not self.event.cfp.is_field_public('avatar_license'))
        ):
            self.fields.pop('avatar_license', None)
        if not self.event.cfp.request_social_links or (
            is_public_view and not self.event.cfp.is_field_public('social_links')
        ):
            self.fields.pop('social_links', None)

    def to_representation(self, instance):
        data = super().to_representation(instance)
        if self.context.get('early_public_read') and 'submissions' in data:
            # Expanding submissions reads every proposal from the profile, including unconfirmed ones.
            data['submissions'] = self.get_submissions(instance)
        request = self.context.get('request')
        team = get_request_team(request) if request else None
        if self.event and team is not None:
            # Team API tokens are anonymous users; their team's policy decides what is hidden.
            if team.force_hide_speaker_names:
                for field in (
                    'fullname',
                    'email',
                    'biography',
                    'job_title',
                    'organization',
                    'avatar_url',
                    'social_links',
                    'avatar_source',
                    'avatar_license',
                ):
                    data.pop(field, None)
            elif team.force_hide_speaker_emails:
                data.pop('email', None)
        elif self.event and request and request.user.is_authenticated:
            from eventyay.talk_rules.orga import (
                can_view_speaker_emails,
                can_view_speaker_names,
                enforces_hide_speaker_emails,
                enforces_hide_speaker_names,
            )

            hide_names = enforces_hide_speaker_names(request.user, self.event) or (
                is_reviewer_only_for_event(request.user, self.event)
                and not can_view_speaker_names(request.user, self.event)
            )
            hide_emails = enforces_hide_speaker_emails(request.user, self.event) or (
                is_reviewer_only_for_event(request.user, self.event)
                and not can_view_speaker_emails(request.user, self.event)
            )

            if hide_names:
                data.pop('fullname', None)
                data.pop('email', None)
                data.pop('biography', None)
                data.pop('job_title', None)
                data.pop('organization', None)
                data.pop('avatar_url', None)
                data.pop('social_links', None)
                data.pop('avatar_source', None)
                data.pop('avatar_license', None)
            elif hide_emails:
                data.pop('email', None)
        return data

    @staticmethod
    def get_avatar_source(obj):
        if obj.has_photo and obj.photo_source:
            return obj.photo_source

    @staticmethod
    def get_avatar_license(obj):
        if obj.has_photo and obj.photo_license:
            return obj.photo_license

    @cached_property
    def extra_flex_field_config(self):
        config = super().extra_flex_field_config
        expanded, nested = config['expand']
        # Wildcard expansion covered submissions while it was a regular flex-fields expansion.
        if self._contains_wildcard_value(expanded) and 'submissions' not in expanded:
            config['expand'] = ([*expanded, 'submissions'], nested)
        return config

    @cached_property
    def team_token_submissions(self):
        """Submissions a privileged team API token may expand, or None for every other caller."""
        request = self.context.get('request')
        team = get_request_team(request) if request else None
        if not self.event or team is None or team.force_hide_speaker_names:
            return None
        if not can_list_submissions(request, self.event):
            return None
        return submissions_for_user(self.event, request.user, request.eventpermset, team).select_related('event')

    @extend_schema_field(list[str])
    def get_submissions(self, obj):
        submissions = self.context.get('submissions')
        if (
            submissions is not None
            and 'submissions' in self.extra_flex_field_config['expand'][0]
            and self.team_token_submissions is not None
        ):
            submissions = self.team_token_submissions
        if not submissions:
            return []
        submissions = submissions.filter(speakers__in=[obj.user])
        if serializer := self.get_extra_flex_field('submissions', submissions):
            return serializer.data
        return submissions.values_list('code', flat=True)

    @extend_schema_field(list[int])
    def get_answers(self, obj):
        request = self.context.get('request')
        if self.event and request and not request.user.has_perm('base.orga_list_speakerprofile', self.event):
            public_answers = filter_public_speaker_answers(obj.user, is_public_only=True)
            if public_answers is not None:
                if serializer := self.get_extra_flex_field('answers', public_answers):
                    return serializer.data
                return [answer.pk for answer in public_answers]
            qs = obj.answers.filter(
                question__event=self.event,
                question__target=TalkQuestionTarget.SPEAKER,
                question__is_public=True,
            )
            if serializer := self.get_extra_flex_field('answers', qs):
                return serializer.data
            return qs.values_list('pk', flat=True)

        questions = self.context.get('questions', [])
        qs = obj.answers.filter(
            question__in=questions,
            question__event=self.event,
            question__target=TalkQuestionTarget.SPEAKER,
        )
        if serializer := self.get_extra_flex_field('answers', qs):
            return serializer.data
        return qs.values_list('pk', flat=True)

    @extend_schema_field(list[dict])
    def get_social_links(self, obj):
        return [serialize_social_link(link) for link in obj.social_links.all()]

    def public_featured_speakers_visible(self) -> bool:
        if self._featured_speakers_visible is None:
            request = self.context.get('request')
            user = getattr(request, 'user', None)
            self._featured_speakers_visible = bool(self.event) and are_featured_speakers_visible(user, self.event)
        return self._featured_speakers_visible

    @extend_schema_field(bool)
    def get_is_featured(self, obj):
        request = self.context.get('request')
        if self.event and request and can_see_stored_featured_speaker_flags(request, self.event):
            return bool(obj.is_featured)
        if not self.public_featured_speakers_visible():
            return False
        return bool(obj.is_featured)

    @extend_schema_field(int | None)
    def get_featured_position(self, obj):
        request = self.context.get('request')
        if self.event and request and can_see_stored_featured_speaker_flags(request, self.event):
            return obj.position
        if not self.public_featured_speakers_visible():
            return None
        return obj.position if obj.is_featured else None

    def update(self, instance, validated_data):
        availabilities_data = validated_data.pop('availabilities', None)
        profile = super().update(instance, validated_data)
        if availabilities_data is not None:
            self._handle_availabilities(profile, availabilities_data, field='person')
        return profile

    def validate_biography(self, value):
        """Validate biography, rejecting empty content when required and
        normalizing optional empty values to empty string.
        """
        if is_empty_rich_text(value):
            if self.event and self.event.cfp.require_biography:
                from django.utils.translation import gettext_lazy as _

                raise exceptions.ValidationError(_('This field is required.'))
            return ''
        return value

    class Meta:
        model = SpeakerProfile
        fields = (
            'code',
            'fullname',
            'biography',
            'job_title',
            'organization',
            'submissions',
            'avatar_url',
            'avatar_source',
            'avatar_license',
            'is_featured',
            'featured_position',
            'answers',
            'social_links',
        )
        extra_expandable_fields = {
            'answers': (
                'eventyay.api.serializers.question.AnswerSerializer',
                {
                    'many': True,
                    'read_only': True,
                },
            ),
            'submissions': (
                'eventyay.api.serializers.submission.SubmissionSerializer',
                {
                    'many': True,
                    'read_only': True,
                },
            ),
        }


@register_serializer(versions=CURRENT_VERSIONS)
class SpeakerOrgaSerializer(AvailabilitiesMixin, SpeakerSerializer):
    email = EmailField(source='user.email', allow_null=True)
    timezone = CharField(source='user.timezone', read_only=True)
    locale = CharField(source='user.locale', read_only=True)
    availabilities = AvailabilitySerializer(many=True, required=False)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.event:
            for field in ('avatar', 'availabilities', 'biography'):
                if field not in self.fields:
                    continue
                if not getattr(self.event.cfp, f'request_{field}'):
                    self.fields.pop(field, None)
                elif getattr(self.event.cfp, f'require_{field}'):
                    if field == 'avatar' and isinstance(self.instance, SpeakerProfile) and self.instance.has_photo:
                        continue
                    self.fields[field].required = True

    class Meta(SpeakerSerializer.Meta):
        fields = SpeakerSerializer.Meta.fields + (
            'email',
            'timezone',
            'locale',
            'has_arrived',
            'availabilities',
        )


@register_serializer(versions=CURRENT_VERSIONS)
class SpeakerUpdateSerializer(SpeakerOrgaSerializer):
    avatar = UploadedFileField(required=False, source='photo', help_text=PHOTO_HELP)
    avatar_crop = JSONField(
        required=False,
        write_only=True,
        help_text=_('Square crop with x, y, width and height in oriented image pixels. Defaults to a centered square.'),
    )

    def validate(self, attrs):
        attrs = super().validate(attrs)
        crop = attrs.pop('avatar_crop', None)
        if 'photo' in attrs:
            try:
                attrs['photo'] = prepare_speaker_photo(attrs['photo'], crop)
            except ValidationError as exc:
                raise exceptions.ValidationError({'avatar': exc.messages}) from exc
        elif crop is not None:
            raise exceptions.ValidationError({'avatar_crop': _('Please upload a photo with your crop selection.')})
        return attrs

    def update(self, instance, validated_data):
        # The photo belongs to this event's profile; the account photo is left alone.
        avatar = validated_data.pop('photo', None)
        user_fields = validated_data.pop('user', None) or {}
        availabilities_data = validated_data.pop('availabilities', None)
        with transaction.atomic(), scope(event=instance.event):
            # Lock User before SpeakerProfile (same order as delete_event_profile and add_speaker).
            User.objects.select_for_update().filter(pk=instance.user_id).first()
            try:
                locked = SpeakerProfile.objects.select_for_update().get(pk=instance.pk)
            except SpeakerProfile.DoesNotExist as exc:
                raise exceptions.NotFound('This speaker profile no longer exists.') from exc
            if locked.removed_at:
                raise exceptions.PermissionDenied('This speaker profile has been removed for this event.')
            # Save only the submitted columns, so a photo the background task
            # replaced meanwhile is not written back from this loaded copy.
            for key, value in validated_data.items():
                setattr(instance, key, value)
            if validated_data:
                instance.save(update_fields=list(validated_data))
            if availabilities_data is not None:
                self._handle_availabilities(instance, availabilities_data, field='person')
            for key, value in user_fields.items():
                setattr(instance.user, key, value)
                instance.user.save(update_fields=[key])
            # An account without a name takes its first one from the event, as in the profile form.
            give_account_first_name(instance.user, instance.display_name)
            if avatar:
                # Replaced files are deleted by FileCleanupMixin once this commits.
                instance.photo_thumbnail = None
                instance.photo_thumbnail_tiny = None
                instance.photo.save(Path(avatar.name).name, avatar, save=False)
                instance.save(update_fields=['photo', 'photo_thumbnail', 'photo_thumbnail_tiny'])
                instance.queue_photo_processing(processed=True)
        return instance

    def validate_email(self, value):
        if value is None:
            raise exceptions.ValidationError('This field may not be null.')
        value = value.lower()
        if User.objects.exclude(pk=self.instance.pk).filter(email__iexact=value).exists():
            raise exceptions.ValidationError('Email already exists in system.')
        return value

    class Meta(SpeakerOrgaSerializer.Meta):
        fields = SpeakerOrgaSerializer.Meta.fields + ('avatar', 'avatar_crop')
