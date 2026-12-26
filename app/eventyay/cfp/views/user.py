import logging
import urllib
from dataclasses import dataclass

from allauth.account.models import EmailAddress
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import models, transaction
from django.db.models import prefetch_related_objects
from django.forms.models import BaseModelFormSet, inlineformset_factory
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect
from django.utils.functional import cached_property
from django.utils.translation import gettext_lazy as _
from django.views.generic import (
    DetailView,
    FormView,
    ListView,
    TemplateView,
    UpdateView,
    View,
)
from django_context_decorator import context
from django_scopes import scope

from eventyay.base.models import (
    Resource,
    ResourceKind,
    SpeakerInvitation,
    SpeakerInvitationMailStates,
    SpeakerInvitationStates,
    SpeakerProfile,
    Submission,
    SubmissionStates,
    TalkQuestionVariant,
    User,
)
from eventyay.base.models.mail import MailTemplateRoles
from eventyay.cfp.flow import get_flow_field_texts
from eventyay.cfp.forms.submissions import SubmissionInvitationForm
from eventyay.cfp.views.event import LoggedInEventPageMixin
from eventyay.cfp.views.wizard import proposal_limit_message
from eventyay.common.forms.fields import SizeFileInput
from eventyay.common.middleware.event import get_login_redirect
from eventyay.common.text.phrases import phrases
from eventyay.common.views import is_form_bound
from eventyay.mail.withdraw_orga import build_withdraw_orga_extra_context
from eventyay.person.forms import SpeakerProfileForm
from eventyay.person.forms.profile import RequiredSpeakerPhotoCopyError
from eventyay.person.social_link_mixin import SpeakerSocialLinksMixin
from eventyay.schedule.forms import AvailabilitiesFormMixin
from eventyay.submission.forms import InfoForm, ResourceForm, TalkQuestionsForm
from eventyay.talk_rules.person import can_view_information


logger = logging.getLogger(__name__)

CHOICE_VARIANTS = (TalkQuestionVariant.CHOICES, TalkQuestionVariant.MULTIPLE, TalkQuestionVariant.SELECT)


@dataclass(frozen=True)
class ProfileOverviewField:
    """One configured speaker field as shown on the read-only overview."""

    name: str
    label: str
    value: object
    is_public: bool
    is_answer: bool = False


def follow_up_applies(question, fields: dict) -> bool:
    """Check the saved parent answers before showing an empty follow-up."""
    parent = fields.get(f'question_{question.dependency_question_id}')
    if not parent or not parent.answer:
        return False
    if parent.question.dependency_question_id and not follow_up_applies(parent.question, fields):
        return False
    values = question.dependency_values
    if parent.question.variant == TalkQuestionVariant.BOOLEAN:
        return str(parent.answer.boolean_answer) in values
    if parent.question.variant in CHOICE_VARIANTS:
        return any(str(option.pk) in values for option in parent.answer.options.all())
    return parent.answer.answer in values


def get_profile_overview_fields(form: SpeakerProfileForm, locale: str) -> list[ProfileOverviewField]:
    """Collect the saved values behind the profile form.

    Going through the form keeps the organiser's field selection, order and
    labels identical on the overview and the edit page.
    """
    profile = form.instance
    cfp = form.event.cfp
    values = {
        'avatar': profile.preview_photo_url('default'),
        'availabilities': profile.availabilities.order_by('start'),
        'social_links': profile.social_links.all(),
    }
    question_fields = [field for name, field in form.fields.items() if name.startswith('question_')]
    prefetch_related_objects([field.answer for field in question_fields if field.answer], 'options')
    overview_fields = []
    for name, field in form.fields.items():
        label = field.label
        is_answer = name.startswith('question_')
        if is_answer:
            # Reuse the loaded event, date and time answers read its timezone.
            field.question.event = form.event
            value = field.answer
            if value:
                # Reuse the loaded question instead of querying it again for every answer.
                value.question = field.question
                value = value if value.is_answered else None
            if (
                not value
                and field.question.dependency_question_id
                and not follow_up_applies(field.question, form.fields)
            ):
                # The edit page hides follow-up questions that do not apply to the speaker.
                continue
            if value and field.question.variant in CHOICE_VARIANTS:
                # The answer text is a copy from when it was saved, the options carry the current labels.
                value = value.answer_string
                is_answer = False
            is_public = field.question.is_public
        else:
            if name == 'social_links':
                label = get_flow_field_texts(form.event, name, locale).label
            value = values[name] if name in values else form.get_initial_for_field(field, name)
            is_public = cfp.is_field_public(name)
            if name in ('avatar_source', 'avatar_license'):
                # The attribution is only published next to a public photo.
                is_public = is_public and cfp.public_avatar
        overview_fields.append(ProfileOverviewField(name, label, value, is_public, is_answer))
    return overview_fields


