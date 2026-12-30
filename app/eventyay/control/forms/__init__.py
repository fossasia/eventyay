import datetime
import os
import re

from django import forms
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.files import File
from django.core.files.uploadedfile import UploadedFile
from django.forms.formsets import ORDERING_FIELD_NAME
from django.forms.utils import from_current_timezone
from django.urls import reverse
from django.utils.timezone import now
from django.utils.translation import gettext_lazy as _

from eventyay.base.forms import I18nModelForm

# Import for backwards compatibility with old import paths
from eventyay.base.forms.widgets import (  # noqa
    DatePickerWidget,
    SplitDateTimePickerWidget,
    TimePickerWidget,
)


class FormsetOrderField(forms.IntegerField):
    def has_changed(self, initial, data):
        # A position alone should not turn a blank extra row into a filled form.
        return False


class ReorderableFormSetMixin:
    def add_fields(self, form, index):
        super().add_fields(form, index)
        order = form.fields[ORDERING_FIELD_NAME]
        form.fields[ORDERING_FIELD_NAME] = FormsetOrderField(
            initial=order.initial,
            label=order.label,
            widget=order.widget,
            required=False,
        )


class TolerantFormsetModelForm(I18nModelForm):
    """
    This is equivalent to a normal I18nModelForm, but works around a problem that
    arises when the form is used inside a FormSet with can_order=True and django-formset-js
    enabled. In this configuration, even empty "extra" forms might have an ORDER value
    sent and Django marks the form as empty and raises validation errors because the other
    fields have not been filled.
    """

    def has_changed(self) -> bool:
        """
        Returns True if data differs from initial. Contrary to the default
        implementation, the ORDER field is being ignored.
        """
        for name, field in self.fields.items():
            if name == 'ORDER' or name == 'id':
                continue
            prefixed_name = self.add_prefix(name)
            data_value = field.widget.value_from_datadict(self.data, self.files, prefixed_name)
            if not field.show_hidden_initial:
                initial_value = self.initial.get(name, field.initial)
                if callable(initial_value):
                    initial_value = initial_value()
            else:
                initial_prefixed_name = self.add_initial_prefix(name)
                hidden_widget = field.hidden_widget()
                try:
                    initial_value = field.to_python(
                        hidden_widget.value_from_datadict(self.data, self.files, initial_prefixed_name)
                    )
                except forms.ValidationError:
                    # Always assume data has changed if validation fails.
                    self._changed_data.append(name)
                    continue
            # We're using a private API of Django here. This is not nice, but no problem as it seems
            # like this will become a public API in future Django.
            if field._has_changed(initial_value, data_value):
                return True
        return False


def selector(values, prop):
    # Given an iterable of PropertyValue objects, this will return a
    # list of their primary keys, ordered by the primary keys of the
    # properties they belong to EXCEPT the value for the property prop2.
    # We'll see later why we need this.
    return [v.id for v in sorted(values, key=lambda v: v.prop.id) if v.prop.id != prop.id]


class ClearableBasenameFileInput(forms.ClearableFileInput):
    template_name = 'pretixbase/forms/widgets/thumbnailed_file_input.html'

    class FakeFile(File):
        def __init__(self, file):
            self.file = file

        @property
        def name(self):
            if isinstance(self.file, str):
                return self.file.split('?')[0].split('/')[-1]
            if hasattr(self.file, 'display_name'):
                return self.file.display_name
            return self.file.name

        @property
        def is_img(self):
            name = self.name
            if not name:
                return False
            return any(name.lower().endswith(e) for e in ('.jpg', '.jpeg', '.png', '.gif', '.svg', '.webp'))

        def __str__(self):
            if isinstance(self.file, str):
                name = self.file.split('?')[0].split('/')[-1]
            elif hasattr(self.file, 'display_name'):
                name = self.file.display_name
            else:
                name = os.path.basename(self.file.name)
            
            # Iteratively strip hash nonces and duplicate extensions.
            changed = True
            while changed:
                changed = False
                parts = name.split('.')
                if len(parts) >= 3 and parts[-1] == parts[-2]:
                    parts.pop(-2)
                    name = '.'.join(parts)
                    changed = True
                parts = name.split('.')
                if len(parts) >= 3 and re.match(r'^[a-zA-Z0-9]{8}$', parts[-2]):
                    parts.pop(-2)
                    name = '.'.join(parts)
                    changed = True

            return name

        @property
        def url(self):
            if isinstance(self.file, str):
                return self.file
            return self.file.url

    def get_context(self, name, value, attrs):
        ctx = super().get_context(name, value, attrs)
        ctx['widget']['value'] = self.FakeFile(value)
        ctx['widget']['cachedfile'] = None
        ctx['widget']['event_settings_image_tools'] = bool(
            attrs and attrs.get('data-event-settings-image-tools') == 'enabled'
        )
        return ctx

    def is_initial(self, value):
        # Backward-compat: plain string means a legacy external URL is stored.
        # Treat it as an initial value so the template shows the link + clear checkbox.
        if isinstance(value, str) and value:
            return True
        return super().is_initial(value)


