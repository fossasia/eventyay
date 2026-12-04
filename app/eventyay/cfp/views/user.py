import html
import logging
import textwrap
import urllib
from contextlib import suppress

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import models, transaction
from django.forms.models import BaseModelFormSet, inlineformset_factory
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect
from django.template.defaultfilters import date as format_date
from django.utils.decorators import method_decorator
from django.utils.functional import cached_property
from django.utils.timezone import now
from django.utils.timezone import override as tzoverride
from django.utils.translation import gettext_lazy as _
from django.utils.translation import override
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
from kombu.exceptions import KombuError
from redis.exceptions import RedisError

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


def format_slot_for_mail(slot, event) -> str:
    """Format a scheduled TalkSlot as localized date/time and room for email text."""
    with override(event.locale), tzoverride(event.tz):
        start_str = format_date(slot.local_start, 'SHORT_DATETIME_FORMAT')
        if slot.local_end:
            if slot.local_start.date() == slot.local_end.date():
                end_str = format_date(slot.local_end, 'TIME_FORMAT')
            else:
                end_str = format_date(slot.local_end, 'SHORT_DATETIME_FORMAT')
            time_str = f'{start_str} – {end_str}'
        else:
            time_str = start_str
        if slot.room:
            return f'{time_str}, {slot.room.name}'
        return time_str


def plain_paragraphs_to_tiptap_html(paragraphs) -> str:
    """Wrap plain-text paragraphs in escaped Tiptap HTML.

    Storing escaped ``<p>`` paragraphs keeps ``QueuedMail.make_html()`` from
    interpreting user input as Markdown or HTML while ``QueuedMail.make_text()``
    converts the paragraphs back to literal plain text.
    """
    rendered = []
    for paragraph in paragraphs:
        for block in str(paragraph).split('\n\n'):
            lines = block.splitlines() or ['']
            rendered.append('<p>' + '<br>'.join(html.escape(line, quote=False) for line in lines) + '</p>')
    return ''.join(rendered)


def build_confirmed_withdrawal_orga_mail(
    submission,
    user,
    *,
    remaining_speakers,
    schedule_slots,
    is_in_published_schedule: bool,
    reason: str,
):
    """Create and persist the organizer notification QueuedMail inside the withdrawal transaction."""
    event = submission.event
    if not (event.email or '').strip():
        logger.warning(
            'Skipping organizer withdrawal email for submission %s: event %s has no organizer email configured.',
            submission.code,
            event.slug,
        )
        return None
    with override(event.locale):
        title = str(submission.title)
        speaker_name = user.get_display_name()
        if remaining_speakers:
            remaining_names = ', '.join(s.get_display_name() for s in remaining_speakers)
            intro = _(
                'Speaker {user} withdrew from the confirmed session “{title}”.\n'
                'The session stays confirmed with the remaining speakers: {remaining_speakers}.'
            ).format(
                user=speaker_name,
                title=title,
                remaining_speakers=remaining_names,
            )
        else:
            intro = _('The confirmed session “{title}” was withdrawn by {user}.').format(
                title=title,
                user=speaker_name,
            )
        lines = [intro]
        slot_text = '; '.join(format_slot_for_mail(slot, event) for slot in schedule_slots if slot.start)
        if slot_text:
            lines.append(_('Schedule slot: {slot}').format(slot=slot_text))
        if reason:
            lines.append(_('Reason: {reason}').format(reason=reason))
        if is_in_published_schedule:
            lines.append(
                _(
                    'This session is in the published schedule. '
                    'Release a new schedule version to bring the public schedule up to date.'
                )
            )
        lines.append(_('You can find details at {url}.').format(url=submission.orga_urls.base.full()))
        greeting = _('Hi,\n\nthis is your content system at {event_dashboard}.').format(
            event_dashboard=event.orga_urls.base.full()
        )
        closing = _('Best regards,\neventyay')
        text = plain_paragraphs_to_tiptap_html([greeting, *lines, closing])
        mail = QueuedMail.objects.create(
            event=event,
            subject=_('News from your content system'),
            text=text,
            to=event.email,
            locale=event.locale,
        )
        mail.submissions.add(submission)
        return mail


def build_confirmed_withdrawal_speaker_mail(submission, user, *, remaining_speakers):
    """Create and persist the speaker confirmation QueuedMail inside the withdrawal transaction."""
    if not (user.email or '').strip():
        return None
    event = submission.event
    locale = submission.get_email_locale(user.locale)
    with override(locale):
        subject = _('Withdrawal confirmed: {title}').format(title=submission.title)
        speaker_name = user.get_display_name()
        title = str(submission.title)
        event_name = str(event.name)
        if remaining_speakers:
            remaining_names = ', '.join(s.get_display_name() for s in remaining_speakers)
            body = _(
                'Hi {name},\n\n'
                'This is a confirmation that you have withdrawn from the session “{title}” at {event}.\n'
                'The session stays confirmed in the program with {remaining_speakers}.\n\n'
                'The {event} organisers'
            ).format(
                name=speaker_name,
                title=title,
                event=event_name,
                remaining_speakers=remaining_names,
            )
        else:
            body = _(
                'Hi {name},\n\n'
                'This is a confirmation that you have withdrawn your session “{title}” from {event}.\n\n'
                'The {event} organisers'
            ).format(
                name=speaker_name,
                title=title,
                event=event_name,
            )
        if len(subject) > 200:
            subject = subject[:198] + '…'
        mail = QueuedMail.objects.create(
            event=event,
            subject=subject,
            text=plain_paragraphs_to_tiptap_html([body]),
            locale=locale,
        )
        mail.to_users.add(user)
        mail.submissions.add(submission)
        return mail