class ProfileView(SpeakerSocialLinksMixin, LoggedInEventPageMixin, TemplateView):
    template_name = 'cfp/event/user_profile.html'

    def get_social_links_profile(self):
        return self.request.user.event_profile(self.request.event)

    def social_links_should_bind_post(self):
        return is_form_bound(self.request, 'profile')

    @cached_property
    def editing(self) -> bool:
        return self.request.method == 'POST' or self.request.GET.get('edit') == '1'

    @context
    @cached_property
    def profile_form(self):
        bind = is_form_bound(self.request, 'profile')
        cfp_flow_config = self.request.event.cfp_flow.config
        try:
            # TODO: There may be a mismatch somewhere else between how the config was saved and how it is loaded.
            # We should use Pydantic model for saving and loading, to make sure the data is consistent.
            field_configuration = cfp_flow_config['steps']['profile']['fields']
        except KeyError:
            field_configuration = None
        return SpeakerProfileForm(
            user=self.request.user,
            event=self.request.event,
            read_only=not self.editing,
            with_email=False,
            allow_save_as_default=self.editing,
            field_configuration=field_configuration,
            data=self.request.POST if bind else None,
            files=self.request.FILES if bind else None,
        )

    @cached_property
    def questions_form(self):
        bind = is_form_bound(self.request, 'questions')
        return TalkQuestionsForm(
            data=self.request.POST if bind else None,
            files=self.request.FILES if bind else None,
            speaker=self.request.user,
            event=self.request.event,
            target='speaker',
        )

    @context
    def profile_question_fields(self):
        return [field for field in self.profile_form if field.name.startswith('question_')]

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        profile = self.profile_form.instance
        context['editing'] = self.editing and not profile.removed_at
        context['profile_title'] = _('Edit your speaker profile') if context['editing'] else _('Your Speaker Profile')
        if context['editing']:
            context.update(self.get_social_links_context())
        elif not profile.removed_at:
            context['profile_fields'] = get_profile_overview_fields(self.profile_form, self.request.LANGUAGE_CODE)
        return context

    def get(self, request, *args, **kwargs):
        if self.editing and self.profile_form.instance.removed_at:
            return redirect(request.event.urls.user)
        return super().get(request, *args, **kwargs)

    def post(self, request, *args, **kwargs):
        if is_form_bound(request, 'profile'):
            form = None
            committed = False
            try:
                with transaction.atomic():
                    form = self.profile_form
                    if not form.is_valid() or not self.social_media_formset_is_valid():
                        return super().get(request, *args, **kwargs)
                    profile = form.save()
                    self.save_social_media_formset(profile)
                    profile.log_action('eventyay.user.profile.update', person=request.user)
                committed = True
            except RequiredSpeakerPhotoCopyError as exc:
                form.add_error('use_default_profile_photo', exc)
                return super().get(request, *args, **kwargs)
            finally:
                if not committed and form is not None:
                    form.rollback_default_photo()
            if form.has_changed() or (self.social_media_formset and self.social_media_formset.has_changed()):
                self.request.event.cache.set('rebuild_schedule_export', True, None)
            if form.warning_messages:
                for warning in form.warning_messages:
                    messages.warning(self.request, warning)
                return redirect(
                    'cfp:event.user.view',
                    organizer=self.request.event.organizer.slug,
                    event=self.request.event.slug,
                )
        elif self.questions_form.is_bound:
            with scope(event=self.request.event), transaction.atomic():
                # Lock User before SpeakerProfile (same order as delete_event_profile and add_speaker).
                User.objects.select_for_update().filter(pk=request.user.pk).first()
                profile = (
                    SpeakerProfile.objects.select_for_update()
                    .filter(event=self.request.event, user=request.user)
                    .order_by('-pk')
                    .first()
                )
                if profile and profile.removed_at:
                    messages.error(self.request, _('Your speaker profile was removed and can no longer be edited.'))
                    return redirect(
                        'cfp:event.user.view',
                        organizer=self.request.event.organizer.slug,
                        event=self.request.event.slug,
                    )
                if not self.questions_form.is_valid():
                    return super().get(request, *args, **kwargs)
                self.questions_form.save()
            if self.questions_form.has_changed():
                self.request.event.cache.set('rebuild_schedule_export', True, None)
        else:
            return super().get(request, *args, **kwargs)

        messages.success(self.request, phrases.base.saved)
        return redirect(
            'cfp:event.user.view', organizer=self.request.event.organizer.slug, event=self.request.event.slug
        )


