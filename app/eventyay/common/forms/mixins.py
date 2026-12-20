import json
import logging
from datetime import timedelta
from functools import partial
from html.parser import HTMLParser

import dateutil.parser
from django import forms
from django.core.exceptions import ValidationError
from django.utils import timezone

from django.core.files import File
from django.core.files.storage import default_storage
from django.core.files.uploadedfile import UploadedFile
from django.db.models import Q
from django.utils.crypto import get_random_string
from django.utils.translation import gettext_lazy as _
from django_countries.fields import Country, CountryField
from hierarkey.forms import HierarkeyForm
from i18nfield.forms import I18nFormField

from eventyay.common.forms.fields import ExtensionFileField
from eventyay.common.forms.other_choice import (
    OtherChoice,
    apply_other_choice_to_answer,
    clear_hidden_other_error,
    with_other_choice,
)
from eventyay.helpers.image_optimize import optimize_question_image
from eventyay.common.forms.validators import (
    MaxDateTimeValidator,
    MaxDateValidator,
    MinDateTimeValidator,
    MinDateValidator,
)
from eventyay.common.forms.widgets import AnswerFileInput, HtmlDateInput, HtmlDateTimeInput
from eventyay.common.text.phrases import phrases
from eventyay.common.utils.language import localize_event_text
from phonenumber_field.formfields import PhoneNumberField
from phonenumber_field.phonenumber import PhoneNumber
from phonenumbers import NumberParseException
from phonenumbers.data import _COUNTRY_CODE_TO_REGION_CODE
from eventyay.base.forms.questions import WrappedPhoneNumberPrefixWidget, guess_country
from eventyay.base.i18n import get_babel_locale, language
from eventyay.common.session_video import exclude_session_video_from_cfp_questions
from eventyay.common.video_embed import get_video_embed_info, parse_video_urls
from eventyay.helpers.countries import CachedCountries
from eventyay.helpers.escapejson import escapejson_attr
from eventyay.base.models import TalkQuestion, TalkQuestionTarget, TalkQuestionVariant
from eventyay.base.models.cfp import BUILTIN_FIELD_KEYS, normalize_field_order, default_fields

logger = logging.getLogger(__name__)

# Tags that separate words in Tiptap HTML. Inline tags (strong, em, u, a) do not,
# so a partly bold word still counts once. Mirrored in common/js/wordCounter.js.
BLOCK_BREAK_TAGS = frozenset(
    {
        'blockquote', 'div', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'hr',
        'li', 'ol', 'p', 'pre', 'table', 'td', 'th', 'title', 'tr', 'ul',
    }
)
WORD_BREAK_TAGS = BLOCK_BREAK_TAGS | {'br'}


class _VisibleTextParser(HTMLParser):
    def __init__(self, *, preserve_breaks=False):
        super().__init__(convert_charrefs=True)
        self.preserve_breaks = preserve_breaks
        self.parts = []
        self.needs_break = False
        self.open_blocks = []

    def _emit_empty_block_break(self):
        if self.parts:
            if self.needs_break or not self.parts[-1].endswith('\n'):
                self.parts.append('\n')
            self.needs_break = True

    def handle_starttag(self, tag, attrs):
        if self.preserve_breaks:
            if tag == 'br':
                if self.open_blocks:
                    self.open_blocks[-1][1] = True
                if self.needs_break and self.parts:
                    self.parts.append('\n')
                    self.needs_break = False
                self.parts.append('\n')
            elif tag in BLOCK_BREAK_TAGS:
                # HTML5 implicitly closes an open <p> when a flow block tag starts,
                # but <title> is metadata content and leaves <p> open.
                if tag != 'title' and self.open_blocks and self.open_blocks[-1][0] == 'p':
                    self.handle_endtag('p')
                if self.open_blocks:
                    self.open_blocks[-1][1] = True
                if tag == 'hr':
                    self._emit_empty_block_break()
                else:
                    self.open_blocks.append([tag, False])
                    if self.parts and not self.parts[-1].endswith('\n'):
                        self.needs_break = True
        elif tag in WORD_BREAK_TAGS:
            self.parts.append(' ')

    def handle_endtag(self, tag):
        if self.preserve_breaks:
            if tag == 'hr':
                return
            if tag in BLOCK_BREAK_TAGS:
                if tag == 'p' and (not self.open_blocks or self.open_blocks[-1][0] != 'p'):
                    # HTML5 parses an unmatched </p> as an empty <p></p>.
                    self._emit_empty_block_break()
                    return
                has_content = self.open_blocks.pop()[1] if self.open_blocks else True
                if not has_content:
                    if self.parts:
                        if self.needs_break:
                            self.parts.append('\n')
                        self.needs_break = True
                elif self.parts and not self.parts[-1].endswith('\n'):
                    self.needs_break = True
        elif tag in WORD_BREAK_TAGS:
            self.parts.append(' ')

    def handle_data(self, data):
        if self.preserve_breaks:
            if data and self.open_blocks:
                self.open_blocks[-1][1] = True
            if self.needs_break and self.parts:
                self.parts.append('\n')
                self.needs_break = False
            data = data.replace('\r\n', '\n')
        self.parts.append(data)


