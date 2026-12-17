import copy
import json

from django import forms
from django.db import transaction
from django.db.models import Count, Q
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from django.utils.translation import override
from django_scopes import scope
from django_scopes.forms import SafeModelChoiceField, SafeModelMultipleChoiceField
from i18nfield.forms import I18nFormField, I18nFormMixin, I18nModelForm, I18nTextInput, I18nTextarea
from i18nfield.strings import LazyI18nString
from eventyay.cfp.flow import (
    get_field_default,
    get_flow_config,
    get_flow_field_entry,
    get_flow_step_entry,
    get_flow_step_texts,
    get_step_default,
    iter_flow_fields,
)
from eventyay.common.forms.fields import I18nRichTextFormField
from eventyay.common.sanitizers import sanitize_rich_text
from eventyay.base.models import (
    AnswerOption,
    SubmissionType,
    SubmitterAccessCode,
    TalkQuestion,
    TalkQuestionTarget,
    TalkQuestionVariant,
    Track,
)
from eventyay.base.models.cfp import CfP, default_fields
from eventyay.base.models.question import TalkQuestionRequired
from eventyay.common.session_video import (
    ensure_session_video_question,
    exclude_session_video_from_cfp_questions,
    get_session_video_question,
    sync_session_video_question_texts,
)
from eventyay.common.forms.fields import ColorField
from eventyay.common.forms.mixins import I18nHelpText, JsonSubfieldMixin, ReadOnlyFlag
from eventyay.common.forms.other_choice import validate_allow_other_setting
from eventyay.common.forms.renderers import InlineFormRenderer
from eventyay.common.forms.widgets import (
    EnhancedSelect,
    EnhancedSelectMultiple,
    HtmlDateInput,
    HtmlDateTimeInput,
    TextInputWithAddon,
)
from eventyay.common.language import get_language_choices_native_with_ui_name
from eventyay.common.text.phrases import phrases
from eventyay.control.forms import MultipleLanguagesWidget
from eventyay.orga.utils.colors import generate_random_high_contrast_color


class CfPGeneralSettingsForm(ReadOnlyFlag, I18nHelpText, JsonSubfieldMixin, I18nFormMixin, forms.Form):
    """
    Form for general CfP settings stored in event.cfp.settings.
    requires an 'obj' argument in __init__ which must be an Event instance with a related 'cfp' object.
    """

    present_multiple_times = forms.BooleanField(
        label=_('Slot Count'),
        required=False,
        help_text=_('Can sessions be held multiple times?'),
    )
    mail_on_new_submission = forms.BooleanField(
        label=_('Send mail on new proposal'),
        help_text=_(
            'If this setting is checked, all event admins will receive an email notification '
            'for every received proposal.'
        ),
        required=False,
    )
    submission_public_review = forms.BooleanField(
        label=_('Allow submitters to share their proposal publicly'),
        help_text=_('Allow submitters to share a secret link to their proposal with others.'),
        required=False,
    )
    count_length_in = forms.ChoiceField(
        label=_('Count text length in'),
        choices=(('chars', _('Characters')), ('words', _('Words'))),
        widget=forms.RadioSelect(),
        required=False,
    )
    max_proposals_per_speaker = forms.IntegerField(
        label=_('Maximum proposals per speaker'),
        help_text=_('How many proposals one speaker can submit to this event. Leave empty for no limit.'),
        required=False,
        min_value=1,
    )

    def __init__(self, *args, obj, **kwargs):
        kwargs.pop('read_only')  # added in ActionFromUrl view mixin, but not needed here.
        self.instance = obj
        super().__init__(*args, **kwargs)
        self.initial['count_length_in'] = obj.cfp.settings.get('count_length_in', 'chars')
        self.initial['max_proposals_per_speaker'] = obj.cfp.max_proposals_per_speaker

    def save(self, *args, **kwargs):
        persist_cfp = kwargs.pop('persist_cfp', True)
        update_count_length_in = kwargs.pop('update_count_length_in', True)

        if update_count_length_in:
            current_count_length_in = self.instance.cfp.settings.get('count_length_in', 'chars')
            if 'count_length_in' in self.cleaned_data:
                new_count_length_in = self.cleaned_data.get('count_length_in') or current_count_length_in
            else:
                new_count_length_in = current_count_length_in
            self.instance.cfp.settings['count_length_in'] = new_count_length_in

        if 'max_proposals_per_speaker' in self.fields:
            self.instance.cfp.settings['max_proposals_per_speaker'] = self.cleaned_data.get('max_proposals_per_speaker')

        if persist_cfp:
            self.instance.cfp.save(update_fields=['settings'])
        super().save(*args, **kwargs)

    class Meta:
        # These are JSON fields on event.settings
        json_fields = {
            'submission_public_review': 'feature_flags',
            'present_multiple_times': 'feature_flags',
            'mail_on_new_submission': 'mail_settings',
        }