class SubmissionViewMixin:
    permission_required = 'base.update_submission'

    def has_permission(self):
        return super().has_permission() or self.request.user.has_perm('base.orga_list_submission', self.request.event)

    def dispatch(self, request, *args, **kwargs):
        if self.request.user not in self.object.speakers.all():
            # User has permission to see permission, but not to see this particular
            # page, so we redirect them to the organiser page
            return redirect(self.object.orga_urls.base)
        return super().dispatch(request, *args, **kwargs)

    def get_object(self):
        return get_object_or_404(
            Submission.all_objects.filter(event=self.request.event)
            .exclude(state=SubmissionStates.DELETED)
            .prefetch_related('answers', 'answers__options', 'speakers'),
            code__iexact=self.kwargs['code'],
        )

    @context
    @cached_property
    def object(self):
        return self.get_object()

    @context
    @cached_property
    def submission(self, **kwargs):
        return self.get_object()


class SubmissionsListView(LoggedInEventPageMixin, ListView):
    template_name = 'cfp/event/user_submissions.html'
    context_object_name = 'submissions'

    @context
    def information(self):
        return [info for info in self.request.event.information.all() if can_view_information(self.request.user, info)]

    @context
    def drafts(self):
        return Submission.all_objects.filter(
            event=self.request.event,
            speakers__in=[self.request.user],
            state=SubmissionStates.DRAFT,
        ).order_by('-updated')

    def get_queryset(self):
        return self.request.event.submissions.filter(speakers__in=[self.request.user])


