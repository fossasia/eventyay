from collections import defaultdict
from urllib.parse import urlencode
from uuid import uuid4

from django import forms
from django.conf import settings
from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Case, Count, Exists, F, IntegerField, OuterRef, Prefetch, Q, Value, When
from django.db.models.expressions import OrderBy
from django.db.models.functions import Coalesce, NullIf
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils.functional import cached_property
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext_lazy as _
from django.utils.translation import ngettext
from django.views.generic import DetailView, FormView, ListView, View
from django_context_decorator import context
from django_scopes import scope, scopes_disabled

from eventyay.agenda.views.utils import clear_schedule_caches
from eventyay.base.models import Answer, SpeakerProfile, Submission, User, Voucher
from eventyay.base.models.base import CachedFile
from eventyay.base.models.information import SpeakerInformation
from eventyay.base.models.mail import MailTemplateRoles
from eventyay.base.models.profile import REMOVED_SPEAKER_NAME
from eventyay.base.models.speaker_voucher import (
    SpeakerVoucher,
    SpeakerVoucherSettings,
    SpeakerVoucherStatus,
)
from eventyay.base.models.submission import SubmissionStates, load_speaker_event_names
from eventyay.base.services.orderimport import parse_csv
from eventyay.base.services.speaker_vouchers import (
    assignment_needs_replacement,
    batch_template_voucher,
    cancel_speaker_voucher,
    profiles_needing_voucher,
    send_speaker_vouchers_task,
    speaker_has_email,
    speaker_summary_counts,
    speaker_voucher_needs_new_code,
    speaker_voucher_row_state,
    validate_batch_voucher_creation,
    voucher_redeem_url,
)
from eventyay.base.services.stale_cache import bump_schedule_cache_version_on_commit
from eventyay.base.services.talkimport import import_speakers
from eventyay.base.templatetags.rich_text import compile_email_body
from eventyay.base.views.tasks import AsyncAction
from eventyay.common.exceptions import SendMailException
from eventyay.common.permissions import is_admin_mode_active
from eventyay.common.text.phrases import phrases
from eventyay.common.urls import build_absolute_uri
from eventyay.common.views.generic import CreateOrUpdateView, OrgaCRUDView
from eventyay.common.views.mixins import (
    ActionConfirmMixin,
    ActionFromUrl,
    EventPermissionRequired,
    Filterable,
    ImportProcessRedirectMixin,
    PaginationMixin,
    PermissionRequired,
    Sortable,
)
from eventyay.consts import SizeKey
from eventyay.eventyay_common.services.email import (
    EMAIL_UNAVAILABLE,
    is_email_claimed_elsewhere,
    is_email_conflict_error,
    lock_email,
)
from eventyay.helpers.http import redirect_to_local_url
from eventyay.mail.context import get_mail_context
from eventyay.orga.forms.importers import SpeakerImportProcessForm, csv_sample_values
from eventyay.orga.forms.speaker import SpeakerVoucherSettingsForm
from eventyay.orga.forms.submission import SubmissionForm
from eventyay.orga.utils.speakers import get_speaker_detail, viewer_is_reviewer_only
from eventyay.person.forms import (
    SpeakerFilterForm,
    SpeakerInformationForm,
    SpeakerProfileForm,
)
from eventyay.person.social_link_mixin import SpeakerSocialLinksMixin
from eventyay.submission.forms import TalkQuestionsForm
from eventyay.talk_rules.person import is_only_reviewer
from eventyay.talk_rules.submission import (
    limit_for_reviewers,
    speaker_profiles_for_user,
    submissions_for_user,
)
from eventyay.talk_rules.tracks import apply_track_limit, get_allowed_tracks


def speaker_name_expression() -> Case:
    return Case(
        When(removed_at__isnull=False, then=Value(str(REMOVED_SPEAKER_NAME))),
        default=Coalesce(NullIf(F('display_name'), Value('')), F('user__fullname')),
    )


