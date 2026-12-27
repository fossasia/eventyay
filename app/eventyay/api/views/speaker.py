from django.db.models import Q
from django.utils.functional import cached_property
from django_filters.rest_framework import DjangoFilterBackend
from drf_spectacular.utils import extend_schema, extend_schema_view
from rest_framework import filters, mixins, serializers, status, viewsets
from rest_framework.permissions import SAFE_METHODS
from rest_framework.response import Response
from rest_framework.views import APIView

from eventyay.api.auth.permission import EventPermission
from eventyay.api.documentation import build_expand_docs, build_search_docs
from eventyay.api.mixins import EarlySpeakersReadMixin, PretalxViewSetMixin, prefetch_speaker_profiles
from eventyay.api.serializers.legacy import (
    LegacySpeakerOrgaSerializer,
    LegacySpeakerReviewerSerializer,
    LegacySpeakerSerializer,
)
from eventyay.api.serializers.speaker import (
    SpeakerOrgaSerializer,
    SpeakerSerializer,
    SpeakerUpdateSerializer,
)
from eventyay.api.versions import LEGACY
from eventyay.base.i18n import language
from eventyay.base.models.profile import SpeakerProfile
from eventyay.base.services.talkimport import import_speaker_records
from eventyay.talk_rules.agenda import (
    can_view_wip_schedule,
    early_public_speaker_profiles,
    early_public_submissions,
)
from eventyay.talk_rules.person import is_only_reviewer
from eventyay.talk_rules.submission import (
    are_featured_speakers_visible,
    public_featured_speaker_profiles,
    questions_for_user,
    speaker_profiles_for_user,
    submissions_for_user,
)


class SpeakerSearchFilter(filters.SearchFilter):
    def get_search_fields(self, view, request):
        if view.is_orga:
            return ('display_name', 'user__fullname', 'user__email')
        return ('display_name',)

    def filter_queryset(self, request, queryset, view):
        if view.is_orga:
            return super().filter_queryset(request, queryset, view)
        # The public never gets removed profiles, with or without a search term.
        queryset = queryset.filter(removed_at__isnull=True)
        # Match the name the public sees: the event name, or the account name
        # only where the event has none.
        no_event_name = Q(display_name__isnull=True) | Q(display_name='')
        for term in self.get_search_terms(request):
            queryset = queryset.filter(
                Q(display_name__icontains=term) | (no_event_name & Q(user__fullname__icontains=term))
            )
        return queryset


class SpeakerImportRecordSerializer(serializers.Serializer):
    identifier = serializers.CharField(required=False, allow_blank=True)
    email = serializers.EmailField(required=True)
    full_name = serializers.CharField(required=False, allow_blank=True)
    first_name = serializers.CharField(required=False, allow_blank=True)
    last_name = serializers.CharField(required=False, allow_blank=True)
    biography = serializers.CharField(required=False, allow_blank=True)
    locale = serializers.CharField(required=False, allow_blank=True)
    linked_submissions = serializers.ListField(
        child=serializers.CharField(),
        required=False,
        allow_empty=True,
    )
    avatar_url = serializers.URLField(required=False, allow_blank=True)
    avatar_source = serializers.CharField(required=False, allow_blank=True)
    avatar_license = serializers.CharField(required=False, allow_blank=True)
    is_featured = serializers.BooleanField(required=False)
    featured_position = serializers.IntegerField(required=False, allow_null=True, min_value=0)
    speaker_extras = serializers.JSONField(required=False)

    def validate_speaker_extras(self, value):
        if value is not None and not isinstance(value, dict):
            raise serializers.ValidationError('speaker_extras must be an object.')
        return value


class SpeakerImportSerializer(serializers.Serializer):
    speakers = SpeakerImportRecordSerializer(many=True, required=True)


class SpeakerImportView(APIView):
    permission_classes = (EventPermission,)
    permission = 'can_change_submissions'
    endpoint = 'speakers'

    @extend_schema(summary='Import Speakers', request=SpeakerImportSerializer)
    def post(self, request, organizer, event):
        serializer = SpeakerImportSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        acting_user = request.user if request.user.is_authenticated else None
        with language(request.LANGUAGE_CODE, request.event.settings.region):
            result = import_speaker_records(
                request.event,
                serializer.validated_data['speakers'],
                acting_user,
            )
        return Response(result, status=status.HTTP_200_OK)


