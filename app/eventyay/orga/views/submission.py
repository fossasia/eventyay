import copy
import json
from collections import Counter
from dataclasses import replace
from itertools import islice
from urllib.parse import urlencode, urlparse

from dateutil import rrule
from django.conf import settings
from django.contrib import messages
from django.contrib.contenttypes.models import ContentType
from django.contrib.syndication.views import Feed
from django.db import transaction
from django.db.models import Count as DbCount, F, OuterRef, Prefetch, Q, Subquery
from django.db.models.functions import Lower, TruncDate
from django.forms.models import BaseModelFormSet, inlineformset_factory
from django.http import Http404, HttpResponse, JsonResponse, QueryDict
from django.shortcuts import get_object_or_404, redirect
from django.template.loader import render_to_string
from django.utils import feedgenerator
from django.utils.functional import cached_property
from django.utils.html import strip_tags
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext, gettext_lazy as _
from django.views.generic import FormView, ListView, TemplateView, UpdateView, View
from django_context_decorator import context
from django_scopes import scope

from eventyay.base.models import (
    Feedback,
    LogEntry,
    Resource,
    ResourceKind,
    SpeakerInvitation,
    SpeakerInvitationMailStates,
    SpeakerInvitationStates,
    SpeakerProfile,
    Submission,
    SubmissionComment,
    SubmissionStates,
    Tag,
    User,
)
from eventyay.base.models.base import CachedFile
from eventyay.base.models.cfp import BUILTIN_SESSION_FIELDS, BUILTIN_SPEAKER_FIELDS, normalize_field_order
from eventyay.base.models.submission import SpeakerRole
from eventyay.common.views.helpers import is_ajax_request
from eventyay.base.models.mail import MailTemplateRoles
from eventyay.base.services.etherpad import (
    EtherpadConfigurationError,
    EtherpadError,
    generate_pad_for_submission,
)
from eventyay.base.services.orderimport import parse_csv
from eventyay.base.services.talkimport import import_submissions
from eventyay.base.views.tasks import AsyncAction
from eventyay.cfp.flow import get_flow_field_texts
from eventyay.common.exceptions import SubmissionError
from eventyay.common.forms.fields import SizeFileInput
from eventyay.common.session_video import (
    SESSION_VIDEO_URL_LIMIT,
    get_submission_video_url,
    prefetch_submission_video_urls,
    session_videos_enabled as event_session_videos_enabled,
    set_submission_video_urls,
    video_urls_from_prefetched_submission,
)
from eventyay.common.video_embed import describe_video_link, parse_video_urls
from eventyay.common.text.phrases import phrases
from eventyay.common.views.generic import CreateOrUpdateView, OrgaCRUDView
from eventyay.common.views.mixins import (
    ActionConfirmMixin,
    ActionFromUrl,
    EventPermissionRequired,
    ImportProcessRedirectMixin,
    PaginationMixin,
    PermissionRequired,
    Sortable,
)
from eventyay.consts import SizeKey
from eventyay.orga.forms.importers import CSV_SAMPLE_ROW_LIMIT, SessionImportProcessForm, csv_sample_values
from eventyay.orga.forms.submission import (
    AddSpeakerForm,
    AddSpeakerInlineForm,
    AnonymiseForm,
    SubmissionForm,
    SubmissionStateChangeForm,
)
from eventyay.orga.speaker_names import event_speaker_sort_key, prime_event_speaker_names
from eventyay.orga.submission_bulk import BULK_STATUS_STATES, orga_submission_state_label
from eventyay.orga.templatetags.staff_session import has_event_perm
from eventyay.orga.utils.speakers import (
    get_submission_answers,
    get_submission_speakers,
    viewer_is_reviewer_only,
)
from eventyay.submission.forms import (
    ResourceForm,
    SubmissionCommentForm,
    SubmissionFilterForm,
    TagForm,
    TalkQuestionsForm,
)
from eventyay.talk_rules.agenda import is_agenda_submission_visible
from eventyay.talk_rules.person import is_only_reviewer
from eventyay.talk_rules.submission import (
    annotate_assigned,
    annotate_reviewer_access,
    get_reviewer_tracks,
    limit_for_reviewers,
)
from eventyay.talk_rules.tracks import apply_track_limit, user_has_track_limits


class SessionVideosContextMixin:
    @cached_property
    def _session_videos_texts(self):
        return get_flow_field_texts(self.request.event, 'session_videos', self.request.LANGUAGE_CODE)

    @context
    def session_videos_label(self):
        return self._session_videos_texts.label

    @context
    def session_videos_help_text(self):
        return self._session_videos_texts.help_text

    @context
    def session_videos_has_custom_help_text(self):
        return self._session_videos_texts.has_custom_help_text

    @context
    def session_videos_column_label(self):
        if self._session_videos_texts.has_custom_label:
            return self._session_videos_texts.label
        return gettext('Video')

    @context
    def session_videos_tooltip(self):
        if self._session_videos_texts.has_custom_help_text:
            return strip_tags(self._session_videos_texts.help_text)
        return gettext('Add a YouTube, Vimeo, or Wikimedia Commons link shown as an embed on the public session page.')


class SubmissionViewMixin(SessionVideosContextMixin, PermissionRequired):
    # Deleted sessions are hidden from organiser views by default. Read-only views
    # and state changes (which can restore a deleted session) opt in explicitly.
    include_deleted = False

    def get_queryset(self):
        return self.get_submission_queryset()

    def get_submission_queryset(self):
        if self.include_deleted:
            return Submission.all_objects.filter(event=self.request.event).exclude(state=SubmissionStates.DRAFT)
        return Submission.objects.filter(event=self.request.event)

    def get_object(self):
        return get_object_or_404(
            self.get_queryset(),
            code__iexact=self.kwargs.get('code'),
        )

    def get_permission_object(self):
        return self.object

    @cached_property
    def object(self):
        return self.get_object()

    @context
    def submission(self):
        return self.object

    @context
    @cached_property
    def has_anonymised_review(self):
        return self.request.event.review_phases.filter(can_see_speaker_names=False).exists()

    @context
    @cached_property
    def is_publicly_visible(self):
        # Check if an anonymous user could see this submission's page
        return is_agenda_submission_visible(None, self.object)


class ReviewerSubmissionFilter:
    @cached_property
    def is_only_reviewer(self):
        return is_only_reviewer(self.request.user, self.request.event)

    @cached_property
    def limit_tracks(self):
        if self.is_only_reviewer:
            return get_reviewer_tracks(self.request.event, self.request.user)

    def get_queryset(self, for_review=False, include_deleted=None):
        if include_deleted is None:
            include_deleted = getattr(self, 'include_deleted', False)
        submissions = (
            self.request.event.submissions(manager='all_objects').exclude(state=SubmissionStates.DRAFT)
            if include_deleted
            else self.request.event.submissions.all()
        )
        queryset = (
            submissions
            .select_related('submission_type', 'event', 'track')
            .prefetch_related(
                Prefetch(
                    'speakers',
                    queryset=User.objects.annotate(
                        event_speaker_sort=event_speaker_sort_key(self.request.event)
                    ).order_by('event_speaker_sort', 'pk'),
                )
            )
        )
        if self.is_only_reviewer:
            queryset = limit_for_reviewers(queryset, self.request.event, self.request.user, self.limit_tracks)
        elif user_has_track_limits(self.request.event, self.request.user):
            queryset = apply_track_limit(queryset, self.request.event, self.request.user)
        if for_review or 'is_reviewer' in self.request.user.get_permissions_for_event(self.request.event):
            queryset = annotate_assigned(queryset, self.request.event, self.request.user)
        return queryset


