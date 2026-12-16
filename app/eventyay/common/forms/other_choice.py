import re
from dataclasses import dataclass
from typing import TypedDict

from django import forms
from django.core.files import File
from django.db import transaction
from django.utils.translation import gettext_lazy as _

from eventyay.common.utils.language import localize_event_text


class SerializedOtherChoice(TypedDict):
    options: list[int]
    other_answer: str


@dataclass(frozen=True)
class OtherChoice:
    options: tuple
    text: str

    def serialize(self) -> SerializedOtherChoice:
        return {'options': [option.pk for option in self.options], 'other_answer': self.text}

    @transaction.atomic
    def save(self, answer):
        answer.other_answer = self.text
        answer.answer = ', '.join([*map(str, self.options), self.text])
        answer.save()
        answer.options.set(self.options)


class OtherChoiceWidget(forms.MultiWidget):
    def __init__(self, choice_widget, marker, *, allow_clear=False):
        super().__init__({
            '': choice_widget,
            'other': forms.TextInput(attrs={
                'class': 'form-control',
                'maxlength': 1000,
                'aria-label': _('Please specify'),
            }),
        })
        self.marker = marker
        self.allow_clear = allow_clear
        self.template_name = (
            'common/forms/widgets/other_choice_group.html' if allow_clear else choice_widget.template_name
        )

    def decompress(self, value):
        if isinstance(value, tuple):
            return value
        if isinstance(value, dict):
            selected = [*value['options'], self.marker] if self.widgets[0].allow_multiple_selected else self.marker
            return selected, value['other_answer']
        return value, ''

    def value_from_datadict(self, data, files, name):
        value = data.get(name)
        if isinstance(value, dict):
            return self.decompress(value)
        return tuple(super().value_from_datadict(data, files, name))

    def use_required_attribute(self, initial):
        # get_context() keeps required on the choices and drops it from the text input.
        return self.widgets[0].use_required_attribute(initial)

    def get_context(self, name, value, attrs):
        context = super().get_context(name, value, attrs)
        choice, text = context['widget']['subwidgets']
        text['attrs'] = {
            key: val for key, val in text['attrs'].items()
            if key in ('id', 'class', 'maxlength', 'disabled', 'aria-label', 'aria-describedby', 'aria-invalid')
        }
        for _group_name, options, _group_index in choice['optgroups']:
            for option in options:
                if option['value'] == self.marker:
                    option['attrs']['data-other-choice'] = True
                    option['choice_template'] = f"django/forms/widgets/{option['type']}_option.html"
                    option['template_name'] = 'common/forms/widgets/other_choice.html'
                    option['other_input'] = text
        if self.allow_clear:
            choice['choice_group_template'] = self.widgets[0].template_name
        return {'widget': choice}


class OtherChoiceField(forms.Field):
    def __init__(self, choice_field, label, saved_text, marker):
        self.choice_field = choice_field
        self.multiple = isinstance(choice_field, forms.ModelMultipleChoiceField)
        self.marker = marker
        choice_field.widget.choices = lambda: [*choice_field.choices, (self.marker, label)]
        initial = choice_field.prepare_value(choice_field.initial)
        if saved_text:
            initial = [*(initial or []), self.marker] if self.multiple else self.marker
        super().__init__(
            widget=OtherChoiceWidget(
                choice_field.widget,
                self.marker,
                allow_clear=not self.multiple and not choice_field.required and not choice_field.disabled,
            ),
            required=choice_field.required,
            disabled=choice_field.disabled,
            label=choice_field.label,
            help_text=choice_field.help_text,
            initial=(initial, saved_text),
        )
        choice_field.required = False
        if hasattr(choice_field, 'original_help_text'):
            self.original_help_text = choice_field.original_help_text

    def prepare_value(self, value):
        # The CfP wizard also restores plain option IDs and lists for answers without Other.
        return self.widget.decompress(value)

    def clean(self, value):
        selected, text = self.prepare_value(value)
        has_other = self.marker in (selected or []) if self.multiple else selected == self.marker
        if not has_other:
            if self.required and not selected:
                raise forms.ValidationError(self.error_messages['required'], code='required')
            return self.choice_field.clean(selected)
        text = forms.CharField(required=False, max_length=1000).clean(text)
        if not text:
            raise forms.ValidationError(
                _('Please enter a response for the “Other” option.'),
                code='other_required',
            )
        predefined = [choice for choice in selected if choice != self.marker] if self.multiple else None
        options = self.choice_field.clean(predefined)
        return OtherChoice(tuple(options) if self.multiple else (), text)

    def has_changed(self, initial, data):
        if self.disabled:
            return False
        original_options, original_text = self.prepare_value(initial)
        selected, text = data
        if self.multiple:
            choices_changed = set(map(str, original_options or [])) != set(map(str, selected or []))
        else:
            choices_changed = str(original_options or '') != str(selected or '')
        return choices_changed or (
            bool(original_text) and original_text != (text or '').strip()
        )


def with_other_choice(field, question, answer):
    text = answer.other_answer if answer else ''
    if not question.allow_other and not text:
        return field
    label = localize_event_text(question.other_label) or _('Other')
    marker = '__other__'
    if field.to_field_name:
        identifiers = {option.identifier for option in question.options.all()}
        while marker in identifiers:
            marker += '_'
    return OtherChoiceField(field, label, text, marker)


def clear_hidden_other_error(form: forms.BaseForm, field_name: str, cleaned_data: dict) -> None:
    """Drop an Other-text-required error when its dependent question is hidden."""
    error_list = form.errors.as_data().get(field_name)
    if not error_list or any(err.code != 'other_required' for err in error_list):
        return
    del form.errors[field_name]
    cleaned_data[field_name] = None


def validate_allow_other_setting(
    *,
    allow_other: bool,
    choice_kind: str,
    supported_kinds: tuple,
    ask_during_checkin: bool = False,
):
    if not allow_other:
        return None
    if choice_kind not in supported_kinds:
        return _('The “Other” option is only available for choice questions.')
    if ask_during_checkin:
        return _('The “Other” option is only available on order forms.')
    return None


def join_choice_answer_labels(option_labels: list[str], other_answer: str) -> str:
    labels = list(option_labels)
    if other_answer:
        labels.append(other_answer)
    return ', '.join(labels)


def apply_other_choice_to_answer(field, answer, value):
    """Persist OtherChoice values. Return None if done; otherwise the effective choice field."""
    if isinstance(value, OtherChoice):
        value.save(answer)
        return None
    if isinstance(field, OtherChoiceField):
        field = field.choice_field
    answer.other_answer = ''
    return field


def apply_bootstrap3_choice_classes(widget, html: str, size_class: str = '') -> str:
    """Apply Bootstrap 3 radio/checkbox wrapper classes to OtherChoiceWidget option rows."""
    if not isinstance(widget, OtherChoiceWidget):
        return html
    choice_widget = widget.widgets[0]
    if isinstance(choice_widget, forms.CheckboxSelectMultiple):
        klass = 'checkbox'
    elif isinstance(choice_widget, forms.RadioSelect):
        klass = 'radio'
    else:
        return html
    classes = f'{klass} {size_class}'.strip()
    return re.sub(r'\s*<div>\s*(?=<label|<div class="other-choice")', f' <div class="{classes}">', html)


def loggable_value(value):
    if isinstance(value, File):
        return value.name
    if isinstance(value, OtherChoice):
        return value.serialize()
    return value