class CfPSettingsForm(CfPGeneralSettingsForm):
    """
    Form for full CfP settings, including specific field requirements and custom questions.
    """

    class Meta(CfPGeneralSettingsForm.Meta):
        # The boolean feature-flag fields (present_multiple_times, etc.) are
        # inherited from CfPGeneralSettingsForm but are NOT rendered on the Forms page
        # template.  If JsonSubfieldMixin.save() were to process them here it would read
        # False from the missing POST keys and silently overwrite the stored values.
        # Override to empty so those flags are only written from CfPGeneralSettingsForm
        # (the Content page), where the checkboxes are actually rendered.
        json_fields = {}

    def __init__(self, *args, obj, **kwargs):
        super().__init__(*args, obj=obj, **kwargs)
        self.fields.pop('max_proposals_per_speaker', None)
        self.length_fields = [
            'title',
            'abstract',
            'description',
            'biography',
            'job_title',
            'organization',
            'avatar_source',
            'avatar_license',
        ]
        self.request_require_fields = [
            'abstract',
            'description',
            'notes',
            'biography',
            'job_title',
            'organization',
            'avatar',
            'avatar_source',
            'avatar_license',
            'additional_speaker',
            'availabilities',
            'do_not_record',
            'image',
            'slides',
            'session_videos',
            'track',
            'duration',
            'slot_count',
            'content_locale',
            'fullname',
            'social_links',
        ]
        self.public_fields = [
            'title',
            'abstract',
            'description',
            'track',
            'duration',
            'content_locale',
            'image',
            'slides',
            'fullname',
            'biography',
            'job_title',
            'organization',
            'avatar',
            'avatar_source',
            'avatar_license',
            'social_links',
        ]
        for attribute in self.length_fields:
            field_name = f'cfp_{attribute}_min_length'
            self.fields[field_name] = forms.IntegerField(
                required=False,
                min_value=0,
                initial=obj.cfp.fields.get(attribute, {'min_length': None}).get('min_length'),
            )
            self.fields[field_name].widget.attrs['placeholder'] = ''
            field_name = f'cfp_{attribute}_max_length'
            self.fields[field_name] = forms.IntegerField(
                required=False,
                min_value=0,
                initial=obj.cfp.fields.get(attribute, {'max_length': None}).get('max_length'),
            )
            self.fields[field_name].widget.attrs['placeholder'] = ''
        self.fields['cfp_slides_max_count'] = forms.IntegerField(
            required=False,
            min_value=1,
            initial=obj.cfp.fields.get('slides', default_fields()['slides']).get('max_count', 1),
            help_text=_('Maximum number of slide files per proposal'),
        )
        self.fields['cfp_slides_max_count'].widget.attrs['placeholder'] = ''
        for attribute in self.request_require_fields:
            field_name = f'cfp_ask_{attribute}'
            # Full Name is always required and always active
            if attribute == 'fullname':
                self.fields[field_name] = forms.ChoiceField(
                    required=True,
                    initial='required',
                    choices=[
                        ('required', _('Ask and require input')),
                    ],
                    widget=forms.Select(attrs={'disabled': True, 'aria-readonly': 'true'}),
                )
            else:
                self.fields[field_name] = forms.ChoiceField(
                    required=True,
                    initial=obj.cfp.fields.get(attribute, default_fields()[attribute])['visibility'],
                    choices=[
                        ('do_not_ask', _('Do not ask')),
                        ('optional', _('Ask, but do not require input')),
                        ('required', _('Ask and require input')),
                    ],
                )
        for attribute in self.public_fields:
            field_name = f'cfp_public_{attribute}'
            self.fields[field_name] = forms.BooleanField(
                required=False,
                initial=obj.cfp.fields.get(attribute, default_fields()[attribute]).get('public', False),
            )

        # Add fields for custom questions
        # We use all_objects because we want to include reviewer questions and inactive questions
        # (so they can be re-activated)
        for question in exclude_session_video_from_cfp_questions(
            TalkQuestion.all_objects.filter(event=obj, is_imported=False)
        ):
            field_name = f'question_{question.pk}'
            initial = 'do_not_ask'
            if question.active:
                if question.question_required == TalkQuestionRequired.REQUIRED:
                    initial = 'required'
                else:
                    initial = 'optional'

            self.fields[field_name] = forms.ChoiceField(
                required=False,
                initial=initial,
                label=question.question,
                choices=[
                    ('do_not_ask', _('Do not ask')),
                    ('optional', _('Ask, but do not require input')),
                    ('required', _('Ask and require input')),
                ],
            )

        available_codes = [code for code, _ in obj.available_content_locales]
        choices = get_language_choices_native_with_ui_name(codes=available_codes)
        existing_codes = {c[0] for c in choices}
        for code, name in obj.available_content_locales:
            if code not in existing_codes:
                choices.append((code, name))

        self.fields['content_locales'] = forms.MultipleChoiceField(
            choices=choices,
            widget=MultipleLanguagesWidget(),
            required=False,
            initial=obj.settings.get('content_locales') or [],
        )

        self.fields['cfp_ask_session_videos'].choices = [
            ('do_not_ask', _('Do not ask')),
            ('optional', _('Ask, but do not require input')),
        ]
        self._init_session_videos_from_question()

    def _init_session_videos_from_question(self):
        question = get_session_video_question(self.instance, create=False)
        if not question:
            return
        self.fields['cfp_ask_session_videos'].initial = (
            'optional' if question.active else 'do_not_ask'
        )

    def _save_session_videos_question(self):
        visibility = self.cleaned_data.get('cfp_ask_session_videos', 'do_not_ask')

        if visibility == 'do_not_ask':
            question = get_session_video_question(self.instance, create=False)
            if question:
                question.active = False
                question.is_public = False
                question.save(update_fields=['active', 'is_public'])
            return

        question = ensure_session_video_question(self.instance)
        question.active = True
        question.is_public = True
        question.save(update_fields=['active', 'is_public'])

    def clean(self):
        cleaned_data = super().clean()
        ask_content_locale = cleaned_data.get('cfp_ask_content_locale')
        content_locales = cleaned_data.get('content_locales')

        if ask_content_locale and ask_content_locale != 'do_not_ask' and not content_locales:
            self.add_error(
                'content_locales',
                forms.ValidationError(
                    _('You must select at least one content language if the Content Locale field is active.')
                )
            )
        return cleaned_data

    def save(self, *args, **kwargs):
        # Preserve fields_config (drag-drop order) before modifying settings
        fields_config = self.instance.cfp.settings.get('fields_config')

        self.instance.cfp.settings['count_length_in'] = self.cleaned_data.get('count_length_in') or 'chars'

        # Restore fields_config after setting other values (also when it is an empty dict)
        if fields_config is not None:
            self.instance.cfp.settings['fields_config'] = fields_config

        if 'content_locales' in self.cleaned_data:
            if 'cfp_ask_content_locale' in self.cleaned_data and self.cleaned_data.get('cfp_ask_content_locale') != 'do_not_ask':
                self.instance.settings.set('content_locales', self.cleaned_data['content_locales'])

        for key in self.request_require_fields:
            if key not in self.instance.cfp.fields:
                self.instance.cfp.fields[key] = default_fields()[key]
            # Full Name is always required and cannot be changed
            if key == 'fullname':
                self.instance.cfp.fields[key]['visibility'] = 'required'
            else:
                self.instance.cfp.fields[key]['visibility'] = self.cleaned_data.get(f'cfp_ask_{key}')

        for key in self.length_fields:
            self.instance.cfp.fields[key]['min_length'] = self.cleaned_data.get(f'cfp_{key}_min_length')
            self.instance.cfp.fields[key]['max_length'] = self.cleaned_data.get(f'cfp_{key}_max_length')

        self.instance.cfp.fields['slides']['max_count'] = self.cleaned_data.get('cfp_slides_max_count') or 1
        for key in self.public_fields:
            if key in {'title', 'track', 'duration', 'fullname'}:
                self.instance.cfp.fields[key]['public'] = True
            else:
                self.instance.cfp.fields[key]['public'] = bool(self.cleaned_data.get(f'cfp_public_{key}'))

        self._save_session_videos_question()

        # Save custom questions
        for question in exclude_session_video_from_cfp_questions(
            TalkQuestion.all_objects.filter(event=self.instance, is_imported=False)
        ):
            field_name = f'question_{question.pk}'
            if field_name in self.cleaned_data:
                value = self.cleaned_data[field_name]
                if value == 'do_not_ask':
                    question.active = False
                else:
                    question.active = True
                    if value == 'required':
                        question.question_required = TalkQuestionRequired.REQUIRED
                    else:
                        question.question_required = TalkQuestionRequired.OPTIONAL
                question.save()

        super().save(*args, persist_cfp=False, update_count_length_in=False, **kwargs)
        self.instance.cfp.save(update_fields=['settings', 'fields'])