class SubmissionStateChange(SubmissionViewMixin, FormView):
    form_class = SubmissionStateChangeForm
    permission_required = 'base.state_change_submission'
    template_name = 'orga/submission/state_change.html'
    include_deleted = True
    TARGETS = {
        'submit': SubmissionStates.SUBMITTED,
        'accept': SubmissionStates.ACCEPTED,
        'reject': SubmissionStates.REJECTED,
        'confirm': SubmissionStates.CONFIRMED,
        'delete': SubmissionStates.DELETED,
        'withdraw': SubmissionStates.WITHDRAWN,
        'cancel': SubmissionStates.CANCELED,
    }

    @cached_property
    def _target(self) -> str:
        """Returns one of
        submit|accept|reject|confirm|delete|withdraw|cancel."""
        return self.TARGETS[self.request.resolver_match.url_name.split('.')[-1]]

    @context
    def target(self):
        return self._target

    def do(self, force=False, pending=False):
        if pending:
            self.object.pending_state = self._target
            self.object.save()
            if self.object.pending_state in SubmissionStates.accepted_states:
                # allow configureability of pending accepted/confirmed talks
                self.object.update_talk_slots()
        else:
            method = getattr(self.object, SubmissionStates.method_names[self._target])
            method(person=self.request.user, force=force, orga=True)

    @transaction.atomic
    def form_valid(self, form):
        if self._target == self.object.state and not self.object.pending_state:
            messages.info(
                self.request,
                _(
                    'Somebody else was faster than you: '
                    'this proposal was already in the state you wanted to change it to.'
                ),
            )
            return redirect(self.get_success_url())

        current = self.object.state
        pending = form.cleaned_data.get('pending')
        try:
            self.do(pending=pending)
        except SubmissionError:
            self.do(force=True, pending=pending)

        if pending:
            return redirect(self.get_success_url())

        check_mail_template = {
            (
                SubmissionStates.ACCEPTED,
                SubmissionStates.REJECTED,
            ): self.request.event.get_mail_template(MailTemplateRoles.SUBMISSION_ACCEPT),
            (
                SubmissionStates.REJECTED,
                SubmissionStates.ACCEPTED,
            ): self.request.event.get_mail_template(MailTemplateRoles.SUBMISSION_REJECT),
        }
        if template := check_mail_template.get((current, self.object.state)):
            pending_emails = self.request.event.queued_mails.filter(
                template=template,
                sent__isnull=True,
                to_users__in=self.object.speakers.all(),
            )
            if pending_emails.exists():
                messages.warning(
                    self.request,
                    _('There may be pending emails for this proposal that are now incorrect or outdated.'),
                )
        return redirect(self.get_success_url())

    def get_success_url(self):
        url = self.request.GET.get('next')
        if self.object.state == SubmissionStates.DELETED and (not url or self.object.code in url):
            return self.request.event.orga_urls.submissions
        elif url and url_has_allowed_host_and_scheme(url, allowed_hosts=None):
            if self._is_emptied_state_list(url):
                return self.request.event.orga_urls.submissions
            return url
        return self.request.event.orga_urls.submissions

    def _is_emptied_state_list(self, url):
        """Whether ``url`` is the session list filtered by state, with nothing left to show.

        When a state change moves the last session out of the filtered list (for
        example the last deleted or submitted one), organisers go back to the full
        list instead of an empty view.
        """
        parsed = urlparse(url)
        list_path = urlparse(str(self.request.event.orga_urls.submissions)).path
        if parsed.path.rstrip('/') != list_path.rstrip('/'):
            return False
        query = QueryDict(parsed.query)
        if not query.getlist('state'):
            return False
        form = SubmissionFilterForm(data=query, event=self.request.event)
        if not form.is_valid():
            return False
        with scope(event=self.request.event):
            submissions = Submission.all_objects.filter(event=self.request.event).exclude(state=SubmissionStates.DRAFT)
            # Match the track access limits the list itself applies, so sessions on
            # inaccessible tracks don't keep the organiser on an empty filtered list.
            if user_has_track_limits(self.request.event, self.request.user):
                submissions = apply_track_limit(submissions, self.request.event, self.request.user)
            return not form.filter_queryset(submissions).exists()

    @context
    def next(self):
        return self.request.GET.get('next')


class SubmissionSpeakersDelete(SubmissionViewMixin, View):
    permission_required = 'base.update_submission'

    def post(self, request, *args, **kwargs):
        submission = self.object
        speaker = get_object_or_404(User, pk=request.POST.get('id') or request.GET.get('id'))

        if submission in speaker.submissions.all():
            submission.remove_speaker(speaker, user=request.user)
            messages.success(request, _('The speaker has been removed from the proposal.'))
        else:
            messages.warning(request, _('The speaker was not part of this proposal.'))
        return redirect(submission.orga_urls.speakers)


class SubmissionEtherpadGenerate(SubmissionViewMixin, View):
    permission_required = 'base.update_submission'

    def post(self, request, *args, **kwargs):
        submission = self.object
        is_ajax = request.headers.get('x-requested-with') == 'XMLHttpRequest'

        def fail(message, status=400):
            if is_ajax:
                return JsonResponse({'error': str(message)}, status=status)
            messages.error(request, message)
            return redirect(submission.orga_urls.edit)

        if not request.event.get_feature_flag('etherpad_enabled'):
            return fail(_('Etherpad is not enabled for this event.'))

        force = request.POST.get('force') == 'true'
        try:
            url = generate_pad_for_submission(request.event, submission, force=force)
        except (EtherpadConfigurationError, EtherpadError) as exc:
            return fail(exc)

        submission.etherpad_url = url
        submission.save(update_fields=['etherpad_url'])
        submission.log_action(
            'eventyay.submission.etherpad.generate',
            person=request.user,
            orga=True,
        )
        if is_ajax:
            return JsonResponse({'url': url})
        messages.success(request, _('An Etherpad link has been generated for this session.'))
        return redirect(submission.orga_urls.edit)


class SubmissionSpeakers(ReviewerSubmissionFilter, SubmissionViewMixin, FormView):
    template_name = 'orga/submission/speakers.html'
    permission_required = 'base.orga_list_speakerprofile'
    form_class = AddSpeakerInlineForm
    include_deleted = True

    def dispatch(self, request, *args, **kwargs):
        # Speakers of a deleted session can be viewed, but not changed or invited.
        # Permissions are checked first so the deleted state is not exposed.
        if request.method not in ('GET', 'HEAD', 'OPTIONS') and self.has_permission() and self.object.is_deleted:
            raise Http404()
        return super().dispatch(request, *args, **kwargs)

    @context
    @cached_property
    def speakers(self):
        speakers = get_submission_speakers(
            self.object,
            for_reviewers=viewer_is_reviewer_only(self.request.user, self.request.event),
            user=self.request.user,
        )
        invitations = {
            invitation.user_id: invitation
            for invitation in self.object.speaker_invitations.filter(user__isnull=False)
        }
        return [replace(speaker, invitation=invitations.get(speaker.user.pk)) for speaker in speakers]

    @context
    @cached_property
    def pending_invitations(self):
        speaker_ids = self.object.speakers.values_list('pk', flat=True)
        return (
            self.object.speaker_invitations.filter(status=SpeakerInvitationStates.PENDING)
            .exclude(user_id__in=speaker_ids)
            .select_related('user')
        )

    def invitation_message(self, invitation, delivered):
        if delivered is None:
            return _('Invitation email added to Outbox.')
        if delivered:
            return _('Speaker information email sent to {email}.').format(email=invitation.email)
        return _('The invitation email could not be sent. Please try again.')

    def render_speakers_section(self):
        form_kwargs = self.get_form_kwargs()
        form_kwargs.pop('data', None)
        form_kwargs.pop('files', None)
        return render_to_string(
            'orga/submission/fragment_speakers.html',
            self.get_context_data(form=self.get_form_class()(**form_kwargs)),
            request=self.request,
        )

    def form_valid(self, form):
        email = form.cleaned_data.get('email')
        if not email:
            return super().form_valid(form)

        speaker, invitation = self.object.add_speaker(
            email=email,
            name=form.cleaned_data.get('name'),
            locale=form.cleaned_data.get('locale'),
            biography=form.cleaned_data.get('biography'),
            user=self.request.user,
            send_immediately=form.cleaned_data.get('send_immediately', True),
        )
        delivered = invitation.mail_state == SpeakerInvitationMailStates.SENT
        if invitation.mail_state == SpeakerInvitationMailStates.QUEUED:
            delivered = None
        message = self.invitation_message(invitation, delivered)

        if is_ajax_request(self.request):
            self.__dict__.pop('speakers', None)
            self.__dict__.pop('pending_invitations', None)
            return JsonResponse(
                {
                    'message': str(message),
                    'success': delivered is not False,
                    'html': self.render_speakers_section(),
                }
            )

        if delivered is False:
            messages.warning(self.request, message)
        else:
            messages.success(self.request, message)
        return redirect(self.get_success_url())

    def form_invalid(self, form):
        if is_ajax_request(self.request):
            return JsonResponse({'errors': form.errors.get_json_data()}, status=400)
        return super().form_invalid(form)

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs['event'] = self.request.event
        kwargs['require_name'] = True
        kwargs['submission'] = self.object
        return kwargs

    def get_success_url(self):
        return self.object.orga_urls.speakers