class SubmissionsWithdrawView(LoggedInEventPageMixin, SubmissionViewMixin, DetailView):
    template_name = 'cfp/event/user_submission_withdraw.html'
    model = Submission
    context_object_name = 'submission'
    permission_required = 'base.is_speaker_submission'

    def get_permission_object(self):
        return self.get_object()

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        submission = self.object
        other_speakers = [s for s in submission.speakers.all() if s.pk != self.request.user.pk]
        ctx['other_speaker_names'] = ', '.join(
            name for speaker in other_speakers if (name := submission.speaker_event_name(speaker))
        )
        return ctx

    def _queue_withdraw_orga_mails(self, locked, *, remaining_speaker_names=''):
        extra_context = build_withdraw_orga_extra_context(
            locked.event,
            locked,
            self.request.user,
            remaining_speaker_names=remaining_speaker_names,
        )
        return locked.event.create_orga_notice_mails(
            MailTemplateRoles.SUBMISSION_WITHDRAWN,
            context_kwargs={'user': self.request.user, 'submission': locked},
            submission=locked,
            extra_context=extra_context,
        )

    def post(self, request, *args, **kwargs):
        obj = self.get_object()
        if self.request.user.has_perm('base.withdraw_submission', obj):
            # Lock, persist any notices with the withdraw, then deliver after
            # commit so a broker failure cannot drop a notice or leave stale state.
            pending_mails = []
            removed_only_self = False
            with scope(event=request.event), transaction.atomic():
                locked = (
                    Submission.objects.select_for_update(of=('self',))
                    .select_related('event')
                    .prefetch_related('speakers')
                    .filter(pk=obj.pk)
                    .first()
                )
                is_confirmed = locked is not None and locked.state == SubmissionStates.CONFIRMED
                speakers = list(locked.speakers.all()) if locked is not None else []
                is_current_speaker = any(s.pk == request.user.pk for s in speakers)
                can_withdraw_locked = (
                    locked is not None
                    and is_current_speaker
                    and (
                        is_confirmed
                        or SubmissionStates.WITHDRAWN
                        in SubmissionStates.valid_next_states.get(locked.state, ())
                    )
                )
                if not can_withdraw_locked:
                    messages.error(self.request, phrases.cfp.submission_not_withdrawn)
                    return redirect(
                        'cfp:event.user.submissions',
                        organizer=self.request.event.organizer.slug,
                        event=self.request.event.slug,
                    )
                if is_confirmed:
                    remaining_speakers = [s for s in speakers if s.pk != request.user.pk]
                    remaining_names = ', '.join(
                        name for s in remaining_speakers if (name := locked.speaker_event_name(s))
                    )
                    pending_mails = self._queue_withdraw_orga_mails(locked, remaining_speaker_names=remaining_names)
                    if remaining_speakers:
                        locked.remove_speaker(request.user, orga=False, user=request.user)
                        removed_only_self = True
                    else:
                        locked.withdraw(person=request.user, force=True)
                else:
                    if locked.state in (SubmissionStates.SUBMITTED, SubmissionStates.ACCEPTED):
                        pending_mails = self._queue_withdraw_orga_mails(locked)
                    locked.withdraw(person=request.user)
                obj = locked

            if pending_mails:
                obj.event.deliver_orga_mails(pending_mails)
            if removed_only_self:
                messages.success(self.request, _('You have been removed from this session.'))
            else:
                messages.success(self.request, phrases.cfp.submission_withdrawn)
        else:
            messages.error(self.request, phrases.cfp.submission_not_withdrawn)
        return redirect(
            'cfp:event.user.submissions', organizer=self.request.event.organizer.slug, event=self.request.event.slug
        )


class SubmissionConfirmView(LoggedInEventPageMixin, SubmissionViewMixin, FormView):
    template_name = 'cfp/event/user_submission_confirm.html'
    form_class = AvailabilitiesFormMixin

    def get_object(self):
        return get_object_or_404(self.request.event.submissions, code__iexact=self.kwargs.get('code'))

    def dispatch(self, request, *args, **kwargs):
        if request.user.is_anonymous:
            return get_login_redirect(request)

        if not request.user.has_perm('base.is_speaker_submission', self.submission):
            self.template_name = 'cfp/event/user_submission_confirm_error.html'
        return super().dispatch(request, *args, **kwargs)

    @cached_property
    def speaker_profile(self):
        return self.request.user.event_profile(self.request.event)

    def get_form_kwargs(self):
        result = super().get_form_kwargs()
        result['instance'] = self.speaker_profile
        result['event'] = self.request.event
        result['limit_to_rooms'] = True
        return result

    def get_form(self):
        form = super().get_form()
        if not self.request.event.cfp.request_availabilities:
            form.fields.pop('availabilities')
        else:
            form.fields['availabilities'].required = self.request.event.cfp.require_availabilities
        return form

    def form_valid(self, form):
        submission = self.submission
        form.save()
        if self.request.user.has_perm('base.confirm_submission', submission):
            submission.confirm(person=self.request.user)
            messages.success(self.request, phrases.cfp.submission_confirmed)
        elif submission.state == SubmissionStates.CONFIRMED:
            messages.success(self.request, phrases.cfp.submission_was_confirmed)
        else:
            messages.error(self.request, phrases.cfp.submission_not_confirmed)
        return redirect(
            'cfp:event.user.submissions', organizer=self.request.event.organizer.slug, event=self.request.event.slug
        )