class SpeakerList(EventPermissionRequired, Sortable, Filterable, PaginationMixin, ListView):
    template_name = 'orga/speaker/list.html'
    context_object_name = 'speakers'
    default_filters = ('user__email__icontains', 'speaker_name__icontains')
    sortable_fields = (
        'position',
        'user__email',
        'speaker_name',
        'is_featured',
        'accepted_submission_count',
        'submission_count',
        'has_arrived',
    )
    default_sort_field = 'position'
    sort_aliases = {'user__fullname': 'speaker_name'}
    secondary_sort = {
        'position': ('speaker_name',),
        'is_featured': ('position', 'speaker_name'),
        'accepted_submission_count': ('speaker_name',),
        'submission_count': ('speaker_name',),
        'voucher_sort': ('speaker_name',),
        'has_arrived': ('speaker_name',),
    }
    permission_required = 'base.orga_list_speakerprofile'

    @context
    @cached_property
    def speaker_vouchers_enabled(self) -> bool:
        """On when a voucher batch (tag) is selected; ignore legacy enabled flag."""
        try:
            with scope(event=self.request.event):
                return bool(self.request.event.speaker_voucher_settings.voucher_tag)
        except SpeakerVoucherSettings.DoesNotExist:
            return False

    def _speaker_list_ordering(self, *, descending=False):
        direction = (
            OrderBy(F('position'), descending=True, nulls_last=True)
            if descending
            else OrderBy(F('position'), nulls_last=True)
        )
        return (direction, 'speaker_name')

    def _ensure_sortable_fields(self) -> None:
        # Only allow voucher sorting when the feature is enabled and annotated.
        if self.speaker_vouchers_enabled and 'voucher_sort' not in self.sortable_fields:
            self.sortable_fields = (*type(self).sortable_fields, 'voucher_sort')

    @context
    def current_sort(self) -> str:
        self._ensure_sortable_fields()
        return super().current_sort()

    def sort_queryset(self, qs):
        self._ensure_sortable_fields()
        sort_key = self._normalize_sort_key(self.request.GET.get('sort') or '')
        if not sort_key or sort_key == 'default':
            sort_key = getattr(self, 'default_sort_field', None) or ''
        plain_key = sort_key[1:] if sort_key.startswith('-') else sort_key
        if plain_key == 'position':
            return self._sort_queryset(qs, list(self._speaker_list_ordering(descending=sort_key.startswith('-'))))
        return super().sort_queryset(qs)

    @context
    def is_manual_order(self) -> bool:
        return self.current_sort() in ('', 'default', 'position')

    @context
    def dragsort_url(self) -> str:
        url = str(self.request.event.orga_urls.speakers)
        if self.request.GET.get('readiness') == 'featured':
            return f'{url}?{urlencode({"readiness": "featured"})}'
        return url

    def get_filter_form(self):
        with scope(event=self.request.event):
            any_arrived = SpeakerProfile.objects.filter(event=self.request.event, has_arrived=True).exists()
        return SpeakerFilterForm(self.request.GET, event=self.request.event, filter_arrival=any_arrived)

    def get_queryset(self):
        with scope(event=self.request.event):
            allowed_all_submissions = apply_track_limit(
                Submission.all_objects.filter(event=self.request.event),
                self.request.event,
                self.request.user,
            )
            hidden_sessions = (
                Value(False)
                if is_admin_mode_active(self.request)
                else Exists(
                    Submission.all_objects.filter(
                        event=self.request.event,
                        speakers=OuterRef('user_id'),
                    ).exclude(pk__in=allowed_all_submissions)
                )
            )
            qs = (
                speaker_profiles_for_user(self.request.event, self.request.user)
                .select_related('event', 'user')
                .annotate(
                    speaker_name=speaker_name_expression(),
                    has_hidden_sessions=hidden_sessions,
                    has_any_sessions=Exists(
                        Submission.all_objects.filter(
                            event=self.request.event,
                            speakers=OuterRef('user_id'),
                        )
                    ),
                    submission_count=Count(
                        'user__submissions',
                        filter=Q(user__submissions__event=self.request.event)
                        & ~Q(user__submissions__state__in=(SubmissionStates.DELETED, SubmissionStates.DRAFT)),
                        distinct=True,
                    ),
                    accepted_submission_count=Count(
                        'user__submissions',
                        filter=Q(user__submissions__event=self.request.event)
                        & Q(user__submissions__state__in=SubmissionStates.accepted_states),
                        distinct=True,
                    ),
                    confirmed_submission_count=Count(
                        'user__submissions',
                        filter=Q(user__submissions__event=self.request.event)
                        & Q(user__submissions__state=SubmissionStates.CONFIRMED),
                        distinct=True,
                    ),
                )
            )
            if self.speaker_vouchers_enabled:
                # Sort by display state, not the raw status string (which puts
                # "not_sent" between "claimed" and "sending" alphabetically).
                qs = qs.select_related('voucher_assignment', 'voucher_assignment__voucher').annotate(
                    voucher_sort=Case(
                        When(
                            Q(voucher_assignment__status=SpeakerVoucherStatus.CLAIMED)
                            | Q(voucher_assignment__voucher__redeemed__gt=0),
                            then=Value(0),
                        ),
                        When(
                            voucher_assignment__status=SpeakerVoucherStatus.SENT,
                            then=Value(1),
                        ),
                        When(
                            voucher_assignment__status=SpeakerVoucherStatus.SENDING,
                            then=Value(2),
                        ),
                        When(
                            voucher_assignment__status=SpeakerVoucherStatus.NOT_SENT,
                            then=Value(3),
                        ),
                        When(
                            voucher_assignment__isnull=True,
                            confirmed_submission_count__gt=0,
                            then=Value(3),
                        ),
                        When(voucher_assignment__isnull=False, then=Value(4)),
                        default=Value(5),
                        output_field=IntegerField(),
                    ),
                )

            qs = self.filter_queryset(qs)

            question = self.request.GET.get('question')
            unanswered = self.request.GET.get('unanswered')
            answer = self.request.GET.get('answer')
            option = self.request.GET.get('answer__options')
            if question and (answer or option):
                if option:
                    answers = Answer.objects.filter(
                        person_id=OuterRef('user_id'),
                        question_id=question,
                        options__pk=option,
                    )
                else:
                    answers = Answer.objects.filter(
                        person_id=OuterRef('user_id'),
                        question_id=question,
                        answer__exact=answer,
                    )
                qs = qs.annotate(has_answer=Exists(answers)).filter(has_answer=True)
            elif question and unanswered:
                answers = Answer.objects.filter(question_id=question, person_id=OuterRef('user_id'))
                qs = qs.annotate(has_answer=Exists(answers)).filter(has_answer=False)
            qs = qs.distinct()
            return self.sort_queryset(qs).prefetch_related(
                Prefetch(
                    'user__submissions',
                    queryset=self._speaker_sessions_queryset(),
                    to_attr='list_sessions',
                )
            )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        # Mirror the template's ``has_event_perm`` check so admin mode renders matching columns.
        can_update_speaker = is_admin_mode_active(self.request) or self.request.user.has_perm(
            'base.update_speakerprofile', self.request.event
        )
        column_count = 6
        if can_update_speaker:
            column_count += 1
        if self.speaker_vouchers_enabled:
            column_count += 1
        if self.speaker_vouchers_enabled and can_update_speaker:
            column_count += 1
        context['table_column_count'] = column_count
        if self.speaker_vouchers_enabled:
            for profile in context.get('speakers') or []:
                profile.voucher_row_state = speaker_voucher_row_state(profile)
                profile.voucher_needs_new_code = speaker_voucher_needs_new_code(profile)
            with scope(event=self.request.event):
                try:
                    settings_obj = self.request.event.speaker_voucher_settings
                except SpeakerVoucherSettings.DoesNotExist:
                    settings_obj = None
                context['voucher_batch_tag'] = settings_obj.voucher_tag if settings_obj else ''
                context['voucher_batch_remaining'] = (
                    settings_obj.batch_remaining_count() if settings_obj and settings_obj.voucher_tag else 0
                )
                context['voucher_batch_total'] = (
                    settings_obj.batch_total_count() if settings_obj and settings_obj.voucher_tag else 0
                )
        return context

    def _speaker_sessions_queryset(self):
        qs = (
            self.request.event.submissions.exclude(
                state__in=(SubmissionStates.DELETED, SubmissionStates.DRAFT),
            )
            .order_by('title')
        )
        if is_only_reviewer(self.request.user, self.request.event):
            qs = limit_for_reviewers(qs, self.request.event, self.request.user)
        return qs

    def post(self, request, *args, **kwargs):
        if not request.user.has_perm('base.update_speakerprofile', request.event):
            raise Http404
        if not self.is_manual_order():
            return HttpResponse(status=400)
        order = request.POST.get('order')
        if not order:
            return HttpResponse(status=400)
        save_order = (
            self._save_featured_speaker_order
            if request.GET.get('readiness') == 'featured'
            else self._save_speaker_order
        )
        if not save_order(order):
            return HttpResponse(status=400)
        return HttpResponse(status=204)

    def _save_speaker_order(self, order: str) -> bool:
        try:
            requested_ids = [int(pk) for pk in order.split(',') if pk]
        except ValueError:
            return False
        if not requested_ids or len(requested_ids) != len(set(requested_ids)):
            return False

        with transaction.atomic(), scope(event=self.request.event):
            profiles = list(
                self._sort_queryset(
                    speaker_profiles_for_user(self.request.event, self.request.user)
                    .select_related('user')
                    .annotate(speaker_name=speaker_name_expression()),
                    list(self._speaker_list_ordering()),
                )
            )
            profile_by_id = {profile.pk: profile for profile in profiles}
            valid_requested_ids = [pk for pk in requested_ids if pk in profile_by_id]
            if not valid_requested_ids:
                return False

            requested_set = set(valid_requested_ids)
            requested_iter = iter(valid_requested_ids)
            reordered_ids = []
            for profile in profiles:
                if profile.pk in requested_set:
                    reordered_ids.append(next(requested_iter))
                else:
                    reordered_ids.append(profile.pk)

            updates = []
            for position, profile_id in enumerate(reordered_ids):
                profile = profile_by_id[profile_id]
                if profile.position != position:
                    profile.position = position
                    updates.append(profile)

            if updates:
                SpeakerProfile.objects.bulk_update(updates, ['position'])
                from eventyay.agenda.views.utils import clear_schedule_caches

                clear_schedule_caches(self.request.event)

        return True

    def _save_featured_speaker_order(self, order: str) -> bool:
        """Reorder featured speakers without moving anyone else.

        Speakers who already have distinct positions trade those values. Speakers
        who still have no position, or who share one, receive distinct positions
        in the posted order. Other speakers keep the positions they have.
        """
        try:
            requested_ids = [int(pk) for pk in order.split(',') if pk]
        except ValueError:
            return False
        if not requested_ids or len(requested_ids) != len(set(requested_ids)):
            return False

        with transaction.atomic(), scope(event=self.request.event):
            featured = speaker_profiles_for_user(self.request.event, self.request.user).filter(
                is_featured=True,
                pk__in=requested_ids,
            )
            profile_by_id = {profile.pk: profile for profile in featured}
            requested = [profile_by_id[pk] for pk in requested_ids if pk in profile_by_id]
            if not requested:
                return False

            occupied = set(
                SpeakerProfile.objects.filter(event=self.request.event)
                .exclude(pk__in=[profile.pk for profile in requested])
                .exclude(position__isnull=True)
                .values_list('position', flat=True)
            )
            position_slots = self._featured_position_slots(requested, occupied)
            updates = []
            for profile, position in zip(requested, position_slots, strict=True):
                if profile.position != position:
                    profile.position = position
                    updates.append(profile)

            if updates:
                SpeakerProfile.objects.bulk_update(updates, ['position'])
                from eventyay.agenda.views.utils import clear_schedule_caches

                clear_schedule_caches(self.request.event)

        return True

    @staticmethod
    def _featured_position_slots(requested, occupied) -> list[int]:
        owned = [profile.position for profile in requested if profile.position is not None]
        unique_owned = sorted(set(owned))
        if len(owned) == len(requested) and len(unique_owned) == len(requested):
            return unique_owned

        slots = list(unique_owned)
        blocked = set(occupied)
        cursor = max([*blocked, *unique_owned], default=-1) + 1
        while len(slots) < len(requested):
            if cursor not in blocked:
                slots.append(cursor)
            cursor += 1
        return sorted(slots)