class SubmissionSpeakerResendInvitation(SubmissionSpeakers):
    permission_required = 'base.update_submission'

    def get(self, request, *args, **kwargs):
        return redirect(self.object.orga_urls.speakers)

    def post(self, request, *args, **kwargs):
        invitation = get_object_or_404(
            SpeakerInvitation,
            submission=self.object,
            pk=self.kwargs['pk'],
        )
        if not invitation.can_resend_orga:
            message = _('This invitation cannot be resent.')
            if is_ajax_request(request):
                return JsonResponse({'message': str(message), 'success': False}, status=409)
            messages.warning(request, message)
            return redirect(self.object.orga_urls.speakers)

        delivered = invitation.resend(requestor=request.user, orga=True)
        if delivered:
            message = _('Invitation sent to {email}.').format(email=invitation.email)
        else:
            message = _('The invitation email could not be sent. Please try again.')

        if is_ajax_request(request):
            self.__dict__.pop('speakers', None)
            self.__dict__.pop('pending_invitations', None)
            return JsonResponse(
                {
                    'message': str(message),
                    'success': bool(delivered),
                    'html': self.render_speakers_section(),
                }
            )

        if delivered:
            messages.success(request, message)
        else:
            messages.warning(request, message)
        return redirect(self.object.orga_urls.speakers)


class SubmissionSpeakerRevokeInvitation(SubmissionSpeakers):
    permission_required = 'base.update_submission'

    def get(self, request, *args, **kwargs):
        return redirect(self.object.orga_urls.speakers)

    def post(self, request, *args, **kwargs):
        invitation = get_object_or_404(
            SpeakerInvitation,
            submission=self.object,
            pk=self.kwargs['pk'],
            status=SpeakerInvitationStates.PENDING,
        )
        email = invitation.email
        if not invitation.revoke(person=request.user):
            message = _('This invitation cannot be revoked.')
            if is_ajax_request(request):
                return JsonResponse({'message': str(message), 'success': False}, status=409)
            messages.warning(request, message)
            return redirect(self.object.orga_urls.speakers)
        message = _('The invitation to {email} was revoked.').format(email=email)

        if is_ajax_request(request):
            self.__dict__.pop('speakers', None)
            self.__dict__.pop('pending_invitations', None)
            return JsonResponse(
                {
                    'message': str(message),
                    'success': True,
                    'html': self.render_speakers_section(),
                }
            )

        messages.success(request, message)
        return redirect(self.object.orga_urls.speakers)


SESSION_FIELD_TEMPLATE_ORDER = (
    'title',
    'submission_type',
    'track',
    'tags',
    'abstract',
    'description',
    'notes',
    'internal_notes',
    'content_locale',
    'do_not_record',
    'is_featured',
    'duration',
    'slot_count',
    'image',
    'slides',
    'session_videos',
    'etherpad_url',
)


def ordered_session_fields(submission_form, questions_form, event, *, include_session_videos):
    """Session fields in CfP order, with custom questions placed among them."""
    cfp = getattr(event, 'cfp', None) if hasattr(event, 'cfp') else None
    saved_order = []
    if cfp is not None:
        saved_order = cfp.settings.get('fields_config', {}).get('session', []) or []
    order = normalize_field_order(list(saved_order) or list(BUILTIN_SESSION_FIELDS), 'session')
    builtin_names = set(BUILTIN_SESSION_FIELDS)

    entries = []
    placed = set()

    def append_session_videos():
        if not include_session_videos or 'session_videos' in placed:
            return
        entries.append('session_videos')
        placed.add('session_videos')

    def append_form_field(form, name):
        if name in placed or name not in form.fields:
            return
        field = form.fields[name]
        if field.widget.is_hidden:
            return
        entries.append(form[name])
        placed.add(name)

    for item in order:
        name = item if isinstance(item, str) else None
        if not name:
            continue
        if name == 'session_videos':
            append_session_videos()
            continue
        if name in builtin_names:
            append_form_field(submission_form, name)
            continue
        question_name = name if name.startswith('question_') else f'question_{name}'
        append_form_field(questions_form, question_name)

    # Organizer-only fields (and any leftover template fields) are not part of
    # the public CfP order, so they follow the configured session fields.
    for name in SESSION_FIELD_TEMPLATE_ORDER:
        if name == 'session_videos':
            append_session_videos()
            continue
        append_form_field(submission_form, name)

    for name in questions_form.fields:
        append_form_field(questions_form, name)
    return entries


# Organizer create-speaker fields that are not part of the public CfP order.
SPEAKER_CFP_FIELD_ALIASES = {
    'fullname': 'name',
}


def ordered_speaker_fields(speaker_form, event):
    """Speaker fields in CfP order, with custom questions placed among them."""
    if speaker_form is None:
        return []
    cfp = getattr(event, 'cfp', None) if hasattr(event, 'cfp') else None
    saved_order = []
    if cfp is not None:
        saved_order = cfp.settings.get('fields_config', {}).get('speaker', []) or []
    order = normalize_field_order(list(saved_order) or list(BUILTIN_SPEAKER_FIELDS), 'speaker')

    entries = []
    placed = set()

    def append_field(name):
        if name in placed or name not in speaker_form.fields:
            return
        field = speaker_form.fields[name]
        if field.widget.is_hidden:
            return
        entries.append(speaker_form[name])
        placed.add(name)

    for name in ('email', 'no_email'):
        append_field(name)

    for item in order:
        name = item if isinstance(item, str) else None
        if not name:
            continue
        form_name = SPEAKER_CFP_FIELD_ALIASES.get(name, name)
        if form_name in speaker_form.fields:
            append_field(form_name)
            continue
        question_name = name if name.startswith('question_') else f'question_{name}'
        append_field(question_name)

    for name in speaker_form.fields:
        append_field(name)
    return entries


def create_speaker_without_email(submission, *, name, biography, locale, actor):
    """Create a speaker who has no account email and no invitation."""
    speaker = User(
        email=None,
        fullname=(name or '').strip(),
        locale=locale or submission.event.locale,
        timezone=submission.event.timezone,
    )
    speaker.save()
    profile = SpeakerProfile(user=speaker, event=submission.event)
    if biography:
        profile.biography = biography
    profile.save()
    submission.speakers.add(speaker)
    submission.log_action('eventyay.submission.speakers.add', person=actor, orga=True)
    return speaker