class CfPForm(ReadOnlyFlag, I18nHelpText, JsonSubfieldMixin, I18nModelForm):
    text = I18nRichTextFormField(
    required=False,
    label=_('Page content'),
    help_text=_('Enter the content using the rich-text editor.'),
    sanitizer=sanitize_rich_text,
    )
    show_deadline = forms.BooleanField(
        label=_('Display deadline publicly'),
        required=False,
        help_text=_('Show the time and date the CfP ends to potential speakers.'),
    )
    hide_after_deadline = forms.BooleanField(
        label=_('Do not show Call for Speakers on the menu after the deadline'),
        required=False,
        help_text=_(
            'If enabled, the Call for Speakers link will be hidden from navigation menus '
            'once the submission deadline has passed.'
        ),
    )

    class Meta:
        model = CfP
        fields = ['headline', 'text', 'deadline']
        widgets = {
            'deadline': HtmlDateTimeInput,
        }
        # These are JSON fields on cfp.settings
        json_fields = {
            'show_deadline': 'settings',
            'hide_after_deadline': 'settings',
        }


class TalkQuestionForm(ReadOnlyFlag, I18nHelpText, I18nModelForm):
    options = forms.FileField(
        label=_('Upload options'),
        help_text=_(
            'You can upload options here, one option per line. '
            'To use multiple languages, please upload a JSON file with a list of '
            'options:'
        )
        + ' <code>[{"en": "English", "de": "Deutsch"}, ...]</code>',
        required=False,
    )
    options_replace = forms.BooleanField(
        label=_('Replace existing options'),
        help_text=_(
            'If you upload new options, do you want to replace the existing ones? '
            'Please note that this will DELETE all existing responses to this custom field! '
            'If you do not check this, the uploaded options will be added to the '
            'existing ones, without adding duplicates.'
        ),
        required=False,
    )

    def __init__(self, *args, event=None, **kwargs):
        """Configure question fields for the supplied event or existing instance."""
        instance = kwargs.get('instance')
        super().__init__(*args, **kwargs)
        event = event or self.instance.event
        self.event = event
        self.fields['question'].required = True
        self.fields['question'].label = _('Custom question')
        if not (instance and instance.pk):
            target = self.initial.get('target')
            if target and 'target' in self.fields:
                self.initial['target'] = target
                self.fields['target'].initial = target
        if not (event.tracks.exists() and event.cfp.request_track):
            self.fields.pop('tracks')
        else:
            self.fields['tracks'].queryset = event.tracks.all()
        if not event.submission_types.count():
            self.fields.pop('submission_types')
        else:
            self.fields['submission_types'].queryset = event.submission_types.all()
        if instance and instance.pk and instance.answers.count() and not instance.is_public:
            self.fields['is_public'].disabled = True

        # Session video is a single auto-managed field; organisers cannot create more.
        is_existing_session_video = bool(
            instance
            and instance.pk
            and instance.variant == TalkQuestionVariant.VIDEO
            and instance.target == TalkQuestionTarget.SUBMISSION
        )
        if is_existing_session_video:
            self.fields['variant'].disabled = True
            if 'target' in self.fields:
                self.fields['target'].disabled = True
        else:
            self.fields['variant'].choices = [
                choice
                for choice in self.fields['variant'].choices
                if choice[0] != TalkQuestionVariant.VIDEO
            ]

        self.fields['dependency_question'].queryset = TalkQuestion.all_objects.filter(
            event=event,
            variant__in=(
                TalkQuestionVariant.BOOLEAN,
                TalkQuestionVariant.CHOICES,
                TalkQuestionVariant.SELECT,
                TalkQuestionVariant.MULTIPLE,
            ),
        )

        if instance and instance.pk:
            self.fields['dependency_question'].queryset = (
                self.fields['dependency_question'].queryset.exclude(pk=instance.pk)
            )
            if instance.target:
                self.fields['dependency_question'].queryset = (
                    self.fields['dependency_question'].queryset.filter(target=instance.target)
                )
        elif 'target' in self.initial:
            self.fields['dependency_question'].queryset = (
                self.fields['dependency_question'].queryset.filter(target=self.initial['target'])
            )

        self.fields['dependency_values'].required = False

    def clean_variant(self):
        variant = self.cleaned_data.get('variant')
        if variant != TalkQuestionVariant.VIDEO:
            return variant
        if self.instance and self.instance.pk and self.instance.variant == TalkQuestionVariant.VIDEO:
            return variant
        raise forms.ValidationError(
            _('The session video field is created automatically. Only one video link field is allowed.')
        )

    def clean_options(self):
        # read uploaded file, return list of strings or list of i18n strings
        options = self.cleaned_data.get('options')
        if not options:
            return
        try:
            content = options.read().decode('utf-8')
        except Exception:
            raise forms.ValidationError(_('Could not read file.'))

        try:
            options = json.loads(content)
            if not isinstance(options, list):
                raise Exception(_('JSON file does not contain a list.'))
            if not all(isinstance(opt, dict) for opt in options):
                raise Exception(_('JSON file does not contain a list of objects.'))
            return [LazyI18nString(data=opt) for opt in options]
        except Exception:
            options = content.split('\n')
            return [opt.strip() for opt in options if opt.strip()]

    def clean_dependency_values(self):
        """Read dependency values through the widget for dict and QueryDict input."""
        if self.is_bound:
            values = self['dependency_values'].value()
        else:
            values = self.cleaned_data.get('dependency_values')
        if not values:
            return []
        if isinstance(values, str):
            values = [values]
        return [v for v in values if v is not None and str(v).strip() != '']

    def clean_dependency_question(self):
        dep = self.cleaned_data.get('dependency_question')
        if dep:
            seen_ids = {self.instance.pk} if self.instance and self.instance.pk else set()
            while dep:
                if dep.pk in seen_ids:
                    raise forms.ValidationError(_('Circular dependency between questions detected.'))
                seen_ids.add(dep.pk)
                dep = dep.dependency_question
        return self.cleaned_data.get('dependency_question')

    def clean(self):
        """Validate deadlines, option uploads and dependency choices together."""
        d = super().clean()
        if d.get('variant') not in TalkQuestion.OTHER_OPTION_TYPES:
            d['allow_other'] = False
        else:
            allow_other_error = validate_allow_other_setting(
                allow_other=d.get('allow_other'),
                choice_kind=d.get('variant'),
                supported_kinds=TalkQuestion.OTHER_OPTION_TYPES,
            )
            if allow_other_error:
                self.add_error('allow_other', allow_other_error)
        deadline = d.get('deadline')
        question_required = d.get('question_required')
        if (not deadline) and (question_required == TalkQuestionRequired.AFTER_DEADLINE):
            self.add_error(
                'deadline',
                forms.ValidationError(_('Please select a deadline after which the field should become mandatory.')),
            )
        if question_required in (TalkQuestionRequired.OPTIONAL, TalkQuestionRequired.REQUIRED):
            d['deadline'] = None
        options = d.get('options')
        options_replace = d.get('options_replace')
        if options_replace and not options:
            self.add_error(
                'options_replace',
                forms.ValidationError(_('You cannot replace options without uploading new ones.')),
            )

        question = d.get('dependency_question')
        dependency_values = d.get('dependency_values')
        target = d.get('target')

        if dependency_values:
            dependency_values = [v for v in dependency_values if v is not None and str(v).strip() != '']

        if question and not dependency_values:
            self.add_error('dependency_values', _('This field is required.'))

        if question and target and question.target != target:
            self.add_error(
                'dependency_question',
                forms.ValidationError(
                    _('The dependency field must have the same field type (per proposal/per speaker) as this field.')
                ),
            )

        if question and dependency_values:
            if question.variant in (
                TalkQuestionVariant.CHOICES,
                TalkQuestionVariant.SELECT,
                TalkQuestionVariant.MULTIPLE,
            ):
                valid_option_ids = set(question.options.values_list('id', flat=True))
                if not valid_option_ids:
                    self.add_error(
                        'dependency_values',
                        forms.ValidationError(_('The selected dependency question has no choices.')),
                    )
                else:
                    clean_dep_values = []
                    for val in dependency_values:
                        try:
                            val_id = int(val)
                        except (ValueError, TypeError):
                            self.add_error(
                                'dependency_values',
                                forms.ValidationError(_('Selected choice is not valid.')),
                            )
                            break
                        if val_id not in valid_option_ids:
                            self.add_error(
                                'dependency_values',
                                forms.ValidationError(_('Selected choice does not belong to the dependency question.')),
                            )
                            break
                        clean_dep_values.append(str(val_id))
                    else:
                        d['dependency_values'] = clean_dep_values
            elif question.variant == TalkQuestionVariant.BOOLEAN:
                valid_bool_values = {'True', 'False'}
                if not all(str(val) in valid_bool_values for val in dependency_values):
                    self.add_error(
                        'dependency_values',
                        forms.ValidationError(_('Selected choice is not valid.')),
                    )
                else:
                    d['dependency_values'] = [str(val) for val in dependency_values]

        if not question:
            d['dependency_values'] = []

        return d

    def option_key(self, option: LazyI18nString | str | dict) -> str:
        """Match stored and uploaded options using non-empty translations."""
        data = getattr(option, 'data', option)
        if not isinstance(data, dict):
            data = {self.event.locale: data}
        return AnswerOption._meta.get_field('answer').get_prep_value(data)

    def sync_editor_texts(self) -> None:
        """Keep existing Editor overrides in sync only for translations edited in Settings."""
        changes = {}
        for name, key in (('question', 'label'), ('help_text', 'help_text')):
            if name not in self.changed_data:
                continue
            widget = self.fields[name].widget
            initial = widget.decompress(self.initial[name])
            for locale, before in zip(widget.locales, initial, strict=True):
                value = self.cleaned_data[name].data[locale]
                if locale in widget.enabled_locales and (before or '') != (value or ''):
                    changes.setdefault(key, {})[locale] = value or ''
        if not changes:
            return

        with scope(event=self.event):
            cfp = CfP.objects.select_for_update().get(pk=self.event.cfp.pk)
        self.event.cfp.settings = cfp.settings
        config = get_flow_config(self.event)
        updated = False
        for _step, key, field in iter_flow_fields(config):
            if key != f'question_{self.instance.pk}':
                continue
            for attr, translations in changes.items():
                if attr not in field:
                    continue
                existing = field[attr]
                if not isinstance(existing, dict):
                    existing = {self.event.locale: existing}
                field[attr] = {**existing, **translations}
                updated = True
        if updated:
            self.event.cfp.settings['flow'] = config
            self.event.cfp.save(update_fields=['settings'])
            self.event.__dict__.pop('cfp_flow', None)

    @transaction.atomic
    def save(self, commit=True):
        """Save the question and merge or replace uploaded response options."""
        editing = bool(self.instance.pk)
        instance = super().save(commit=commit)
        if not commit:
            return instance
        if editing:
            self.sync_editor_texts()
        options = self.cleaned_data.get('options')
        options_replace = self.cleaned_data.get('options_replace')
        if not options:
            return instance
        if options_replace:
            instance.answers.all().delete()
            instance.options.all().delete()
            for index, option in enumerate(options):
                instance.options.create(answer=option, position=index + 1)
            return instance

        # If we aren't replacing all existing options, we need to make sure
        # we don't add duplicates.
        existing_options = list(instance.options.all())
        position = max((option.position for option in existing_options), default=0)
        use_i18n = isinstance(options[0], LazyI18nString) and instance.event.is_multilingual
        if not use_i18n:
            # Monolangual i18n strings with strings aren't equal, so we're normalising.
            with override(instance.event.locale):
                existing_keys = {str(opt.answer) for opt in existing_options}
                options = [str(opt) for opt in options]
        else:
            existing_keys = {self.option_key(opt.answer) for opt in existing_options}
        new_options = []
        for option in options:
            option_key = self.option_key(option) if use_i18n else option
            if option_key in existing_keys:
                continue
            position += 1
            new_options.append(AnswerOption(question=instance, answer=option, position=position))
            existing_keys.add(option_key)
        AnswerOption.objects.bulk_create(new_options)
        return instance

    class Meta:
        model = TalkQuestion
        fields = [
            'target',
            'variant',
            'allow_other',
            'other_label',
            'question',
            'help_text',
            'is_public',
            'contains_personal_data',
            'is_visible_to_reviewers',
            'tracks',
            'submission_types',
            'question_required',
            'deadline',
            'freeze_after',
            'min_length',
            'max_length',
            'min_number',
            'max_number',
            'min_date',
            'max_date',
            'min_datetime',
            'max_datetime',
            'dependency_question',
            'dependency_values',
        ]
        widgets = {
            'deadline': HtmlDateTimeInput,
            'question_required': forms.RadioSelect(),
            'freeze_after': HtmlDateTimeInput,
            'min_datetime': HtmlDateTimeInput,
            'max_datetime': HtmlDateTimeInput,
            'min_date': HtmlDateInput,
            'max_date': HtmlDateInput,
            'tracks': EnhancedSelectMultiple,
            'submission_types': EnhancedSelectMultiple,
            'dependency_values': forms.SelectMultiple,
        }
        field_classes = {
            'variant': SafeModelChoiceField,
            'tracks': SafeModelMultipleChoiceField,
            'submission_types': SafeModelMultipleChoiceField,
            'dependency_question': SafeModelChoiceField,
        }


