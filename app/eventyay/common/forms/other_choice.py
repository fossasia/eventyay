from dataclasses import dataclass

from django import forms
from django.db import transaction
from django.utils.translation import gettext_lazy as _

from eventyay.common.utils.language import localize_event_text


@dataclass
class OtherChoice:
    options: list
    text: str

    @transaction.atomic
    def save(self, answer):
        answer.other_answer = self.text
        answer.answer = ', '.join([*map(str, self.options), self.text])
        answer.save()
        answer.options.set(self.options)


class OtherChoiceWidget(forms.MultiWidget):
    template_name = 'common/forms/widgets/other_choice.html'

    def __init__(self, choice_widget, marker):
        super().__init__({
            '': choice_widget,
            'other': forms.TextInput(attrs={'class': 'form-control', 'maxlength': 1000}),
        })
        self.marker = marker

    def decompress(self, value):
        return [None, '']

    def use_required_attribute(self, initial):
        # The text is required only when Other is selected.
        return False

    def get_context(self, name, value, attrs):
        context = super().get_context(name, value, attrs)
        choice, text = context['widget']['subwidgets']
        for _, options, _ in choice['optgroups']:
            for option in options:
                if option['value'] == self.marker:
                    option['attrs']['data-other-choice'] = True
                    option['template_name'] = f"django/forms/widgets/{option['type']}_option.html"
        text['attrs'] = {
            key: val for key, val in text['attrs'].items()
            if key in ('id', 'class', 'maxlength', 'disabled', 'aria-describedby', 'aria-invalid')
        }
        text['attrs']['class'] = 'form-control'
        return context


class OtherChoiceField(forms.Field):
    def __init__(self, choice_field, label, saved_text):
        self.choice_field = choice_field
        self.multiple = isinstance(choice_field, forms.ModelMultipleChoiceField)
        self.marker = '__other__'
        if choice_field.to_field_name:
            while choice_field.queryset.filter(**{choice_field.to_field_name: self.marker}).exists():
                self.marker += '_'
        choice_field.widget.choices = lambda: [*choice_field.choices, (self.marker, label)]
        initial = choice_field.prepare_value(choice_field.initial)
        if saved_text:
            initial = [*(initial or []), self.marker] if self.multiple else self.marker
        super().__init__(
            widget=OtherChoiceWidget(choice_field.widget, self.marker),
            required=choice_field.required,
            disabled=choice_field.disabled,
            label=choice_field.label,
            help_text=choice_field.help_text,
            initial=[initial, saved_text],
        )
        choice_field.required = False
        if hasattr(choice_field, 'original_help_text'):
            self.original_help_text = choice_field.original_help_text

    def clean(self, value):
        selected, text = value
        has_other = self.marker in (selected or []) if self.multiple else selected == self.marker
        if not has_other:
            if self.required and not selected:
                raise forms.ValidationError(self.error_messages['required'], code='required')
            return self.choice_field.clean(selected)
        text = forms.CharField(
            max_length=1000,
            error_messages={'required': _('Please enter a response for the “Other” option.')},
        ).clean(text)
        predefined = [choice for choice in selected if choice != self.marker] if self.multiple else None
        options = self.choice_field.clean(predefined)
        return OtherChoice(list(options) if self.multiple else [], text)

    def has_changed(self, initial, data):
        if self.disabled:
            return False
        original_options, original_text = initial
        selected, text = data
        if self.multiple:
            choices_changed = {str(choice) for choice in original_options or []} != set(selected or [])
        else:
            choices_changed = str(original_options or '') != (selected or '')
        return choices_changed or (
            bool(original_text) and original_text != (text or '').strip()
        )


def with_other_choice(field, question, answer):
    text = answer.other_answer if answer else ''
    if not question.allow_other and not text:
        return field
    label = localize_event_text(question.other_label) or _('Other')
    return OtherChoiceField(field, label, text)