class SubmissionContent(ActionFromUrl, ReviewerSubmissionFilter, SubmissionViewMixin, CreateOrUpdateView):
    model = Submission
    form_class = SubmissionForm
    template_name = 'orga/submission/content_edit.html'

    def get_object(self):
        try:
            return super().get_object()
        except Http404 as not_found:
            if self.request.path.rstrip('/').endswith('/new'):
                return None
            return not_found

    @cached_property
    def write_permission_required(self):
        if self.kwargs.get('code'):
            return 'base.update_submission'
        return 'base.create_submission'

    @context
    def size_warning(self):
        return SizeFileInput.get_size_warning()

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['ordered_session_fields'] = ordered_session_fields(
            context['form'],
            self._questions_form,
            self.request.event,
            include_session_videos=self.action != 'create' and self.session_videos_enabled,
        )
        context['ordered_speaker_fields'] = ordered_speaker_fields(
            self.new_speaker_form,
            self.request.event,
        )
        return context

    @cached_property
    def _formset(self):
        formset_class = inlineformset_factory(
            Submission,
            Resource,
            form=ResourceForm,
            formset=BaseModelFormSet,
            can_delete=True,
            extra=0,
        )
        submission = self.get_object()
        return formset_class(
            self.request.POST if self.request.method == 'POST' else None,
            files=self.request.FILES if self.request.method == 'POST' else None,
            queryset=(
                submission.resources.exclude(kind=ResourceKind.SLIDES) if submission else Resource.objects.none()
            ),
            prefix='resource',
        )

    @context
    def formset(self):
        return self._formset

    @context
    @cached_property
    def new_speaker_form(self):
        if not self.get_object():
            return AddSpeakerForm(
                data=self.request.POST if self.request.method == 'POST' else None,
                files=self.request.FILES if self.request.method == 'POST' else None,
                event=self.request.event,
                prefix='speaker',
                include_biography=True,
                allow_no_email=True,
                include_speaker_questions=True,
                email_autocomplete=False,
                draft_save=self.request.POST.get('state') == SubmissionStates.DRAFT,
            )

    @context
    @cached_property
    def existing_speakers(self):
        """Speakers already registered for this event, used for linking on creation.

        Only returned when the requesting user has permission to list speaker
        profiles; team members subject to "always hide speaker details" receive
        an empty list so speaker names/emails are not disclosed on this page.
        """
        if self.get_object():
            return []
        if not self.request.user.has_perm('base.orga_list_speakerprofile', self.request.event):
            return []
        with scope(event=self.request.event):
            return (
                SpeakerProfile.objects
                .filter(event=self.request.event, user__isnull=False)
                .select_related('user')
                .order_by('user__fullname')
            )

    @context
    @cached_property
    def show_existing_speaker_emails(self):
        """Whether the current user may see speaker email addresses in the link-speaker dropdown."""
        return self.request.user.has_perm('base.orga_view_speaker_emails', self.request.event)

    @context
    @cached_property
    def selected_existing_speaker_ids(self):
        """Re-populate the existing-speaker selects on a failed POST."""
        if not self.request.user.has_perm('base.orga_list_speakerprofile', self.request.event):
            return []
        selected = []
        for raw_pk in self.request.POST.getlist('existing_speaker_id'):
            raw_pk = str(raw_pk).strip()
            if raw_pk and raw_pk not in selected:
                selected.append(raw_pk)
        return selected

    @cached_property
    def _questions_form(self):
        submission = self.get_object()
        form_kwargs = self.get_form_kwargs()
        kwargs = {
            'data': self.request.POST if self.request.method == 'POST' else None,
            'files': self.request.FILES if self.request.method == 'POST' else None,
            'target': 'submission',
            'submission': submission,
            'event': self.request.event,
            'include_session_video': False,
            'for_reviewers': (
                not self.request.user.has_perm('base.orga_update_submission', self.request.event)
                and self.request.user.has_perm('base.list_review', self.request.event)
            ),
            'readonly': form_kwargs['read_only'],
        }
        # When creating a new submission, filter out track/type specific questions
        if not submission:
            kwargs['skip_limited_questions'] = True
        return TalkQuestionsForm(**kwargs)

    @context
    def questions_form(self):
        return self._questions_form

    @context
    @cached_property
    def session_videos_enabled(self):
        """Return whether session video links are enabled for the current event."""
        return event_session_videos_enabled(self.request.event)

    @context
    @cached_property
    def session_video_urls(self):
        """Return the list of stored video URLs for the current submission."""
        if not event_session_videos_enabled(self.request.event):
            return []
        submission = self.get_object()
        if not submission:
            return []
        stored = get_submission_video_url(submission)
        return [line for line in stored.splitlines() if line.strip()] if stored else []

    @context
    @cached_property
    def session_video_links(self):
        """Return described video link dictionaries with labels and icons."""
        return [describe_video_link(url) for url in self.session_video_urls]

    @context
    @cached_property
    def session_video_url_rows(self):
        """Return video URL rows for editing from POST data or stored URLs."""
        if self.request.method == 'POST':
            return self._posted_session_video_urls()
        return list(self.session_video_urls)

    @context
    def session_video_url_limit(self):
        """Return the maximum number of session video links allowed."""
        return SESSION_VIDEO_URL_LIMIT

    @context
    @property
    def session_video_urls_error(self):
        """Return any error message from saving session video URLs."""
        return getattr(self, '_session_video_urls_error', None)

    def _posted_session_video_urls(self):
        """Extract non-empty video URLs line-by-line from submitted form values."""
        urls = []
        for value in self.request.POST.getlist('session_video_urls'):
            for line in str(value).splitlines():
                raw = line.strip()
                if raw:
                    urls.append(raw)
        return urls

    def _save_session_video_urls(self, submission):
        """Validate and save submitted video URLs to the submission."""
        if not event_session_videos_enabled(self.request.event):
            return True
        if not self.request.user.has_perm('base.orga_update_submission', self.request.event):
            return True
        try:
            set_submission_video_urls(submission, self._posted_session_video_urls())
        except ValueError as exc:
            self._session_video_urls_error = str(exc)
            return False
        return True

    def save_formset(self, obj):
        if not self._formset.is_valid():
            return False

        for form in self._formset.initial_forms:
            if form in self._formset.deleted_forms:
                if not form.instance.pk:
                    continue
                obj.log_action(
                    'eventyay.submission.resource.delete',
                    person=self.request.user,
                    data={'id': form.instance.pk},
                )
                form.instance.delete()
                form.instance.pk = None
            elif form.has_changed():
                form.instance.submission = obj
                form.instance.kind = ResourceKind.GENERIC
                form.save()
                change_data = {key: form.cleaned_data.get(key) for key in form.changed_data}
                change_data['id'] = form.instance.pk
                obj.log_action(
                    'eventyay.submission.resource.update',
                    person=self.request.user,
                    orga=True,
                )

        extra_forms = [
            form
            for form in self._formset.extra_forms
            if form.has_changed and not self._formset._should_delete_form(form) and form.is_valid()
        ]
        for form in extra_forms:
            form.instance.submission = obj
            form.instance.kind = ResourceKind.GENERIC
            form.save()
            obj.log_action(
                'eventyay.submission.resource.create',
                person=self.request.user,
                orga=True,
                data={'id': form.instance.pk},
            )

        return True

    def get_permission_required(self):
        if 'code' in self.kwargs:
            return ['base.orga_update_submission']
        return ['base.create_submission']

    @property
    def permission_object(self):
        return self.object or self.request.event

    def get_permission_object(self):
        return self.permission_object

    def get_success_url(self) -> str:
        return self.object.orga_urls.base

    @transaction.atomic()
    def form_valid(self, form):
        created = not self.object
        self._questions_form.submission = form.instance
        if not self._questions_form.is_valid():
            messages.error(self.request, phrases.base.error_saving_changes)
            return self.form_invalid(form)

        if created:
            add_new_speaker = self.request.POST.get('add_new_speaker') == 'on'
            existing_speaker_ids = self.selected_existing_speaker_ids

            # Only validate the speaker sub-form when the "add new speaker" toggle is on.
            if add_new_speaker and not self.new_speaker_form.is_valid():
                messages.error(self.request, phrases.base.error_saving_changes)
                return self.form_invalid(form)

        self.object = form.instance
        form.instance.event = self.request.event

        class RollbackTransaction(Exception):
            pass

        try:
            with transaction.atomic():
                form.save()
                self._questions_form.save()
                if not self._save_session_video_urls(form.instance):
                    raise RollbackTransaction()

                if created:
                    if add_new_speaker:
                        # New speaker — only add if an email (or no_email) was supplied.
                        email = self.new_speaker_form.cleaned_data.get('email', '')
                        no_email = self.new_speaker_form.cleaned_data.get('no_email', False)
                        if no_email:
                            speaker = create_speaker_without_email(
                                form.instance,
                                name=self.new_speaker_form.cleaned_data.get('name', ''),
                                biography=self.new_speaker_form.cleaned_data.get('biography'),
                                locale=self.new_speaker_form.cleaned_data.get('locale'),
                                actor=self.request.user,
                            )
                            self.new_speaker_form.save_speaker_questions(speaker)
                        elif email:
                            # Recheck skipped questions before add_speaker can create a profile or send mail.
                            removed_id = self.new_speaker_form.removed_speaker_id
                            if removed_id is not None:
                                with scope(event=self.request.event):
                                    user_exists = User.objects.select_for_update().filter(
                                        pk=removed_id, email__iexact=email
                                    ).exists()
                                    if not user_exists or not SpeakerProfile.objects.select_for_update().filter(
                                        event=self.request.event, user_id=removed_id, removed_at__isnull=False
                                    ).exists():
                                        form.add_error(None, _('The speaker profile changed. Reload and try again.'))
                                        raise RollbackTransaction()
                            speaker, _invitation = form.instance.add_speaker(
                                email=email,
                                name=self.new_speaker_form.cleaned_data.get('name', ''),
                                locale=self.new_speaker_form.cleaned_data.get('locale'),
                                user=self.request.user,
                                biography=self.new_speaker_form.cleaned_data.get('biography'),
                                send_immediately=self.new_speaker_form.cleaned_data.get('send_immediately', True),
                            )
                            with scope(event=self.request.event):
                                is_removed = SpeakerProfile.objects.filter(
                                    event=self.request.event,
                                    user=speaker,
                                    removed_at__isnull=False,
                                ).exists()
                            if not is_removed:
                                self.new_speaker_form.save_speaker_questions(speaker)
                    elif existing_speaker_ids and self.request.user.has_perm(
                        'base.orga_list_speakerprofile', self.request.event
                    ):
                        try:
                            requested_ids = [int(pk) for pk in existing_speaker_ids]
                        except (TypeError, ValueError):
                            requested_ids = []
                        if requested_ids:
                            requested_id_set = set(requested_ids)
                            with scope(event=self.request.event):
                                pre_lock_pairs = list(
                                    SpeakerProfile.objects.filter(
                                        pk__in=requested_id_set,
                                        event=self.request.event,
                                        user__isnull=False,
                                    ).values_list('pk', 'user_id')
                                )
                                pre_lock_profile_ids = [pk for pk, _ in pre_lock_pairs]
                                if set(pre_lock_profile_ids) != requested_id_set:
                                    raise RollbackTransaction()
                                user_ids = sorted({user_id for _, user_id in pre_lock_pairs})
                                if user_ids:
                                    # Lock User before SpeakerProfile (same order as delete_event_profile)
                                    # so a concurrent deletion cannot commit a session link without a profile.
                                    locked_user_ids = list(
                                        User.objects.select_for_update()
                                        .filter(pk__in=user_ids)
                                        .order_by('pk')
                                        .values_list('pk', flat=True)
                                    )
                                    profiles = list(
                                        SpeakerProfile.objects.select_for_update()
                                        .filter(
                                            pk__in=pre_lock_profile_ids,
                                            event=self.request.event,
                                            user_id__in=locked_user_ids,
                                        )
                                        .select_related('user')
                                        .order_by('pk')
                                    )
                                else:
                                    profiles = []
                                if len(profiles) != len(pre_lock_profile_ids):
                                    raise RollbackTransaction()
                            for profile in profiles:
                                form.instance.speakers.add(profile.user)
                else:
                    formset_result = self.save_formset(form.instance)
                    if not formset_result:
                        raise RollbackTransaction()
        except RollbackTransaction:
            messages.error(self.request, phrases.base.error_saving_changes)
            return self.form_invalid(form)

        if not created:
            messages.success(self.request, _('The proposal has been updated!'))
        if form.has_changed():
            action = 'eventyay.submission.' + ('create' if created else 'update')
            form.instance.log_action(action, person=self.request.user, orga=True)
            self.request.event.cache.set('rebuild_schedule_export', True, None)
            if 'is_featured' in form.changed_data:
                from eventyay.agenda.views.utils import clear_schedule_caches
                clear_schedule_caches(self.request.event, submission=form.instance)
        return redirect(self.get_success_url())

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs['event'] = self.request.event
        instance = kwargs.get('instance')
        kwargs['anonymise'] = getattr(instance, 'pk', None) and not self.request.user.has_perm(
            'base.orga_list_speakerprofile', instance
        )
        kwargs['read_only'] = kwargs['read_only'] or kwargs['anonymise']
        return kwargs

    @context
    @cached_property
    def can_edit(self):
        return self.object and self.request.user.has_perm('base.orga_update_submission', self.request.event)


