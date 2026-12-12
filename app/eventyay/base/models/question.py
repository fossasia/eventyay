from contextlib import suppress
from pathlib import Path

import dateutil.parser
from django.db import models
from django.utils.dateparse import parse_date, parse_datetime
from django.utils.formats import date_format
from django.utils.functional import cached_property
from django.utils.timezone import now
from django.utils.translation import gettext_lazy as _
from django_scopes import ScopedManager
from i18nfield.fields import I18nCharField
from django_scopes import scope

from eventyay.base.models import Choices
from eventyay.base.models.fields import MultiStringField
from eventyay.common.image import ALLOWED_IMAGE_EXTENSIONS
from eventyay.common.text.path import path_with_hash
from eventyay.common.text.phrases import phrases
from eventyay.common.urls import EventUrls
from eventyay.helpers.countries import get_country_name
from eventyay.talk_rules.agenda import is_agenda_visible
from eventyay.talk_rules.event import can_change_event_settings
from eventyay.talk_rules.person import is_reviewer
from eventyay.talk_rules.submission import is_cfp_open, orga_can_change_submissions

from .mixins import OrderedModel, PretalxModel


def answer_file_path(instance, filename):
    return path_with_hash(filename, base_path=f'{instance.question.event.slug}/question_uploads/')


def _as_pk_lookup(value):
    """Normalize a filter argument into a value usable with a ``pk__in`` lookup.

    A :class:`~django.db.models.QuerySet` is passed through unchanged so the ORM can
    turn it into an efficient subquery. Any other iterable (list, tuple, set,
    generator, ``dict_values``, …) is reduced to a list of primary keys, accepting
    either model instances or raw primary keys as items. A single instance or
    primary key is wrapped in a list.
    """
    if isinstance(value, models.QuerySet):
        return value
    if isinstance(value, (models.Model, int, str)):
        return [getattr(value, 'pk', value)]
    return [getattr(item, 'pk', item) for item in value]


class TalkQuestionManager(models.Manager):
    def get_queryset(self):
        return super().get_queryset().exclude(active=False).exclude(target=TalkQuestionTarget.REVIEWER)


class AllTalkQuestionManager(models.Manager):
    pass


class TalkQuestionVariant(Choices):
    NUMBER = 'number'
    STRING = 'string'
    TEXT = 'text'
    URL = 'url'
    VIDEO = 'video'
    DATE = 'date'
    DATETIME = 'datetime'
    BOOLEAN = 'boolean'
    FILE = 'file'
    CHOICES = 'choices'
    MULTIPLE = 'multiple_choice'
    SELECT = 'select'
    COUNTRY = 'country'
    PHONE_NUMBER = 'tel'

    valid_choices = [
        (NUMBER, _('Number')),
        (STRING, _('Text (one-line)')),
        (TEXT, _('Multi-line text')),
        (URL, _('URL')),
        (VIDEO, _('Video link')),
        (DATE, _('Date')),
        (DATETIME, _('Date and time')),
        (BOOLEAN, _('Confirmation')),
        (FILE, _('File upload')),
        (CHOICES, _('Radio button (Choose one option)')),
        (MULTIPLE, _('Checkbox (Choose one or several options)')),
        (SELECT, _('Select (one option)')),
        (COUNTRY, _('Country List')),
        (PHONE_NUMBER, _('Phone number')),
    ]


class TalkQuestionTarget(Choices):
    SUBMISSION = 'submission'
    SPEAKER = 'speaker'
    REVIEWER = 'reviewer'

    valid_choices = [
        (SUBMISSION, _('per proposal')),
        (SPEAKER, _('per speaker')),
        (REVIEWER, _('for reviewers')),
    ]


class TalkQuestionRequired(Choices):
    OPTIONAL = 'optional'
    REQUIRED = 'required'
    AFTER_DEADLINE = 'after_deadline'

    valid_choices = [
        (OPTIONAL, _('always optional')),
        (REQUIRED, _('always required')),
        (AFTER_DEADLINE, _('required after a deadline')),
    ]


