import logging
import textwrap
import urllib

from celery.exceptions import CeleryError
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import models, transaction
from django.forms.models import BaseModelFormSet, inlineformset_factory
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect
from django.utils.decorators import method_decorator
from django.utils.formats import date_format
from django.utils.functional import cached_property
from django.utils.translation import gettext, override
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
from kombu.exceptions import OperationalError as BrokerOperationalError

from eventyay.base.models import (
    QueuedMail,
    Resource,
    ResourceKind,
    SpeakerInvitation,
    SpeakerInvitationMailStates,
    SpeakerInvitationStates,
    Submission,
    SubmissionStates,
)
from eventyay.cfp.forms.submissions import SubmissionInvitationForm
from eventyay.cfp.views.event import LoggedInEventPageMixin
from eventyay.common.exceptions import SendMailException
from eventyay.common.forms.fields import SizeFileInput
from eventyay.common.image import gravatar_csp
from eventyay.common.middleware.event import get_login_redirect
from eventyay.common.text.phrases import phrases
from eventyay.common.views import is_form_bound
from eventyay.helpers.database import OF_SELF
from eventyay.person.forms import SpeakerProfileForm
from eventyay.person.social_link_mixin import SpeakerSocialLinksMixin
from eventyay.schedule.forms import AvailabilitiesFormMixin
from eventyay.submission.forms import InfoForm, ResourceForm, TalkQuestionsForm
from eventyay.talk_rules.person import can_view_information


logger = logging.getLogger(__name__)