class AnswerOptionForm(ReadOnlyFlag, I18nHelpText, I18nModelForm):
    class Meta:
        model = AnswerOption
        fields = ['answer', 'position']
        widgets = {
            'position': forms.HiddenInput,
        }


class NameRequiredMixin:
    """Mixin to ensure the name field is always marked as required in the UI."""
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['name'].required = True


class SubmissionTypeForm(NameRequiredMixin, ReadOnlyFlag, I18nHelpText, I18nModelForm):
    def __init__(self, *args, event=None, **kwargs):
        self.event = event
        super().__init__(*args, **kwargs)

    def clean_name(self):
        name = self.cleaned_data['name']
        qs = self.event.submission_types.all()
        if self.instance and self.instance.pk:
            qs = qs.exclude(pk=self.instance.pk)
        if any(str(stype.name) == str(name) for stype in qs):
            raise forms.ValidationError(_('You already have a session type by this name!'))
        return name

    def save(self, commit=True):
        """Persist only edited type fields and let the model propagate duration changes."""
        instance = super().save(commit=False)
        if commit:
            update_fields = {field.name for field in instance._meta.concrete_fields if field.name in self.changed_data}
            if not instance.pk:
                instance.save()
            elif update_fields:
                instance.save(update_fields=update_fields)
            self.save_m2m()
        return instance

    class Meta:
        model = SubmissionType
        fields = ('name', 'default_duration', 'deadline', 'requires_access_code')
        widgets = {
            'deadline': HtmlDateTimeInput,
            'default_duration': TextInputWithAddon(addon_after=_('minutes')),
        }