class SubmissionDraftDiscardView(LoggedInEventPageMixin, SubmissionViewMixin, TemplateView):
    template_name = 'cfp/event/user_submission_discard.html'
    form_class = AvailabilitiesFormMixin

    def get_object(self):
        submission = super().get_object()
        if submission.state != SubmissionStates.DRAFT:
            raise Http404()
        return submission

    def post(self, request, *args, **kwargs):
        self.submission.delete()
        messages.success(self.request, _('Your draft was discarded.'))
        return redirect(
            'cfp:event.user.submissions', organizer=self.request.event.organizer.slug, event=self.request.event.slug
        )


class SubmissionsEditView(LoggedInEventPageMixin, SubmissionViewMixin, UpdateView):
    template_name = 'cfp/event/user_submission_edit.html'
    model = Submission
    form_class = InfoForm
    context_object_name = 'submission'
    permission_required = 'base.view_submission'
    write_permission_required = 'base.update_submission'

    def get_permission_object(self):
        return self.object

    @context
    def size_warning(self):
        return SizeFileInput.get_size_warning()

    @context
    @cached_property
    def pending_invitations(self):
        speaker_ids = self.object.speakers.values_list('pk', flat=True)
        speaker_emails = [
            e.strip().lower()
            for e in self.object.speakers.values_list('email', flat=True)
            if e and e.strip()
        ]
        return (
            self.object.speaker_invitations.filter(status=SpeakerInvitationStates.PENDING)
            .exclude(user_id__in=speaker_ids)
            .exclude(email__in=speaker_emails)
            .select_related('user')
        )

    @context
    @cached_property
    def formset(self):
        formset_class = inlineformset_factory(
            Submission,
            Resource,
            form=ResourceForm,
            formset=BaseModelFormSet,
            can_delete=True,
            extra=0,
        )
        submission = self.object
        return formset_class(
            self.request.POST if self.request.method == 'POST' else None,
            files=self.request.FILES if self.request.method == 'POST' else None,
            queryset=(
                submission.resources.exclude(kind=ResourceKind.SLIDES) if submission else Resource.objects.none()
            ),
            prefix='resource',
        )

    def save_formset(self, obj):
        if not self.formset.is_valid():
            return False

        for form in self.formset.initial_forms:
            if form in self.formset.deleted_forms:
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
                obj.log_action('eventyay.submission.resource.update', person=self.request.user)

        extra_forms = [
            form
            for form in self.formset.extra_forms
            if form.has_changed() and not self.formset._should_delete_form(form)
        ]
        for form in extra_forms:
            form.instance.submission = obj
            form.instance.kind = ResourceKind.GENERIC
            form.save()
            obj.log_action(
                'eventyay.submission.resource.create',
                person=self.request.user,
                data={'id': form.instance.pk},
            )

        return True


    @cached_property
    def object(self):
        return self.get_object()

    def post(self, request, *args, **kwargs):
        form = self.get_form()
        if form.is_valid():
            return self.form_valid(form)
        return self.form_invalid(form)

    @context
    @cached_property
    def can_edit(self):
        return self.object.editable

    def is_draft_action(self):
        return (
            self.object.state == SubmissionStates.DRAFT
            and self.request.method == 'POST'
            and self.request.POST.get('action', 'submit') != 'dedraft'
        )

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs['event'] = self.request.event
        kwargs['field_configuration'] = (
            self.request.event.cfp_flow.config.get('steps', {}).get('info', {}).get('fields')
        )
        kwargs['readonly'] = not self.can_edit
        kwargs['not_strict'] = self.is_draft_action()
        kwargs['draft_save'] = self.is_draft_action()
        return kwargs

    @transaction.atomic
    def form_valid(self, form):
        """Save speaker edits and their derived schedule timings in one transaction."""
        if self.can_edit:
            with scope(event=self.request.event):
                if self.request.POST.get('action') == 'dedraft':
                    self.request.event.cfp.lock_speaker_for_limit(self.request.user)
                if (
                    {'duration', 'submission_type', 'slot_count'}.intersection(form.changed_data)
                    or self.request.POST.get('action') == 'dedraft'
                ):
                    type(self.request.event).objects.select_for_update(no_key=True).get(pk=self.request.event.pk)
                default_values = getattr(form, 'default_values', {})
                previous_defaults = {key: getattr(form.instance, key, None) for key in default_values}
                form.instance.refresh_for_update(form.changed_data)
                for key, previous in previous_defaults.items():
                    current = getattr(form.instance, key, None)
                    if current != previous:
                        default_values[key] = current
            # Validate formset before saving form to prevent partial persistence
            result = self.save_formset(form.instance)
            if not result:
                return self.get(self.request, *self.args, **self.kwargs)
            # Save form only after formset validation succeeds
            form.save()
            if form.has_changed():
                if form.instance.pk and (
                    'duration' in form.changed_data
                    or ('submission_type' in form.changed_data and form.instance.duration is None)
                ):
                    form.instance.update_duration()
                if form.instance.pk and 'track' in form.changed_data:
                    form.instance.update_review_scores()
                form.instance.log_action('eventyay.submission.update', person=self.request.user)
                self.request.event.cache.set('rebuild_schedule_export', True, None)
            if (
                form.instance.state == SubmissionStates.DRAFT
                and self.request.method == 'POST'
                and self.request.POST.get('action', 'submit') == 'dedraft'
            ):
                if self.request.event.cfp.proposal_limit_reached(self.request.user):
                    messages.error(
                        self.request,
                        proposal_limit_message(self.request.event.cfp, self.request.user),
                    )
                    return redirect(self.object.urls.user_base)
                form.instance.make_submitted(person=self.request.user)
                form.instance.log_action('eventyay.submission.create', person=self.request.user)
                messages.success(self.request, _('Your proposal has been submitted.'))
                return redirect(self.request.event.urls.user_submissions)
            else:
                messages.success(self.request, phrases.base.saved)
        else:
            messages.error(self.request, phrases.cfp.submission_uneditable)
        return redirect(self.object.urls.user_base)


