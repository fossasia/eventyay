import logging
from django import forms
from django.db.models import Prefetch
from django.utils.functional import cached_property
from django.utils.translation import gettext_lazy as _
from i18nfield.forms import I18nModelForm

from eventyay.common.forms.mixins import I18nHelpText
from eventyay.common.forms.renderers import InlineFormRenderer
from eventyay.common.forms.widgets import EnhancedSelectMultiple
from eventyay.common.session_video import (
    exclude_session_video_from_cfp_questions,
    get_submission_video_answer,
    prefetch_submission_video_urls,
    session_videos_enabled,
)
from eventyay.common.text.phrases import phrases
from eventyay.base.models import MailTemplateRoles
from eventyay.orga.forms.export import ExportForm
from eventyay.base.models import Schedule, TalkSlot
from eventyay.schedule.utils import guess_schedule_version
from eventyay.base.models.submission import Submission, SubmissionStates


logger = logging.getLogger(__name__)


class ScheduleReleaseForm(I18nHelpText, I18nModelForm):
    default_renderer = InlineFormRenderer

    notify_speakers = forms.BooleanField(label=_('Notify speakers of changes'), required=False, initial=True)

    def __init__(self, *args, event=None, **kwargs):
        """Initialize release defaults and notification help for the event."""
        super().__init__(*args, **kwargs)
        self.event = event
        self.fields['version'].required = True
        self.fields['comment'].widget.attrs['rows'] = 4
        url = self.event.get_mail_template(MailTemplateRoles.NEW_SCHEDULE).urls.base
        self.fields['notify_speakers'].help_text = f"<a href='{url}'>{_('Email template')}</a>"
        if not self.event.current_schedule:
            self.fields['comment'].initial = phrases.schedule.first_schedule if phrases.schedule else _('We released our first schedule!')
        else:
            self.fields['comment'].initial = _('We released a new schedule version!')
        if not self.fields['version'].initial:
            self.fields['version'].initial = guess_schedule_version(self.event)

    def clean_version(self):
        """Reject reserved or previously used version names before schedule release."""
        version = self.cleaned_data['version'].strip()
        if version.lower() in ('wip', 'latest'):
            raise forms.ValidationError(_('This schedule version is reserved. Please choose a different name.'))
        if self.event.schedules.filter(version__iexact=version).exists():
            raise forms.ValidationError(_('This schedule version was used already, please choose a different one.'))
        return version

    class Meta:
        model = Schedule
        fields = (
            'version',
            'comment',
        )