class TrackForm(NameRequiredMixin, ReadOnlyFlag, I18nHelpText, I18nModelForm):
    def __init__(self, *args, event=None, **kwargs):
        self.event = event
        # Set initial color for new tracks (when creating, not editing)
        instance = kwargs.get('instance')
        if not instance or not instance.pk:
            initial = dict(kwargs.get('initial') or {})
            if 'color' not in initial or not initial.get('color'):
                # Prefer an existing color on the instance (if provided) before generating a new one
                instance_color = getattr(instance, 'color', None) if instance is not None else None
                if instance_color:
                    initial['color'] = instance_color
                elif event:
                    existing_colors = {color.lower() for color in event.tracks.values_list('color', flat=True) if color}
                    try:
                        initial['color'] = generate_random_high_contrast_color(exclude_colors=existing_colors)
                    except ValueError:
                        # If we cannot generate a color, fall back to no initial color
                        pass
            kwargs['initial'] = initial
        super().__init__(*args, **kwargs)
        if self.instance.pk:
            url = f'{event.cfp.urls.new_access_code}?track={self.instance.pk}'
            self.fields['requires_access_code'].help_text += ' ' + _(
                'You can create an access code <a href="{url}">here</a>.'
            ).format(url=url)

    def clean_name(self):
        name = self.cleaned_data['name']
        qs = self.event.tracks.all()
        if self.instance and self.instance.pk:
            qs = qs.exclude(pk=self.instance.pk)
        if any(str(track.name) == str(name) for track in qs):
            raise forms.ValidationError(_('You already have a track by this name!'))
        return name

    class Meta:
        model = Track
        fields = ('name', 'description', 'color', 'requires_access_code')
        field_classes = {
            'color': ColorField,
        }


