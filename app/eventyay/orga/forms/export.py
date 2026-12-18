from __future__ import annotations

import json
from collections.abc import Collection
from io import StringIO
from typing import NamedTuple

from defusedcsv import csv
from django import forms
from django.http import HttpResponse
from django.utils.functional import cached_property
from django.utils.translation import gettext_lazy as _
from i18nfield.utils import I18nJSONEncoder

from eventyay.base.models import Event
from eventyay.common.text.phrases import phrases
from eventyay.common.text.rich_text import rich_text_to_plain_text


class ExportRow(NamedTuple):
    code: str | None
    field_values: tuple[tuple[str, object], ...]
    question_values: tuple[tuple[str, object], ...]
    additional_data: dict[str, object]


def unique_export_header(
    label: str,
    existing_keys: Collection[str],
    reserved_keys: Collection[str] | None = None,
) -> str:
    """Return a unique column header so custom question titles never overwrite built-in columns."""
    if label not in existing_keys:
        return label
    blocked_keys = existing_keys if reserved_keys is None else set(existing_keys) | set(reserved_keys)
    index = 2
    while f'{label} ({index})' in blocked_keys:
        index += 1
    return f'{label} ({index})'


def convert_rich_text_value(value):
    """Convert rich-text HTML strings (or lists of strings) to plain text, keeping None unchanged."""
    if value is None:
        return None
    if isinstance(value, list):
        return [rich_text_to_plain_text(item) for item in value if item is not None]
    return rich_text_to_plain_text(value)


def convert_csv_rich_text_fields(
    field_values: tuple[tuple[str, object], ...],
    rich_text_fields: Collection[str],
) -> tuple[tuple[str, object], ...]:
    """Convert designated rich-text fields to plain text using internal field names."""
    if not rich_text_fields:
        return field_values
    return tuple(
        (field_name, convert_rich_text_value(value) if field_name in rich_text_fields else value)
        for field_name, value in field_values
    )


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
    rich_text_fields: tuple[str, ...] = ()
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

    def extract_export_rows(self, queryset, fields, questions) -> list[ExportRow]:
        rows: list[ExportRow] = []

        for obj in queryset:
            code = getattr(obj, 'code', None)
            # TODO: Bad OOP design: The parent class has to know about the custom method `_prepare_object_data`
            # that the child class added. May fix in the future.
            prepare_method = getattr(self, '_prepare_object_data', None)
            if prepare_method:
                # This method mutates the input `obj`.
                prepare_method(obj)
            field_values = tuple((field, self.get_object_attribute(obj, field)) for field in fields)
            question_values = tuple(
                (str(question.question), answer.answer_string if (answer := self.get_answer(question, obj)) else None)
                for question in questions
            )
            additional_data = dict(self.get_additional_data(obj)) if hasattr(self, 'get_additional_data') else {}
            rows.append(
                ExportRow(
                    code=code,
                    field_values=field_values,
                    question_values=question_values,
                    additional_data=additional_data,
                )
            )
        return rows

    def assemble_export_rows(self, rows: list[ExportRow]) -> list[dict[str, object]]:
        """Build export row dicts with distinct headings for the selected questions."""
        if not rows:
            return []
        include_id = any(row.code for row in rows)
        used_labels = {str(self.fields[field_name].label) for field_name, _ in rows[0].field_values}
        if include_id:
            used_labels.add('ID')
        question_titles = [title for title, _ in rows[0].question_values]
        # Keep existing headings such as "ID (2)" available for the question that owns them.
        reserved_labels = used_labels | set(question_titles)
        question_headers: list[str] = []
        for title in question_titles:
            header = unique_export_header(title, used_labels, reserved_labels)
            used_labels.add(header)
            reserved_labels.add(header)
            question_headers.append(header)

        data: list[dict[str, object]] = []
        for row in rows:
            object_data: dict[str, object] = {}
            if include_id:
                object_data['ID'] = row.code
            for field_name, value in row.field_values:
                object_data[str(self.fields[field_name].label)] = value
            for header, (_, answer_value) in zip(question_headers, row.question_values, strict=True):
                object_data[header] = answer_value
            if row.additional_data:
                object_data.update(**row.additional_data)
            data.append(object_data)
        return data

    def prepare_csv_rows(self, rows: list[ExportRow]) -> list[dict[str, object]]:
        converted_rows = [
            row._replace(field_values=convert_csv_rich_text_fields(row.field_values, self.rich_text_fields))
            for row in rows
        ]
        return self.assemble_export_rows(converted_rows)

    def get_data(self, queryset, fields, questions):
        return self.assemble_export_rows(self.extract_export_rows(queryset, fields, questions))

    def export_data(self):
        fields = [field_name for field_name in self.export_field_names if self.cleaned_data.get(field_name)]
        questions = [question for question in self.questions if self.cleaned_data.get(f'question_{question.pk}')]
        rows = self.extract_export_rows(self.get_queryset(), fields, questions)
        if not rows:
            return
        if self.cleaned_data.get('export_format') == 'csv':
            return self.csv_export(self.prepare_csv_rows(rows))
        return self.json_export(self.assemble_export_rows(rows))

    def csv_export(self, data):
        delimiters = {
            'newline': '\n',
            'comma': ', ',
        }
        delimiter = delimiters[self.cleaned_data.get('data_delimiter') or 'newline']

        for row in data:
            for key, raw_value in row.items():
                value = (
                    delimiter.join(str(item) for item in raw_value if item is not None)
                    if isinstance(raw_value, list)
                    else raw_value
                )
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