class SubmissionsWithdrawView(LoggedInEventPageMixin, SubmissionViewMixin, DetailView):
    template_name = 'cfp/event/user_submission_withdraw.html'
    model = Submission
    context_object_name = 'submission'
    permission_required = 'base.is_speaker_submission'

    def get_permission_object(self):
        return self.get_object()

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        submission = self.object
        is_confirmed = submission.state == SubmissionStates.CONFIRMED
        other_speakers = list(submission.speakers.exclude(pk=self.request.user.pk)) if is_confirmed else []
        context['is_confirmed'] = is_confirmed
        context['other_speaker_names'] = ', '.join(speaker.get_display_name() for speaker in other_speakers)
        return context

    def post(self, request, *args, **kwargs):
        obj = self.get_object()
        reason = (request.POST.get('reason') or '').strip()
        mails_to_send = []
        with scope(event=self.request.event), transaction.atomic():
            # Lock the event first (matching Schedule.freeze) so a concurrent schedule release
            # cannot publish this session while it is being withdrawn.
            type(self.request.event).objects.select_for_update(no_key=True).get(pk=self.request.event.pk)
            locked_obj = Submission.all_objects.select_for_update().get(pk=obj.pk)
            with suppress(AttributeError):
                del locked_obj.event.current_schedule
            with suppress(AttributeError):
                del locked_obj.event.wip_schedule
            request.user.permission_cache.pop(('base.withdraw_submission', locked_obj), None)
            is_speaker = locked_obj.speakers.filter(pk=request.user.pk).exists()
            if not is_speaker or not self.request.user.has_perm('base.withdraw_submission', locked_obj):
                messages.error(self.request, phrases.cfp.submission_not_withdrawn)
                return redirect(
                    'cfp:event.user.submissions',
                    organizer=self.request.event.organizer.slug,
                    event=self.request.event.slug,
                )

            was_accepted = locked_obj.state == SubmissionStates.ACCEPTED
            was_confirmed = locked_obj.state == SubmissionStates.CONFIRMED
            remaining_speakers = (
                list(locked_obj.speakers.exclude(pk=request.user.pk)) if was_confirmed else []
            )
            published_slots = (
                list(
                    locked_obj.event.current_schedule.talks.filter(
                        submission=locked_obj, is_visible=True
                    )
                    .select_related('room')
                    .order_by('start')
                )
                if was_confirmed and locked_obj.event.current_schedule
                else []
            )
            schedule_slots = published_slots
            if was_confirmed and not schedule_slots and locked_obj.event.wip_schedule:
                schedule_slots = list(
                    locked_obj.event.wip_schedule.talks.filter(
                        submission=locked_obj, start__isnull=False
                    )
                    .select_related('room')
                    .order_by('start')
                )

            if was_confirmed and remaining_speakers:
                locked_obj.remove_speaker(request.user, orga=False, user=request.user)
                removed_self_only = True
            else:
                locked_obj.withdraw(person=request.user)
                removed_self_only = False

            if was_confirmed:
                orga_mail = build_confirmed_withdrawal_orga_mail(
                    locked_obj,
                    request.user,
                    remaining_speakers=remaining_speakers,
                    schedule_slots=schedule_slots,
                    is_in_published_schedule=bool(published_slots),
                    reason=reason,
                )
                speaker_mail = build_confirmed_withdrawal_speaker_mail(
                    locked_obj,
                    request.user,
                    remaining_speakers=remaining_speakers,
                )
                mails_to_send = [mail for mail in (orga_mail, speaker_mail) if mail is not None]

        if was_accepted and hasattr(locked_obj.event, 'send_orga_mail'):
            with override(locked_obj.event.locale):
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
                try:
                    locked_obj.event.send_orga_mail(
                        template,
                        title=locked_obj.title,
                        speakers=locked_obj.display_speaker_names,
                        user=request.user.get_display_name(),
                        event_dashboard=request.event.orga_urls.base.full(),
                        url=locked_obj.orga_urls.edit.full(),
                    )
                except (SendMailException, KombuError, RedisError, OSError):
                    logger.exception(
                        'Failed to send accepted-session withdrawal mail for submission %s',
                        locked_obj.code,
                    )
        else:
            for mail in mails_to_send:
                try:
                    mail.send(requestor=request.user, orga=False)
                except (SendMailException, KombuError, RedisError, OSError):
                    logger.exception(
                        'Failed to send confirmed-session withdrawal mail %s for submission %s',
                        mail.pk,
                        locked_obj.code,
                    )
                    if mail.scheduled_at is None:
                        with scope(event=self.request.event):
                            mail.scheduled_at = now()
                            mail.save(update_fields=['scheduled_at'])

        if removed_self_only:
            messages.success(self.request, _('You have been removed from this session.'))
        else:
            messages.success(self.request, phrases.cfp.submission_withdrawn)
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
            self.request.user.permission_cache.pop(('base.add_speaker_submission', locked_submission), None)
            if (
                locked_submission.state in SubmissionStates.terminal_states
                or not self.request.user.has_perm('base.add_speaker_submission', locked_submission)
            ):
                messages.error(self.request, _('You cannot accept this invitation.'))
                return redirect(self.request.event.urls.user)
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