class ScheduleExportForm(ExportForm):
    rich_text_fields = ('abstract', 'description', 'notes', 'internal_notes')

    target = forms.MultipleChoiceField(
        required=True,
        label=_('Target group'),
        choices=[('all', phrases.base.all_choices)]
        + [
            (state, name)
            for (state, name) in SubmissionStates.valid_choices
            if state not in (SubmissionStates.DRAFT, SubmissionStates.DELETED)
        ],
        widget=EnhancedSelectMultiple(color_field=SubmissionStates.get_color),
        initial=['all'],
    )

    class Meta:
        model = Submission
        model_fields = [
            'title',
            'state',
            'pending_state',
            'submission_type',
            'track',
            'created',
            'tags',
            'abstract',
            'description',
            'notes',
            'internal_notes',
            'duration',
            'slot_count',
            'content_locale',
            'is_featured',
            'do_not_record',
            'image',
        ]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['speaker_ids'] = forms.BooleanField(
            required=False,
            initial=True,
            label=_('Speaker IDs'),
            help_text=_('The unique ID of a speaker is used in the speaker URL and in exports'),
        )
        self.fields['speaker_names'] = forms.BooleanField(
            required=False,
            initial=True,
            label=_('Speaker names'),
        )
        self.fields['room'] = forms.BooleanField(
            required=False,
            initial=True,
            label=TalkSlot._meta.get_field('room').verbose_name,
            help_text=TalkSlot._meta.get_field('room').help_text,
        )
        self.fields['start'] = forms.BooleanField(
            required=False,
            label=TalkSlot._meta.get_field('start').verbose_name,
            help_text=TalkSlot._meta.get_field('start').help_text,
        )
        self.fields['start_date'] = forms.BooleanField(
            required=False,
            label=TalkSlot._meta.get_field('start').verbose_name + ' (' + _('date') + ')',
            help_text=TalkSlot._meta.get_field('start').help_text,
        )
        self.fields['start_time'] = forms.BooleanField(
            required=False,
            label=TalkSlot._meta.get_field('start').verbose_name + ' (' + _('time') + ')',
            help_text=TalkSlot._meta.get_field('start').help_text,
        )
        self.fields['end'] = forms.BooleanField(
            required=False,
            label=TalkSlot._meta.get_field('end').verbose_name,
            help_text=TalkSlot._meta.get_field('end').help_text,
        )
        self.fields['end_date'] = forms.BooleanField(
            required=False,
            label=TalkSlot._meta.get_field('end').verbose_name + ' (' + _('date') + ')',
            help_text=TalkSlot._meta.get_field('end').help_text,
        )
        self.fields['end_time'] = forms.BooleanField(
            required=False,
            label=TalkSlot._meta.get_field('end').verbose_name + ' (' + _('time') + ')',
            help_text=TalkSlot._meta.get_field('end').help_text,
        )
        self.fields['median_score'] = forms.BooleanField(
            required=False,
            label=_('Median score'),
            help_text=_('Median review score, if there have been reviews yet'),
        )
        self.fields['mean_score'] = forms.BooleanField(
            required=False,
            label=_('Average (mean) score'),
            help_text=_('Average review score, if there have been reviews yet'),
        )
        self.fields['resources'] = forms.BooleanField(
            required=False,
            label=_('Resources'),
            help_text=_('Resources provided by the speaker, either as links or as uploaded files'),
        )
        self.fields['session_videos'] = forms.BooleanField(
            required=False,
            initial=True,
            label=_('Session videos'),
            help_text=_('YouTube or Vimeo links stored on the session'),
        )
        self.fields['review_link'] = forms.BooleanField(
            required=False,
            label=_('Review page link'),
        )

    @cached_property
    def questions(self):
        # Include inactive questions so organisers can still export answers
        # after a custom field was switched off. Session-video fields stay
        # on the dedicated session_videos column instead.
        return exclude_session_video_from_cfp_questions(
            self.event.talkquestions(manager='all_objects').filter(
                target='submission',
            )
        ).prefetch_related('answers', 'answers__submission', 'options', 'answers__options')

    @cached_property
    def filename(self):
        return f'{self.event.slug}_sessions'

    @cached_property
    def export_field_names(self):
        return self.Meta.model_fields + [
            'speaker_ids',
            'speaker_names',
            'room',
            'start',
            'start_date',
            'start_time',
            'end',
            'end_date',
            'end_time',
            'median_score',
            'mean_score',
            'resources',
            'session_videos',
            'review_link',
        ]

    def get_queryset(self):
        target = self.cleaned_data.get('target')
        queryset = self.event.submissions
        if 'all' not in target:
            queryset = queryset.filter(state__in=target)
        queryset = queryset.prefetch_related(
            Prefetch('slots', queryset=TalkSlot.objects.select_related('room', 'schedule'))
        )
        queryset = (
            queryset.prefetch_related('tags', 'speakers')
            .select_related('submission_type', 'track', 'event', 'event__organizer')
            .prefetch_related('resources')
            .order_by('code')
        )
        if self.cleaned_data.get('session_videos'):
            queryset = prefetch_submission_video_urls(queryset, self.event)
        return queryset

    def get_answer(self, question, obj):
        return question.answers.filter(submission=obj).first()

    def _get_speaker_ids_value(self, obj):
        codes = []
        for speaker in obj.speakers.all():
            if not speaker.code:
                logger.warning(
                    "Speaker for submission %s is missing a code.",
                    getattr(obj, 'id', obj),
                )
            else:
                codes.append(speaker.code)
        return codes

    def _get_speaker_names_value(self, obj):
        # Fall back to the account name only, never to an email address.
        names = (obj.speaker_event_name(speaker, account_fallback=False) for speaker in obj.speakers.all())
        return [name for name in names if name]

    def _get_room_value(self, obj):
        slot = obj.slot
        if slot and slot.room:
            return slot.room.name

    def _get_start(self, obj):
        slot = obj.slot
        if slot and slot.start:
            return slot.local_start

    def _get_end(self, obj):
        slot = obj.slot
        if slot and slot.real_end:
            return slot.local_end

    def _get_start_date_value(self, obj):
        start = self._get_start(obj)
        return start.date().isoformat() if start else None

    def _get_start_time_value(self, obj):
        start = self._get_start(obj)
        return start.time().isoformat() if start else None

    def _get_end_date_value(self, obj):
        end = self._get_end(obj)
        return end.date().isoformat() if end else None

    def _get_end_time_value(self, obj):
        end = self._get_end(obj)
        return end.time().isoformat() if end else None

    def _get_start_value(self, obj):
        start = self._get_start(obj)
        return start.isoformat() if start else None

    def _get_end_value(self, obj):
        end = self._get_end(obj)
        return end.isoformat() if end else None

    def _get_duration_value(self, obj):
        return obj.get_duration()

    def _get_image_value(self, obj):
        return obj.image_url

    def _get_created_value(self, obj):
        return obj.created.isoformat() if obj.created else None

    def _get_submission_type_value(self, obj):
        return obj.submission_type.name if obj.submission_type else None

    def _get_track_value(self, obj):
        return obj.track.name if obj.track else None

    def _get_tags_value(self, obj):
        return [tag.tag for tag in obj.tags.all()] or None

    def _get_resources_value(self, obj):
        return [resource.url for resource in obj.active_resources if resource.url]

    @cached_property
    def _session_videos_enabled(self):
        return session_videos_enabled(self.event)

    def _get_session_videos_value(self, obj):
        if not self._session_videos_enabled:
            return ''
        answers = getattr(obj, '_session_video_answers', None)
        if answers is not None:
            answer = answers[0] if answers else None
        else:
            answer = get_submission_video_answer(obj)
        return (answer.answer or '').strip() if answer else ''

    def _get_review_link_value(self, obj):
        return obj.orga_urls.reviews.full()