class SpeakerViewMixin(PermissionRequired):
    def get_object(self):
        with scope(event=self.request.event):
            return get_object_or_404(
                User.objects.filter(profiles__in=speaker_profiles_for_user(self.request.event, self.request.user))
                .order_by('id')
                .distinct(),
                code=self.kwargs['code'],
            )

    @cached_property
    def object(self):
        return self.get_object()

    @context
    @cached_property
    def profile(self):
        if isinstance(self.object, SpeakerProfile):
            return self.object
        return self.object.event_profile(self.request.event)

    def get_permission_object(self):
        return self.profile

    @cached_property
    def permission_object(self):
        return self.get_permission_object()

    def _has_remove_permission_for(self, profile, *, submission_ids=None) -> bool:
        if is_admin_mode_active(self.request):
            return True
        if not self.request.user.has_perm('base.orga_update_submission', self.request.event):
            return False
        if not self.request.user.has_perm('base.update_speakerprofile', profile):
            return False
        with scope(event=self.request.event):
            allowed = apply_track_limit(
                Submission.all_objects.filter(event=self.request.event),
                self.request.event,
                self.request.user,
            )
            qs = (
                Submission.all_objects.filter(pk__in=submission_ids)
                if submission_ids is not None
                else Submission.all_objects.filter(event=self.request.event, speakers=profile.user)
            )
            return not qs.exclude(pk__in=allowed).exists()

    def has_remove_speaker_details_permission(self) -> bool:
        return self._has_remove_permission_for(self.profile)

    @context
    @cached_property
    def can_remove_speaker_details(self) -> bool:
        if not self.has_remove_speaker_details_permission():
            return False
        if not self.profile.removed_at:
            return True
        with scope(event=self.request.event):
            return not Submission.all_objects.filter(
                event=self.request.event,
                speakers=self.profile.user,
            ).exists()


class SpeakerSessionMixin:
    def get_session_speaker(self):
        return None

    @context
    @cached_property
    def can_link_sessions(self):
        return is_admin_mode_active(self.request) or self.request.user.has_perm(
            'base.orga_update_submission', self.request.event
        )

    def linkable_sessions(self):
        sessions = submissions_for_user(self.request.event, self.request.user).exclude(
            state__in=(SubmissionStates.DELETED, SubmissionStates.DRAFT)
        )
        if speaker := self.get_session_speaker():
            sessions = sessions.exclude(speakers=speaker)
        return sessions.order_by('title')

    @context
    @cached_property
    def existing_sessions(self):
        return self.linkable_sessions().only('pk', 'title', 'code')

    @context
    @cached_property
    def selected_session_ids(self):
        return [pk for pk in self.request.POST.getlist('existing_session_id') if str(pk).strip()]

    @cached_property
    def adding_session(self):
        return self.request.method == 'POST' and self.request.POST.get('add_session') == 'on'

    @context
    @cached_property
    def session_form(self):
        form = SubmissionForm(
            data=self.request.POST if self.adding_session else None,
            files=self.request.FILES if self.adding_session else None,
            event=self.request.event,
            prefix='session',
        )
        if 'track' in form.fields:
            allowed_tracks = get_allowed_tracks(self.request.event, self.request.user)
            if allowed_tracks is not None:
                form.fields['track'].queryset = form.fields['track'].queryset.filter(
                    pk__in=[track.pk for track in allowed_tracks]
                )
                form.fields['track'].required = True
        return form

    @context
    @cached_property
    def session_questions_form(self):
        return TalkQuestionsForm(
            data=self.request.POST if self.adding_session else None,
            files=self.request.FILES if self.adding_session else None,
            target='submission',
            event=self.request.event,
            prefix='session_questions',
            skip_limited_questions=True,
        )

    def clean_session_options(self, form):
        add_session = self.adding_session
        session_pks = []
        for value in self.request.POST.getlist('existing_session_id'):
            raw_pk = str(value).strip()
            if raw_pk and raw_pk not in session_pks:
                session_pks.append(raw_pk)
        if add_session:
            session_pks = []

        if (add_session or session_pks) and not self.can_link_sessions:
            form.add_error(None, forms.ValidationError(_('You do not have permission to change sessions.')))
            return None

        if add_session and (not self.session_form.is_valid() or not self.session_questions_form.is_valid()):
            form.add_error(None, forms.ValidationError(_('Please fix the errors in the session details below.')))
            return None

        existing_sessions = []
        if session_pks:
            try:
                requested_ids = [int(pk) for pk in session_pks]
            except (TypeError, ValueError):
                form.add_error(None, forms.ValidationError(_('The selected session does not exist.')))
                return None
            existing_sessions = list(self.linkable_sessions().filter(pk__in=requested_ids))
            if len(existing_sessions) != len(requested_ids):
                form.add_error(None, forms.ValidationError(_('The selected session does not exist.')))
                return None

        return add_session, existing_sessions

    def save_session_options(self, user, add_session, existing_sessions):
        sessions = list(existing_sessions)
        if add_session:
            self.session_form.instance.event = self.request.event
            session = self.session_form.save()
            self.session_questions_form.submission = session
            self.session_questions_form.save()
            sessions.insert(0, session)
        for session in sessions:
            session.speakers.add(user)
            session.log_action('eventyay.submission.speakers.add', person=self.request.user, orga=True)
            clear_schedule_caches(self.request.event, submission=session)
        if sessions:
            self.request.event.cache.set('rebuild_schedule_export', True, None)
        return sessions