class SubmissionContentView(SubmissionContent):
    template_name = 'orga/submission/content.html'
    http_method_names = ['get', 'head', 'options']
    include_deleted = True

    @context
    @cached_property
    def submission_answers(self):
        submission = self.get_object()
        if not submission:
            return []
        return get_submission_answers(
            submission,
            for_reviewers=viewer_is_reviewer_only(self.request.user, self.request.event),
        )

    def get_permission_required(self):
        if 'code' in self.kwargs:
            return ['base.orga_list_submission']  # View permission for reviewers
        return ['base.create_submission']

    @context
    def available_tags_json(self):
        tags = []
        for tag in self.request.event.tags.all().order_by('tag'):
            description = tag.description
            if description is not None and not isinstance(description, str):
                description = str(description)
            tags.append(
                {
                    'id': tag.id,
                    'tag': tag.tag,
                    'color': tag.color,
                    'foreground_color': tag.foreground_color,
                    'description': description or '',
                }
            )
        return tags

    @context
    @cached_property
    def scheduled_slot(self):
        submission = self.get_object()
        if not isinstance(submission, Submission) or not submission.pk:
            return None
        return (
            submission.slots.filter(
                schedule__version__isnull=True,
                start__isnull=False,
            )
            .select_related('room')
            .order_by('start')
            .first()
        )


class BaseSubmissionList(Sortable, ReviewerSubmissionFilter, PaginationMixin, ListView):
    model = Submission
    context_object_name = 'submissions'
    filter_fields = ()
    sortable_fields = (
        'code',
        'title',
        'state',
        'is_featured',
        'submission_type__name',
        'track__name',
    )
    usable_states = None

    def get_filter_form(self):
        return SubmissionFilterForm(
            data=self.request.GET,
            event=self.request.event,
            usable_states=self.usable_states,
            limit_tracks=self.limit_tracks,
            search_fields=self.get_default_filters(),
        )

    @context
    @cached_property
    def filter_form(self):
        return self.get_filter_form()

    def get_default_filters(self, *args, **kwargs):
        default_filters = {'code__icontains', 'title__icontains'}
        if self.request.user.has_perm('base.orga_list_speakerprofile', self.request.event):
            default_filters.add('speakers__fullname__icontains')
        return default_filters

    def _get_base_queryset(self, for_review=False):
        # If somebody has *only* reviewer permissions for this event, they can only
        # see the proposals they can review.
        qs = super().get_queryset(for_review=for_review, include_deleted=True).order_by('-id')
        unreviewed = self.request.GET.get('unreviewed') == '1'
        if unreviewed or self.request.GET.get('manager_scope') == '1':
            qs = apply_track_limit(qs, self.request.event, self.request.user, managers_only=True)
        if unreviewed:
            qs = qs.filter(reviews__isnull=True)
        if not self.filter_form.is_valid():
            return qs.exclude(state=SubmissionStates.DELETED)
        return self.filter_form.filter_queryset(qs)

    def get_queryset(self):
        return self.sort_queryset(self._get_base_queryset()).distinct()

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        submissions = ctx.get('submissions') or ctx.get('object_list') or []
        prime_event_speaker_names(
            self.request,
            [speaker.pk for submission in submissions for speaker in submission.speakers.all()],
        )
        return ctx


class SubmissionList(SessionVideosContextMixin, EventPermissionRequired, BaseSubmissionList):
    template_name = 'orga/submission/list.html'
    permission_required = 'base.orga_list_submission'
    paginate_by = 25
    default_sort_field = 'state'
    secondary_sort = {'state': ('pending_state',)}

    @context
    def show_submission_types(self):
        return self.request.event.submission_types.all().count() > 1

    @cached_property
    def can_view_speakers(self) -> bool:
        # Same check the template uses to show the Speakers column, so admin mode counts.
        return has_event_perm(
            'base.orga_list_speakerprofile',
            self.request.user,
            self.request,
            self.request.event,
        )

    @context
    def current_sort(self) -> str:
        sort_key = self._normalize_sort_key(self.request.GET.get('sort') or '')
        if sort_key in ('speakers', '-speakers'):
            return sort_key if self.can_view_speakers else ''
        return super().current_sort()

    def sort_queryset(self, qs):
        sort_key = self._normalize_sort_key(self.request.GET.get('sort') or '')
        if sort_key not in ('speakers', '-speakers') or not self.can_view_speakers:
            return super().sort_queryset(qs)
        # Sort by the first speaker shown in the Speakers column, so a session with
        # several speakers has exactly one, predictable position. Sessions without
        # speakers go last in both directions.
        first_speaker = (
            SpeakerRole.objects.filter(submission=OuterRef('pk'))
            .annotate(
                name=event_speaker_sort_key(
                    self.request.event, user_id_field='user_id', account_prefix='user__'
                )
            )
            .order_by('name', 'user__pk')
            .values('name')[:1]
        )
        qs = qs.annotate(speaker_sort=Subquery(first_speaker))
        if sort_key.startswith('-'):
            order = F('speaker_sort').desc(nulls_last=True)
        else:
            order = F('speaker_sort').asc(nulls_last=True)
        return qs.order_by(order, Lower('title'), 'pk')

    @context
    @cached_property
    def pending_changes(self):
        return self.get_queryset().filter(pending_state__isnull=False).count()

    @context
    @cached_property
    def show_tracks(self):
        with scope(event=self.request.event):
            if self.limit_tracks:
                return len(self.limit_tracks) > 1
            return self.request.event.tracks.count() > 1

    @context
    def session_videos_enabled(self):
        return event_session_videos_enabled(self.request.event)

    @cached_property
    def can_change_submission(self) -> bool:
        return has_event_perm(
            'base.state_change_submission',
            self.request.user,
            self.request,
            self.request.event,
        )

    @context
    def submission_colspan(self):
        can_view_speakers = has_event_perm(
            'base.orga_list_speakerprofile',
            self.request.user,
            self.request,
            self.request.event,
        )
        show_submission_types = bool(self.show_submission_types())
        use_tracks = bool(self.request.event.get_feature_flag('use_tracks'))
        session_videos_enabled = bool(self.session_videos_enabled())

        colspan = 2  # Title and State columns are always present
        if can_view_speakers:
            colspan += 1
        if show_submission_types:
            colspan += 1
        if use_tracks:
            colspan += 1
        if self.can_change_submission:
            colspan += 2  # Featured and Actions columns
            if session_videos_enabled:
                colspan += 1
        if self.can_bulk_change:
            colspan += 1
        return colspan

    @context
    @cached_property
    def can_bulk_change(self) -> bool:
        return has_event_perm(
            'base.orga_update_submission',
            self.request.user,
            self.request,
            self.request.event,
        )

    @context
    def bulk_status_choices(self):
        if not self.can_bulk_change:
            return ()
        return tuple((state, orga_submission_state_label(state)) for state in BULK_STATUS_STATES)

    def get_reviewable_pks(self, submissions) -> set[int]:
        event, user = self.request.event, self.request.user
        queryset = event.submissions(manager='all_objects').filter(pk__in=[submission.pk for submission in submissions])
        queryset = annotate_reviewer_access(annotate_assigned(queryset, event, user), event, user)
        return set(queryset.filter(reviewer_has_access=True).values_list('pk', flat=True))

    def get_queryset(self):
        qs = super().get_queryset()
        if event_session_videos_enabled(self.request.event):
            return prefetch_submission_video_urls(qs, self.request.event)
        return qs

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        submissions = ctx.get('submissions') or ctx.get('object_list') or []
        enabled = event_session_videos_enabled(self.request.event)
        # Organizers can open every review page, so only check access for reviewers who see the action column.
        reviewable_pks = set()
        if self.can_change_submission and not self.can_bulk_change:
            reviewable_pks = self.get_reviewable_pks(submissions)
        for submission in submissions:
            if enabled:
                urls = video_urls_from_prefetched_submission(submission)
            else:
                urls = []
            submission.session_video_urls = urls
            submission.session_video_urls_json = json.dumps(urls)
            submission.show_review_link = self.can_bulk_change or submission.pk in reviewable_pks
        if self.request.event.tracks.exists():
            ctx['track_colors'] = {
                track.pk: track.color
                for track in self.request.event.tracks.all()
            }
        ctx['session_video_url_limit'] = SESSION_VIDEO_URL_LIMIT
        return ctx


