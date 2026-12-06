from __future__ import annotations

import json
from io import StringIO

from defusedcsv import csv
from django import forms
from django.http import HttpResponse
from django.utils.functional import cached_property
from django.utils.translation import gettext_lazy as _
from i18nfield.utils import I18nJSONEncoder

from eventyay.base.models import Event
from eventyay.common.text.phrases import phrases


class ExportForm(forms.Form):
    """Form for exporting data.

    To customize how a field's value is retrieved, subclasses can define a method named `_get_{field_name}_value`.
    For example, to customize the 'title' field, define `_get_title_value`.

    As a side-note, the `get_object_attribute` method uses this convention: it looks for a method named
    `_get_{attribute}_value` and calls it if present, otherwise it accesses the attribute directly.
    """
    export_format = forms.ChoiceField(
        required=True,
        label=_('Export format'),
        help_text=_('A CSV export can be opened directly in Excel and similar applications.'),
        choices=(
            ('csv', _('CSV export')),
            ('json', _('JSON export')),
        ),
        widget=forms.RadioSelect,
        initial='csv',
    )
    data_delimiter = forms.ChoiceField(
        required=False,
        label=_('Data delimiter'),
        help_text=_(
            'How do you want to separate data within a single cell '
            '(for example, multiple speakers in one session/multiple sessions for one speaker)?'
        ),
        choices=(
            ('comma', _('Comma')),
            ('newline', _('Newline')),
        ),
        widget=forms.RadioSelect,
        initial='comma',
    )
    event: Event

    def __init__(self, *args, event: Event, **kwargs):
        """The ``event`` parameter is required so that we can access the event settings
        and decide which fields to add / remove.
        """
        super().__init__(*args, **kwargs)
        self.event = event
        self._build_model_fields()
        self._build_question_fields()
        if 'data_delimiter' in self.fields:
            self.fields['data_delimiter'].widget.attrs['class'] = 'hide-optional'

    @property
    def questions(self):
        raise NotImplementedError

    @property
    def filename(self):
        raise NotImplementedError

    @cached_property
    def question_field_names(self):
        return [f'question_{question.pk}' for question in self.questions]

    @cached_property
    def export_fields(self):
        return [
            forms.BoundField(self, self.fields[field], field)
            for field in self.export_field_names + self.question_field_names
        ]

    def _build_model_fields(self):
        for field in self.Meta.model_fields:
            self.fields[field] = forms.BooleanField(
                required=False,
                initial=True,
                label=self.Meta.model._meta.get_field(field).verbose_name,
            )

    def _build_question_fields(self):
        for question in self.questions:
            self.fields[f'question_{question.pk}'] = forms.BooleanField(
                required=False,
                initial=True,
                label=f'{phrases.base.quotation_open}{question.question}{phrases.base.quotation_close}',
            )

    def clean(self):
        data = super().clean()
        if data.get('export_format') == 'csv' and 'data_delimiter' in self.fields and not data.get('data_delimiter'):
            data['data_delimiter'] = 'comma'
        selected_fields = [name for name in self.export_field_names if data.get(name)]
        selected_questions = [name for name in self.question_field_names if data.get(name)]
        if not selected_fields and not selected_questions:
            raise forms.ValidationError(_('Please select at least one data field to export.'))
        return data

    def get_object_attribute(self, obj, attribute: str):
        method = getattr(self, f'_get_{attribute}_value', None)
        if method:
            return method(obj)
        return getattr(obj, attribute, None)

    def _neutralize_formula(self, value):
        if value and isinstance(value, str) and value.lstrip().startswith(('=', '+', '-', '@', '|')):
            return f"'{value}"
        return value

    def get_data(self, queryset, fields, questions):
        """Build export rows with distinct headings for the selected questions."""
        include_id = any(getattr(obj, 'code', None) for obj in queryset)
        field_columns = [(field, str(self.fields[field].label)) for field in fields]
        question_labels = [(question, str(question.question)) for question in questions]
        used_labels = {label for _, label in field_columns}
        if include_id:
            used_labels.add('ID')

        # Keep existing headings such as "ID (2)" available for the question that owns them.
        reserved_labels = used_labels | {label for _, label in question_labels}
        question_columns = []
        for question, label in question_labels:
            heading = label
            if heading in used_labels:
                number = 2
                while (heading := f'{label} ({number})') in reserved_labels:
                    number += 1
            used_labels.add(heading)
            reserved_labels.add(heading)
            question_columns.append((question, heading))

        data = []
        for obj in queryset:
            object_data = {}
            if include_id:
                object_data['ID'] = getattr(obj, 'code', None)
            # TODO: Bad OOP design: The parent class has to know about the custom method `_prepare_object_data`
            # that the child class added. May fix in the future.
            prepare_method = getattr(self, '_prepare_object_data', None)
            if prepare_method:
                # This method mutates the input `obj`.
                prepare_method(obj)
            for field, heading in field_columns:
                object_data[heading] = self.get_object_attribute(obj, field)

            for question, heading in question_columns:
                answer = self.get_answer(question, obj)
                object_data[heading] = answer.answer_string if answer else None

            if hasattr(self, 'get_additional_data'):
                object_data.update(**self.get_additional_data(obj))
            data.append(object_data)
        return data

    def export_data(self):
        fields = [field_name for field_name in self.export_field_names if self.cleaned_data.get(field_name)]
        questions = [question for question in self.questions if self.cleaned_data.get(f'question_{question.pk}')]
        data = self.get_data(self.get_queryset(), fields, questions)
        if not data:
            return
        if self.cleaned_data.get('export_format') == 'csv':
            return self.csv_export(data)
        return self.json_export(data)

    def csv_export(self, data):
        delimiters = {
            'newline': '\n',
            'comma': ', ',
        }
        delimiter = delimiters[self.cleaned_data.get('data_delimiter') or 'newline']

        for row in data:
            for key, value in row.items():
                if isinstance(value, list):
                    value = delimiter.join(str(item) for item in value if item is not None)
                row[key] = self._neutralize_formula(value)

        output = StringIO()
        writer = csv.DictWriter(output, fieldnames=data[0].keys())
        writer.writeheader()
        writer.writerows(data)
        content = output.getvalue()
        return HttpResponse(
            content,
            content_type='text/plain; charset=utf-8',
            headers={
                'Content-Disposition': f'attachment; filename="{self.filename}.csv"',
                'Access-Control-Allow-Origin': '*',
            },
        )

    def json_export(self, data):
        content = json.dumps(data, cls=I18nJSONEncoder, indent=2)
        return HttpResponse(
            content,
            content_type='application/json; charset=utf-8',
            headers={
                'Content-Disposition': f'attachment; filename="{self.filename}.json"',
                'Access-Control-Allow-Origin': '*',
            },
        )