class SubmitterAccessCodeForm(forms.ModelForm):
    def __init__(self, *args, event, **kwargs):
        self.event = event
        initial = kwargs.get('initial', {})
        if not kwargs.get('instance'):
            initial['code'] = SubmitterAccessCode.generate_code()
        # Accept legacy single-track deep links (?track=) as a multi-select initial
        if 'track' in initial and 'tracks' not in initial:
            initial['tracks'] = [initial.pop('track')]
        kwargs['initial'] = initial
        super().__init__(*args, **kwargs)
        if not self.instance.event_id:
            self.instance.event = event
        self.fields['submission_types'].queryset = SubmissionType.objects.filter(event=self.event)
        self.fields['submission_types'].required = False
        if event.tracks.exists():
            self.fields['tracks'].queryset = Track.objects.filter(event=self.event)
            self.fields['tracks'].required = False
        else:
            self.fields.pop('tracks')

    class Meta:
        model = SubmitterAccessCode
        fields = (
            'code',
            'valid_until',
            'maximum_uses',
            'tracks',
            'submission_types',
        )
        field_classes = {
            'tracks': SafeModelMultipleChoiceField,
            'submission_types': SafeModelMultipleChoiceField,
        }
        widgets = {
            'valid_until': HtmlDateTimeInput,
            'tracks': EnhancedSelectMultiple(color_field='color'),
            'submission_types': EnhancedSelectMultiple,
        }


class AccessCodeSendForm(forms.Form):
    to = forms.EmailField(label=_('To'))
    subject = forms.CharField(label=phrases.base.email_subject)
    text = forms.CharField(widget=forms.Textarea(), label=phrases.base.text_body)

    def __init__(self, *args, instance, user, **kwargs):
        self.access_code = instance
        subject = _('Access code for the {event} CfP').format(event=instance.event.name)
        text = (
            str(
                _(
                    """Hi!

This is an access code for the {event} CfP."""
                ).format(event=instance.event.name)
            )
            + ' '
        )
        track_names = [str(t.name) for t in instance.tracks.all()]
        if track_names:
            text += (
                str(
                    _('It will allow you to submit a proposal to the following tracks: {tracks}.').format(
                        tracks=', '.join(track_names)
                    )
                )
                + ' '
            )
        else:
            text += str(_('It will allow you to submit a proposal to our CfP.')) + ' '
        if instance.valid_until:
            text += (
                str(
                    _('This access code is valid until {date}.').format(
                        date=instance.valid_until.strftime('%Y-%m-%d %H:%M')
                    )
                )
                + ' '
            )
        if instance.maximum_uses and instance.maximum_uses != 1 and instance.maximum_uses - instance.redeemed > 1:
            text += str(_('The code can be redeemed multiple times ({num}).').format(num=instance.redemptions_left))
        text += _(
            """
Please follow this URL to use the code:

  {url}

I’m looking forward to your proposal!
{name}"""
        ).format(
            url=instance.urls.cfp_url.full(),
            name=user.get_display_name(),
        )
        initial = kwargs.get('intial', {})
        initial['subject'] = f'[{instance.event.slug}] {subject}'
        initial['text'] = text
        kwargs['initial'] = initial
        super().__init__(*args, **kwargs)

    def save(self):
        self.access_code.send_invite(
            to=self.cleaned_data['to'].strip(),
            subject=self.cleaned_data['subject'],
            text=self.cleaned_data['text'],
        )