@method_decorator(gravatar_csp(), name='dispatch')
class ProfileView(SpeakerSocialLinksMixin, LoggedInEventPageMixin, TemplateView):
    template_name = 'cfp/event/user_profile.html'

    def get_social_links_profile(self):
        return self.request.user.event_profile(self.request.event)

    def social_links_should_bind_post(self):
        return is_form_bound(self.request, 'profile')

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
            read_only=False,
            with_email=False,
            enforce_account_name_match=True,
            field_configuration=field_configuration,
            data=self.request.POST if bind else None,
            files=self.request.FILES if bind else None,
        )

    @context
    @context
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
        context.update(self.get_social_links_context())
        return context

    def post(self, request, *args, **kwargs):
        if self.profile_form.is_bound:
            if self.profile_form.is_valid() and self.social_media_formset_is_valid():
                with transaction.atomic():
                    self.profile_form.save()
                    profile = self.request.user.profiles.get_or_create(event=self.request.event)[0]
                    self.save_social_media_formset(profile)
                    profile.log_action('eventyay.user.profile.update', person=request.user)
                if self.profile_form.has_changed() or (
                    self.social_media_formset and self.social_media_formset.has_changed()
                ):
                    self.request.event.cache.set('rebuild_schedule_export', True, None)
            else:
                return super().get(request, *args, **kwargs)
        elif self.questions_form.is_bound and self.questions_form.is_valid():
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

    @context
    def other_speaker_names(self):
        return speaker_names(speaker for speaker in self.object.speakers.all() if speaker != self.request.user)

    @context
    def withdrawal_slots(self):
        # The page header lists slots only when the schedule is public.
        if self.object.state != SubmissionStates.CONFIRMED or self.object.public_slots:
            return []
        return get_withdrawal_slots(self.object)[0]

    def redirect_to_submissions(self):
        return redirect(
            'cfp:event.user.submissions', organizer=self.request.event.organizer.slug, event=self.request.event.slug
        )

    def post(self, request, *args, **kwargs):
        obj = self.get_object()
        if obj.state == SubmissionStates.CONFIRMED:
            return self.withdraw_confirmed(obj)
        if self.request.user.has_perm('base.withdraw_submission', obj):
            if obj.state == SubmissionStates.ACCEPTED and hasattr(obj.event, 'send_orga_mail'):
                with override(obj.event.locale):
                    template = _(
                        textwrap.dedent(
                            """
                Hi,

                this is your content system at {event_dashboard}.
                Your accepted talk “{title}” by {speakers} was just withdrawn by {user}.
                You can find details at {url}.

                Best regards,
                eventyay
                """
                        )
                    )
                    obj.event.send_orga_mail(
                        template,
                        title=obj.title,
                        speakers=obj.display_speaker_names,
                        user=request.user.get_display_name(),
                        event_dashboard=request.event.orga_urls.base.full(),
                        url=obj.orga_urls.edit.full(),
                    )
            obj.withdraw(person=request.user)
            messages.success(self.request, phrases.cfp.submission_withdrawn)
        else:
            messages.error(self.request, phrases.cfp.submission_not_withdrawn)
        return redirect(
            'cfp:event.user.submissions', organizer=self.request.event.organizer.slug, event=self.request.event.slug
        )

    def withdraw_confirmed(self, obj):
        """Withdraw a speaker from a confirmed session.

        With other speakers on the session, only this speaker is removed and
        the session stays confirmed. Otherwise the whole session is withdrawn.
        Either way the organisers and the speaker are told by email.
        """
        user = self.request.user

        with transaction.atomic():
            # Take the event lock that a schedule release holds first, so a
            # release in progress finishes before the slots and their
            # publication are read, and the two cannot deadlock on the slots.
            type(self.request.event).objects.select_for_update(no_key=True).get(pk=self.request.event.pk)
            # Lock the session so that co-speakers withdrawing at the same time,
            # or an organiser changing it, are handled one after the other. The
            # state, speakers and slots are read again under the lock.
            obj = type(obj).all_objects.select_for_update(no_key=True).get(pk=obj.pk)
            # Organisers remove speakers without the session lock. Locking the
            # speaker rows makes such a removal finish first, so the last
            # speaker withdraws the session, or wait until this one is done.
            list(obj.speaker_roles.select_for_update(of=OF_SELF).values_list('pk', flat=True))
            speakers = list(obj.speakers.all())
            if obj.state != SubmissionStates.CONFIRMED or user not in speakers:
                messages.error(self.request, phrases.cfp.submission_not_withdrawn)
                return self.redirect_to_submissions()
            remaining_speakers = [speaker for speaker in speakers if speaker != user]
            # Read the slots before changing anything: withdrawing removes the
            # session's WIP slots.
            slots, is_published = get_withdrawal_slots(obj)

            if remaining_speakers:
                obj.remove_speaker(user, orga=False, user=user)
            elif user.has_perm('base.withdraw_submission', obj):
                obj.withdraw(person=user)
            else:
                messages.error(self.request, phrases.cfp.submission_not_withdrawn)
                return redirect(obj.urls.user_base)

            # The emails are saved with the withdrawal, so a failed dispatch
            # leaves them in the organisers' outbox to be sent again.
            mails = queue_confirmed_withdrawal_mails(
                submission=obj,
                user=user,
                remaining_speakers=remaining_speakers,
                slots=slots,
                is_published=is_published,
            )

        for mail in mails:
            try:
                mail.send(requestor=user, orga=False)
            except (BrokerOperationalError, CeleryError, SendMailException):
                logger.exception('Could not send withdrawal email %s for proposal %s', mail.pk, obj.code)
        if remaining_speakers:
            messages.success(self.request, _('You have been removed from this session.'))
        else:
            messages.success(self.request, phrases.cfp.submission_withdrawn)
        # The speaker list just changed, so check access again, not from cache.
        user.permission_cache.clear()
        if not user.has_perm('base.view_event', self.request.event):
            # Removed from their only session while talk pages are unpublished:
            # the speaker area of this event is no longer open to them.
            return redirect('eventyay_common:dashboard')
        return self.redirect_to_submissions()


def get_withdrawal_slots(submission):
    """Return the session's scheduled slots and whether they are published.

    Slots in the released schedule win, also when they have no room:
    releasing a schedule makes every slot with a start time visible. If the
    session is only in the unreleased (WIP) schedule, those slots are
    returned instead.
    """
    # ``format_slot`` reads ``slot.event``, which goes through the submission.
    current_slots = submission.current_slots
    released = list(current_slots.select_related('submission__event')) if current_slots is not None else []
    if released:
        return [slot for slot in released if slot.start], True
    wip_slots = submission.event.wip_schedule.talks.filter(
        submission=submission, start__isnull=False
    ).select_related('room', 'submission__event')
    return list(wip_slots), False


def speaker_names(speakers):
    return ', '.join(speaker.get_display_name() for speaker in speakers)


def create_withdrawal_mail(submission, *, subject, lines, locale, to=None, user=None):
    mail = QueuedMail.objects.create(
        event=submission.event,
        subject=bounded_subject(subject),
        text='\n'.join(lines),
        to=to,
        locale=locale,
    )
    if user:
        mail.to_users.add(user)
    mail.submissions.add(submission)
    return mail


def bounded_subject(subject):
    """Shorten a subject that would not fit into ``QueuedMail.subject``."""
    max_length = QueuedMail._meta.get_field('subject').max_length
    if len(subject) <= max_length:
        return subject
    return subject[: max_length - 1] + '…'