class SpeakerCreate(
    SpeakerSessionMixin, SpeakerSocialLinksMixin, EventPermissionRequired, ActionFromUrl, CreateOrUpdateView
):
    template_name = 'orga/speaker/create.html'
    form_class = SpeakerProfileForm
    model = SpeakerProfile
    permission_required = 'base.orga_list_speakerprofile'
    write_permission_required = 'base.update_speakerprofile'

    def get_object(self):
        return None

    def get_permission_object(self):
        return self.request.event

    def get_success_url(self) -> str:
        return self.request.event.orga_urls.speakers

    def get_social_links_profile(self):
        return None

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs.update(
            {
                'event': self.request.event,
                'user': self.object,
                'allow_no_email': True,
                'ignore_first_time_exclude': True,
            }
        )
        if not self.request.user.has_perm('base.orga_view_speaker_emails', self.request.event):
            kwargs['with_email'] = False
            kwargs.setdefault('initial', {})
            kwargs['initial']['no_email'] = True
        return kwargs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.update(self.get_social_links_context())
        return context

    @transaction.atomic
    def form_valid(self, form):
        with scope(event=self.request.event):
            if not self.social_media_formset_is_valid():
                return self.form_invalid(form)

            session_options = self.clean_session_options(form)
            if session_options is None:
                return self.form_invalid(form)
            add_session, existing_sessions = session_options

            email = form.cleaned_data.get('email')
            if email and not form.cleaned_data.get('no_email'):
                lock_email(email)
                existing_user = User.objects.filter(email__iexact=email).first()
                if existing_user:
                    # Lock User before SpeakerProfile (same order as delete_event_profile and add_speaker).
                    User.objects.select_for_update().filter(pk=existing_user.pk).first()
                    existing_profile = (
                        SpeakerProfile.objects.select_for_update()
                        .filter(event=self.request.event, user=existing_user)
                        .order_by('-pk')
                        .first()
                    )
                    if existing_profile and existing_profile.removed_at:
                        form.add_error(
                            'email',
                            forms.ValidationError(
                                _('This speaker profile was removed and can no longer be edited.')
                            ),
                        )
                        return self.form_invalid(form)
                    if existing_profile:
                        form.add_error('email', forms.ValidationError(EMAIL_UNAVAILABLE, code='email_taken'))
                        return self.form_invalid(form)
                elif is_email_claimed_elsewhere(email, None):
                    form.add_error('email', forms.ValidationError(EMAIL_UNAVAILABLE, code='email_taken'))
                    return self.form_invalid(form)

            try:
                # Nested atomic creates a savepoint so IntegrityError does not abort
                # the outer transaction before form_invalid re-queries for the response.
                with transaction.atomic():
                    self.object = form.save()
            except IntegrityError as exc:
                if not is_email_conflict_error(exc):
                    raise
                form.add_error('email', forms.ValidationError(EMAIL_UNAVAILABLE, code='email_taken'))
                return self.form_invalid(form)

            user = self.object.user
            self.save_social_media_formset(profile=self.object)

            sessions = self.save_session_options(user, add_session, existing_sessions)
            session = sessions[0] if sessions else None
            is_preexisting = getattr(form, '_user_was_preexisting', False)

            if add_session:
                messages.success(self.request, _('Speaker and session created successfully.'))
            elif existing_sessions:
                messages.success(
                    self.request,
                    ngettext(
                        'Speaker added and linked to existing session successfully.',
                        'Speaker added and linked to {count} existing sessions successfully.',
                        len(existing_sessions),
                    ).format(count=len(existing_sessions)),
                )
            else:
                messages.success(self.request, _('Speaker created successfully.'))

            self._send_new_speaker_invite(user, form, session, is_preexisting)

            return redirect(self.get_success_url())

    def _speaker_profile_form(self, prefix, bind=False):
        kwargs = {
            'event': self.request.event,
            'allow_no_email': True,
            'ignore_first_time_exclude': True,
            'prefix': prefix,
        }
        if not self.request.user.has_perm('base.orga_view_speaker_emails', self.request.event):
            kwargs['with_email'] = False
            kwargs['initial'] = {'no_email': True}
        if bind:
            kwargs['data'] = self.request.POST
            kwargs['files'] = self.request.FILES
        return SpeakerProfileForm(**kwargs)



    def _send_new_speaker_invite(self, user, form, session, is_preexisting):
        if form.cleaned_data.get('no_email') or not user.email:
            return
        if is_preexisting:
            invitation_link = build_absolute_uri(
                'cfp:event.login',
                kwargs={
                    'organizer': self.request.event.organizer.slug,
                    'event': self.request.event.slug,
                },
            )
        else:
            invitation_link = build_absolute_uri(
                'cfp:event.new_recover',
                kwargs={
                    'organizer': self.request.event.organizer.slug,
                    'event': self.request.event.slug,
                    'token': user.pw_reset_token,
                },
            )
        context_kwargs = {'user': user, 'event': self.request.event}
        mail_context = {
            'user': user,
            'event': self.request.event,
            'invitation_link': invitation_link,
        }
        if session is not None:
            context_kwargs['submission'] = session
            mail_context['submission'] = session
        template = self.request.event.get_mail_template(MailTemplateRoles.NEW_SPEAKER_INVITE)
        template.to_mail(
            user=user,
            event=self.request.event,
            context=mail_context,
            context_kwargs=context_kwargs,
            locale=self.request.event.locale,
            commit=True,
            skip_queue=is_preexisting,
        )


class SpeakerDetailView(SpeakerViewMixin, DetailView):
    template_name = 'orga/speaker/detail.html'
    model = User
    http_method_names = ['get', 'head', 'options']
    permission_required = 'base.orga_list_speakerprofile'

    @context
    @cached_property
    def submissions(self):
        qs = self.request.event.submissions.filter(speakers__in=[self.object])
        if is_only_reviewer(self.request.user, self.request.event):
            return limit_for_reviewers(qs, self.request.event, self.request.user)
        if not is_admin_mode_active(self.request):
            return apply_track_limit(qs, self.request.event, self.request.user)
        return qs

    @context
    @cached_property
    def accepted_submissions(self):
        return self.submissions.filter(state__in=SubmissionStates.accepted_states)

    @context
    @cached_property
    def can_view_mails(self):
        return is_admin_mode_active(self.request) or self.request.user.has_perm(
            'base.list_queuedmail', self.request.event
        )

    @context
    @cached_property
    def mails(self):
        if not self.can_view_mails:
            return self.object.mails.none()
        return self.object.mails.filter(sent__isnull=False, event=self.request.event).order_by('-sent')

    @context
    @cached_property
    def speaker_detail(self):
        return get_speaker_detail(
            self.profile,
            for_reviewers=is_only_reviewer(self.request.user, self.request.event),
            answers_for_reviewers=viewer_is_reviewer_only(self.request.user, self.request.event),
            user=self.request.user,
            submissions=self.submissions,
        )