class FeedbackList(SubmissionViewMixin, PaginationMixin, ListView):
    template_name = 'orga/submission/feedback_list.html'
    context_object_name = 'feedback'
    paginate_by = 25
    permission_required = 'base.view_feedback_submission'
    include_deleted = True

    def get_queryset(self):
        return self.submission.feedback.all().order_by('pk')

    def get_object(self):
        return get_object_or_404(
            self.get_submission_queryset(),
            code__iexact=self.kwargs.get('code'),
        )

    @cached_property
    def submission(self):
        return self.get_object()

    def get_permission_object(self):
        return self.submission


class ToggleFeatured(SubmissionViewMixin, View):
    permission_required = 'base.orga_update_submission'

    def get_permission_object(self):
        return self.object or self.request.event

    def post(self, *args, **kwargs):
        self.object.is_featured = not self.object.is_featured
        self.object.save(update_fields=['is_featured'])
        from eventyay.agenda.views.utils import clear_schedule_caches
        clear_schedule_caches(self.request.event, submission=self.object)
        return HttpResponse()


class SubmissionVideoLink(SubmissionViewMixin, View):
    """Create/update/clear canonical session video links from the overview table."""

    permission_required = 'base.orga_update_submission'

    def get_permission_object(self):
        return self.object or self.request.event

    def post(self, request, *args, **kwargs):
        if not event_session_videos_enabled(self.request.event):
            return JsonResponse(
                {'ok': False, 'error': gettext('Session videos are disabled for this event.')},
                status=403,
            )
        try:
            payload = json.loads(request.body.decode() or '{}')
        except json.JSONDecodeError:
            payload = request.POST
        if not hasattr(payload, 'get'):
            payload = {}
        if 'urls' in payload:
            raw_urls = payload.get('urls') or []
            if isinstance(raw_urls, str):
                urls = parse_video_urls(raw_urls)
            elif isinstance(raw_urls, list):
                urls = [str(item).strip() for item in raw_urls if str(item).strip()]
            else:
                urls = []
        else:
            urls = parse_video_urls(payload.get('url', '') or '')
        try:
            stored = set_submission_video_urls(self.object, urls)
        except ValueError as exc:
            return JsonResponse({'ok': False, 'error': str(exc)}, status=400)

        from eventyay.agenda.views.utils import clear_schedule_caches

        clear_schedule_caches(self.request.event, submission=self.object)
        return JsonResponse(
            {
                'ok': True,
                'urls': stored,
                'url': '\n'.join(stored),
                'has_video': bool(stored),
            }
        )


class ApplyPending(SubmissionViewMixin, View):
    permission_required = 'base.state_change_submission'
    include_deleted = True

    def post(self, request, *args, **kwargs):
        submission = self.object
        try:
            submission.apply_pending_state(person=request.user)
        except Exception:
            submission.apply_pending_state(person=request.user, force=True)
        return redirect(submission.orga_urls.base)


class Anonymise(SubmissionViewMixin, UpdateView):
    permission_required = 'base.orga_update_submission'
    template_name = 'orga/submission/anonymise.html'
    form_class = AnonymiseForm

    def get_permission_object(self):
        return self.object or self.request.event

    @context
    @cached_property
    def next_unanonymised(self):
        return self.request.event.submissions.filter(Q(anonymised_data='{}') | Q(anonymised_data__isnull=True)).first()

    def form_valid(self, form):
        if self.object.is_anonymised:
            message = _('The anonymisation has been updated.')
        else:
            message = _('This proposal is now marked as anonymised.')
        form.save()
        messages.success(self.request, message)
        if self.request.POST.get('action', 'save') == 'next' and self.next_unanonymised:
            return redirect(self.next_unanonymised.orga_urls.anonymise)
        return redirect(self.object.orga_urls.anonymise)


class SubmissionHistory(SubmissionViewMixin, ListView):
    template_name = 'orga/submission/history.html'
    permission_required = 'base.orga_update_submission'
    paginate_by = 200
    context_object_name = 'log_entries'
    include_deleted = True

    @context
    @cached_property
    def submission(self):
        return get_object_or_404(
            self.get_submission_queryset(),
            code__iexact=self.kwargs.get('code'),
        )

    @context
    @cached_property
    def object(self):
        return self.submission

    def get_queryset(self):
        # TODO: This does not include everything regarding this submission. Missing:
        # - scheduling changes
        # - new comments
        # - new feedback
        # - emails sent to speakers (important?)
        # - reviews written and changes
        return self.submission.logged_actions().all()

    def get_permission_object(self):
        return self.request.event


class SubmissionFeed(EventPermissionRequired, ReviewerSubmissionFilter, Feed):
    permission_required = 'base.orga_list_submission'
    feed_type = feedgenerator.Atom1Feed

    def __call__(self, request, *args, **kwargs):
        # Django calls this shared Feed instance directly instead of going
        # through dispatch(), so the permission mixin never runs on its own.
        # Run the whole request on a copy to keep the shared instance stateless.
        feed = copy.copy(self)
        feed.request = request
        if not feed.has_permission():
            return feed.handle_no_permission()
        return super(SubmissionFeed, feed).__call__(request, *args, **kwargs)

    def get_object(self, request, *args, **kwargs):
        return request.event

    def title(self, obj):
        return _('{name} proposal feed').format(name=obj.name)

    def link(self, obj):
        return obj.orga_urls.submissions.full()

    def feed_url(self, obj):
        return obj.orga_urls.submission_feed.full()

    def feed_guid(self, obj):
        return obj.orga_urls.submission_feed.full()

    def description(self, obj):
        return _('Updates to the {name} schedule.').format(name=obj.name)

    def items(self, obj):
        # Same reviewer and track limits as the submissions list.
        return self.get_queryset().order_by('-pk')

    def item_title(self, item):
        return _('New {event} proposal: {title}').format(event=item.event.name, title=item.title)

    def item_link(self, item):
        return item.orga_urls.base.full()

    def item_description(self, item):
        # Feed falls back to str(item), which includes the proposal state.
        return None

    def item_pubdate(self, item):
        return item.created