# TalkQuestion and question option permissions should be in sync
QUESTION_PERMISSIONS = {
    'list': is_cfp_open | is_agenda_visible | orga_can_change_submissions | is_reviewer,
    'orga_list': orga_can_change_submissions,
    'view': is_cfp_open | is_agenda_visible | orga_can_change_submissions | is_reviewer,
    'orga_view': orga_can_change_submissions,
    'create': can_change_event_settings,
    'update': can_change_event_settings,
    'delete': can_change_event_settings,
}


class TalkQuestion(OrderedModel, PretalxModel):
    """TalkQuestions can be asked per.

    :class:`~pretalx.submission.models.submission.Submission`, per speaker, or
    of reviewers per :class:`~pretalx.submission.models.review.Review`.

    TalkQuestions can have many types, which offers a flexible framework to give organisers
    the opportunity to get all the information they need.

    :param variant: Can be any of 'number', 'string', 'text', 'url', 'video',
        'date', 'datetime', 'boolean', 'file', 'choices', 'multiple_choice',
        'select', 'country', or 'tel'. Defined in the ``TalkQuestionVariant`` class.
    :param target: Can be any of 'submission', 'speaker', or 'reviewer'.
        Defined in the ``TalkQuestionTarget`` class.
    :param deadline: Datetime field. This field is required for 'after deadline' and 'freeze after' options of
        question_required field and optional for the other ones. For 'after deadline' it shows that the answer will
        be optional before the deadline and mandatory after that deadline. For 'freeze after' it shows that the
        answer will be allowed before the deadline and frozen after that deadline
    :param question_required: Can be any of 'none', 'require ', 'after deadline', or 'freeze after'.
        Defined in the ``TalkQuestionRequired`` class.
        'required' answering this question will always be required.
        'optional' means that it will never be mandatory.
        'after deadline' the answer will be optional before the deadline and mandatory after the deadline.
    :param freeze_after: Can be a datetime field or null.
        For 'freeze after' the answer will be allowed before the deadline and frozen after the deadline.
    :param position: Position in the question order in this event.
    """

    OTHER_OPTION_TYPES = (TalkQuestionVariant.CHOICES, TalkQuestionVariant.MULTIPLE)

    event = models.ForeignKey(to='Event', on_delete=models.PROTECT, related_name='talkquestions')
    variant = models.CharField(
        max_length=TalkQuestionVariant.get_max_length(),
        choices=TalkQuestionVariant.get_choices(),
        default=TalkQuestionVariant.STRING,
    )
    allow_other = models.BooleanField(default=False, verbose_name=_('Add an “Other” option'))
    other_label = I18nCharField(max_length=255, blank=True, verbose_name=_('Custom “Other” label'))
    target = models.CharField(
        max_length=TalkQuestionTarget.get_max_length(),
        choices=TalkQuestionTarget.get_choices(),
        default=TalkQuestionTarget.SUBMISSION,
        verbose_name=_('Field type'),
        help_text=_('Do you require an answer from every speaker or for every session?'),
    )
    deadline = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name=_('Deadline'),
        help_text=_('Set a deadline to make this field required after the given date.'),
    )
    freeze_after = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name=_('freeze after'),
        help_text=_('Set a deadline to stop changes to responses after the given date.'),
    )
    question_required = models.CharField(
        max_length=TalkQuestionRequired.get_max_length(),
        choices=TalkQuestionRequired.get_choices(),
        default=TalkQuestionRequired.OPTIONAL,
        verbose_name=_('Field required'),
    )
    tracks = models.ManyToManyField(
        to='Track',
        related_name='questions',
        help_text=_('You can limit this field to some tracks. Leave empty to apply to all tracks.'),
        verbose_name=_('Tracks'),
        blank=True,
    )
    submission_types = models.ManyToManyField(
        to='SubmissionType',
        related_name='questions',
        help_text=_('You can limit this field to some session types. Leave empty to apply to all session types.'),
        verbose_name=_('Session Types'),
        blank=True,
    )
    question = I18nCharField(max_length=800, verbose_name=_('Custom question'))
    help_text = I18nCharField(
        null=True,
        blank=True,
        max_length=800,
        verbose_name=_('help text'),
        help_text=_('Will appear just like this text below the custom input field.') + ' ' + phrases.base.use_markdown,
    )
    default_answer = models.TextField(null=True, blank=True, verbose_name=_('default answer'))
    position = models.IntegerField(default=0)
    active = models.BooleanField(
        default=True,
        verbose_name=_('active'),
        help_text=_('Inactive fields will no longer be shown.'),
    )
    contains_personal_data = models.BooleanField(
        default=False,
        verbose_name=_('Responses contain personal data'),
        help_text=_('If a user deletes their account, responses containing personal data will be removed, too.'),
    )
    min_length = models.PositiveIntegerField(
        null=True,
        blank=True,
        verbose_name=_('Minimum text length'),
        help_text=_('Minimum allowed text in characters or words (set in CfP settings).'),
    )
    max_length = models.PositiveIntegerField(
        null=True,
        blank=True,
        verbose_name=_('Maximum text length'),
        help_text=_('Maximum allowed text length in characters or words (set in CfP settings).'),
    )
    min_number = models.DecimalField(
        decimal_places=6,
        max_digits=16,
        null=True,
        blank=True,
        verbose_name=_('Minimum value'),
    )
    max_number = models.DecimalField(
        decimal_places=6,
        max_digits=16,
        null=True,
        blank=True,
        verbose_name=_('Maximum value'),
    )
    min_date = models.DateField(
        null=True,
        blank=True,
        verbose_name=_('Minimum value'),
    )
    max_date = models.DateField(
        null=True,
        blank=True,
        verbose_name=_('Maximum value'),
    )
    min_datetime = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name=_('Minimum value'),
    )
    max_datetime = models.DateTimeField(null=True, blank=True, verbose_name=_('Maximum value'))
    is_public = models.BooleanField(
        default=False,
        verbose_name=_('Publish answers'),
        help_text=_(
            'Responses will be shown on session or speaker pages as appropriate. '
            'Please note that you cannot make a field public after the first answers have been given, '
            'to allow speakers explicit consent before publishing information.'
        ),
    )
    is_imported = models.BooleanField(
        default=False,
        verbose_name=_('Imported field'),
        help_text=_('Imported fields are managed automatically and hidden from normal form configuration.'),
    )
    import_key = models.CharField(
        max_length=100,
        null=True,
        blank=True,
        db_index=True,
        verbose_name=_('Import key'),
    )
    is_visible_to_reviewers = models.BooleanField(
        default=True,
        verbose_name=_('Show answers to reviewers'),
        help_text=_(
            'Should responses to this field be shown to reviewers? This is helpful if you want to collect '
            'personal information, but use anonymous reviews.'
        ),
    )
    dependency_question = models.ForeignKey(
        'TalkQuestion',
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='dependent_questions',
        verbose_name=_('Custom field dependency'),
        help_text=_('This field will only be shown if the selected field has one of the specified values.'),
    )
    dependency_values = MultiStringField(
        default=list,
        verbose_name=_('Dependency values'),
    )
    objects = ScopedManager(event='event', _manager_class=TalkQuestionManager)
    all_objects = ScopedManager(event='event', _manager_class=AllTalkQuestionManager)

    log_prefix = 'eventyay.question'

    class Meta:
        ordering = ('position', 'id')
        rules_permissions = QUESTION_PERMISSIONS
        constraints = [
            models.UniqueConstraint(
                fields=('event', 'target', 'import_key'),
                condition=models.Q(import_key__isnull=False) & ~models.Q(import_key=''),
                name='unique_import_question_per_event_target',
            )
        ]

    @property
    def log_parent(self):
        return self.event

    @cached_property
    def required(self):
        _now = now()
        # TalkQuestion should become optional in order to be frozen
        if self.read_only:
            return False
        if self.question_required == TalkQuestionRequired.REQUIRED:
            return True
        if self.question_required == TalkQuestionRequired.AFTER_DEADLINE:
            return self.deadline <= _now
        return False

    @property
    def read_only(self):
        return self.freeze_after and (self.freeze_after <= now())

    class urls(EventUrls):
        """URL patterns for question views."""

        base = '{self.event.cfp.urls.questions}{self.pk}/'
        edit = '{base}edit/'
        delete = '{base}delete/'
        toggle = '{self.event.cfp.urls.questions}{self.pk}/toggle/'

    def __str__(self):
        return str(self.question)

    @staticmethod
    def get_order_queryset(event):
        return event.questions(manager='all_objects').all()

    def missing_answers(self, filter_speakers=None, filter_talks=None) -> int:
        """Returns how many answers are still missing for this question.

        :param filter_speakers: Apply only to these speakers (queryset or iterable).
        :param filter_talks: Apply only to these talks (queryset or iterable).
        """
        from eventyay.base.models import SubmissionStates, User

        if self.target == TalkQuestionTarget.SUBMISSION:
            if filter_talks is None:
                submissions = self.event.submissions.all()
            else:
                submissions = self.event.submissions.filter(pk__in=_as_pk_lookup(filter_talks))
            submissions = submissions.filter(state__in=SubmissionStates.valid_submission_states)
            if self.tracks.exists():
                submissions = submissions.filter(track__in=self.tracks.all())
            if self.submission_types.exists():
                submissions = submissions.filter(submission_type__in=self.submission_types.all())
            answered = self.answers.filter(submission__in=submissions).order_by().values('submission').distinct().count()
            return max(submissions.count() - answered, 0)

        if self.target == TalkQuestionTarget.SPEAKER:
            speaker_filter = models.Q(
                submissions__event_id=self.event_id,
                submissions__state__in=SubmissionStates.valid_submission_states,
            )
            # Kept in the same Q so track and type apply to the same submission.
            if self.tracks.exists():
                speaker_filter &= models.Q(submissions__track__in=self.tracks.all())
            if self.submission_types.exists():
                speaker_filter &= models.Q(submissions__submission_type__in=self.submission_types.all())
            if filter_speakers is not None:
                speaker_filter &= models.Q(pk__in=_as_pk_lookup(filter_speakers))
            speakers = User.objects.filter(speaker_filter).distinct()
            answered = self.answers.filter(person__in=speakers).order_by().values('person').distinct().count()
            return max(speakers.count() - answered, 0)

        return 0