class SubmissionInviteView(LoggedInEventPageMixin, SubmissionViewMixin, FormView):
    form_class = SubmissionInvitationForm
    template_name = 'cfp/event/user_submission_invitation.html'
    permission_required = 'base.add_speaker_submission'

    def get_permission_object(self):
        return self.get_object()

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs['submission'] = self.submission
        kwargs['speaker'] = self.request.user
        if 'email' in self.request.GET and self.request.method != 'POST':
            initial = kwargs.get('initial', {})
            initial['speaker'] = urllib.parse.unquote(self.request.GET['email'])
            kwargs['initial'] = initial

            try:
                validate_email(initial['speaker'])
            except ValidationError:
                messages.warning(self.request, phrases.cfp.invite_invalid_email)
        return kwargs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['can_invite_co_speakers'] = self.submission.can_invite_co_speakers
        return context

    def form_valid(self, form):
        try:
            invitation = form.save()
        except ValidationError as e:
            messages.error(self.request, e.message if hasattr(e, 'message') else str(e))
            return redirect(self.submission.urls.user_base)

        self.submission.log_action('eventyay.submission.speakers.invite', person=self.request.user)
        if invitation and invitation.mail_state == SpeakerInvitationMailStates.SENT:
            messages.success(
                self.request,
                _('Invitation sent to {email}.').format(email=invitation.email),
            )
        elif invitation:
            messages.error(
                self.request,
                _(
                    'The invitation email to {email} could not be sent. '
                    'You can resend it from the list of pending invitations.'
                ).format(email=invitation.email),
            )
        return super().form_valid(form)

    def get_success_url(self):
        return self.submission.urls.user_base