class SubmissionStatsMixin:
    @context
    @cached_property
    def can_view_submission_stats(self):
        return self.request.user.has_perm('base.orga_list_submission', self.request.event)

    @context
    @cached_property
    def show_submission_types(self):
        if not self.can_view_submission_stats:
            return False
        return self.request.event.submission_types.all().count() > 1

    @context
    @cached_property
    def show_tracks(self):
        if not self.can_view_submission_stats:
            return False
        with scope(event=self.request.event):
            return bool(self.request.event.tracks.exists())

    @context
    @cached_property
    def show_tags(self):
        if not self.can_view_submission_stats:
            return False
        return self.request.event.tags.exists()

    @context
    def id_mapping(self):
        if not self.can_view_submission_stats:
            return '{}'
        data = {
            'type': {
                str(submission_type): submission_type.id
                for submission_type in self.request.event.submission_types.all()
            },
            'state': {str(value): key for key, value in SubmissionStates.display_values.items()},
        }
        if self.show_tracks:
            data['track'] = {str(track): track.id for track in self.request.event.tracks.all()}
        if self.show_tags:
            data['tag'] = {tag.tag: tag.id for tag in self.request.event.tags.all()}
        locales_dict = dict(self.request.event.named_content_locales)
        data['language'] = {locales_dict.get(code, code): code for code in self.request.event.content_locales}
        return json.dumps(data)

    @context
    def timeline_annotations(self):
        if not self.can_view_submission_stats:
            return json.dumps({'deadlines': []})
        deadlines = [
            (
                submission_type.deadline.astimezone(self.request.event.tz).strftime('%Y-%m-%d'),
                str(_('Deadline')) + f' ({submission_type.name})',
            )
            for submission_type in self.request.event.submission_types.filter(deadline__isnull=False)
        ]
        if hasattr(self.request.event, 'cfp') and self.request.event.cfp.deadline:
            deadlines.append(
                (
                    self.request.event.cfp.deadline.astimezone(self.request.event.tz).strftime('%Y-%m-%d'),
                    str(_('Deadline')),
                )
            )
        return json.dumps({'deadlines': deadlines})

    @cached_property
    def raw_submission_timeline_data(self):
        if not self.can_view_submission_stats:
            return []
        rows = (
            self.request.event.submissions
            .exclude(state=SubmissionStates.DELETED)
            .filter(created__isnull=False)
            .annotate(date=TruncDate('created', tzinfo=self.request.event.tz))
            .values('date')
            .annotate(count=DbCount('id'))
            .order_by('date')
        )
        if not rows:
            return []

        dates = {row['date']: row['count'] for row in rows if row['date']}
        if not dates:
            return []

        min_date = min(dates.keys())
        max_date = max(dates.keys())
        date_range = rrule.rrule(
            rrule.DAILY,
            count=(max_date - min_date).days + 1,
            dtstart=min_date,
        )
        return [
            {'x': date.date().isoformat(), 'y': dates.get(date.date(), 0)}
            for date in date_range
        ]

    def _stats_base_qs(self, scope='all'):
        qs = (
            Submission.all_objects
            .exclude(state=SubmissionStates.DRAFT)
            .filter(event=self.request.event)
        )
        if scope == 'accepted':
            return qs.filter(state__in=SubmissionStates.accepted_states)
        if scope == 'not_accepted':
            return qs.exclude(state__in=SubmissionStates.accepted_states).exclude(
                state=SubmissionStates.DELETED
            )
        return qs.exclude(state=SubmissionStates.DELETED)

    @context
    @cached_property
    def stats_filter_tracks(self):
        if not self.show_tracks:
            return []
        return [
            {
                'id': track.id,
                'label': str(track.name),
                'color': track.color or '#2185d0',
            }
            for track in self.request.event.tracks.all()
        ]

    @context
    @cached_property
    def stats_filter_tags(self):
        if not self.show_tags:
            return []
        return [
            {
                'id': tag.id,
                'label': tag.tag,
                'color': tag.color or '#2185d0',
            }
            for tag in self.request.event.tags.all()
        ]

    @context
    def stats_payload(self):
        """Analytics chart payload for safe JSON embedding via json_script."""
        if not self.can_view_submission_stats:
            return None

        qs = (
            self._stats_base_qs('all')
            .select_related('submission_type', 'track')
            .prefetch_related('tags')
        )
        state_labels = dict(SubmissionStates.get_choices())
        locales_dict = dict(self.request.event.named_content_locales)
        accepted_states = set(SubmissionStates.accepted_states)
        event_tz = self.request.event.tz

        scheduled_ids = set()
        wip_schedule = getattr(self.request.event, 'wip_schedule', None)
        if wip_schedule is not None:
            scheduled_ids = set(
                wip_schedule.talks.filter(
                    submission__isnull=False,
                    start__isnull=False,
                )
                .values_list('submission_id', flat=True)
                .distinct()
            )

        records = []
        for submission in qs:
            created = None
            if submission.created:
                created = submission.created.astimezone(event_tz).date().isoformat()
            track = submission.track
            records.append(
                {
                    'date': created,
                    'type': str(submission.submission_type) if submission.submission_type_id else None,
                    'track_id': track.id if track else None,
                    'track': str(track.name) if track else None,
                    'track_color': (track.color if track else None) or '#2185d0',
                    'tags': [
                        {
                            'id': tag.id,
                            'label': tag.tag,
                            'color': tag.color or '#2185d0',
                        }
                        for tag in submission.tags.all()
                    ],
                    'state': submission.state,
                    'state_label': str(state_labels.get(submission.state, submission.state)),
                    'language': str(
                        locales_dict.get(submission.content_locale, submission.content_locale)
                    )
                    if submission.content_locale
                    else None,
                    'language_code': submission.content_locale or None,
                    'accepted': submission.state in accepted_states,
                    'scheduled': submission.id in scheduled_ids,
                }
            )

        date_axis = []
        if self.raw_submission_timeline_data:
            date_axis = [point['x'] for point in self.raw_submission_timeline_data]

        return {
            'records': records,
            'dateAxis': date_axis,
            'meta': {
                'tracks': self.stats_filter_tracks,
                'tags': self.stats_filter_tags,
            },
            'titles': {
                'all': str(_('Submissions over time')),
                'accepted': str(_('Accepted sessions over time')),
                'not_accepted': str(_('Not accepted over time')),
            },
        }

    @context
    def room_status(self):
        """Room assignment breakdown for session analytics.

        Rows are mutually exclusive and sum to confirmed submissions:
        published on current schedule, assigned in WIP but unpublished, and unassigned.
        """
        if not self.can_view_submission_stats:
            return None
        event = self.request.event
        total = event.submissions.filter(state=SubmissionStates.CONFIRMED).count()
        if not total:
            return None

        wip_schedule = getattr(event, 'wip_schedule', None)
        assigned_ids = set()
        if wip_schedule is not None:
            assigned_ids = set(
                wip_schedule.talks.filter(
                    submission__isnull=False,
                    submission__state=SubmissionStates.CONFIRMED,
                    room__isnull=False,
                    room__deleted=False,
                )
                .values_list('submission_id', flat=True)
                .distinct()
            )

        published_ids = set()
        current_schedule = getattr(event, 'current_schedule', None)
        if current_schedule is not None:
            published_ids = set(
                current_schedule.talks.filter(
                    submission__isnull=False,
                    submission__state=SubmissionStates.CONFIRMED,
                    room__isnull=False,
                    room__deleted=False,
                    is_visible=True,
                )
                .values_list('submission_id', flat=True)
                .distinct()
            )

        # Published = on current visible schedule with a room.
        # Not published = room assigned in WIP but missing from published schedule
        # (includes the case where no current schedule exists yet).
        published = len(assigned_ids & published_ids) if current_schedule is not None else 0
        not_published = len(assigned_ids - published_ids) if current_schedule is not None else len(assigned_ids)
        not_assigned = max(0, total - len(assigned_ids))

        def pct(count):
            return round((count / total) * 100, 1) if total else 0.0

        def row_url(room_status_key):
            return '{base}?{query}'.format(
                base=event.orga_urls.submissions,
                query=urlencode({'state': SubmissionStates.CONFIRMED, 'room_status': room_status_key}),
            )

        return {
            'rows': [
                {
                    'label': _('Room published'),
                    'count': published,
                    'pct': pct(published),
                    'status': 'success',
                    'url': row_url('published'),
                },
                {
                    'label': _('Room not published'),
                    'count': not_published,
                    'pct': pct(not_published),
                    'status': 'info' if not_published else 'neutral',
                    'url': row_url('not_published'),
                },
                {
                    'label': _('Room not assigned'),
                    'count': not_assigned,
                    'pct': pct(not_assigned),
                    'status': 'warning' if not_assigned else 'neutral',
                    'url': row_url('not_assigned'),
                },
            ],
            'total': total,
            'schedule_url': event.orga_urls.schedule,
        }


