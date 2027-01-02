import datetime as dt
import json
import logging
from pathlib import Path
from urllib.parse import urlparse

import jwt
from django.db import IntegrityError
from django.db.models import Prefetch
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404
from django.utils.decorators import method_decorator
from django.utils.functional import cached_property
from django.views import View
from django.views.decorators.csrf import csrf_exempt
from django_filters import rest_framework as filters
from django_scopes import scope, scopes_disabled
from drf_spectacular.utils import OpenApiResponse, extend_schema, extend_schema_view
from rest_flex_fields import FIELDS_PARAM, OMIT_PARAM, WILDCARD_VALUES, split_levels
from rest_framework import serializers, status, viewsets
from rest_framework.authentication import SessionAuthentication, get_authorization_header
from rest_framework.decorators import (
    action,
    api_view,
    authentication_classes,
    permission_classes,
)
from rest_framework.exceptions import PermissionDenied
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from eventyay.api.auth.permission import EventPermission
from eventyay.api.documentation import build_expand_docs, build_search_docs
from eventyay.api.mixins import (
    CachedCatalogListMixin,
    EarlySpeakersReadMixin,
    PretalxViewSetMixin,
    WriteRulesMixin,
    prefetch_legacy_submission_speakers,
    prefetch_submission_relations,
)
from eventyay.api.serializers.legacy import (
    LegacySubmissionOrgaSerializer,
    LegacySubmissionReviewerSerializer,
    LegacySubmissionSerializer,
)
from eventyay.api.serializers.submission import (
    SubmissionOrgaSerializer,
    SubmissionSerializer,
    SubmissionTypeSerializer,
    TagSerializer,
    TrackSerializer,
)
from eventyay.api.versions import LEGACY
from eventyay.base.i18n import language
from eventyay.base.models.auth import User
from eventyay.base.models.review import Review
from eventyay.base.models.submission import (
    Submission,
    SubmissionFavouriteDeprecated,
    SubmissionFavouriteDeprecatedSerializer,
    SubmissionStates,
)
from eventyay.base.models.tag import Tag
from eventyay.base.models.track import Track
from eventyay.base.models.type import SubmissionType
from eventyay.base.services.talkimport import import_submission_records
from eventyay.common import exceptions
from eventyay.common.auth import TokenAuthentication
from eventyay.common.exceptions import SubmissionError
from eventyay.common.text.rich_text import is_empty_rich_text
from eventyay.talk_rules.agenda import early_public_submissions
from eventyay.talk_rules.orga import (
    can_view_speaker_names,
    enforces_hide_speaker_names,
    is_reviewer_only_for_event,
)
from eventyay.talk_rules.submission import (
    accepted_featured_submissions,
    are_featured_submissions_visible,
    can_list_submissions,
    can_view_schedule_slots,
    get_request_team,
    questions_for_user,
    speaker_profiles_for_user,
    submissions_for_user,
)


logger = logging.getLogger(__name__)


def is_pdf_url(value: str) -> bool:
    return Path(urlparse(value).path).suffix.lower() == '.pdf'


class AddSpeakerSerializer(serializers.Serializer):
    email = serializers.EmailField(required=True)
    name = serializers.CharField(required=True, allow_blank=False)
    locale = serializers.CharField(required=False, allow_null=True, allow_blank=True)
    biography = serializers.CharField(required=False, allow_blank=True)


class RemoveSpeakerSerializer(serializers.Serializer):
    user = serializers.CharField(required=True)