class AnswerOption(PretalxModel):
    """Provides the possible answers for.

    :class:`~pretalx.submission.models.question.TalkQuestion` objects of variant
    'choice' or 'multiple_choice'.
    """

    question = models.ForeignKey(to='TalkQuestion', on_delete=models.PROTECT, related_name='options')
    answer = I18nCharField(verbose_name=_('Response'))
    position = models.IntegerField(default=0)

    objects = ScopedManager(event='question__event')
    log_prefix = 'eventyay.question.option'

    class Meta:
        ordering = ('position', 'id')
        rules_permissions = QUESTION_PERMISSIONS

    @cached_property
    def event(self):
        return self.question.event

    @property
    def log_parent(self):
        return self.question

    def __str__(self):
        """Used in choice forms."""
        return str(self.answer)


class Answer(PretalxModel):
    """Answers are connected to a.

    :class:`~pretalx.submission.models.question.TalkQuestion`, and, depending on
    type, a :class:`~pretalx.person.models.user.User`, a
    :class:`~pretalx.submission.models.submission.Submission`, or a
    :class:`~pretalx.submission.models.review.Review`.
    """

    question = models.ForeignKey(to='TalkQuestion', on_delete=models.PROTECT, related_name='answers')
    submission = models.ForeignKey(
        to='Submission',
        on_delete=models.PROTECT,
        related_name='answers',
        null=True,
        blank=True,
    )
    person = models.ForeignKey(
        to='User',
        on_delete=models.PROTECT,
        related_name='answers',
        null=True,
        blank=True,
    )
    review = models.ForeignKey(
        to='Review',
        on_delete=models.PROTECT,
        related_name='answers',
        null=True,
        blank=True,
    )
    answer = models.TextField()
    other_answer = models.CharField(max_length=1000, blank=True)
    answer_file = models.FileField(upload_to=answer_file_path, null=True, blank=True)
    options = models.ManyToManyField(to='AnswerOption', related_name='answers')

    objects = ScopedManager(event='question__event')

    @cached_property
    def speaker_profile(self):
        if not self.person_id:
            return None
            
        with scope(event=self.question.event):
            for profile in self.person.profiles.all():
                if profile.event_id == self.question.event_id:
                    return profile
            return None

    class Meta:
        rules_permissions = {
            # Getting the answer API right is even trickier than getting the
            # question API right. TalkQuestions and options follow the same logic:
            # if you can see or change the question, the same goes for the option.
            # Not so with answers: Not all answers to public questions are public,
            # for example, and answers to reviewer questions are visible to people
            # depending on both their role and the current review phase.
            # To escape this complexity, we restrict the entire endpoint to people
            # with "change_event_settings" permissions for now, and tackle this
            # properly if there is demand and a) funding or b) contributions.
            'api': can_change_event_settings & orga_can_change_submissions
        }

    @cached_property
    def event(self):
        return self.question.event

    @property
    def log_parent(self):
        return self.event

    def __str__(self):
        """Help when debugging."""
        return f'Answer(question={self.question.question}, answer={self.answer})'

    def remove(self, person=None, force=False):
        """Deletes an answer."""
        for option in self.options.all():
            option.answers.remove(self)
        self.delete()

    remove.alters_data = True

    @cached_property
    def boolean_answer(self):
        if self.answer == 'True':
            return True
        if self.answer == 'False':
            return False

    @property
    def answer_file_name(self):
        """The uploaded file's name, without the internal storage path."""
        if not self.answer_file:
            return ''
        return Path(self.answer_file.name).name

    @property
    def answer_file_is_image(self):
        """Whether the upload can be displayed inline with an ``<img>`` tag."""
        if not self.answer_file:
            return False
        return Path(self.answer_file.name).suffix.lower() in ALLOWED_IMAGE_EXTENSIONS

    @property
    def answer_date(self):
        """A date question's answer as a ``date``, or ``None`` if it does not parse."""
        with suppress(ValueError):
            return parse_date(self.answer or '')
        return None

    @property
    def answer_datetime(self):
        """A date and time question's answer as a ``datetime``, or ``None`` if it does not parse."""
        with suppress(ValueError):
            return parse_datetime(self.answer or '')
        return None

    @property
    def answer_string(self):
        if self.question.variant in ('number', 'string', 'text', 'url', 'video', 'tel'):
            return self.answer or ''
        if self.question.variant == 'boolean':
            if self.boolean_answer is True:
                return _('Yes')
            if self.boolean_answer is False:
                return _('No')
            return ''
        if self.question.variant == 'file':
            return self.answer_file.url if self.answer_file else ''
        if self.question.variant in ('choices', 'multiple_choice', 'select'):
            labels = [str(option.answer) for option in self.options.all()]
            if self.other_answer:
                labels.append(self.other_answer)
            return ', '.join(labels)
        if self.question.variant == TalkQuestionVariant.COUNTRY:
            return get_country_name(self.answer) or self.answer or ''
        if self.question.variant in (TalkQuestionVariant.DATE, TalkQuestionVariant.DATETIME):
            if not self.answer:
                return ''
            try:
                value = dateutil.parser.parse(self.answer)
                if self.question.variant == TalkQuestionVariant.DATE:
                    return date_format(value, 'SHORT_DATE_FORMAT')
                if value.tzinfo:
                    value = value.astimezone(self.event.tz)
                return date_format(value, 'SHORT_DATETIME_FORMAT')
            except (ValueError, OverflowError):
                return self.answer

    @property
    def stored_options_text(self):
        """Return stored predefined option labels separate from ``other_answer``."""
        stored = self.answer or ''
        if not self.other_answer:
            return stored
        if not stored:
            return ', '.join(str(option.answer) for option in self.options.all())
        if stored == self.other_answer:
            return ''
        suffix = f', {self.other_answer}'
        if stored.endswith(suffix):
            return stored[: -len(suffix)]
        return stored

    @property
    def is_answered(self):
        return bool(self.answer_string)

    def log_action(self, *args, content_object=None, **kwargs):
        if not content_object:
            if self.question.target == TalkQuestionTarget.SPEAKER:
                content_object = self.person
            elif self.question.target == TalkQuestionTarget.SUBMISSION:
                content_object = self.submission
            elif self.question.target == TalkQuestionTarget.REVIEWER:
                content_object = self.review
        return super().log_action(*args, content_object=content_object, **kwargs)