class QuestionFilterForm(forms.Form):
    default_renderer = InlineFormRenderer

    role = forms.ChoiceField(
        choices=(
            ('', phrases.base.all_choices),
            ('accepted', _('Accepted or confirmed speakers')),
            ('confirmed', _('Confirmed speakers')),
        ),
        required=False,
        label=_('Recipients'),
        widget=EnhancedSelect,
    )
    track = SafeModelChoiceField(Track.objects.none(), required=False, widget=EnhancedSelect)
    submission_type = SafeModelChoiceField(SubmissionType.objects.none(), required=False, widget=EnhancedSelect)

    def __init__(self, *args, event, **kwargs):
        self.event = event
        super().__init__(*args, **kwargs)
        self.fields['submission_type'].queryset = SubmissionType.objects.filter(event=event)
        if not event.tracks.exists():
            self.fields.pop('track', None)
        elif 'track' in self.fields:
            self.fields['track'].queryset = event.tracks.all()

    def get_submissions(self):
        role = self.cleaned_data['role']
        track = self.cleaned_data.get('track')
        submission_type = self.cleaned_data['submission_type']
        talks = self.event.submissions.all()
        if role == 'accepted':
            talks = talks.filter(Q(state='accepted') | Q(state='confirmed'))
        elif role == 'confirmed':
            talks = talks.filter(state='confirmed')
        if track:
            talks = talks.filter(track=track)
        if submission_type:
            talks = talks.filter(submission_type=submission_type)
        return talks

    def get_question_information(self, question):
        result = {}
        talks = self.get_submissions()
        speakers = self.event.submitters.filter(submissions__in=talks)
        answers = question.answers.filter(Q(person__in=speakers) | Q(submission__in=talks))
        result['answer_count'] = answers.count()
        result['missing_answers'] = question.missing_answers(filter_speakers=speakers, filter_talks=talks)
        if question.variant in (TalkQuestionVariant.CHOICES, TalkQuestionVariant.MULTIPLE, TalkQuestionVariant.SELECT):
            option_answers = (
                answers.exclude(options__isnull=True, other_answer__gt='')
                .order_by('options')
                .values('options', 'options__answer')
                .annotate(count=Count('id'))
            )
            custom_answers = (
                answers.exclude(other_answer='')
                .order_by()
                .values('other_answer')
                .annotate(count=Count('id'))
            )
            grouped_answers = sorted(
                [*option_answers, *(dict(a, answer=a['other_answer']) for a in custom_answers)],
                key=lambda answer: -answer['count'],
            )
        elif question.variant == TalkQuestionVariant.FILE:
            grouped_answers = [{'answer': answer, 'count': 1} for answer in answers]
        else:
            grouped_answers = answers.order_by('answer').values('answer').annotate(count=Count('id')).order_by('-count')
        result['grouped_answers'] = grouped_answers
        return result


class ReminderFilterForm(QuestionFilterForm):
    questions = SafeModelMultipleChoiceField(
        TalkQuestion.objects.none(),
        required=False,
        help_text=_('If you select no custom field, all will be used.'),
        label=phrases.cfp.custom_fields,
        widget=EnhancedSelectMultiple,
    )

    def get_question_queryset(self):
        # We want to exclude questions with "freeze after", the deadlines of which have passed
        return TalkQuestion.objects.filter(
            event=self.event,
            target__in=['speaker', 'submission'],
        ).exclude(freeze_after__lt=timezone.now())

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['questions'].queryset = self.get_question_queryset()


def _sanitize_i18n_rich_text(val):
    if not val:
        return val
    if isinstance(val, LazyI18nString):
        return LazyI18nString({k: sanitize_rich_text(v) if v else v for k, v in val.data.items()})
    if isinstance(val, dict):
        return {k: sanitize_rich_text(v) if v else v for k, v in val.items()}
    return sanitize_rich_text(str(val))


def _init_i18n_field_initial(stored_value, locales, primary_locale, default_fn, attr, *, allow_empty=False):
    has_non_empty = False
    if isinstance(stored_value, LazyI18nString):
        has_non_empty = any(bool(stored_value.data.get(loc)) for loc in locales)
    elif isinstance(stored_value, dict):
        has_non_empty = any(bool(stored_value.get(loc)) for loc in locales)
    elif isinstance(stored_value, str):
        has_non_empty = bool(stored_value)

    result = {}
    for loc in locales:
        val = None
        if stored_value is not None:
            if isinstance(stored_value, LazyI18nString):
                if loc in stored_value.data:
                    val = stored_value.data[loc]
            elif isinstance(stored_value, dict):
                if loc in stored_value:
                    val = stored_value[loc]
            elif isinstance(stored_value, str):
                if loc == primary_locale:
                    val = stored_value
        if (val is None) if (allow_empty or has_non_empty) else (not val):
            val = default_fn(attr, loc)
        result[loc] = val
    return LazyI18nString(result)


def _merge_i18n_flow_entry(entry_dict, key, submitted, locales, default_fn, attr, *, sanitize=False):
    existing = entry_dict.get(key) or {}
    if isinstance(existing, LazyI18nString):
        existing = copy.deepcopy(existing.data)
    elif not isinstance(existing, dict):
        fallback_loc = locales[0] if locales else 'en'
        existing = {fallback_loc: str(existing)}
    else:
        existing = copy.deepcopy(existing)

    submitted_data = (
        submitted.data
        if isinstance(submitted, LazyI18nString)
        else (submitted if isinstance(submitted, dict) else {})
    )
    for loc in locales:
        if loc in submitted_data:
            val = submitted_data[loc]
            existing[loc] = sanitize_rich_text(val) if (sanitize and val) else val

    defaults = {}
    for loc in locales:
        default_val = default_fn(attr, loc)
        defaults[loc] = sanitize_rich_text(default_val) if (sanitize and default_val) else default_val

    if existing == defaults:
        entry_dict.pop(key, None)
    else:
        entry_dict[key] = existing