def count_words(value, is_html=False):
    """Count the words a speaker sees in ``value``.

    Rich text fields arrive as Tiptap HTML, so markup must not change the
    count. ``common/js/wordCounter.js`` applies the same rule in the browser.
    """
    text = value or ''
    if is_html:
        parser = _VisibleTextParser()
        parser.feed(text)
        parser.close()
        text = ''.join(parser.parts)
    return len(text.split())


def count_chars(value, is_html=False):
    """Count the visible characters (Unicode code points) in ``value``.

    Normalizes CRLF to LF and strips surrounding whitespace to match Django
    CharField validation; for rich text HTML, extracts visible text with
    meaningful block boundaries and ``<br>`` counted as one newline.
    Mirrored in ``common/js/wordCounter.js``.
    """
    text = (value or '').strip()
    if is_html:
        parser = _VisibleTextParser(preserve_breaks=True)
        parser.feed(text)
        parser.close()
        text = ''.join(parser.parts)
        if not text.strip():
            return 0
        return len(text)
    return len(text.replace('\r\n', '\n'))


COUNTER_TEXTS = {
    ('chars', True, True): _('{count} / {max_length} characters (minimum {min_length})'),
    ('chars', False, True): _('{count} / {max_length} characters'),
    ('chars', True, False): _('Character count: {count} (minimum {min_length})'),
    ('words', True, True): _('{count} / {max_length} words (minimum {min_length})'),
    ('words', False, True): _('{count} / {max_length} words'),
    ('words', True, False): _('Word count: {count} (minimum {min_length})'),
}


def add_word_counter_attrs(widget, min_length, max_length, count_in='words'):
    """Expose a character or word limit to ``common/js/wordCounter.js``.

    The counter text is translated here so the script only has to fill in
    ``{count}``.
    """
    if not min_length and not max_length:
        return
    text = COUNTER_TEXTS[(count_in, bool(min_length), bool(max_length))]
    widget.attrs['data-word-counter-unit'] = count_in
    if max_length:
        widget.attrs['data-word-counter-max'] = max_length
    if min_length:
        widget.attrs['data-word-counter-min'] = min_length
    widget.attrs['data-word-counter-text'] = str(text).format(
        count='{count}', min_length=min_length, max_length=max_length
    )


class EventLocalizedModelChoiceField(forms.ModelChoiceField):
    def label_from_instance(self, obj):
        return localize_event_text(getattr(obj, 'answer', obj))


class EventLocalizedModelMultipleChoiceField(forms.ModelMultipleChoiceField):
    def label_from_instance(self, obj):
        return localize_event_text(getattr(obj, 'answer', obj))