class SpeakerDetail(SpeakerSessionMixin, SpeakerSocialLinksMixin, SpeakerViewMixin, ActionFromUrl, CreateOrUpdateView):
    template_name = 'orga/speaker/form.html'
    form_class = SpeakerProfileForm
    model = User
    permission_required = 'base.update_speakerprofile'
    write_permission_required = 'base.update_speakerprofile'

    def has_permission(self):
        if is_admin_mode_active(self.request):
            return True
        return self.request.user.has_perms(
            self.get_permission_required(), self.get_permission_object()
        )

    def get_success_url(self) -> str:
        return self.profile.orga_urls.base

    def get_social_links_profile(self):
        return self.profile

    def get_session_speaker(self):
        return self.profile.user

    @context
    @cached_property
    def submissions(self):
        qs = self.request.event.submissions.filter(speakers__in=[self.object])
        if is_only_reviewer(self.request.user, self.request.event):
            return limit_for_reviewers(qs, self.request.event, self.request.user)
        if not is_admin_mode_active(self.request):
            return apply_track_limit(qs, self.request.event, self.request.user)
        return qs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.update(self.get_social_links_context())
        return context

    @transaction.atomic()
    def form_valid(self, form):
        if not self.social_media_formset_is_valid():
            return self.get(self.request, *self.args, **self.kwargs)
        with scope(event=self.request.event):
            email = form.cleaned_data.get('email') if 'email' in form.user_fields else None
            if email and form.account_email_changed(email):
                lock_email(email)
            # Lock User before SpeakerProfile (same order as delete_event_profile and add_speaker).
            User.objects.select_for_update().filter(pk=self.profile.user_id).first()
            try:
                profile = SpeakerProfile.objects.select_for_update().get(pk=self.profile.pk)
            except SpeakerProfile.DoesNotExist as exc:
                raise Http404 from exc
            if profile.removed_at:
                raise PermissionDenied
            session_options = self.clean_session_options(form)
            if session_options is None:
                return self.form_invalid(form)
            add_session, existing_sessions = session_options
            try:
                with transaction.atomic():
                    result = super().form_valid(form)
            except IntegrityError as exc:
                if not is_email_conflict_error(exc):
                    raise
                self.object.refresh_from_db()
                form.add_error('email', forms.ValidationError(EMAIL_UNAVAILABLE, code='email_taken'))
                return self.form_invalid(form)
            self.save_social_media_formset(self.profile)
            if form.has_changed():
                form.instance.log_action('eventyay.user.profile.update', person=self.request.user, orga=True)
            if form.has_changed() or (
                self.social_media_formset and self.social_media_formset.has_changed()
            ):
                self.request.event.cache.set('rebuild_schedule_export', True, None)
            sessions = self.save_session_options(self.profile.user, add_session, existing_sessions)
        if add_session:
            messages.success(self.request, _('The new session has been created for this speaker.'))
        elif sessions:
            messages.success(
                self.request,
                ngettext(
                    'The speaker has been added to the selected session.',
                    'The speaker has been added to the {count} selected sessions.',
                    len(sessions),
                ).format(count=len(sessions)),
            )
        else:
            messages.success(self.request, phrases.base.saved)
        return result

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs.update({'event': self.request.event, 'user': self.object, 'allow_no_email': True})
        if not self.request.user.has_perm('base.orga_view_speaker_emails', self.request.event):
            kwargs['with_email'] = False
        else:
            if not self.object.email:
                kwargs.setdefault('initial', {})
                kwargs['initial']['no_email'] = True
        kwargs['for_reviewers'] = (
            not self.request.user.has_perm('base.orga_update_submission', self.request.event)
            and self.request.user.has_perm('base.list_review', self.request.event)
        )
        return kwargs


class SpeakerPasswordReset(SpeakerViewMixin, ActionConfirmMixin, DetailView):
    permission_required = 'base.update_speakerprofile'
    model = User
    context_object_name = 'speaker'
    action_confirm_icon = 'key'
    action_confirm_label = phrases.base.password_reset_heading
    action_title = phrases.base.password_reset_heading
    action_text = _(
        'Do your really want to reset this user’s password? They won’t be able to log in until they set a new password.'
    )

    def action_object_name(self):
        user = self.get_object()
        name = load_speaker_event_names(self.request.event, [user.pk]).get(user.pk)
        return f'{str(name) if name else user.get_display_name()} ({user.email})'

    def action_back_url(self):
        return self.get_object().event_profile(self.request.event).orga_urls.base

    def post(self, request, *args, **kwargs):
        user = self.get_object()
        try:
            with transaction.atomic():
                user.reset_password(
                    event=getattr(self.request, 'event', None),
                    user=self.request.user,
                    orga=False,
                )
                messages.success(self.request, phrases.orga.password_reset_success)
        except SendMailException:  # pragma: no cover
            messages.error(self.request, phrases.orga.password_reset_fail)
        return redirect(user.event_profile(self.request.event).orga_urls.base)