def format_slot(slot):
    start = slot.local_start
    end = slot.local_end
    slot_text = (
        f'{date_format(start, "DATE_FORMAT")}, {date_format(start, "TIME_FORMAT")}–{date_format(end, "TIME_FORMAT")}'
        f' ({slot.event.tz})'
    )
    if slot.room:
        return f'{slot_text}, {slot.room.name}'
    return slot_text


def queue_confirmed_withdrawal_mails(*, submission, user, remaining_speakers, slots, is_published):
    """Save the organiser and speaker emails for a confirmed withdrawal.

    Returns the saved, not yet sent, emails.
    """
    event = submission.event
    remaining_names = speaker_names(remaining_speakers)
    orga_email = event.email or event.organizer.settings.get('contact_mail')
    mails = []

    if orga_email:
        with override(event.locale):
            # Formatted here so that dates and room names follow the event
            # language, not the language of the speaker's request.
            slot_text = '; '.join(format_slot(slot) for slot in slots)
            # The body is rendered as Markdown for the HTML part, so the fields
            # are list items: plain lines would run into one paragraph.
            details = [
                gettext('Session: {title}').format(title=submission.title),
                gettext('Withdrawn by: {user}').format(user=user.get_display_name()),
            ]
            if remaining_speakers:
                details.append(gettext('Remaining speakers: {speakers}').format(speakers=remaining_names))
            if slot_text:
                details.append(gettext('Schedule slot: {slot}').format(slot=slot_text))
            details.append(gettext('Details: {url}').format(url=submission.orga_urls.edit.full()))
            lines = [
                gettext('Hi,'),
                '',
                (
                    gettext('{user} withdrew from the confirmed session “{title}”.')
                    if remaining_speakers
                    else gettext('{user} withdrew the confirmed session “{title}”.')
                ).format(user=user.get_display_name(), title=submission.title),
                '',
                *(f'- {detail}' for detail in details),
            ]
            if is_published:
                lines += [
                    '',
                    gettext(
                        'This session is in the published schedule. '
                        'Release a new schedule version to bring the public schedule up to date.'
                    ),
                ]
            lines += ['', gettext('Best regards,'), 'eventyay']
            mails.append(
                create_withdrawal_mail(
                    submission,
                    subject=gettext('Speaker withdrew from “{title}”').format(title=submission.title),
                    lines=lines,
                    locale=event.locale,
                    to=orga_email,
                )
            )

    if user.email:
        locale = submission.get_email_locale(user.locale)
        with override(locale):
            if remaining_speakers:
                body = gettext(
                    'you have withdrawn from the session “{title}” at {event}. '
                    'The session stays in the program with {speakers}.'
                ).format(title=submission.title, event=event.name, speakers=remaining_names)
            else:
                body = gettext('you have withdrawn your session “{title}” at {event}.').format(
                    title=submission.title, event=event.name
                )
            lines = [gettext('Hi {name},').format(name=user.get_display_name()), '', body]
            if orga_email:
                lines.append(gettext('The organizers have been informed.'))
            lines += ['', gettext('Best regards,'), gettext('The {event} team').format(event=event.name)]
            # Addressed to the account, not the bare address, so the speaker
            # finds it under their emails and in the organisers' speaker view.
            mails.append(
                create_withdrawal_mail(
                    submission,
                    subject=gettext('You withdrew from “{title}”').format(title=submission.title),
                    lines=lines,
                    locale=locale,
                    user=user,
                )
            )
    return mails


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

    def has_permission(self):
        try:
            submission = Submission.objects.get(code__iexact=self.kwargs.get('code'))
            token = self.kwargs.get('invitation')
            if token and submission.invitation_token and submission.invitation_token.lower() == token.lower():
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
            if token and (
                not submission.invitation_token or submission.invitation_token.lower() != token.lower()
            ):
                messages.error(request, _('This invitation link is invalid or has expired.'))
                return redirect(request.event.urls.user)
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
            locked_submission = type(submission).all_objects.select_for_update().get(pk=submission.pk)
            token = kwargs.get('invitation') or self.kwargs.get('invitation')
            if token and (
                not locked_submission.invitation_token
                or locked_submission.invitation_token.lower() != token.lower()
            ):
                messages.error(self.request, _('This invitation link is invalid or has expired.'))
                return redirect(self.request.event.urls.user)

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
        return self.request.user.mails.filter(sent__isnull=False).order_by('-sent')