class SubmissionInviteResendView(LoggedInEventPageMixin, SubmissionViewMixin, View):
    permission_required = 'base.add_speaker_submission'

    def get_permission_object(self):
        return self.get_object()

    def post(self, request, *args, **kwargs):
        invitation = get_object_or_404(
            SpeakerInvitation, submission=self.submission, pk=self.kwargs['pk']
        )
        if not invitation.can_resend:
            if invitation.resend_count >= invitation.MAX_RESENDS:
                messages.warning(
                    request,
                    phrases.cfp.invite_resend_limit_reached.format(count=invitation.MAX_RESENDS),
                )
            else:
                messages.warning(request, _('This invitation cannot be resent.'))
            return redirect(self.submission.urls.user_base)

        try:
            delivered = invitation.resend(requestor=request.user)
        except ValidationError as e:
            messages.error(request, e.message)
        else:
            if delivered:
                messages.success(
                    request,
                    _('Invitation sent to {email}.').format(email=invitation.email),
                )
            else:
                messages.error(
                    request, _('The invitation email could not be sent. Please try again.')
                )
        return redirect(self.submission.urls.user_base)


class SubmissionInviteRevokeView(LoggedInEventPageMixin, SubmissionViewMixin, View):
    permission_required = 'base.add_speaker_submission'

    def get_permission_object(self):
        return self.get_object()

    def post(self, request, *args, **kwargs):
        with scope(event=self.request.event), transaction.atomic():
            locked_submission = type(self.submission).all_objects.select_for_update().get(pk=self.submission.pk)
            invitation = get_object_or_404(
                SpeakerInvitation.objects.select_for_update(),
                submission=locked_submission,
                pk=self.kwargs['pk'],
                status=SpeakerInvitationStates.PENDING,
            )
            email = invitation.email
            if not invitation.revoke(person=request.user, orga=False):
                messages.warning(request, _('This invitation cannot be revoked.'))
                return redirect(self.submission.urls.user_base)
        messages.success(
            request,
            _('The invitation to {email} was revoked.').format(email=email),
        )
        return redirect(self.submission.urls.user_base)