class SpeakerRemoveDetails(SpeakerViewMixin, DetailView):
    permission_required = 'base.update_speakerprofile'
    model = User
    context_object_name = 'speaker'
    template_name = 'orga/speaker/remove.html'

    @cached_property
    def profile(self):
        with scope(event=self.request.event):
            profile = SpeakerProfile.objects.filter(event=self.request.event, user=self.object).order_by('-pk').first()
        if profile is None:
            raise Http404
        return profile

    def has_permission(self):
        return self.has_remove_speaker_details_permission()

    def handle_no_permission(self):
        raise PermissionDenied

    def dispatch(self, request, *args, **kwargs):
        try:
            return super().dispatch(request, *args, **kwargs)
        except Http404:
            if request.method == 'POST' and request.user.has_perm('base.orga_update_submission', request.event):
                messages.warning(request, _('This speaker was already removed from this event.'))
                return redirect(request.event.orga_urls.speakers)
            raise

    @cached_property
    def linked_sessions(self):
        event = self.request.event
        event_tz = event.tz
        current_schedule = event.current_schedule
        current_schedule_id = current_schedule.pk if current_schedule else None
        with scope(event=event):
            submissions = list(
                event.submissions.filter(speakers=self.profile.user)
                .select_related('submission_type')
                .prefetch_related('slots__room', 'slots__schedule', 'speakers')
                .order_by('code')
            )
            speaker_ids = {
                speaker.pk
                for submission in submissions
                for speaker in submission.speakers.all()
            }
            speaker_event_names = load_speaker_event_names(event, speaker_ids)
            result = []
            for submission in submissions:
                slot = None
                if current_schedule_id is not None:
                    matching_slots = [
                        s for s in submission.slots.all() if s.schedule_id == current_schedule_id
                    ]
                    if matching_slots:
                        # Match TalkSlot.Meta.ordering = ('start',) with nulls last.
                        slot = min(
                            matching_slots,
                            key=lambda s: (0, s.start, s.pk) if s.start is not None else (1, s.pk, 0),
                        )
                when = ''
                if slot and slot.start:
                    start = slot.start.astimezone(event_tz)
                    if slot.end:
                        end = slot.end.astimezone(event_tz)
                        if start.date() == end.date():
                            when = f'{start:%Y-%m-%d} · {start:%H:%M}–{end:%H:%M}'
                        else:
                            when = f'{start:%Y-%m-%d %H:%M} – {end:%Y-%m-%d %H:%M}'
                    else:
                        when = f'{start:%Y-%m-%d %H:%M}'
                speaker_names = (
                    speaker_event_names[speaker.pk]
                    if speaker.pk in speaker_event_names
                    else speaker.get_display_name()
                    for speaker in submission.speakers.all()
                )
                result.append(
                    {
                        'title': submission.title,
                        'code': submission.code,
                        'state': submission.state,
                        'speakers': ', '.join(str(name) for name in speaker_names if name),
                        'when': when,
                        'submission_url': submission.orga_urls.base,
                    }
                )
        return result

    @cached_property
    def has_any_sessions(self) -> bool:
        with scope(event=self.request.event):
            return Submission.all_objects.filter(event=self.request.event, speakers=self.profile.user).exists()

    def get_back_url(self) -> str:
        if self.request.GET.get('from') == 'list':
            return str(self.request.event.orga_urls.speakers)
        return str(self.profile.orga_urls.base)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['profile'] = self.profile
        context['speaker_name'] = self.profile.get_display_name()
        context['linked_sessions'] = self.linked_sessions
        context['has_linked_sessions'] = bool(self.linked_sessions)
        context['has_any_sessions'] = self.has_any_sessions
        context['back_url'] = self.get_back_url()
        return context

    def post(self, request, *args, **kwargs):
        action = request.POST.get('action')
        if action not in ('delete_profile', 'remove_details'):
            messages.error(request, _('Please choose a valid confirmation action.'))
            return redirect_to_local_url(request.get_full_path())

        submitted_profile_id = request.POST.get('profile_id')
        speaker_user = self.profile.user
        has_sessions = False
        mutated = False

        with transaction.atomic(), scope(event=request.event):
            # Lock User -> SpeakerProfile -> linked Submissions in deterministic order.
            User.objects.select_for_update().filter(pk=speaker_user.pk).first()
            locked_profile = (
                SpeakerProfile.objects.select_for_update()
                .filter(event=request.event, user=speaker_user)
                .order_by('-pk')
                .first()
            )
            if locked_profile is None:
                messages.warning(request, _('This speaker was already removed from this event.'))
                return redirect(request.event.orga_urls.speakers)
            if str(locked_profile.pk) != str(submitted_profile_id or ''):
                messages.warning(
                    request,
                    _('This speaker profile changed before confirmation. Please review the current details below.'),
                )
                return redirect_to_local_url(request.get_full_path())

            locked_submission_ids = list(
                Submission.all_objects.select_for_update()
                .filter(
                    event=request.event,
                    pk__in=Submission.all_objects.filter(
                        event=request.event,
                        speakers=speaker_user,
                    ).values('pk'),
                )
                .order_by('pk')
                .values_list('pk', flat=True)
            )
            if not self._has_remove_permission_for(locked_profile, submission_ids=locked_submission_ids):
                raise PermissionDenied

            has_sessions = bool(locked_submission_ids)
            if action == 'delete_profile':
                mutated = locked_profile.delete_event_profile(actor=request.user)
            else:
                mutated = locked_profile.remove_event_details(actor=request.user)

            if mutated:
                request.event.settings.set('schedule_export_rebuild_pending', uuid4().hex)
                bump_schedule_cache_version_on_commit(request.event.pk)
                transaction.on_commit(
                    lambda: clear_schedule_caches(request.event, speaker=speaker_user),
                    robust=True,
                )
                transaction.on_commit(
                    lambda: request.event.cache.set('rebuild_schedule_export', True, None),
                    robust=True,
                )

        if action == 'delete_profile':
            if mutated:
                messages.success(request, _('The speaker was removed from this event.'))
                return redirect(request.event.orga_urls.speakers)
            if has_sessions:
                messages.warning(
                    request,
                    _(
                        'This speaker has linked sessions and cannot be deleted completely. '
                        'Review the options below.'
                    ),
                )
            return redirect_to_local_url(request.get_full_path())

        if mutated:
            messages.success(request, _('The speaker details were removed for this event.'))
        return redirect(request.event.orga_urls.speakers)


class SpeakerToggleArrived(SpeakerViewMixin, View):
    permission_required = 'base.mark_arrived_speakerprofile'

    def post(self, request, *args, **kwargs):
        self.profile.has_arrived = not self.profile.has_arrived
        self.profile.save(update_fields=['has_arrived'])
        action = 'eventyay.speaker.arrived' if self.profile.has_arrived else 'eventyay.speaker.unarrived'
        self.object.log_action(
            action,
            data={'event': self.request.event.slug},
            user=self.request.user,
            # orga=True,
        )
        if url := self.request.GET.get('next'):
            if url_has_allowed_host_and_scheme(
                url,
                allowed_hosts={request.get_host()},
                require_https=request.is_secure(),
            ):
                return redirect(url)
        return redirect(self.request.event.orga_urls.speakers)

    def get(self, request, *args, **kwargs):
        return redirect(self.profile.orga_urls.base)


class SpeakerToggleFeatured(SpeakerViewMixin, View):
    permission_required = 'base.update_speakerprofile'

    @cached_property
    def profile(self):
        # User.event_profile would recreate a concurrently deleted profile.
        with scope(event=self.request.event):
            return get_object_or_404(SpeakerProfile, event=self.request.event, user=self.object)

    def post(self, request, *args, **kwargs):
        with transaction.atomic(), scope(event=request.event):
            get_object_or_404(User.objects.select_for_update(), pk=self.object.pk)
            profile = get_object_or_404(
                SpeakerProfile.objects.select_for_update(), pk=self.profile.pk, event=request.event, user=self.object
            )
            if profile.removed_at:
                raise PermissionDenied
            profile.is_featured = not profile.is_featured
            profile.save(update_fields=['is_featured'])
            action = 'eventyay.speaker.featured' if profile.is_featured else 'eventyay.speaker.unfeatured'
            self.object.log_action(action, data={'event': request.event.slug}, user=request.user)

        clear_schedule_caches(request.event)
        return HttpResponse()


class SpeakerInformationView(OrgaCRUDView):
    model = SpeakerInformation
    form_class = SpeakerInformationForm
    template_namespace = 'orga/speaker'
    context_object_name = 'information'

    def get_queryset(self):
        return self.request.event.information.all().prefetch_related('limit_tracks', 'limit_types').order_by('pk')

    def get_permission_required(self):
        permission_map = {'detail': 'orga_detail'}
        permission = permission_map.get(self.action, self.action)
        return self.model.get_perm(permission)

    def get_generic_title(self, instance=None):
        if self.action != 'list':
            return _('Speaker Information Note')
        return _('Speaker Information Notes')