class SubmissionImportRecordSerializer(serializers.Serializer):
    title = serializers.CharField(required=True, allow_blank=False)
    code = serializers.CharField(required=False, allow_blank=True)
    abstract = serializers.CharField(required=False, allow_blank=True)
    description = serializers.CharField(required=False, allow_blank=True)
    submission_type = serializers.CharField(required=False, allow_blank=True)
    track = serializers.CharField(required=False, allow_blank=True)
    state = serializers.CharField(required=False, allow_blank=True)
    tags = serializers.ListField(
        child=serializers.CharField(),
        required=False,
        allow_empty=True,
    )
    duration = serializers.IntegerField(required=False)
    content_locale = serializers.CharField(required=False, allow_blank=True)
    do_not_record = serializers.BooleanField(required=False)
    is_featured = serializers.BooleanField(required=False)
    notes = serializers.CharField(required=False, allow_blank=True)
    internal_notes = serializers.CharField(required=False, allow_blank=True)
    start = serializers.DateTimeField(required=False)
    end = serializers.DateTimeField(required=False)
    linked_speakers = serializers.ListField(
        child=serializers.CharField(),
        required=False,
        allow_empty=True,
    )
    speakers = serializers.ListField(
        child=serializers.CharField(),
        required=False,
        allow_empty=True,
    )
    room = serializers.CharField(required=False, allow_blank=True)
    slides_link = serializers.URLField(required=False, allow_blank=True)
    slides_links = serializers.ListField(
        child=serializers.URLField(),
        required=False,
        allow_empty=True,
    )
    room_metadata = serializers.JSONField(required=False)
    scheduled_public = serializers.BooleanField(required=False)
    submission_extras = serializers.JSONField(required=False)

    def validate_slides_link(self, value):
        if value and not is_pdf_url(value):
            raise serializers.ValidationError('Slides link must point to a PDF file.')
        return value

    def validate_slides_links(self, value):
        for slide_link in value:
            if slide_link and not is_pdf_url(slide_link):
                raise serializers.ValidationError('Slides links must point to PDF files.')
        return value

    def validate_room_metadata(self, value):
        if value is not None and not isinstance(value, dict):
            raise serializers.ValidationError('room_metadata must be an object.')
        return value

    def validate_submission_extras(self, value):
        if value is not None and not isinstance(value, dict):
            raise serializers.ValidationError('submission_extras must be an object.')
        return value


class SubmissionImportSerializer(serializers.Serializer):
    submissions = SubmissionImportRecordSerializer(many=True, required=True)


class SubmissionImportView(APIView):
    permission_classes = (EventPermission,)
    permission = 'can_change_submissions'
    endpoint = 'submissions'

    @extend_schema(summary='Import Submissions', request=SubmissionImportSerializer)
    def post(self, request, organizer, event):
        serializer = SubmissionImportSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        acting_user = request.user if request.user.is_authenticated else None
        with language(request.LANGUAGE_CODE, request.event.settings.region):
            result = import_submission_records(
                request.event,
                serializer.validated_data['submissions'],
                acting_user,
            )
        return Response(result, status=status.HTTP_200_OK)


with scopes_disabled():

    class SubmissionFilter(filters.FilterSet):
        state = filters.MultipleChoiceFilter(choices=SubmissionStates.get_choices())

        class Meta:
            model = Submission
            fields = ('state', 'content_locale', 'submission_type', 'is_featured')