class CachedFileInput(forms.ClearableFileInput):
    template_name = 'pretixbase/forms/widgets/thumbnailed_file_input.html'
    session_key = None

    class FakeFile(File):
        def __init__(self, file):
            self.file = file

        @property
        def name(self):
            return self.file.filename

        @property
        def is_img(self):
            return any(self.file.filename.lower().endswith(e) for e in ('.jpg', '.jpeg', '.png', '.gif', '.svg', '.webp'))

        def __str__(self):
            return self.file.filename

        @property
        def url(self):
            return reverse('cachedfile.download', kwargs={'id': self.file.id})

    def value_from_datadict(self, data, files, name):
        from ...base.models import CachedFile

        v = super().value_from_datadict(data, files, name)
        if v is None and data.get(name + '-cachedfile'):  # An explicit "[x] clear" would be False, not None
            if not self.session_key:
                return None
            cf = CachedFile.objects.filter(id=data[name + '-cachedfile']).first()
            return cf if cf and cf.is_allowed_for_session(self.session_key) else None
        return v

    def get_context(self, name, value, attrs):
        from ...base.models import CachedFile

        if isinstance(value, CachedFile):
            value = self.FakeFile(value)

        ctx = super().get_context(name, value, attrs)
        ctx['widget']['event_settings_image_tools'] = bool(
            attrs and attrs.get('data-event-settings-image-tools') == 'enabled'
        )
        ctx['widget']['value'] = value
        ctx['widget']['cachedfile'] = value.file if isinstance(value, self.FakeFile) else None
        ctx['widget']['hidden_name'] = name + '-cachedfile'
        return ctx


class SizeFileField(forms.FileField):
    def __init__(self, *args, **kwargs):
        self.max_size = kwargs.pop('max_size', None)
        super().__init__(*args, **kwargs)

        if self.max_size:
            size_warning = _('Please do not upload files larger than {size}!').format(
                size=SizeFileField._sizeof_fmt(self.max_size)
            )
            self.widget.attrs['data-maxsize'] = self.max_size
            self.widget.attrs['data-sizewarning'] = size_warning

            if size_warning not in (self.help_text or ''):
                self.help_text = f'{self.help_text} {size_warning}'.strip() if self.help_text else size_warning

    @staticmethod
    def _sizeof_fmt(num, suffix='B'):
        for unit in ['', 'K', 'M', 'G', 'T', 'P', 'E', 'Z']:
            if abs(num) < 1024.0:
                return '%3.1f%s%s' % (num, unit, suffix)
            num /= 1024.0
        return '%.1f%s%s' % (num, 'Yi', suffix)

    def clean(self, *args, **kwargs):
        data = super().clean(*args, **kwargs)
        if isinstance(data, UploadedFile) and self.max_size and data.size > self.max_size:
            raise forms.ValidationError(
                _('Please do not upload files larger than {size}!').format(
                    size=SizeFileField._sizeof_fmt(self.max_size)
                )
            )
        return data


class ExtFileField(SizeFileField):
    widget = ClearableBasenameFileInput

    def __init__(self, *args, **kwargs):
        ext_whitelist = kwargs.pop('ext_whitelist')
        self.ext_whitelist = [i.lower() for i in ext_whitelist]
        super().__init__(*args, **kwargs)

        if self.ext_whitelist:
            self.widget.attrs['accept'] = ','.join(self.ext_whitelist)

            supported_formats = ', '.join(sorted(self.ext_whitelist))
            extension_help = _('Supported formats: {formats}').format(formats=supported_formats)

            if extension_help not in (self.help_text or ''):
                self.help_text = f'{self.help_text} {extension_help}'.strip() if self.help_text else extension_help

    def clean(self, *args, **kwargs):
        data = super().clean(*args, **kwargs)
        if isinstance(data, File):
            filename = data.name
            ext = os.path.splitext(filename)[1]
            ext = ext.lower()
            if ext not in self.ext_whitelist:
                supported_formats = ', '.join(sorted(self.ext_whitelist))
                raise forms.ValidationError(
                    _("The file type '{extension}' is not supported. Please upload one of the supported formats: {formats}.").format(
                        extension=ext,
                        formats=supported_formats
                    )
                )
        return data