@extend_schema_view(
    list=extend_schema(
        summary='List Speakers',
        description=(
            'List speakers for this event. For organizers, all event speakers are returned. '
            'Before the schedule is released, if "show featured speakers" is enabled on the event, '
            'featured speakers of accepted sessions are publicly returned in organizer-configured order '
            'without requiring organizer permissions. Once the schedule is released, all public schedule '
            'speakers are returned.'
        ),
        parameters=[
            build_search_docs(
                'name',
                extra_description='Organizer search also includes email addresses.',
            ),
            build_expand_docs('submissions', 'answers', 'answers.question'),
        ],
    ),
    retrieve=extend_schema(
        summary='Show Speaker',
        parameters=[
            build_expand_docs('submissions', 'answers', 'answers.question'),
        ],
    ),
    update=extend_schema(
        summary='Update Speaker',
        request=SpeakerUpdateSerializer,
        responses={200: SpeakerOrgaSerializer},
    ),
    partial_update=extend_schema(
        summary='Update Speaker (Partial Update)',
        request=SpeakerUpdateSerializer,
        responses={200: SpeakerOrgaSerializer},
    ),
)
class SpeakerViewSet(
    EarlySpeakersReadMixin,
    PretalxViewSetMixin,
    mixins.RetrieveModelMixin,
    mixins.UpdateModelMixin,
    mixins.ListModelMixin,
    viewsets.GenericViewSet,
):
    serializer_class = SpeakerSerializer
    queryset = SpeakerProfile.objects.none()
    lookup_field = 'user__code__iexact'
    search_fields = ('display_name', 'user__fullname', 'user__email')
    endpoint = 'speakers'
    allow_public_read = True
    write_permission = 'can_change_submissions'
    filter_backends = (SpeakerSearchFilter, DjangoFilterBackend)

    def get_legacy_serializer_class(self):  # pragma: no cover
        if self.request.user.has_perm('base.orga_update_submission', self.event):
            return LegacySpeakerOrgaSerializer
        if self.request.user.has_perm('base.orga_list_speakerprofile', self.event):
            return LegacySpeakerReviewerSerializer
        return LegacySpeakerSerializer

    def get_legacy_queryset(self):  # pragma: no cover
        if self.request.user.has_perm('base.orga_list_speakerprofile', self.event):
            return SpeakerProfile.objects.filter(event=self.event, user__isnull=False).order_by('pk')
        if self.event.current_schedule and self.event.get_feature_flag('show_schedule'):
            return (
                SpeakerProfile.objects.filter(
                    event=self.event,
                    user__submissions__pk__in=self.event.current_schedule.talks.filter(is_visible=True).values_list(
                        'submission_id', flat=True
                    ),
                )
                .distinct()
                .order_by('pk')
            )
        if not self.event.private_testmode_talks_enabled and are_featured_speakers_visible(
            self.request.user, self.event
        ):
            return public_featured_speaker_profiles(self.event)
        return SpeakerProfile.objects.none()

    def get_serializer(self, *args, **kwargs):
        if self.api_version == LEGACY:  # pragma: no cover
            kwargs['questions'] = (self.request.query_params.get('questions') or '').split(',')
            kwargs['event'] = self.event
        return super().get_serializer(*args, **kwargs)

    @cached_property
    def is_orga(self):
        return self.event and self.request.user.has_perm('base.orga_list_submission', self.event)

    def get_serializer_class(self):
        if self.api_version == LEGACY:  # pragma: no cover
            return self.get_legacy_serializer_class()
        return super().get_serializer_class()

    def get_unversioned_serializer_class(self):
        if self.is_orga:
            if self.request.method not in SAFE_METHODS:
                return SpeakerUpdateSerializer
            return SpeakerOrgaSerializer
        return SpeakerSerializer

    @cached_property
    def submissions_for_user(self):
        if self.is_early_public_read:
            return early_public_submissions(self.event).select_related('event')
        return submissions_for_user(self.event, self.request.user).select_related('event')

    def get_serializer_context(self):
        context = super().get_serializer_context()
        if not self.event:
            return context
        context['questions'] = questions_for_user(self.request, self.event, self.request.user)
        # We don’t need to check for anonymisation here, because endpoint access implies
        # that the user isn’t restricted to anonymised content.
        context['submissions'] = self.submissions_for_user
        return context

    def list_speakers_from_public_rules(self):
        """Public callers who are not reading a schedule, review queue, or WIP list."""
        user = self.request.user
        if self.is_orga:
            return False
        if self.event.current_schedule and user.has_perm('base.list_schedule', self.event):
            return False
        if not user.is_anonymous and is_only_reviewer(user, self.event):
            return False
        wip = self.event.wip_schedule
        if not user.is_anonymous and wip and can_view_wip_schedule(user, self.event):
            return False
        return True

    def get_queryset(self):
        if self.api_version == LEGACY:  # pragma: no cover
            queryset = self.get_legacy_queryset() or self.queryset
            return queryset.select_related('user', 'event', 'event__cfp').prefetch_related('social_links')
        if not self.event:
            # This is just during api doc creation
            return self.queryset
        if self.is_early_public_read:
            profiles = early_public_speaker_profiles(self.event)
            if not self.event.private_testmode_talks_enabled and are_featured_speakers_visible(
                self.request.user, self.event
            ):
                featured = public_featured_speaker_profiles(self.event)
                profiles = SpeakerProfile.objects.filter(
                    Q(pk__in=profiles.values('pk'))
                    | (Q(pk__in=featured.values('pk')) & ~Q(user_id__in=profiles.values('user_id')))
                )
            queryset = profiles.order_by('pk')
        elif self.list_speakers_from_public_rules():
            # Featured sessions must not fill the speaker list when featured speakers are hidden.
            if not self.event.private_testmode_talks_enabled and are_featured_speakers_visible(
                self.request.user, self.event
            ):
                queryset = public_featured_speaker_profiles(self.event)
            else:
                queryset = SpeakerProfile.objects.none()
        else:
            queryset = speaker_profiles_for_user(
                self.event, self.request.user, submissions=self.submissions_for_user
            ).order_by('pk')
        queryset = prefetch_speaker_profiles(queryset, self.event)
        if fields := self.check_expanded_fields(
            'answers.question',
            'answers.question.tracks',
            'answers.question.submission_types',
            'submissions',
            'submissions.track',
            'submissions.submission_type',
        ):
            prefetches = [f'user__{field.replace(".", "__")}' for field in fields]
            queryset = queryset.prefetch_related(*prefetches)
        return queryset