@extend_schema_view(
    list=extend_schema(
        summary='List Submissions',
        description=(
            'List submissions for this event. For organizers, all event submissions are returned. '
            'Before the schedule is released, if "show featured sessions" is enabled on the event, '
            'accepted featured sessions are publicly returned without requiring organizer permissions. '
            'Once the schedule is released, all public schedule sessions are returned.'
        ),
        parameters=[
            build_search_docs('title', 'speaker.fullname'),
            build_expand_docs(
                'speakers',
                'speakers.answers',
                'track',
                'submission_type',
                'tags',
                'slots',
                'slots.room',
                'answers',
                'answers.question',
                'resources',
            ),
        ],
    ),
    retrieve=extend_schema(
        summary='Show Submission',
        parameters=[
            build_expand_docs(
                'speakers',
                'track',
                'submission_type',
                'tags',
                'slots',
                'slots.room',
                'answers',
                'resources',
            ),
        ],
    ),
    create=extend_schema(
        summary='Create Submission',
        description=(
            'Note that a submission created via the API will start in the submitted state and without speakers. '
            'No notification emails will be sent, and the submission may be in an invalid state '
            '(e.g. if the event has required custom fields).'
        ),
        request=SubmissionOrgaSerializer,
        responses={200: SubmissionOrgaSerializer},
    ),
    update=extend_schema(
        summary='Update Submission',
        request=SubmissionOrgaSerializer,
        responses={200: SubmissionOrgaSerializer},
    ),
    partial_update=extend_schema(
        summary='Update Submission (Partial Update)',
        request=SubmissionOrgaSerializer,
        responses={200: SubmissionOrgaSerializer},
    ),
    destroy=extend_schema(
        summary='Delete Submission',
        description='This endpoint is only available to server administrators.',
    ),
    accept=extend_schema(summary='Accept Submission'),
    reject=extend_schema(summary='Reject Submission'),
    confirm=extend_schema(summary='Confirm Submission'),
    cancel=extend_schema(summary='Cancel Submission'),
    make_submitted=extend_schema(summary='Make Submission Submitted'),
    add_speaker=extend_schema(
        summary='Add Speaker to Submission',
        request=AddSpeakerSerializer,
        responses={200: SubmissionOrgaSerializer},
    ),
    remove_speaker=extend_schema(
        summary='Remove Speaker from Submission',
        request=RemoveSpeakerSerializer,
        responses={200: SubmissionOrgaSerializer},
    ),
)
class SubmissionViewSet(WriteRulesMixin, EarlySpeakersReadMixin, PretalxViewSetMixin, viewsets.ModelViewSet):
    serializer_class = SubmissionSerializer
    queryset = Submission.objects.none()
    lookup_field = 'code__iexact'
    search_fields = ('title', 'speakers__fullname')
    filterset_class = SubmissionFilter
    allow_public_read = True
    write_permission = ('can_change_submissions', 'is_reviewer')
    rules_bypass_permission = 'can_change_submissions'
    # Reviewers may change proposal states when the active review phase allows it.
    write_rules = {
        'accept': 'accept',
        'reject': 'reject',
        'make_submitted': 'state_change',
    }
    permission_map = {
        'make_submitted': 'submission.state_change_submission',
        'add_speaker': 'submission.update_submission',
        'remove_speaker': 'submission.update_submission',
    }
    endpoint = 'submissions'

    def prefetch_legacy_queryset(self, queryset):
        return prefetch_legacy_submission_speakers(
            queryset.prefetch_related('resources'),
            self.event,
        ).order_by('code')

    def get_legacy_queryset(self):  # pragma: no cover
        base_qs = self.prefetch_legacy_queryset(self.event.submissions.all())
        if get_request_team(self.request) is not None and can_list_submissions(self.request, self.event):
            # Team tokens are anonymous users, so go through the track-limit aware queryset.
            return self.prefetch_legacy_queryset(self._visible_submissions())
        if not self.request.user.has_perm('base.orga_list_submission', self.event):
            if self.request.user.has_perm('base.list_schedule', self.event) and self.event.current_schedule:
                talk_submission_ids = self.event.current_schedule.talks.filter(is_visible=True).values_list(
                    'submission_id', flat=True
                )
                return base_qs.filter(pk__in=talk_submission_ids)
            if not self.event.private_testmode_talks_enabled and are_featured_submissions_visible(
                self.request.user, self.event
            ):
                return base_qs.filter(pk__in=accepted_featured_submissions(self.event))
            return Submission.objects.none()
        return base_qs

    def get_legacy_serializer_class(self):  # pragma: no cover
        if self.request.user.has_perm('base.orga_update_submission', self.event):
            return LegacySubmissionOrgaSerializer
        if get_request_team(self.request) is not None and can_list_submissions(self.request, self.event):
            return LegacySubmissionOrgaSerializer
        if self.request.user.has_perm('base.orga_list_submission', self.event):
            return LegacySubmissionReviewerSerializer
        return LegacySubmissionSerializer

    def get_legacy_serializer(self, *args, **kwargs):  # pragma: no cover
        serializer_questions = (self.request.query_params.get('questions') or '').split(',')
        can_view_speakers = self.request.user.has_perm(
            'schedule.list_schedule', self.event
        ) or self.request.user.has_perm('base.orga_list_speakerprofile', self.event)
        hide_speaker_names = enforces_hide_speaker_names(self.request.user, self.event) or (
            is_reviewer_only_for_event(self.request.user, self.event)
            and not can_view_speaker_names(self.request.user, self.event)
        )
        if self.request.user.has_perm('base.orga_list_submission', self.event) and hide_speaker_names:
            can_view_speakers = False
        elif get_request_team(self.request) is not None and can_list_submissions(self.request, self.event):
            # The serializer applies the team's force_hide_speaker_* policy.
            can_view_speakers = True
        if self.request.query_params.get('anon'):
            can_view_speakers = False
        return super().get_serializer(
            *args,
            can_view_speakers=can_view_speakers,
            event=self.event,
            questions=serializer_questions,
            **kwargs,
        )

    def get_serializer_class(self):
        if self.api_version == LEGACY:  # pragma: no cover
            return self.get_legacy_serializer_class()
        return super().get_serializer_class()

    def get_unversioned_serializer_class(self):
        if self.is_orga:
            return SubmissionOrgaSerializer
        return SubmissionSerializer

    def list_fields(self) -> set[str]:
        # Match flex-fields' repeated and bracketed parameters as well as comma-separated lists.
        def values(name: str) -> list[str]:
            params = self.request.query_params
            items = params.getlist(name) or params.getlist(f'{name}[]')
            return items[0].split(',') if len(items) == 1 else items

        fields, _ = split_levels(values(FIELDS_PARAM))
        omitted, nested_omits = split_levels(values(OMIT_PARAM))
        if not fields or set(fields).intersection(WILDCARD_VALUES or ()):
            fields = self.get_unversioned_serializer_class().Meta.fields
        return set(fields) - (set(omitted) - nested_omits.keys())

    @cached_property
    def is_orga(self):
        if not self.event:
            return False
        if self.request.user.has_perm('base.orga_list_submission', self.event):
            return True
        eventpermset = getattr(self.request, 'eventpermset', set())
        return 'can_change_submissions' in eventpermset

    def get_serializer(self, *args, **kwargs):
        if self.api_version == LEGACY:  # pragma: no cover
            return self.get_legacy_serializer(*args, **kwargs)
        return super().get_serializer(*args, **kwargs)

    @cached_property
    def speaker_profiles_for_user(self):
        if not self.event:
            return
        if get_request_team(self.request) is not None and can_list_submissions(self.request, self.event):
            # Team API tokens authenticate as AnonymousUser, so derive speakers from what the token can list.
            return speaker_profiles_for_user(self.event, self.request.user, submissions=self._visible_submissions())
        return speaker_profiles_for_user(self.event, self.request.user)

    def get_serializer_context(self):
        context = super().get_serializer_context()
        if not self.event:
            return context
        context['questions'] = questions_for_user(self.request, self.event, self.request.user)
        context['speakers'] = self.speaker_profiles_for_user
        # Slots carry the date and room, which early session pages and pre-release featured reads must not reveal.
        context['schedule'] = (
            None
            if self.is_early_public_read or not can_view_schedule_slots(self.request, self.event)
            else self.event.current_schedule
        )
        context['public_slots'] = not self.has_perm('delete')
        return context

    def _visible_submissions(self):
        """Submissions visible to the caller; team tokens act through their team's permissions."""
        return submissions_for_user(
            self.event,
            self.request.user,
            getattr(self.request, 'eventpermset', None),
            get_request_team(self.request),
        )

    def get_queryset(self):
        if self.api_version == LEGACY:  # pragma: no cover
            return self.get_legacy_queryset()
        if not self.event:
            # This is just during api doc creation
            return self.queryset
        if self.is_early_public_read:
            queryset = early_public_submissions(self.event).order_by('code')
        else:
            queryset = self._visible_submissions().order_by('code')
        if self.action == 'list':
            fields = self.list_fields()
            queryset = queryset.prefetch_related(*(name for name in ('tags', 'resources') if name in fields))
            if self.is_orga and fields.intersection({'reviews', 'median_score', 'mean_score'}):
                with scope(event=self.event):
                    queryset = queryset.prefetch_related(
                        Prefetch('reviews', queryset=Review.objects.only('submission_id', 'score'))
                    )
            if self.is_orga and 'assigned_reviewers' in fields:
                queryset = queryset.prefetch_related(Prefetch('assigned_reviewers', queryset=User.objects.only('code')))
        expanded_fields = list(
            self.check_expanded_fields(
                'speakers',
                'speakers.user',
                'answers.question',
                'answers.question.tracks',
                'answers.question.submission_types',
                'slots.room',
                'answers',
            )
        )
        if self.action != 'list':
            expanded_fields.extend(self.check_expanded_fields('resources'))
        return prefetch_submission_relations(
            queryset,
            self.event,
            expanded_fields,
            speaker_codes_only=self.action == 'list' and 'speakers' not in expanded_fields,
        )

    def perform_destroy(self, request, *args, **kwargs):
        self.get_object().remove(force=True, person=self.request.user)

    def update_submission_status(self, request, transition: str) -> Response:
        submission = self.get_object()
        try:
            getattr(submission, transition)(person=request.user, orga=True)
            return Response(SubmissionOrgaSerializer(submission).data)
        except SubmissionError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        except Exception:
            # Preserve the status actions' JSON response for unexpected failures.
            logger.exception('Submission status update failed for transition %s', transition)
            return Response(
                {'detail': 'Could not update submission status.'},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

    @action(detail=True, methods=['POST'])
    def accept(self, request, **kwargs):
        return self.update_submission_status(request, 'accept')

    @action(detail=True, methods=['POST'])
    def reject(self, request, **kwargs):
        return self.update_submission_status(request, 'reject')

    @action(detail=True, methods=['POST'])
    def confirm(self, request, **kwargs):
        return self.update_submission_status(request, 'confirm')

    @action(detail=True, methods=['POST'])
    def cancel(self, request, **kwargs):
        return self.update_submission_status(request, 'cancel')

    @action(detail=True, methods=['POST'], url_path='make-submitted')
    def make_submitted(self, request, **kwargs):
        return self.update_submission_status(request, 'make_submitted')

    @action(detail=True, methods=['POST'], url_path='add-speaker')
    def add_speaker(self, request, **kwargs):
        serializer = AddSpeakerSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        submission = self.get_object()

        if submission.event.cfp.require_biography:
            provided_bio = data.get('biography')
            if provided_bio and is_empty_rich_text(provided_bio):
                provided_bio = None

            user = User.objects.filter(email__iexact=data['email']).first()
            profile = user.event_profile(submission.event) if user else None

            final_biography = provided_bio if provided_bio else (profile.biography if profile else '')
            if is_empty_rich_text(final_biography):
                return Response({'biography': ['This field is required.']}, status=status.HTTP_400_BAD_REQUEST)

            # Update data so we don't pass empty rich text to add_speaker
            data['biography'] = provided_bio

        submission.add_speaker(
            email=data['email'], name=data.get('name'), locale=data.get('locale'), biography=data.get('biography')
        )
        submission.refresh_from_db()
        return Response(SubmissionOrgaSerializer(submission).data)

    @action(detail=True, methods=['POST'], url_path='remove-speaker')
    def remove_speaker(self, request, **kwargs):
        serializer = RemoveSpeakerSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        submission = self.get_object()
        speaker = submission.speakers.filter(code=serializer.validated_data['user']).first()
        if not speaker:  # pragma: no cover
            return Response({'detail': 'Speaker not found.'}, status=status.HTTP_400_BAD_REQUEST)
        submission.remove_speaker(speaker, user=self.request.user)
        submission.refresh_from_db()
        return Response(SubmissionOrgaSerializer(submission).data)


@extend_schema(
    summary='List favourite submissions',
    description='This endpoint is used by the schedule widget and uses session authentication.',
    responses={
        status.HTTP_200_OK: list[str],
    },
)
@api_view(['GET'])
@permission_classes([IsAuthenticated])
@authentication_classes((SessionAuthentication, TokenAuthentication))
def favourites_view(request, event):
    if not request.user.has_perm('base.list_schedule', request.event):
        raise PermissionDenied()
    return Response(
        [sub.code for sub in Submission.objects.filter(favourites__user__in=[request.user], event=request.event)]
    )


@extend_schema(
    summary='Add or remove a submission from favourites',
    description='This endpoint is used by the schedule widget and uses session authentication.',
    request=None,
    responses={
        status.HTTP_200_OK: {},
        status.HTTP_404_NOT_FOUND: OpenApiResponse(description='Submission not found.'),
    },
)
@api_view(['POST', 'DELETE'])
@permission_classes([IsAuthenticated])
@authentication_classes((SessionAuthentication, TokenAuthentication))
def favourite_view(request, event, code):
    if not request.user.has_perm('base.list_schedule', request.event):
        raise PermissionDenied()
    submission = submissions_for_user(request.event, request.user).filter(code__iexact=code).first()
    if not submission:
        raise Http404

    if request.method == 'POST':
        submission.add_favourite(request.user)
    else:
        submission.remove_favourite(request.user)
    return Response({})


@extend_schema(
    summary='Merge local favourites with server-side favourites',
    description=(
        'Accepts a list of submission codes the client collected while '
        'unauthenticated (localStorage). Returns the full merged list of '
        'favourite codes for this user + event.'
    ),
    request=list[str],
    responses={
        status.HTTP_200_OK: list[str],
    },
)
@api_view(['POST'])
@permission_classes([IsAuthenticated])
@authentication_classes((SessionAuthentication, TokenAuthentication))
def favourites_merge_view(request, event):
    if not request.user.has_perm('base.list_schedule', request.event):
        raise PermissionDenied()

    local_codes = request.data
    if not isinstance(local_codes, list):
        return Response(
            {'detail': 'Expected a JSON array of submission codes.'},
            status=status.HTTP_400_BAD_REQUEST,
        )

    existing = set(
        Submission.objects.filter(favourites__user=request.user, event=request.event).values_list('code', flat=True)
    )

    eligible = submissions_for_user(request.event, request.user).filter(
        code__in=[c for c in local_codes if c not in existing]
    )
    for sub in eligible:
        sub.add_favourite(request.user)

    merged = list(
        Submission.objects.filter(favourites__user=request.user, event=request.event).values_list('code', flat=True)
    )
    return Response(merged)


@extend_schema_view(
    list=extend_schema(summary='List tags', parameters=[build_search_docs('tag')]),
    retrieve=extend_schema(summary='Show Tags'),
    create=extend_schema(summary='Create Tags'),
    update=extend_schema(summary='Update Tags'),
    partial_update=extend_schema(summary='Update Tags (Partial Update)'),
    destroy=extend_schema(summary='Delete Tags'),
)
class TagViewSet(WriteRulesMixin, CachedCatalogListMixin, PretalxViewSetMixin, viewsets.ModelViewSet):
    serializer_class = TagSerializer
    queryset = Tag.objects.none()
    endpoint = 'tags'
    search_fields = ('tag',)
    allow_public_read = True
    write_permission = ('can_change_submissions', 'is_reviewer')
    rules_bypass_permission = 'can_change_submissions'
    # Reviewers may create or change tags when the active review phase allows it.
    write_rules = {
        'create': 'create',
        'update': 'update',
        'partial_update': 'update',
        'destroy': 'delete',
    }
    catalog_name = 'tags'
    catalog_max_age = 3600

    def get_queryset(self):
        return self.event.tags.all().order_by('pk')


class SubmissionFavouriteDeprecatedView(View):
    """DEPRECATED: Use /submissions/favourites/ and /submissions/{code}/favourite/ instead.

    A view for handling user's favourite talks.

    - GET: Retrieve the list of favourite talks for the authenticated user.
    - PUT: Add talks to the user's favourite list.
    """

    @method_decorator(csrf_exempt)
    def dispatch(self, request, *args, **kwargs):
        import warnings

        warnings.warn(
            'SubmissionFavouriteDeprecatedView is deprecated, '
            'use /submissions/favourites/ and /submissions/{code}/favourite/',
            DeprecationWarning,
            stacklevel=2,
        )
        return super().dispatch(request, *args, **kwargs)

    def get(self, request, *args, **kwargs) -> JsonResponse:
        """
        Handle GET requests to retrieve the list of favourite talks
        """
        try:
            user_id = request.user.id
            # user_id = 52
            fav_talks = get_object_or_404(SubmissionFavouriteDeprecated, user=user_id)
            return JsonResponse(fav_talks.talk_list, safe=False)
        except Http404:
            # As user not have any favourite talk yet
            return JsonResponse([], safe=False)
        except Exception:
            logger.exception('Could not retrieve favourite submissions')
            return JsonResponse(
                {'error': 'Favourite submissions are temporarily unavailable.'},
                safe=False,
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

    @staticmethod
    def post(request, *args, **kwargs) -> JsonResponse:
        """
        Handle POST requests to add talks to the user's favourite list.
        """
        try:
            user_id = request.user.id
            if user_id is None:
                user_id = SubmissionFavouriteDeprecatedView.get_user_from_token(
                    request, request.event.venueless_settings
                )
            talk_list = json.loads(request.body.decode())
            talk_list_valid = []
            for talk in talk_list:
                with scopes_disabled():
                    if Submission.objects.filter(code=talk).exists():
                        talk_list_valid.append(talk)

            data = {'user': user_id, 'talk_list': talk_list_valid}
            serializer = SubmissionFavouriteDeprecatedSerializer(data=data)
            if serializer.is_valid():
                fav_talks = serializer.save(user_id, talk_list_valid)
                # Legacy video sync removed — video app now uses the same REST API
            else:
                logger.error('Validation error: %s', serializer.errors)
                return JsonResponse(
                    {'error': serializer.errors},
                    safe=False,
                    status=status.HTTP_400_BAD_REQUEST,
                )

            return JsonResponse(fav_talks.talk_list, safe=False, status=status.HTTP_200_OK)

        except Http404:
            logger.info("User not login yet, so can't add favourite talks.")
            return JsonResponse('user_not_logged_in', safe=False, status=status.HTTP_400_BAD_REQUEST)
        except IntegrityError:
            logger.exception('Could not save favourite submissions')
            return JsonResponse({'error': 'Could not save favourite submissions.'}, status=status.HTTP_400_BAD_REQUEST)
        except Exception:
            logger.exception('Could not save favourite submissions')
            return JsonResponse(
                {'error': 'Favourite submissions are temporarily unavailable.'},
                safe=False,
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

    @staticmethod
    def get_user_video_token(user_code, video_settings):
        iat = dt.datetime.now(dt.UTC)
        exp = iat + dt.timedelta(days=30)
        payload = {
            'iss': video_settings.issuer,
            'aud': video_settings.audience,
            'exp': exp,
            'iat': iat,
            'uid': user_code,
        }
        token = jwt.encode(payload, video_settings.secret, algorithm='HS256')
        return token

    @staticmethod
    def get_user_from_token(request, video_settings):
        auth_header = get_authorization_header(request).split()
        if not auth_header:
            raise Http404
        if auth_header and auth_header[0].lower() == b'bearer':
            if len(auth_header) == 1:
                raise exceptions.AuthenticationFailedError('Invalid token header. No credentials provided.')
            elif len(auth_header) > 2:
                raise exceptions.AuthenticationFailedError(
                    'Invalid token header. Token string should not contain spaces.'
                )
        token_decode = jwt.decode(
            auth_header[1],
            video_settings.secret,
            algorithms=['HS256'],
            audience=video_settings.audience,
            issuer=video_settings.issuer,
        )
        user_code = token_decode.get('uid')
        return get_object_or_404(User, code=user_code).id


@extend_schema_view(
    list=extend_schema(summary='List Submission Types', parameters=[build_search_docs('name')]),
    retrieve=extend_schema(summary='Show Submission Types'),
    create=extend_schema(summary='Create Submission Types'),
    update=extend_schema(summary='Update Submission Types'),
    partial_update=extend_schema(summary='Update Submission Types (Partial Update)'),
    destroy=extend_schema(summary='Delete Submission Types'),
)
class SubmissionTypeViewSet(CachedCatalogListMixin, PretalxViewSetMixin, viewsets.ModelViewSet):
    serializer_class = SubmissionTypeSerializer
    queryset = SubmissionType.objects.none()
    endpoint = 'submission-types'
    search_fields = ('name',)
    allow_public_read = True
    write_permission = 'can_change_event_settings'
    catalog_name = 'submission-types'
    catalog_max_age = 3600

    def get_queryset(self):
        return self.event.submission_types.all()


@extend_schema_view(
    list=extend_schema(summary='List Tracks', parameters=[build_search_docs('name')]),
    retrieve=extend_schema(summary='Show Tracks'),
    create=extend_schema(summary='Create Tracks'),
    update=extend_schema(summary='Update Tracks'),
    partial_update=extend_schema(summary='Update Tracks (Partial Update)'),
    destroy=extend_schema(summary='Delete Tracks'),
)
class TrackViewSet(CachedCatalogListMixin, PretalxViewSetMixin, viewsets.ModelViewSet):
    serializer_class = TrackSerializer
    queryset = Track.objects.none()
    endpoint = 'tracks'
    search_fields = ('name',)
    allow_public_read = True
    write_permission = 'can_change_event_settings'
    catalog_name = 'tracks'
    catalog_max_age = 3600

    def get_queryset(self):
        return self.event.tracks.all()