class SubmissionInviteAcceptView(LoggedInEventPageMixin, DetailView):
    template_name = 'cfp/event/invitation.html'
    context_object_name = 'submission'

    @cached_property
    def has_confirmed_email(self):
        """People can log in without confirming their email, so a matching
        address alone doesn't prove that an invitation is theirs."""
        user = self.request.user
        return EmailAddress.objects.filter(user=user, email__iexact=user.email, verified=True).exists()

    def refuse_link(self):
        if self.has_confirmed_email:
            message = _('This invitation link is invalid or has expired.')
        else:
            message = _(
                'This invitation link is invalid or has expired. If you were invited by email, '
                'please confirm your email address in your account settings, then open the link again.'
            )
        messages.error(self.request, message)
        return redirect(self.request.event.urls.user)

    def link_is_valid(self, submission, token):
        """Whether ``token`` lets the current user use the invite page.

        The current invite link works for anyone. Removing a speaker replaces
        the link, so an older link stops working for people without an
        invitation.

        Someone with a pending invitation can still use an older link if they
        have confirmed their email address. That keeps invitation emails sent
        before a rotation working.
        """
        if submission.invitation_token and submission.invitation_token.lower() == token.lower():
            return True
        user = self.request.user
        if not user.is_authenticated or not self.has_confirmed_email:
            return False
        with scope(event=submission.event):
            return submission.speaker_invitations.filter(
                models.Q(email__iexact=user.email) | models.Q(user=user),
                status=SpeakerInvitationStates.PENDING,
            ).exists()

    def has_permission(self):
        try:
            submission = Submission.objects.get(code__iexact=self.kwargs.get('code'))
            token = self.kwargs.get('invitation')
            if token and self.link_is_valid(submission, token):
                if self.request.user.is_authenticated:
                    user_invites = submission.speaker_invitations.filter(
                        models.Q(email__iexact=self.request.user.email) | models.Q(user=self.request.user)
                    )
                    if user_invites.exists() and not user_invites.filter(
                        status=SpeakerInvitationStates.PENDING
                    ).exists():
                        return False
                return True
        except (Submission.DoesNotExist, KeyError):
            pass
        return super().has_permission()

    def get_object(self, queryset=None):
        try:
            return Submission.objects.get(code__iexact=self.kwargs['code'])
        except Submission.DoesNotExist:
            raise Http404()

    def dispatch(self, request, *args, **kwargs):
        if request.user.is_anonymous:
            return get_login_redirect(request)

        try:
            submission = Submission.objects.get(code__iexact=kwargs['code'])
            token = kwargs.get('invitation') or self.kwargs.get('invitation')
            if token and not self.link_is_valid(submission, token):
                return self.refuse_link()
            user_invites = submission.speaker_invitations.filter(
                models.Q(email__iexact=request.user.email) | models.Q(user=request.user)
            )
            if user_invites.exists() and not user_invites.filter(status=SpeakerInvitationStates.PENDING).exists():
                messages.error(request, _('This invitation has been revoked.'))
                return redirect(request.event.urls.user)
        except Submission.DoesNotExist:
            messages.error(request, _('This invitation link is invalid.'))
            return redirect(request.event.urls.user)

        return super().dispatch(request, *args, **kwargs)

    def has_seat(self, submission):
        """Whether the user can join without exceeding MAX_CO_SPEAKERS.

        Speakers and invited users already count toward the limit.
        """
        user = self.request.user
        if submission.speakers.filter(pk=user.pk).exists():
            return True
        if submission.speaker_invitations.filter(models.Q(email__iexact=user.email) | models.Q(user=user)).exists():
            return True
        return submission.co_speaker_count < submission.MAX_CO_SPEAKERS

    @context
    @cached_property
    def deny_reason(self):
        submission = self.get_object()
        if not self.request.user.has_perm('base.add_speaker_submission', submission):
            return 'permission'
        if not self.has_seat(submission):
            return 'limit'
        return None

    @context
    @cached_property
    def can_accept_invite(self):
        return self.deny_reason is None

    def post(self, request, *args, **kwargs):
        submission = self.get_object()
        if self.deny_reason == 'permission':
            messages.error(self.request, _('You cannot accept this invitation.'))
            return redirect(self.request.event.urls.user)

        with scope(event=self.request.event), transaction.atomic():
            # Lock User before Submission (same order as delete_event_profile and add_speaker).
            User.objects.select_for_update().filter(pk=self.request.user.pk).first()
            locked_submission = type(submission).all_objects.select_for_update().get(pk=submission.pk)
            token = kwargs.get('invitation') or self.kwargs.get('invitation')
            if token and not self.link_is_valid(locked_submission, token):
                return self.refuse_link()

            matching_invitations = list(
                locked_submission.speaker_invitations.select_for_update().filter(
                    models.Q(email__iexact=self.request.user.email) | models.Q(user=self.request.user)
                )
            )
            if matching_invitations:
                pending_invitations = [i for i in matching_invitations if i.status == SpeakerInvitationStates.PENDING]
                if not pending_invitations:
                    messages.error(self.request, _('This invitation has been revoked.'))
                    return redirect(self.request.event.urls.user)
            else:
                pending_invitations = []

            if not self.has_seat(locked_submission):
                messages.error(
                    self.request,
                    _('This proposal has already reached the maximum of {count} co-speakers.').format(
                        count=locked_submission.MAX_CO_SPEAKERS
                    ),
                )
                return redirect(self.request.event.urls.user)

            locked_submission.speakers.add(self.request.user)
            locked_submission.log_action('eventyay.submission.speakers.add', person=self.request.user)
            locked_submission.save()
            for invitation in pending_invitations:
                invitation.accept(user=self.request.user)

        messages.success(self.request, phrases.cfp.invite_accepted)
        return redirect(
            'cfp:event.user.view', organizer=self.request.event.organizer.slug, event=self.request.event.slug
        )


class MailListView(LoggedInEventPageMixin, TemplateView):
    template_name = 'cfp/event/user_mails.html'

    @context
    def mails(self):
        event = self.request.event
        with scope(event=event):
            return list(self.request.user.mails.filter(event=event, sent__isnull=False).order_by('-sent'))