class AllFeedbacksList(EventPermissionRequired, PaginationMixin, ListView):
    model = Feedback
    context_object_name = 'feedback'
    template_name = 'orga/submission/feedbacks_list.html'
    permission_required = 'base.orga_list_submission'
    paginate_by = 25

    def get_queryset(self):
        qs = Feedback.objects.order_by('-pk').select_related('talk', 'author').filter(talk__event=self.request.event)
        
        tab = self.request.GET.get('tab', 'published')
        if tab == 'published':
            qs = qs.filter(status='published', is_public=True)
        elif tab == 'pending':
            qs = qs.filter(status='pending', is_public=True)
        elif tab == 'hidden':
            qs = qs.filter(status='hidden', is_public=True)
        elif tab == 'anonymous':
            qs = qs.filter(is_public=False)
            
        return qs
        
    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['current_tab'] = self.request.GET.get('tab', 'published')
        context['banned_user_ids'] = list(self.request.event.banned_users.values_list('id', flat=True))
        return context

class FeedbackBulkAction(EventPermissionRequired, View):
    permission_required = 'base.orga_update_submission'

    def post(self, request, *args, **kwargs):
        action = request.POST.get('action')
        feedback_ids = request.POST.getlist('feedback_ids')
        
        if not feedback_ids:
            messages.warning(request, _('No items selected.'))
            next_url = request.GET.get('next')
            if next_url and url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
                return redirect(next_url)
            return redirect(request.event.orga_urls.feedback)
            
        feedbacks = Feedback.objects.filter(pk__in=feedback_ids, talk__event=request.event)
        
        if action == 'approve':
            count = feedbacks.filter(status='pending').update(status='published')
            messages.success(request, _('Successfully approved %d feedback(s).') % count)
        elif action == 'hide':
            count = feedbacks.exclude(status='hidden').update(status='hidden')
            messages.success(request, _('Successfully hid %d feedback(s).') % count)
        elif action == 'delete':
            count = feedbacks.exclude(status='deleted').update(status='deleted')
            messages.success(request, _('Successfully deleted %d feedback(s).') % count)

        next_url = request.GET.get('next')
        if next_url and url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
            return redirect(next_url)
        return redirect(request.event.orga_urls.feedback)

class FeedbackUpdateStatus(EventPermissionRequired, View):
    permission_required = 'base.orga_update_submission'

    def get(self, request, *args, **kwargs):
        feedback = get_object_or_404(Feedback, pk=self.kwargs['pk'], talk__event=request.event)
        action = request.GET.get('action')
        if action == 'delete':
            from django.shortcuts import render
            return render(request, 'orga/submission/feedback_delete.html', {'object': feedback})
        next_url = request.GET.get('next')
        if next_url and url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
            return redirect(next_url)
        return redirect(request.event.orga_urls.feedback)

    def post(self, request, *args, **kwargs):
        feedback = get_object_or_404(Feedback, pk=self.kwargs['pk'], talk__event=request.event)
        action = request.POST.get('action')
        
        if action == 'approve' and feedback.status == 'pending':
            feedback.status = 'published'
            feedback.save()
            messages.success(request, _('Feedback approved.'))
        elif action == 'hide' and feedback.status != 'hidden':
            feedback.status = 'hidden'
            feedback.save()
            messages.success(request, _('Feedback hidden.'))
        elif action == 'delete':
            feedback.status = 'deleted'
            feedback.save()
            messages.success(request, _('Feedback deleted.'))
        elif action == 'ban':
            if feedback.author:
                request.event.banned_users.add(feedback.author)
                feedback.status = 'hidden'
                feedback.save()
                messages.success(request, _('User banned successfully.'))
            else:
                messages.error(request, _('Cannot ban anonymous user.'))
        elif action == 'unban':
            if feedback.author:
                request.event.banned_users.remove(feedback.author)
                messages.success(request, _('User unbanned successfully.'))
            else:
                messages.error(request, _('Cannot unban anonymous user.'))
            
        next_url = request.GET.get('next')
        if next_url and url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
            return redirect(next_url)
        return redirect(request.event.orga_urls.feedback)


class TagView(OrgaCRUDView):
    model = Tag
    form_class = TagForm
    template_namespace = 'orga/submission'

    def get_queryset(self):
        return self.request.event.tags.all().order_by('tag')

    def get_generic_title(self, instance=None):
        if instance:
            return _('Tag') + f' {phrases.base.quotation_open}{instance.tag}{phrases.base.quotation_close}'
        if self.action == 'create':
            return _('New tag')
        return _('Tags')


class CommentList(SubmissionViewMixin, FormView):
    template_name = 'orga/submission/comments.html'
    permission_required = 'base.view_submissioncomment'
    write_permission_required = 'base.add_submissioncomment'
    form_class = SubmissionCommentForm
    include_deleted = True

    def dispatch(self, request, *args, **kwargs):
        # Comments of a deleted session can be read, but not added.
        # Permissions are checked first so the deleted state is not exposed.
        if request.method not in ('GET', 'HEAD', 'OPTIONS') and self.has_permission() and self.object.is_deleted:
            raise Http404()
        return super().dispatch(request, *args, **kwargs)

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs['submission'] = self.object
        kwargs['user'] = self.request.user
        return kwargs

    @context
    @cached_property
    def comments(self):
        return self.object.comments.all().select_related('user').order_by('created')

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        prime_event_speaker_names(
            self.request,
            [comment.user_id for comment in self.comments if comment.user_id],
        )
        return ctx

    def form_valid(self, form):
        form.save()
        messages.success(self.request, phrases.base.saved)
        return redirect(self.object.orga_urls.comments)


class CommentDelete(SubmissionViewMixin, ActionConfirmMixin, TemplateView):
    permission_required = 'base.delete_submissioncomment'

    @property
    def action_back_url(self):
        return self.object.submission.orga_urls.comments

    @property
    def action_object_name(self):
        return _('Your comment on “{title}”').format(title=self.object.submission.title)

    def get_object(self):
        return get_object_or_404(
            SubmissionComment,
            submission__code__iexact=self.kwargs['code'],
            pk=self.kwargs['pk'],
        )

    def post(self, request, *args, **kwargs):
        comment = self.get_object()
        comment.submission.log_action('eventyay.submission.comment.delete', person=request.user, orga=True)
        comment.delete()
        messages.success(request, _('The comment has been deleted.'))
        return redirect(comment.submission.orga_urls.comments)


class ApplyPendingBulk(EventPermissionRequired, BaseSubmissionList):
    permission_required = 'base.state_change_submission'
    template_name = 'orga/submission/apply_pending.html'

    @cached_property
    def submissions(self):
        return self.get_queryset().filter(pending_state__isnull=False)

    @context
    @cached_property
    def submission_count(self):
        return len(self.submissions)

    def post(self, request, *args, **kwargs):
        for submission in self.submissions:
            try:
                submission.apply_pending_state(person=self.request.user)
            except Exception:
                submission.apply_pending_state(person=self.request.user, force=True)
        messages.success(
            self.request,
            str(_('Changed {count} proposal states.')).format(count=self.submission_count),
        )
        url = self.request.GET.get('next')
        if url and url_has_allowed_host_and_scheme(url, allowed_hosts=None):
            return redirect(url)
        return redirect(self.request.event.orga_urls.submissions)

    @context
    def next(self):
        return self.request.GET.get('next')


class SubmissionImportProcessView(ImportProcessRedirectMixin, EventPermissionRequired, AsyncAction, FormView):
    permission_required = 'base.update_event'
    template_name = 'orga/submission/import_process.html'
    form_class = SessionImportProcessForm
    task = import_submissions
    known_errortypes = ['ImportExecutionError']
    IMPORT_FILENAME = 'session_import.csv'

    import_process_url_name = 'settings.import_export.submissions_import_process'
    import_page_url_name = 'import_export_settings'
    import_target = 'session'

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
            self._cached_parsed_rows = list(islice(self.parsed, CSV_SAMPLE_ROW_LIMIT)) if self.parsed else []
        return self._cached_parsed_rows

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        headers = list(self.parsed.fieldnames or []) if self.parsed else []
        kwargs['headers'] = headers
        kwargs['event'] = self.request.event
        kwargs['initial'] = self.request.event.settings.submission_import_settings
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
        self.request.event.settings.submission_import_settings = form.cleaned_data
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
            msg = _('Session import complete: {created} created, {updated} updated, {skipped} skipped.').format(
                created=value.get('created', 0),
                updated=value.get('updated', 0),
                skipped=value.get('skipped', 0),
            )
            errors = value.get('errors', [])
            if errors:
                msg += ' ' + _('Errors: {errors}').format(errors='; '.join(str(e) for e in errors[:10]))
            return msg
        return _('The session import was successful.')