class CfPBuiltinFieldSettingsForm(I18nFormMixin, forms.Form):
    label = I18nFormField(
        label=_('Field label / title'),
        widget=I18nTextInput,
        required=True,
    )
    help_text = I18nFormField(
        label=_('Help text'),
        widget=I18nTextarea,
        widget_kwargs={'attrs': {'rows': '2'}},
        required=False,
    )

    def clean_help_text(self):
        return _sanitize_i18n_rich_text(self.cleaned_data.get('help_text'))

    def __init__(self, *args, event, field_key, **kwargs):
        self.event = event
        self.field_key = field_key
        locales = event.locales
        super().__init__(*args, locales=locales, **kwargs)

        _, field_data = get_flow_field_entry(event, field_key, create=False)
        field_data = field_data or {}

        primary_locale = getattr(event, 'primary_locale', None) or (locales[0] if locales else 'en')
        default_fn = lambda attr, loc: get_field_default(field_key, attr, loc)
        self.initial['label'] = _init_i18n_field_initial(
            field_data.get('label'), locales, primary_locale, default_fn, 'label', allow_empty=False
        )
        self.initial['help_text'] = _init_i18n_field_initial(
            field_data.get('help_text'), locales, primary_locale, default_fn, 'help_text', allow_empty=True
        )

    def save(self):
        with transaction.atomic():
            if self.event.cfp.pk:
                locked_cfp = type(self.event.cfp).objects.select_for_update().get(pk=self.event.cfp.pk)
                self.event.cfp.settings = locked_cfp.settings
            config, field_entry = get_flow_field_entry(self.event, self.field_key, create=True)

            existing_label = field_entry.get('label') or {}
            if isinstance(existing_label, LazyI18nString):
                existing_label = copy.deepcopy(existing_label.data)
            elif not isinstance(existing_label, dict):
                fallback_loc = self.event.locales[0] if self.event.locales else 'en'
                existing_label = {fallback_loc: str(existing_label)}
            else:
                existing_label = copy.deepcopy(existing_label)

            label_val = self.cleaned_data['label']
            submitted_label = (
                label_val.data
                if isinstance(label_val, LazyI18nString)
                else (label_val if isinstance(label_val, dict) else {})
            )
            for loc in self.event.locales:
                if loc in submitted_label:
                    existing_label[loc] = submitted_label[loc]
            # An unchanged label is not stored, so the form keeps its own label and translations.
            if existing_label == {loc: get_field_default(self.field_key, 'label', loc) for loc in self.event.locales}:
                field_entry.pop('label', None)
            else:
                field_entry['label'] = existing_label

            existing_help_text = field_entry.get('help_text') or {}
            if isinstance(existing_help_text, LazyI18nString):
                existing_help_text = copy.deepcopy(existing_help_text.data)
            elif not isinstance(existing_help_text, dict):
                fallback_loc = self.event.locales[0] if self.event.locales else 'en'
                existing_help_text = {fallback_loc: str(existing_help_text)}
            else:
                existing_help_text = copy.deepcopy(existing_help_text)

            help_text_val = self.cleaned_data['help_text']
            submitted_help_text = (
                help_text_val.data
                if isinstance(help_text_val, LazyI18nString)
                else (help_text_val if isinstance(help_text_val, dict) else {})
            )
            for loc in self.event.locales:
                if loc in submitted_help_text:
                    val = submitted_help_text[loc]
                    existing_help_text[loc] = sanitize_rich_text(val) if val else val
            # An unchanged help text is not stored, so the form keeps its own help text and translations.
            default_help_text = {}
            for loc in self.event.locales:
                default = get_field_default(self.field_key, 'help_text', loc)
                default_help_text[loc] = sanitize_rich_text(default) if default else default
            if existing_help_text == default_help_text:
                field_entry.pop('help_text', None)
            else:
                field_entry['help_text'] = existing_help_text

            self.event.cfp.settings['flow'] = config
            self.event.cfp.save(update_fields=['settings'])
            self.event.__dict__.pop('cfp_flow', None)
            if self.field_key == 'session_videos':
                sync_session_video_question_texts(self.event)


class CfPStepIntroSettingsForm(I18nFormMixin, forms.Form):
    title = I18nFormField(
        label=_('Heading'),
        widget=I18nTextInput,
        required=True,
    )
    text = I18nFormField(
        label=_('Introductory text'),
        widget=I18nTextarea,
        widget_kwargs={'attrs': {'rows': '3'}},
        required=False,
    )

    def clean_text(self):
        return _sanitize_i18n_rich_text(self.cleaned_data.get('text'))

    def __init__(self, *args, event, step_id, **kwargs):
        self.event = event
        self.step_id = step_id
        locales = event.locales
        super().__init__(*args, locales=locales, **kwargs)

        _, step_data = get_flow_step_entry(event, step_id)
        primary_locale = getattr(event, 'primary_locale', None) or (locales[0] if locales else 'en')
        resolved_texts = {loc: get_flow_step_texts(event, step_id, loc) for loc in locales}

        def intro_fallback_fn(attr, loc):
            return resolved_texts[loc][0 if attr == 'title' else 1]

        self.initial['title'] = _init_i18n_field_initial(
            step_data.get('title'), locales, primary_locale, intro_fallback_fn, 'title', allow_empty=False
        )
        self.initial['text'] = _init_i18n_field_initial(
            step_data.get('text'), locales, primary_locale, intro_fallback_fn, 'text', allow_empty=True
        )

    def save(self):
        default_fn = lambda attr, loc: get_step_default(self.step_id, attr, loc)
        with transaction.atomic():
            locked_cfp = self.event.cfp.__class__.objects.select_for_update().get(pk=self.event.cfp.pk)
            self.event.cfp = locked_cfp
            config, step_data = get_flow_step_entry(self.event, self.step_id)
            _merge_i18n_flow_entry(
                step_data, 'title', self.cleaned_data['title'], self.event.locales, default_fn, 'title'
            )
            _merge_i18n_flow_entry(
                step_data,
                'text',
                self.cleaned_data['text'],
                self.event.locales,
                default_fn,
                'text',
                sanitize=True,
            )
            locked_cfp.settings['flow'] = config
            locked_cfp.save(update_fields=['settings'])
            self.event.__dict__.pop('cfp_flow', None)