class ReadOnlyFlag:
    def __init__(self, *args, read_only=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.read_only = read_only
        if read_only:
            for field in self.fields.values():
                field.disabled = True

    def clean(self):
        if self.read_only:
            raise forms.ValidationError(_('You are trying to change read-only data.'))
        return super().clean()


class PublicContent:
    public_fields = []

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        event = getattr(self, 'event', None)
        if event and not event.get_feature_flag('show_schedule'):
            return
        for field_name in self.Meta.public_fields:
            if event and hasattr(event, 'cfp') and not event.cfp.is_field_public(field_name):
                continue
            field = self.fields.get(field_name)
            if field:
                if not getattr(field, 'original_help_text', None):
                    field.original_help_text = field.help_text or ''
                field.added_help_text = getattr(field, 'added_help_text', '') + str(phrases.base.public_content)
                field.help_text = ' '.join(
                    str(part) for part in (field.original_help_text, field.added_help_text) if part
                )


class RequestRequire:
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        _cfp = getattr(self.event, 'cfp', None) if hasattr(self.event, 'cfp') else None
        _cfp_settings = _cfp.settings if _cfp else {}
        _cfp_fields = _cfp.fields if _cfp else default_fields()
        count_length_in = _cfp_settings.get('count_length_in', 'chars')
        for key in self.Meta.request_require:
            visibility = _cfp_fields.get(key, default_fields()[key])['visibility']
            if visibility == 'do_not_ask':
                self.fields.pop(key, None)
            elif field := self.fields.get(key):
                field.required = visibility == 'required'
                min_value = _cfp_fields.get(key, {}).get('min_length')
                max_value = _cfp_fields.get(key, {}).get('max_length')
                if min_value or max_value:
                    # Tiptap mounts on this attribute and submits the field as HTML.
                    is_html = 'data-tiptap-profile' in field.widget.attrs
                    add_word_counter_attrs(field.widget, min_value, max_value, count_in=count_length_in)
                    field.validators.append(
                        partial(
                            self.validate_field_length,
                            min_length=min_value,
                            max_length=max_value,
                            count_in=count_length_in,
                            is_html=is_html,
                            required=field.required,
                        )
                    )
                    field.original_help_text = getattr(field, 'original_help_text', '')
                    field.added_help_text = self.get_help_text(
                        '',
                        min_value,
                        max_value,
                        count_length_in,
                    )
                    field.help_text = field.original_help_text + ' ' + field.added_help_text

    @staticmethod
    def get_help_text(text, min_length, max_length, count_in='chars'):
        if not min_length and not max_length:
            return text
        if text:
            text = str(text) + ' '
        else:
            text = ''
        texts = {
            'minmaxwords': _('Please write between {min_length} and {max_length} words.'),
            'minmaxchars': _('Please write between {min_length} and {max_length} characters.'),
            'minwords': _('Please write at least {min_length} words.'),
            'minchars': _('Please write at least {min_length} characters.'),
            'maxwords': _('Please write at most {max_length} words.'),
            'maxchars': _('Please write at most {max_length} characters.'),
        }
        length = ('min' if min_length else '') + ('max' if max_length else '')
        message = texts[length + count_in].format(min_length=min_length, max_length=max_length)
        return (text + str(message)).strip()

    @staticmethod
    def validate_field_length(value, min_length, max_length, count_in, is_html=False, required=True):
        """Raise a ValidationError when ``value`` is outside the configured length."""
        if count_in == 'chars':
            length = count_chars(value, is_html=is_html)
        else:
            length = count_words(value, is_html=is_html)
        if not required and length == 0:
            return
        if (min_length and min_length > length) or (max_length and max_length < length):
            error_message = RequestRequire.get_help_text('', min_length, max_length, count_in)
            errors = {
                'chars': _('You wrote {count} characters.'),
                'words': _('You wrote {count} words.'),
            }
            error_message += ' ' + str(errors[count_in]).format(count=length)
            raise forms.ValidationError(error_message)


class QuestionFieldsMixin:
    @staticmethod
    def _resolve_single_choice_initial(initial_object, choices, default_answer):
        """Return a valid AnswerOption initial, ignoring removed options."""
        if initial_object:
            return initial_object.options.filter(pk__in=choices.values_list('pk', flat=True)).first()
        if default_answer:
            return choices.filter(answer=default_answer).first()
        return None

    @staticmethod
    def _resolve_multiple_choice_initial(initial_object, choices, default_answer):
        """Return initial values for checkboxes, ignoring removed options.

        Returns a list of valid AnswerOption instances for saved answers.
        For unsaved answers, ``default_answer`` is passed through unchanged, since
        it is configured by question settings and consumed directly by form fields.
        """
        if initial_object:
            return list(initial_object.options.filter(pk__in=choices.values_list('pk', flat=True)))
        if default_answer:
            return default_answer
        return []

    def get_question_queryset(self, target, event):
        qs = TalkQuestion.all_objects.filter(
            event=event,
            active=True,
            is_imported=False,
            target=target,
        )
        return exclude_session_video_from_cfp_questions(qs).order_by('position')

    def inject_questions_into_fields(
        self,
        target,
        event,
        submission=None,
        speaker=None,
        review=None,
        track=None,
        submission_type=None,
        allowed_tracks=None,
        allowed_submission_types=None,
        readonly=False,
        for_reviewers=False,
    ):
        """
        Injects custom question fields into the form, filtered by track/type and pre-filled with answers.

        Args:
            target (str): TalkQuestionTarget (SUBMISSION/SPEAKER/REVIEWER).
            event (Event): Event context.
            submission, speaker, review: Answer contexts.
            track, submission_type: Visibility filters.
            readonly (bool): If True, fields are disabled.
            for_reviewers (bool): If True, only fetch questions visible to reviewers.
        """
        questions = self.get_question_queryset(target, event)
        if for_reviewers:
            questions = questions.filter(is_visible_to_reviewers=True)
        # Apply filters based on submission context. A single selected track or
        # session type wins. Otherwise an access code's allowed set still drops
        # questions that only apply to a track or type the code does not allow.
        if track:
            questions = questions.filter(Q(tracks__in=[track]) | Q(tracks__isnull=True))
        elif allowed_tracks is not None:
            questions = questions.filter(Q(tracks__in=allowed_tracks) | Q(tracks__isnull=True))
        if submission_type:
            questions = questions.filter(Q(submission_types__in=[submission_type]) | Q(submission_types__isnull=True))
        elif allowed_submission_types is not None:
            questions = questions.filter(
                Q(submission_types__in=allowed_submission_types) | Q(submission_types__isnull=True)
            )

        # Pre-fetch existing answers
        target_object = None
        if target == TalkQuestionTarget.SUBMISSION:
            target_object = submission
        elif target == TalkQuestionTarget.SPEAKER:
            target_object = speaker
        elif target == TalkQuestionTarget.REVIEWER:
            target_object = review

        answers_by_question = {}
        if target_object:
            # Build a lookup dict to avoid scanning all answers for each question
            for answer in target_object.answers.all():
                # Preserve the first answer per question to match previous behavior
                answers_by_question.setdefault(answer.question_id, answer)

        for question in questions.prefetch_related('options'):
            initial_object = None
            initial = question.default_answer

            if target_object:
                answer = answers_by_question.get(question.id)
                if answer:
                    initial_object = answer
                    initial = answer.answer_file if question.variant == TalkQuestionVariant.FILE else answer.answer

            field = self.get_field(
                question=question,
                initial=initial,
                initial_object=initial_object,
                readonly=readonly,
            )
            if field is None:
                continue
            field.question = question
            field.answer = initial_object

            if question.dependency_question_id:
                field.widget.attrs['data-question-dependency'] = question.dependency_question_id
                field.widget.attrs['data-question-dependency-values'] = escapejson_attr(json.dumps(question.dependency_values))
                if question.variant != TalkQuestionVariant.MULTIPLE:
                    field.widget.attrs['required'] = question.required
                    field._required = question.required
                field.required = False

            field_name = f'question_{question.pk}'
            if field_name not in self.fields:
                self.fields[field_name] = field

    def get_field(self, *, question, initial, initial_object, readonly):
        from eventyay.base.models import TalkQuestionVariant
        from eventyay.base.templatetags.rich_text import rich_text

        read_only = readonly or question.read_only
        label_text = localize_event_text(question.question)
        original_help_text = localize_event_text(question.help_text)
        help_text = rich_text(original_help_text or '')[len('<p>') : -len('</p>')]
        if question.is_public and self.event.get_feature_flag('show_schedule'):
            help_text += ' ' + str(phrases.base.public_content)
        count_length_in = getattr(getattr(self.event, 'cfp', None), 'settings', {}).get('count_length_in', 'chars')
        if question.variant == TalkQuestionVariant.BOOLEAN:
            # For some reason, django-bootstrap4 does not set the required attribute
            # itself.
            widget = (
                forms.CheckboxInput(attrs={'required': 'required', 'placeholder': ''})
                if question.required
                else forms.CheckboxInput()
            )

            field = forms.BooleanField(
                disabled=read_only,
                help_text=help_text,
                label=label_text,
                required=question.required,
                widget=widget,
                initial=((initial == 'True') if initial else bool(question.default_answer)),
            )
            field.original_help_text = original_help_text
            return field
        if question.variant == TalkQuestionVariant.NUMBER:
            field = forms.DecimalField(
                disabled=read_only,
                help_text=help_text,
                label=label_text,
                required=question.required,
                min_value=question.min_number,
                max_value=question.max_number,
                initial=initial,
            )
            field.original_help_text = original_help_text
            field.widget.attrs['placeholder'] = ''  # XSS
            return field
        if question.variant == TalkQuestionVariant.STRING:
            field = forms.CharField(
                disabled=read_only,
                help_text=RequestRequire.get_help_text(
                    help_text,
                    question.min_length,
                    question.max_length,
                    count_length_in,
                ),
                label=label_text,
                required=question.required,
                initial=initial,
            )
            field.original_help_text = original_help_text
            field.widget.attrs['placeholder'] = ''  # XSS
            add_word_counter_attrs(
                field.widget, question.min_length, question.max_length, count_in=count_length_in
            )
            field.validators.append(
                partial(
                    RequestRequire.validate_field_length,
                    min_length=question.min_length,
                    max_length=question.max_length,
                    count_in=count_length_in,
                    required=field.required,
                )
            )
            return field
        if question.variant == TalkQuestionVariant.URL:
            field = forms.URLField(
                label=label_text,
                required=question.required,
                disabled=read_only,
                help_text=original_help_text,
                initial=initial,
            )
            field.original_help_text = original_help_text
            field.widget.attrs['placeholder'] = ''  # XSS
            return field
        if question.variant == TalkQuestionVariant.PHONE_NUMBER:

            with language(get_babel_locale()):
                default_country = guess_country(self.event)
                default_prefix = None
                if default_country:
                    for prefix, values in _COUNTRY_CODE_TO_REGION_CODE.items():
                        if str(default_country) in values:
                            default_prefix = prefix
                            break
                try:
                    initial_val = PhoneNumber().from_string(initial) if initial else (f'+{default_prefix}.' if default_prefix else None)
                except NumberParseException:
                    initial_val = None
                
                field = PhoneNumberField(
                    label=label_text,
                    required=question.required,
                    disabled=read_only,
                    help_text=original_help_text,
                    initial=initial_val,
                    widget=WrappedPhoneNumberPrefixWidget(),
                )
                field.original_help_text = original_help_text
                return field
        if question.variant == TalkQuestionVariant.VIDEO:
            video_help = original_help_text or _(
                'Paste YouTube, Vimeo, or Wikimedia Commons URLs, one per line. '
                'Publish this field to embed the videos on the public session page.'
            )

            def validate_video_urls(value):
                urls = parse_video_urls(value)
                if value and str(value).strip() and not urls:
                    raise ValidationError(
                        _('Please enter valid YouTube, Vimeo, or Wikimedia Commons URLs, one per line.')
                    )
                for url in urls:
                    if get_video_embed_info(url) is None:
                        raise ValidationError(
                            _('Please enter valid YouTube, Vimeo, or Wikimedia Commons URLs, one per line.')
                        )

            field = forms.CharField(
                label=label_text,
                required=question.required,
                disabled=read_only,
                help_text=video_help,
                initial=initial,
                widget=forms.Textarea(attrs={'rows': 3}),
                validators=[validate_video_urls],
            )
            field.original_help_text = original_help_text
            field.widget.attrs['placeholder'] = (
                'https://www.youtube.com/watch?v=…\nhttps://vimeo.com/…\nhttps://commons.wikimedia.org/wiki/File:…'
            )
            return field
        if question.variant == TalkQuestionVariant.TEXT:
            field = forms.CharField(
                label=label_text,
                required=question.required,
                widget=forms.Textarea,
                disabled=read_only,
                help_text=RequestRequire.get_help_text(
                    help_text,
                    question.min_length,
                    question.max_length,
                    count_length_in,
                ),
                initial=initial,
            )
            field.validators.append(
                partial(
                    RequestRequire.validate_field_length,
                    min_length=question.min_length,
                    max_length=question.max_length,
                    count_in=count_length_in,
                    required=field.required,
                )
            )
            field.original_help_text = original_help_text
            field.widget.attrs['placeholder'] = ''  # XSS
            add_word_counter_attrs(
                field.widget, question.min_length, question.max_length, count_in=count_length_in
            )
            return field
        if question.variant == TalkQuestionVariant.FILE:
            field = ExtensionFileField(
                label=label_text,
                required=question.required,
                disabled=read_only,
                help_text=help_text,
                initial=initial,
                widget=AnswerFileInput(attrs={'alt': label_text}),
                extensions={
                    '.png': ['image/png', '.png'],
                    '.jpg': ['image/jpeg', '.jpg'],
                    '.gif': ['image/gif', '.gif'],
                    '.jpeg': ['image/jpeg', '.jpeg'],
                    '.webp': ['image/webp', '.webp'],
                    '.svg': ['image/svg+xml', '.svg'],
                    '.bmp': ['image/bmp', '.bmp'],
                    '.tif': ['image/tiff', '.tif'],
                    '.tiff': ['image/tiff', '.tiff'],
                    '.pdf': [
                        'application/pdf',
                        'application/x-pdf',
                        'application/acrobat',
                        'applications/vnd.pdf',
                        '.pdf',
                    ],
                    '.txt': ['text/plain'],
                    '.docx': [
                        'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
                        'application/msword',
                        '.docx',
                    ],
                    'doc': ['.doc'],
                    'rtf': ['application/rtf'],
                    '.pptx': [
                        'application/vnd.openxmlformats-officedocument.presentationml.presentation',
                        'application/vnd.ms-powerpoint',
                        '.pptx',
                    ],
                    '.ppt': ['.ppt'],
                    '.xlsx': [
                        'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
                        'application/vnd.ms-excel',
                        '.xlsx',
                    ],
                    '.xls': ['.xls'],
                },
            )
            field.original_help_text = original_help_text
            field.widget.attrs['placeholder'] = ''  # XSS
            return field
        if question.variant == TalkQuestionVariant.CHOICES:
            choices = question.options.all()
            initial_value = self._resolve_single_choice_initial(
                initial_object, choices, question.default_answer
            )
            field = EventLocalizedModelChoiceField(
                queryset=choices,
                label=label_text,
                required=question.required,
                empty_label=None if question.required else _('— No selection —'),
                # Django 6 clears empty_label for RadioSelect unless blank=True.
                blank=not question.required,
                initial=initial_value,
                disabled=read_only,
                help_text=help_text,
                widget=forms.RadioSelect,
            )
            field.original_help_text = original_help_text
            return with_other_choice(field, question, initial_object)
        if question.variant == TalkQuestionVariant.SELECT:
            choices = question.options.all()
            initial_value = self._resolve_single_choice_initial(
                initial_object, choices, question.default_answer
            )
            field = EventLocalizedModelChoiceField(
                queryset=choices,
                label=label_text,
                required=question.required,
                empty_label=(
                    None
                    if question.required and initial_value is not None
                    else _('— No selection —')
                ),
                initial=initial_value,
                disabled=read_only,
                help_text=help_text,
                widget=forms.Select(attrs={'class': 'enhanced'}),
            )
            field.original_help_text = original_help_text
            field.widget.attrs['placeholder'] = ''  # XSS
            return field
        if question.variant == TalkQuestionVariant.MULTIPLE:
            choices = question.options.all()
            field = EventLocalizedModelMultipleChoiceField(
                queryset=choices,
                label=label_text,
                required=question.required,
                widget=(
                    forms.CheckboxSelectMultiple
                    if question.allow_other or (initial_object and initial_object.other_answer) or len(choices) < 8
                    else forms.SelectMultiple(attrs={'class': 'enhanced'})
                ),
                initial=self._resolve_multiple_choice_initial(
                    initial_object, choices, question.default_answer
                ),
                disabled=read_only,
                help_text=help_text,
            )
            field.original_help_text = original_help_text
            field.widget.attrs['placeholder'] = ''  # XSS
            return with_other_choice(field, question, initial_object)
        if question.variant == TalkQuestionVariant.DATE:
            attrs = {}
            if question.min_date:
                attrs['data-date-start-date'] = question.min_date.isoformat()
            if question.max_date:
                attrs['data-date-end-date'] = question.max_date.isoformat()
            field = forms.DateField(
                label=label_text,
                required=question.required,
                disabled=read_only,
                help_text=help_text,
                initial=dateutil.parser.parse(initial).date() if initial else None,
                widget=HtmlDateInput(attrs=attrs),
            )
            field.original_help_text = original_help_text
            field.widget.attrs['placeholder'] = ''  # XSS
            if question.min_date:
                field.validators.append(MinDateValidator(question.min_date))
            if question.max_date:
                field.validators.append(MaxDateValidator(question.max_date))
            return field
        elif question.variant == TalkQuestionVariant.DATETIME:
            attrs = {}
            if question.min_datetime:
                attrs['min'] = question.min_datetime.isoformat()
            if question.max_datetime:
                attrs['max'] = question.max_datetime.isoformat()
            field = forms.DateTimeField(
                label=label_text,
                required=question.required,
                disabled=read_only,
                help_text=help_text,
                initial=(dateutil.parser.parse(initial).astimezone(self.event.tz) if initial else None),
                widget=HtmlDateTimeInput(attrs=attrs),
            )
            field.original_help_text = original_help_text
            field.widget.attrs['placeholder'] = ''  # XSS
            if question.min_datetime:
                field.validators.append(MinDateTimeValidator(question.min_datetime))
            if question.max_datetime:
                field.validators.append(MaxDateTimeValidator(question.max_datetime))
            return field
        if question.variant == TalkQuestionVariant.COUNTRY:
            field = CountryField(countries=CachedCountries).formfield(
                label=label_text,
                required=question.required,
                disabled=read_only,
                help_text=help_text,
                initial=initial or None,
            )
            field.original_help_text = original_help_text
            field.widget.attrs['placeholder'] = ''  # XSS
            return field
        return None

    def question_applies(self, question):
        """Whether a question currently applies from the cleaned parent answers."""
        parent_id = question.dependency_question_id
        if not parent_id:
            return True
        parent_name = f'question_{parent_id}'
        parent_field = self.fields.get(parent_name)
        if parent_field is None or not hasattr(parent_field, 'question'):
            return False
        if not self.question_applies(parent_field.question):
            return False
        if parent_name not in self.cleaned_data:
            return False
        parent_value = self.cleaned_data[parent_name]
        if isinstance(parent_value, OtherChoice):
            parent_value = parent_value.options
        values = question.dependency_values
        if parent_value is None or parent_value == '':
            return False
        if isinstance(parent_value, bool):
            return ('True' in values and parent_value) or ('False' in values and not parent_value)
        if isinstance(parent_value, str):
            return parent_value in values
        if hasattr(parent_value, '__iter__'):
            return any((str(v.pk) if hasattr(v, 'pk') else str(v)) in values for v in parent_value)
        if hasattr(parent_value, 'pk'):
            return str(parent_value.pk) in values
        return str(parent_value) in values

    def save_questions(self, key, value):
        """Receives a key and value from cleaned_data."""
        from eventyay.base.models import Answer, TalkQuestionTarget, TalkQuestionVariant

        field = self.fields[key]
        if field.question.variant == TalkQuestionVariant.BOOLEAN and self.question_applies(field.question):
            # An unchecked checkbox is omitted from POST and cleans to False.
            # Persist that False so later pages can tell No from unanswered.
            value = 'True' if value else 'False'
            if field.answer:
                self._save_to_answer(field, field.answer, value)
            else:
                answer = Answer(
                    review=(self.review if field.question.target == TalkQuestionTarget.REVIEWER else None),
                    submission=(self.submission if field.question.target == TalkQuestionTarget.SUBMISSION else None),
                    person=(self.speaker if field.question.target == TalkQuestionTarget.SPEAKER else None),
                    question=field.question,
                )
                self._save_to_answer(field, answer, value)
            return
        if field.answer:
            # We already have a cached answer object, so we don't
            # have to create a new one
            if value == '' or value is None or value is False:
                field.answer.delete()
            else:
                self._save_to_answer(field, field.answer, value)
        elif value != '' and value is not None and value is not False:
            answer = Answer(
                review=(self.review if field.question.target == TalkQuestionTarget.REVIEWER else None),
                submission=(self.submission if field.question.target == TalkQuestionTarget.SUBMISSION else None),
                person=(self.speaker if field.question.target == TalkQuestionTarget.SPEAKER else None),
                question=field.question,
            )
            self._save_to_answer(field, answer, value)

    def _save_to_answer(self, field, answer, value):
        field = apply_other_choice_to_answer(field, answer, value)
        if field is None:
            return
        if isinstance(field, forms.ModelMultipleChoiceField):
            answstr = ', '.join([str(option) for option in value])
            if not answer.pk:
                answer.save()
            else:
                answer.options.clear()
            answer.answer = answstr
            if value:
                answer.options.add(*value)
        elif isinstance(field, forms.ModelChoiceField):
            if not answer.pk:
                answer.save()
            else:
                answer.options.clear()
            if value:
                answer.options.add(value)
                answer.answer = value.answer
            else:
                answer.answer = ''
        elif isinstance(field, forms.FileField):
            if isinstance(value, UploadedFile):
                upload = optimize_question_image(value)
                answer.answer_file.save(upload.name, upload, save=False)
                answer.answer = f'file://{answer.answer_file.name}'
            value = answer.answer
        elif value is not None and isinstance(value, Country):
            answer.answer = value.code
        else:
            answer.answer = value
        answer.save()

    def clean(self):
        cleaned_data = super().clean()

        question_cache = {
            field.question.pk: field.question
            for field_name, field in self.fields.items()
            if field_name.startswith('question_') and hasattr(field, 'question')
        }

        def question_is_visible(parent_id, dep_values):
            if parent_id not in question_cache:
                return False
            parent_question = question_cache[parent_id]
            if parent_question.dependency_question_id and not question_is_visible(
                parent_question.dependency_question_id, parent_question.dependency_values
            ):
                return False
            parent_field_name = f'question_{parent_id}'
            if parent_field_name not in cleaned_data:
                return False
            parent_value = cleaned_data[parent_field_name]
            if isinstance(parent_value, OtherChoice):
                parent_value = parent_value.options
            if parent_value is None or parent_value == '':
                return False
            if isinstance(parent_value, bool):
                return ('True' in dep_values and parent_value) or ('False' in dep_values and not parent_value)
            if isinstance(parent_value, str):
                return parent_value in dep_values
            if hasattr(parent_value, '__iter__'):
                return any(
                    (str(v.pk) if hasattr(v, 'pk') else str(v)) in dep_values
                    for v in parent_value
                )
            if hasattr(parent_value, 'pk'):
                return str(parent_value.pk) in dep_values
            return str(parent_value) in dep_values

        for field_name, field in self.fields.items():
            if not field_name.startswith('question_') or not hasattr(field, 'question'):
                continue
            question = field.question
            if not question.dependency_question_id:
                continue
            if not question_is_visible(question.dependency_question_id, question.dependency_values):
                clear_hidden_other_error(self, field_name, cleaned_data)
                continue
            if not question.required:
                continue
            value = cleaned_data.get(field_name)
            if value is None or value == '' or (hasattr(value, '__len__') and len(value) == 0):
                self.add_error(field_name, forms.ValidationError(_('This field is required.')))

        return cleaned_data


class I18nHelpText:
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            if isinstance(field, I18nFormField) and not field.widget.attrs.get('placeholder'):
                field.widget.attrs['placeholder'] = field.label


class JsonSubfieldMixin:
    def __init__(self, *args, **kwargs):
        obj = kwargs.pop('obj', None)
        super().__init__(*args, **kwargs)
        if not getattr(self, 'instance', None):
            if obj:
                self.instance = obj
            elif getattr(self, 'obj', None):
                self.instance = self.obj
        for field, path in self.Meta.json_fields.items():
            data_dict = getattr(self.instance, path) or {}
            if field in data_dict:
                self.fields[field].initial = data_dict.get(field)
            else:
                defaults = self.instance._meta.get_field(path).default()
                if field in defaults:
                    self.fields[field].initial = defaults.get(field)

    def save(self, *args, **kwargs):
        if getattr(super(), 'save', None):
            instance = super().save(*args, **kwargs)
        else:
            instance = self.instance
        modified_paths = set()
        for field, path in self.Meta.json_fields.items():
            # Fields may be conditionally removed (e.g. feature-gated); leave any
            # stored value untouched rather than overwriting it with None.
            if field not in self.fields:
                continue
            # We don't need nested data for now
            data_dict = getattr(instance, path) or {}
            data_dict[field] = self.cleaned_data.get(field)
            setattr(instance, path, data_dict)
            modified_paths.add(path)
        if kwargs.get('commit', True):
            # Only save the modified JSON fields to avoid overwriting other model fields
            instance.save(update_fields=list(modified_paths))
        return instance


class HierarkeyMixin:
    """This basically vendors hierarkey.forms.HierarkeyForm, but with more
    selective saving of fields."""

    BOOL_CHOICES = HierarkeyForm.BOOL_CHOICES

    def __init__(self, *args, obj, attribute_name='settings', **kwargs):
        self.obj = obj
        self.attribute_name = attribute_name
        self._s = getattr(obj, attribute_name)
        base_initial = self._s.freeze()
        base_initial.update(**kwargs['initial'])
        kwargs['initial'] = base_initial
        super().__init__(*args, **kwargs)

    def save(self, *args, **kwargs):
        """Saves all changed values to the database."""
        super().save(*args, **kwargs)
        for name in self.Meta.hierarkey_fields:
            field = self.fields.get(name)
            value = self.cleaned_data[name]
            if isinstance(value, UploadedFile):
                # Delete old file
                fname = self._s.get(name, as_type=File)
                if fname:
                    try:
                        default_storage.delete(fname.name)
                    except OSError:  # pragma: no cover
                        logger.error('Deleting file %s failed.', fname.name)

                # Create new file
                newname = default_storage.save(self.get_new_filename(value.name), value)
                value._name = newname
                self._s.set(name, value)
            elif isinstance(value, File):
                # file is unchanged
                continue
            elif not value and isinstance(field, forms.FileField):
                # file is deleted
                fname = self._s.get(name, as_type=File)
                if fname:
                    try:
                        default_storage.delete(fname.name)
                    except OSError:  # pragma: no cover
                        logger.error('Deleting file %s failed.', fname.name)
                del self._s[name]
            elif value is None:
                del self._s[name]
            elif self._s.get(name, as_type=type(value)) != value:
                self._s.set(name, value)

    def get_new_filename(self, name: str) -> str:
        nonce = get_random_string(length=8)
        suffix = name.split('.')[-1]
        return f'{self.obj._meta.model_name}-{self.attribute_name}/{self.obj.pk}/{name}.{nonce}.{suffix}'


class ConfiguredFieldOrderMixin:
    def order_fields_by_config(self, config_key):
        _cfp = getattr(self.event, 'cfp', None) if hasattr(self.event, 'cfp') else None
        fields_config = (_cfp.settings.get('fields_config', {}).get(config_key, []) if _cfp else [])
        if fields_config:
            builtin_names = set(BUILTIN_FIELD_KEYS.get(config_key, ()))
            # Ensure every built-in field is present at its canonical position.
            # This handles both config-with-no-builtins and partially-populated
            # configs (e.g. a new built-in added after the config was saved).
            fields_config = normalize_field_order(fields_config, config_key)
            configured_names = []
            for item in fields_config:
                name = None
                if isinstance(item, str):
                    name = item
                elif isinstance(item, dict):
                    # Try common keys for field name in configuration dicts
                    name = item.get('name') or item.get('field')
                else:
                    logger.warning('Field configuration item %r is ignored (unknown type)', item)

                if not name:
                    continue

                # Config stores custom question IDs as bare digit strings
                # (e.g. '42'), but form fields are named 'question_42'.
                # Only remap when the entry is not a known built-in field.
                if name not in builtin_names and name not in self.fields:
                    question_name = f'question_{name}'
                    if question_name in self.fields:
                        name = question_name
                    else:
                        logger.warning(
                            'fields_config[%s] entry %r does not match '
                            'any form field; skipping.',
                            config_key, name,
                        )
                        continue

                if name in self.fields and name not in configured_names:
                    configured_names.append(name)

            if configured_names:
                # Preserve any fields not mentioned in the configuration at the end
                remaining = [n for n in self.fields if n not in configured_names]
                self.order_fields(configured_names + remaining)


class ScheduledAtValidationMixin:
    def clean_scheduled_at(self):
        scheduled_at = self.cleaned_data.get('scheduled_at')
        if getattr(self, 'draft_save', False):
            return scheduled_at
        if scheduled_at is not None:
            if timezone.is_naive(scheduled_at):
                scheduled_at = timezone.make_aware(scheduled_at, timezone.get_current_timezone())
            buffer = timedelta(minutes=1)
            if scheduled_at < timezone.now() - buffer:
                raise forms.ValidationError(
                    _('Scheduled time must not be in the past.')
                )
        return scheduled_at