class SpeakerImportProcessView(ImportProcessRedirectMixin, EventPermissionRequired, AsyncAction, FormView):
    permission_required = 'base.update_event'
    template_name = 'orga/speaker/import_process.html'
    form_class = SpeakerImportProcessForm
    task = import_speakers
    known_errortypes = ['ImportExecutionError']
    IMPORT_FILENAME = 'speaker_import.csv'

    import_process_url_name = 'settings.import_export.speakers_import_process'
    import_page_url_name = 'import_export_settings'
    import_target = 'speaker'

    @cached_property
    def import_settings_url(self):
        base = self.request.event.orga_urls.import_export_settings
        query = urlencode({'import_target': self.import_target})
        return f'{base}?{query}#tab-import'

    def dispatch(self, request, *args, **kwargs):
        if 'async_id' in request.GET and settings.HAS_CELERY:
            return super().dispatch(request, *args, **kwargs)
        try:
            self.file
        except Http404:
            messages.error(request, _('The uploaded CSV file is missing or expired. Please upload it again.'))
            return redirect(self.import_settings_url)
        return super().dispatch(request, *args, **kwargs)

    @cached_property
    def file(self):
        return get_object_or_404(
            CachedFile,
            pk=self.kwargs.get('file'),
            filename=self.IMPORT_FILENAME,
            session_key=self.request.session.session_key,
        )

    @cached_property
    def parsed(self):
        return parse_csv(self.file.file, settings.MAX_SIZE_CONFIG[SizeKey.UPLOAD_SIZE_CSV])

    def _parsed_rows(self):
        if not hasattr(self, '_cached_parsed_rows'):
            self._cached_parsed_rows = list(self.parsed) if self.parsed else []
        return self._cached_parsed_rows

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        headers = list(self.parsed.fieldnames or []) if self.parsed else []
        kwargs['headers'] = headers
        kwargs['event'] = self.request.event
        kwargs['initial'] = self.request.event.settings.speaker_import_settings
        kwargs['sample_values'] = csv_sample_values(self._parsed_rows(), headers)
        return kwargs

    @context
    def preview_rows(self):
        if not self.parsed:
            return []
        headers = self.parsed.fieldnames or []
        return [[row.get(header, '') for header in headers] for row in self._parsed_rows()[:5]]

    @context
    def headers(self):
        return self.parsed.fieldnames if self.parsed else []

    def get(self, request, *args, **kwargs):
        if 'async_id' in request.GET and settings.HAS_CELERY:
            return self.get_result(request)
        if not self.parsed:
            messages.error(request, _('Could not parse the uploaded CSV file.'))
            return redirect(self.import_settings_url)
        return FormView.get(self, request, *args, **kwargs)

    def post(self, request, *args, **kwargs):
        if not self.parsed:
            messages.error(request, _('Could not parse the uploaded CSV file.'))
            return redirect(self.import_settings_url)
        return FormView.post(self, request, *args, **kwargs)

    def form_valid(self, form):
        self.request.event.settings.speaker_import_settings = form.cleaned_data
        return self.do(
            self.request.event.pk,
            str(self.file.id),
            form.cleaned_data,
            self.request.LANGUAGE_CODE,
            self.request.user.pk,
        )

    def get_success_url(self, value):
        return self.import_settings_url

    def get_error_url(self):
        return self.import_settings_url

    def get_success_message(self, value):
        if isinstance(value, dict):
            msg = _('Speaker import complete: {created} created, {updated} updated, {skipped} skipped.').format(
                created=value.get('created', 0),
                updated=value.get('updated', 0),
                skipped=value.get('skipped', 0),
            )
            errors = value.get('errors', [])
            if errors:
                msg += ' ' + _('Errors: {errors}').format(errors='; '.join(str(e) for e in errors[:10]))
            return msg
        return _('The speaker import was successful.')


class SpeakerVoucherPermissionMixin(EventPermissionRequired):
    permission_required = 'base.update_speakerprofile'

    def has_permission(self):
        request = getattr(self, 'request', None)
        if (
            request
            and hasattr(request, 'user')
            and hasattr(request.user, 'has_active_staff_session')
            and request.user.has_active_staff_session(request.session.session_key)
        ):
            return True
        event = getattr(request, 'event', None)
        if not event or not hasattr(request, 'user'):
            return False
        return request.user.has_perm(self.permission_required, event) and request.user.has_event_permission(
            event.organizer, event, 'can_change_vouchers', request
        )


class SpeakerVoucherSettingsView(SpeakerVoucherPermissionMixin, FormView):
    template_name = 'orga/speaker/vouchers.html'
    form_class = SpeakerVoucherSettingsForm

    def get_success_url(self):
        return self.request.event.orga_urls.speaker_vouchers

    def _get_settings(self):
        with scope(event=self.request.event):
            obj, _created = SpeakerVoucherSettings.objects.get_or_create(event=self.request.event)
        return obj

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs['event'] = self.request.event
        return kwargs

    def get_initial(self):
        settings_obj = self._get_settings()
        return {
            'voucher_tag': settings_obj.voucher_tag,
        }

    def _pending_send_counts(self, settings_obj):
        """Return (recipient_count, new_vouchers_needed, remaining, remaining_after, codes_to_create)."""
        with scope(event=self.request.event):
            recipients = list(profiles_needing_voucher(self.request.event))
            new_needed = 0
            for profile in recipients:
                try:
                    assignment = profile.voucher_assignment
                except SpeakerVoucher.DoesNotExist:
                    new_needed += 1
                    continue
                if assignment_needs_replacement(assignment):
                    new_needed += 1
            remaining = settings_obj.batch_remaining_count() if settings_obj.voucher_tag else 0
            batch_total = settings_obj.batch_total_count() if settings_obj.voucher_tag else 0
        # Empty batches cannot seed new codes — do not promise a create count.
        codes_to_create = max(new_needed - remaining, 0) if batch_total else 0
        # After send, unused leftovers are only possible when the batch already had enough codes.
        remaining_after = max(remaining - new_needed, 0)
        return len(recipients), new_needed, remaining, remaining_after, codes_to_create

    def _send_blocker(self, settings_obj):
        if not settings_obj.voucher_tag:
            return _('Select a voucher batch and save before sending.')
        recipient_count, new_needed, remaining, _remaining_after, codes_to_create = self._pending_send_counts(
            settings_obj
        )
        if not recipient_count:
            return _('Every eligible speaker already has a voucher.')
        # A batch with no voucher at all cannot be a template for auto-created codes.
        if new_needed and settings_obj.batch_total_count() == 0:
            return _('This batch has no voucher yet. Create at least one code in Tickets → Vouchers.')
        if codes_to_create:
            template = batch_template_voucher(self.request.event, settings_obj.voucher_tag)
            if template is None:
                return _('This batch has no voucher yet. Create at least one code in Tickets → Vouchers.')
            try:
                validate_batch_voucher_creation(self.request.event, template, codes_to_create)
            except ValidationError as exc:
                return '; '.join(exc.messages)
        return None

    def _email_preview(self, settings_obj):
        event = self.request.event
        template = event.get_mail_template(MailTemplateRoles.SPEAKER_VOUCHER)
        sample_code = 'SPEAKER-EXAMPLE'
        sample_url = voucher_redeem_url(event, sample_code)
        with scope(event=event):
            sample_profile = profiles_needing_voucher(event).first() or SpeakerProfile.objects.filter(
                event=event
            ).select_related('user').first()
        user = sample_profile.user if sample_profile else self.request.user
        context = get_mail_context(event=event, user=user)
        context.update({'voucher_code': sample_code, 'voucher_url': sample_url})
        raw_subject = str(template.subject)
        raw_text = str(template.text)
        try:
            subject = raw_subject.format_map(defaultdict(str, context))
            text = raw_text.format_map(defaultdict(str, context))
            preview_note = _(
                'This preview uses an example voucher code. Each speaker receives their own code.'
            )
        except (KeyError, IndexError, ValueError):
            subject = raw_subject
            text = raw_text
            preview_note = _(
                'This template could not be rendered for preview. Fix placeholders in the mail template.'
            )
        return {
            'template': template,
            'subject': subject,
            'html': compile_email_body(text),
            'sample_note': preview_note,
        }

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        settings_obj = self._get_settings()
        with scopes_disabled():
            has_batches = (
                Voucher.objects.filter(event=self.request.event).exclude(tag='').exists()
            )
        with scope(event=self.request.event):
            summary = speaker_summary_counts(self.request.event, settings_obj)
        recipient_count, vouchers_to_use, _remaining, remaining_after, codes_to_create = (
            self._pending_send_counts(settings_obj)
        )
        batch_tag = (settings_obj.voucher_tag or 'speaker').strip() or 'speaker'
        create_batch_url = (
            reverse(
                'control:event.vouchers.bulk',
                kwargs={
                    'organizer': self.request.event.organizer.slug,
                    'event': self.request.event.slug,
                },
            )
            + '?'
            + urlencode({'tag': batch_tag})
        )
        context.update(
            {
                'voucher_settings': settings_obj,
                'has_voucher_batches': has_batches,
                'summary': summary,
                'send_blocker': self._send_blocker(settings_obj),
                'create_batch_url': create_batch_url,
                'email_preview': self._email_preview(settings_obj),
                'pending_recipient_count': recipient_count,
                'vouchers_to_use': vouchers_to_use,
                'vouchers_remaining_after': remaining_after,
                'vouchers_to_create': codes_to_create,
            }
        )
        return context

    def form_valid(self, form):
        settings_obj = self._get_settings()
        # Legacy ``enabled`` is ignored; selecting a batch turns the feature on.
        settings_obj.voucher_tag = form.cleaned_data['voucher_tag'] or ''
        settings_obj.save(update_fields=['voucher_tag'])
        messages.success(self.request, _('Voucher settings saved.'))
        return super().form_valid(form)