class CachedFileField(ExtFileField):
    widget = CachedFileInput

    def __init__(self, *args, session_key=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.set_session_key(session_key)

    def set_session_key(self, session_key):
        self.session_key = session_key
        self.widget.session_key = session_key

    def to_python(self, data):
        from ...base.models import CachedFile

        if isinstance(data, CachedFile):
            return data

        return super().to_python(data)

    def bound_data(self, data, initial):
        from ...base.models import CachedFile

        if isinstance(data, File):
            if hasattr(data, '_uploaded_to'):
                return data._uploaded_to
            cf = CachedFile.objects.create(
                expires=now() + datetime.timedelta(days=1),
                date=now(),
                web_download=True,
                filename=data.name,
                type=data.content_type,
                session_key=self.session_key,
            )
            cf.file.save(data.name, data.file)
            cf.save()
            data._uploaded_to = cf
            return cf
        if isinstance(data, CachedFile):
            return data
        return super().bound_data(data, initial)

    def clean(self, *args, **kwargs):
        from ...base.models import CachedFile

        data = super().clean(*args, **kwargs)
        if isinstance(data, File):
            if hasattr(data, '_uploaded_to'):
                return data._uploaded_to
            cf = CachedFile.objects.create(
                expires=now() + datetime.timedelta(days=1),
                web_download=True,
                date=now(),
                filename=data.name,
                type=data.content_type,
                session_key=self.session_key,
            )
            cf.file.save(data.name, data.file)
            cf.save()
            data._uploaded_to = cf
            return cf
        return data


def bind_cached_file_session_key(form, request):
    from ...base.models import CachedFile

    for name, field in form.fields.items():
        if not isinstance(field, CachedFileField):
            continue
        if not request.session.session_key:
            request.session.create()
        field.set_session_key(request.session.session_key)
        # Initial files come from the server, e.g. when copying a mail written in another session.
        initial = form.get_initial_for_field(field, name)
        if isinstance(initial, CachedFile):
            initial.grant_session_access(request.session.session_key)
    return form


class SlugWidget(forms.TextInput):
    template_name = 'pretixcontrol/slug_widget.html'
    prefix = ''

    def get_context(self, name, value, attrs):
        ctx = super().get_context(name, value, attrs)
        ctx['pre'] = self.prefix
        return ctx


class MultipleLanguagesWidget(forms.CheckboxSelectMultiple):
    template_name = 'pretixcontrol/language_grid_select.html'
    option_template_name = 'pretixcontrol/multi_languages_grid_option.html'

    def sort(self):
        self.choices = sorted(
            self.choices,
            key=lambda l: (
                (0 if l[0] in settings.LANGUAGES_OFFICIAL else (1 if l[0] not in settings.LANGUAGES_INCUBATING else 2)),
                str(l[1]),
            ),
        )

    def options(self, name, value, attrs=None):
        self.sort()
        return super().options(name, value, attrs)

    def optgroups(self, name, value, attrs=None):
        self.sort()
        return super().optgroups(name, value, attrs)

    def create_option(self, name, value, label, selected, index, subindex=None, attrs=None):
        opt = super().create_option(name, value, label, selected, index, subindex, attrs)
        opt['official'] = value in settings.LANGUAGES_OFFICIAL
        opt['incubating'] = value in settings.LANGUAGES_INCUBATING
        return opt

    def get_context(self, name, value, attrs):
        context = super().get_context(name, value, attrs)
        widget_attrs = context['widget'].get('attrs', {})
        context['widget']['ordered_default'] = widget_attrs.get('data-ordered-default') == 'true'
        context['widget']['default_locale_input'] = widget_attrs.get('data-default-locale-input', '')
        context['widget']['selected_order'] = widget_attrs.get('data-selected-order', '')
        return context


class SingleLanguageWidget(forms.Select):
    def modify(self):
        if hasattr(self, '_modified'):
            return self.choices
        self.choices = sorted(
            self.choices,
            key=lambda l: (
                (0 if l[0] in settings.LANGUAGES_OFFICIAL else (1 if l[0] not in settings.LANGUAGES_INCUBATING else 2)),
                str(l[1]),
            ),
        )
        self._modified = True

    def options(self, name, value, attrs=None):
        self.modify()
        return super().options(name, value, attrs)

    def optgroups(self, name, value, attrs=None):
        self.modify()
        return super().optgroups(name, value, attrs)


class SplitDateTimeField(forms.SplitDateTimeField):
    def compress(self, data_list):
        # Differs from the default implementation: If only a time is given and no date, we consider the field empty
        if data_list:
            if data_list[0] in self.empty_values:
                return None
            if data_list[1] in self.empty_values:
                raise ValidationError(self.error_messages['invalid_date'], code='invalid_date')
            result = datetime.datetime.combine(*data_list)
            return from_current_timezone(result)
        return None


class FontSelect(forms.RadioSelect):
    option_template_name = 'pretixcontrol/font_option.html'

    def create_option(self, name, value, label, selected, index, subindex=None, attrs=None):
        option = super().create_option(name, value, label, selected, index, subindex, attrs)
        from eventyay.base.models import Event  # noqa: PLC0415
        from eventyay.presale.style import (  # noqa: PLC0415
            BASE_SANS_STACK,
            SYSTEM_FONTS,
            escape_font_name,
            get_fonts,
        )

        font_key = value
        if font_key == '' and hasattr(self, 'obj'):
            if isinstance(self.obj, Event) and hasattr(self.obj, 'organizer'):
                font_key = self.obj.organizer.settings.get('primary_font') or 'Open Sans'
            else:
                font_key = 'Open Sans'

        if not hasattr(self, '_fonts_dict'):
            self._fonts_dict = get_fonts()

        font_family = None
        if font_key in SYSTEM_FONTS:
            font_family = SYSTEM_FONTS[font_key]
        elif font_key in self._fonts_dict:
            escaped_font = escape_font_name(font_key)
            font_family = f'"{escaped_font}", {BASE_SANS_STACK}'
        else:
            font_family = SYSTEM_FONTS.get('Open Sans')

        option['font_family'] = font_family
        return option