class SpeakerVoucherBulkSendView(SpeakerVoucherPermissionMixin, View):

    def _redirect_after_send(self, request, event):
        next_url = request.POST.get('next')
        if next_url and url_has_allowed_host_and_scheme(next_url, allowed_hosts=None):
            return redirect(next_url)
        return redirect(event.orga_urls.speaker_vouchers)

    def post(self, request, *args, **kwargs):
        event = request.event
        with scope(event=event):
            try:
                settings_obj = event.speaker_voucher_settings
            except SpeakerVoucherSettings.DoesNotExist:
                settings_obj = None

            if not settings_obj or not settings_obj.voucher_tag:
                messages.error(request, _('Configure a voucher batch first.'))
                return self._redirect_after_send(request, event)

            raw_profile_ids = request.POST.getlist('profile_ids')
            selected_ids = [
                int(value)
                for value in raw_profile_ids
                if str(value).isdigit()
            ]
            # Speakers list always posts profile_ids. Reject invalid selections instead of
            # falling through to the settings-page "send everyone eligible" path.
            from_speakers_list = bool(raw_profile_ids)
            if from_speakers_list and not selected_ids:
                messages.warning(request, _('No valid speakers were selected.'))
                return self._redirect_after_send(request, event)
            if selected_ids:
                # Speakers list bulk send: include resends for already-sent codes.
                profiles = list(
                    SpeakerProfile.objects.filter(event=event, pk__in=selected_ids)
                    .select_related('user', 'voucher_assignment', 'voucher_assignment__voucher')
                )
            else:
                profiles = list(profiles_needing_voucher(event))
            if not profiles:
                if from_speakers_list:
                    messages.info(
                        request,
                        _('None of the selected speakers can receive a voucher email.'),
                    )
                else:
                    messages.info(request, _('Every eligible speaker already has a voucher.'))
                return self._redirect_after_send(request, event)

            # Preflight: check that there are enough vouchers before dispatching the
            # background task, so we can surface an actionable error immediately.
            # Only count speakers who actually need a new voucher code from the batch
            # (i.e. no assignment, or assignment has an expired/cancelled voucher).
            # Resends of an already-usable code do not consume a new batch slot.
            # Speakers without email are skipped here — allocation would reject them too.
            needed = 0
            recipients = []
            for profile in profiles:
                if not speaker_has_email(profile):
                    continue
                state = speaker_voucher_row_state(profile)
                if state not in ('not_sent', 'sent'):
                    continue
                recipients.append(profile)
                if speaker_voucher_needs_new_code(profile):
                    needed += 1

            if from_speakers_list and not recipients:
                messages.info(
                    request,
                    _('None of the selected speakers can receive a voucher email.'),
                )
                return self._redirect_after_send(request, event)

            available = settings_obj.batch_remaining_count()
            missing = max(needed - available, 0)
            if missing and settings_obj.batch_total_count() == 0:
                messages.error(
                    request,
                    _(
                        'This batch has no voucher yet. Create at least one code in '
                        'Tickets → Vouchers before sending.'
                    ),
                )
                return self._redirect_after_send(request, event)
            if missing:
                template = batch_template_voucher(event, settings_obj.voucher_tag)
                if template is None:
                    messages.error(
                        request,
                        _(
                            'This batch has no voucher yet. Create at least one code in '
                            'Tickets → Vouchers before sending.'
                        ),
                    )
                    return self._redirect_after_send(request, event)
                try:
                    validate_batch_voucher_creation(event, template, missing)
                except ValidationError as exc:
                    messages.error(request, '; '.join(exc.messages))
                    return self._redirect_after_send(request, event)

            profile_pks = [p.pk for p in recipients] if from_speakers_list else [p.pk for p in profiles]
            send_count = len(recipients) if from_speakers_list else len(profile_pks)

        user_pk = request.user.pk if request.user and request.user.is_authenticated else None
        send_speaker_vouchers_task.apply_async(
            args=[event.pk, settings_obj.pk, profile_pks, user_pk],
        )
        messages.success(
            request,
            ngettext(
                'Sending a voucher to {count} speaker — '
                'the email will appear in Mails → Sent shortly.',
                'Sending vouchers to {count} speakers — '
                'emails will appear in Mails → Sent as they go out.',
                send_count,
            ).format(count=send_count),
        )
        return self._redirect_after_send(request, event)


class SpeakerVoucherCancelView(SpeakerViewMixin, View):
    permission_required = 'base.update_speakerprofile'
    write_permission_required = 'base.update_speakerprofile'

    def get_permission_object(self):
        return self.request.event

    def _redirect_speakers(self):
        next_url = self.request.GET.get('next') or self.request.POST.get('next')
        if next_url and url_has_allowed_host_and_scheme(next_url, allowed_hosts=None):
            return redirect(next_url)
        return redirect(self.request.event.orga_urls.speakers)

    def post(self, request, *args, **kwargs):
        event = request.event
        try:
            settings_obj = event.speaker_voucher_settings
        except SpeakerVoucherSettings.DoesNotExist:
            settings_obj = None
        if not settings_obj or not settings_obj.voucher_tag:
            messages.error(request, _('Configure a voucher batch first.'))
            return self._redirect_speakers()

        profile = self.profile
        with scope(event=event):
            try:
                assignment = profile.voucher_assignment
            except SpeakerVoucher.DoesNotExist:
                assignment = None
            if assignment is None:
                messages.warning(request, _('This speaker has no voucher to cancel.'))
                return self._redirect_speakers()
            try:
                cancel_speaker_voucher(assignment, requestor=request.user)
            except ValueError as exc:
                if str(exc) == 'claimed':
                    messages.warning(
                        request,
                        _('This voucher has already been claimed and cannot be cancelled.'),
                    )
                elif str(exc) == 'already_expired':
                    messages.info(request, _('This voucher is already expired.'))
                else:
                    raise
                return self._redirect_speakers()
        messages.success(request, _('Speaker voucher cancelled.'))
        return self._redirect_speakers()
