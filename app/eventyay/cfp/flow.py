import copy
import json
import logging
from collections import OrderedDict
from collections.abc import Iterator
from contextlib import suppress
from pathlib import Path
from types import SimpleNamespace
from typing import NamedTuple

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login
from django.core.files.storage import FileSystemStorage
from django.core.files.uploadedfile import UploadedFile
from django.db import transaction
from django.db.models import F
from django.forms import ValidationError
from django.http import HttpResponseNotAllowed
from django.shortcuts import redirect
from django.urls import reverse
from django.utils.datastructures import MultiValueDict
from django.utils.functional import Promise, cached_property
from django.utils.translation import get_language, gettext, override
from django.utils.translation import gettext_lazy as _
from django.views.generic.base import TemplateResponseMixin
from i18nfield.strings import LazyI18nString
from i18nfield.utils import I18nJSONEncoder

from eventyay.base.models import (
    SubmissionStates,
    SubmissionType,
    Track,
    User,
)
from eventyay.cfp.signals import cfp_steps
from eventyay.common.exceptions import SendMailException
from eventyay.common.language import language
from eventyay.common.sanitizers import sanitize_rich_text
from eventyay.common.social_links import get_social_link_value
from eventyay.common.text.phrases import phrases
from eventyay.common.utils.language import get_current_event_language
from eventyay.helpers.http import redirect_to_local_url
from eventyay.person.forms import (
    SpeakerProfileForm,
    UserForm,
    build_speaker_social_links_formset,
    cleaned_social_links_from_formset,
    formset_has_social_links,
    social_link_prefixes,
    social_links_formset_initial,
)
from eventyay.submission.constants import AUTO_DRAFT_TITLE
from eventyay.submission.forms import InfoForm
from eventyay.submission.forms.submission import allowed_choice


logger = logging.getLogger(__name__)


FIELD_STEP_MAP = {
    # Session fields (InfoStep)
    'title': 'info',
    'submission_type': 'info',
    'abstract': 'info',
    'description': 'info',
    'notes': 'info',
    'track': 'info',
    'duration': 'info',
    'slot_count': 'info',
    'content_locale': 'info',
    'image': 'info',
    'slides': 'info',
    'session_videos': 'info',
    'do_not_record': 'info',
    # Speaker fields (ProfileStep)
    'fullname': 'profile',
    'biography': 'profile',
    'job_title': 'profile',
    'organization': 'profile',
    'avatar': 'profile',
    'avatar_source': 'profile',
    'avatar_license': 'profile',
    'availabilities': 'profile',
    'additional_speaker': 'profile',
    'social_links': 'profile',
}

FIELD_DEFAULTS = {
    'title': {
        'label': _('Title'),
        'help_text': '',
    },
    'submission_type': {
        'label': _('Session type'),
        'help_text': '',
    },
    'abstract': {
        'label': _('Abstract'),
        'help_text': phrases.base.use_markdown,
    },
    'description': {
        'label': _('Description'),
        'help_text': phrases.base.use_markdown,
    },
    'notes': {
        'label': _('Notes'),
        'help_text': _('These notes are meant for the organiser and won’t be made public.'),
    },
    'track': {
        'label': _('Track'),
        'help_text': '',
    },
    'duration': {
        'label': _('Duration'),
        'help_text': _('The duration in minutes.'),
    },
    'slot_count': {
        'label': _('Slot Count'),
        'help_text': _('How many times this session will take place.'),
    },
    'content_locale': {
        'label': _('Language'),
        'help_text': '',
    },
    'image': {
        'label': _('Session image'),
        'help_text': _('Use this if you want an illustration to go with your proposal.'),
    },
    'slides': {
        'label': _('Slides'),
        'help_text': '',
    },
    'session_videos': {
        'label': _('Session videos'),
        'help_text': _('YouTube, Vimeo, or Wikimedia Commons URL.'),
    },
    'do_not_record': {
        'label': _('Don’t record this session.'),
        'help_text': '',
    },
    'fullname': {
        'label': _('Full name'),
        'help_text': '',
    },
    'biography': {
        'label': _('Biography'),
        'help_text': phrases.base.use_markdown,
    },
    'job_title': {
        'label': _('Job title/role'),
        'help_text': _('What is your official job title?'),
    },
    'organization': {
        'label': _('Organization'),
        'help_text': _('What organization or company do you represent?'),
    },
    'avatar': {
        'label': _('Speaker photo'),
        'help_text': '',
    },
    'avatar_source': {
        'label': _('Speaker photo source'),
        'help_text': _('Please enter the name of the author or source of image and a link if applicable.'),
    },
    'avatar_license': {
        'label': _('Speaker photo license'),
        'help_text': _('Please enter the name of the license of the photo and link to it if applicable.'),
    },
    'availabilities': {
        'label': _('Availability'),
        'help_text': '',
    },
    'additional_speaker': {
        'label': _('Additional Speaker'),
        'help_text': _(
            'If you have a co-speaker, please add their email address here, and we will invite them '
            'to create an account. If you have more than one co-speaker, you can add more speakers '
            'after finishing the proposal process.'
        ),
    },
    'social_links': {
        'label': _('Social Media'),
        'help_text': '',
    },
}


STEP_INTRO_DEFAULTS = {
    'info': {
        'title': _('Hey, nice to meet you!'),
        'text': _(
            'We’re glad that you want to contribute to our event with your proposal. '
            'Let’s get started, this won’t take long.'
        ),
    },
    'profile': {
        'title': _('Tell us something about yourself!'),
        'text': _(
            'This information will be publicly displayed next to your session - '
            'you can always edit for as long as proposals are still open.'
        ),
    },
}


def _get_localized_default(defaults_map: dict, key: str, attr: str, locale: str) -> str:
    defaults = defaults_map.get(key, {})
    val = defaults.get(attr, '')
    if not val:
        return ''
    with override(locale):
        return str(val)


def get_field_default(field_key: str, attr: str, locale: str) -> str:
    return _get_localized_default(FIELD_DEFAULTS, field_key, attr, locale)


def get_step_default(step_id: str, attr: str, locale: str) -> str:
    return _get_localized_default(STEP_INTRO_DEFAULTS, step_id, attr, locale)


def get_flow_config(event) -> dict:
    config = copy.deepcopy(event.cfp.settings.get('flow') or {})
    if isinstance(config, str):
        try:
            config = json.loads(config)
        except (ValueError, TypeError):
            config = {}
    if not isinstance(config, dict):
        config = {}
    return config


def get_flow_step_entry(event, step_id: str) -> tuple[dict, dict]:
    """Retrieve the flow config and the mutable step_data dict for step_id."""
    config = get_flow_config(event)
    steps = config.get('steps')
    if not isinstance(steps, dict):
        steps = {}
        config['steps'] = steps
    step_data = steps.get(step_id)
    if not isinstance(step_data, dict):
        step_data = {}
        steps[step_id] = step_data
    return config, step_data


def _localize_step_value(value, locale: str, *, preserve_empty: bool = False) -> str | None:
    if preserve_empty and (isinstance(value, LazyI18nString) or isinstance(getattr(value, 'data', None), dict)):
        if locale in value.data:
            if value.data[locale] == '':
                return ''
        elif '-' in locale:
            base_locale = locale.split('-')[0]
            if base_locale in value.data and value.data[base_locale] == '':
                return ''
    if hasattr(value, 'localize'):
        return value.localize(locale)
    if isinstance(value, dict):
        return value.get(locale)
    return str(value) if value is not None else None


def get_flow_step_texts(event, step_id: str, locale: str) -> tuple[str, str]:
    """Resolve customized heading and introductory text for a step with default fallback."""
    _, step_data = get_flow_step_entry(event, step_id)
    locales = getattr(event, 'locales', None) or [event.locale]

    raw_title = step_data.get('title')
    if raw_title:
        normalized_title = i18n_string(raw_title, locales)
        title = _localize_step_value(normalized_title, locale, preserve_empty=False)
    else:
        title = None
    if not title:
        title = get_step_default(step_id, 'title', locale)

    raw_text = step_data.get('text') if 'text' in step_data else None
    if raw_text is not None:
        normalized_text = i18n_string(raw_text, locales)
        text_val = _localize_step_value(normalized_text, locale, preserve_empty=True)
    else:
        text_val = None
    if text_val is None:
        text_val = get_step_default(step_id, 'text', locale)
    text = sanitize_rich_text(str(text_val)) if text_val else ''
    return title, text


def get_flow_field_entry(event, field_key: str, create: bool = False):
    """Retrieve the flow config and the field entry for field_key.

    Converts dict-style field configurations to a list within the target step.
    If create is True and the field entry is not present, appends a new entry.
    Returns (config, field_entry).
    """
    step_id = FIELD_STEP_MAP.get(field_key, 'info')
    config, step_data = get_flow_step_entry(event, step_id)
    fields_list = step_data.setdefault('fields', [])
    if isinstance(fields_list, dict):
        converted = []
        for k, v in fields_list.items():
            if isinstance(v, dict):
                entry = copy.deepcopy(v)
                entry.setdefault('key', k)
                converted.append(entry)
            else:
                converted.append({'key': k})
        fields_list = converted
        step_data['fields'] = fields_list

    field_entry = next((f for f in fields_list if isinstance(f, dict) and f.get('key') == field_key), None)
    if not field_entry and create:
        field_entry = {'key': field_key}
        fields_list.append(field_entry)

    return config, field_entry


class FlowFieldTexts(NamedTuple):
    label: str
    help_text: str
    has_custom_label: bool
    has_custom_help_text: bool


def _localize_flow_value(value, locale: str, *, allow_empty: bool = True) -> str | None:
    if hasattr(value, 'localize'):
        localized = value.localize(locale)
        return localized if isinstance(localized, str) and (allow_empty or localized) else None
    if isinstance(value, dict):
        sanitized = {k: v for k, v in value.items() if isinstance(k, str) and isinstance(v, str)}
        if not sanitized:
            return None
        if locale in sanitized and (allow_empty or sanitized[locale]):
            return sanitized[locale]
        localized = LazyI18nString(sanitized).localize(locale)
        return localized if isinstance(localized, str) and (allow_empty or localized) else None
    if isinstance(value, str):
        return value if (allow_empty or value) else None
    return None


def iter_flow_fields(config: dict) -> Iterator[tuple[str, str, dict]]:
    """Yield mutable field entries from both list and legacy dictionary configurations."""
    steps = config.get('steps')
    if not isinstance(steps, dict):
        return
    for step_id, step in steps.items():
        if not isinstance(step, dict):
            continue
        fields = step.get('fields')
        if isinstance(fields, dict):
            for key, field in fields.items():
                if isinstance(key, str) and isinstance(field, dict):
                    yield step_id, key, field
        elif isinstance(fields, list):
            for field in fields:
                if isinstance(field, dict) and isinstance(field.get('key'), str):
                    yield step_id, field['key'], field


def get_overview_field_texts(event, locale: str) -> tuple[dict[str, str], dict[str, str]]:
    """Collect built-in defaults and Editor overrides for the Forms overview in one pass."""
    labels = {key: get_field_default(key, 'label', locale) for key in FIELD_STEP_MAP}
    help_texts = {key: get_field_default(key, 'help_text', locale) for key in FIELD_STEP_MAP}
    for step_id, key, field in iter_flow_fields(get_flow_config(event)):
        if FIELD_STEP_MAP.get(key) != step_id and not key.startswith('question_'):
            continue
        label = _localize_flow_value(field.get('label'), locale, allow_empty=False)
        if label:
            labels[key] = label
        help_text = _localize_flow_value(field.get('help_text'), locale)
        if help_text is not None:
            help_texts[key] = help_text
    return labels, help_texts


def get_flow_field_texts(event, field_key: str, locale: str) -> FlowFieldTexts:
    """Resolve customized label and help_text for a built-in field with default fallback."""
    _, raw_field = get_flow_field_entry(event, field_key, create=False)
    field_data = raw_field or {}

    custom_label = (
        _localize_flow_value(field_data.get('label'), locale, allow_empty=False)
        if field_data.get('label')
        else None
    )
    label = custom_label or get_field_default(field_key, 'label', locale)

    help_text_val = None
    if 'help_text' in field_data and field_data['help_text'] is not None:
        help_text_val = _localize_flow_value(field_data['help_text'], locale)

    has_custom_help_text = help_text_val is not None
    if not has_custom_help_text:
        help_text_val = get_field_default(field_key, 'help_text', locale)

    help_text = sanitize_rich_text(str(help_text_val)) if help_text_val else ''
    return FlowFieldTexts(
        label=label,
        help_text=help_text,
        has_custom_label=bool(custom_label),
        has_custom_help_text=has_custom_help_text,
    )



def i18n_string(data, locales):
    if isinstance(data, LazyI18nString):
        return data
    data = copy.deepcopy(data)
    with language('en'):
        if isinstance(data, Promise):
            data = str(data)
        if isinstance(data, str):
            data = {'en': str(data)}
        elif not isinstance(data, dict):
            data = {'en': ''}
        english = data.get('en', '')

    for locale in locales:
        if locale != 'en':
            if locale not in data and '-' in locale and data.get(locale.split('-')[0]) == '':
                continue
            if locale in data and data[locale] == '':
                continue
            stored = data.get(locale, '')
            # Re-evaluate if missing OR if the stored value is identical to English,
            # which indicates a failed gettext lookup that was cached as a fallback.
            if not stored or stored == english:
                if english:
                    with language(locale):
                        data[locale] = gettext(english)
    return LazyI18nString(data)


def serialize_value(value):
    if getattr(value, 'pk', None):
        return value.pk
    if getattr(value, '__iter__', None):
        return [serialize_value(element) for element in value]
    if getattr(value, 'serialize', None):
        return value.serialize()
    return str(value)


def cfp_session(request):
    request.session.modified = True
    if 'cfp' not in request.session or not request.session['cfp']:
        request.session['cfp'] = {}
    session_data = request.session['cfp']
    key = request.resolver_match.kwargs['tmpid']
    if key not in session_data:
        session_data[key] = {
            'data': {},
            'initial': {},
            'files': {},
        }
    return session_data[key]


class BaseCfPStep:
    icon = 'pencil'

    def __init__(self, event):
        self.event = event
        self.request = None

    @property
    def identifier(self):
        raise NotImplementedError()

    @property
    def label(self):
        raise NotImplementedError()

    @property
    def priority(self):
        return 100

    def is_applicable(self, request):
        return True

    def is_completed(self, request):
        raise NotImplementedError()

    @cached_property
    def cfp_session(self):
        return cfp_session(self.request)

    def get_next_applicable(self, request):
        next_step = getattr(self, '_next', None)
        if next_step:
            if not next_step.is_applicable(request):
                return next_step.get_next_applicable(request)
            return next_step

    def get_prev_applicable(self, request):
        previous_step = getattr(self, '_previous', None)
        if previous_step:
            if not previous_step.is_applicable(request):
                return previous_step.get_prev_applicable(request)
            return previous_step

    def get_prev_url(self, request):
        prev = self.get_prev_applicable(request)
        if prev:
            return prev.get_step_url(request, query={'draft': False})

    def get_next_url(self, request):
        next_step = self.get_next_applicable(request)
        if next_step:
            return next_step.get_step_url(request)

    def get_step_url(self, request, query=None):
        kwargs = request.resolver_match.kwargs
        kwargs['step'] = self.identifier
        url = reverse('cfp:event.submit', kwargs=kwargs)
        new_query = request.GET.copy()
        query = query or {}
        for key, value in query.items():
            if value is False:
                new_query.pop(key, None)
            else:
                new_query.update({key: value})
        if new_query:
            for key, value in new_query.items():
                if value is False:
                    new_query.pop(key)
            url += f'?{new_query.urlencode()}'
        return url

    def get(self, request):
        return HttpResponseNotAllowed([])

    def post(self, request):
        return HttpResponseNotAllowed([])

    def done(self, request, draft=False):
        pass

    def get_csp_update(self, request):
        pass

    def __getstate__(self):
        """
        Ensure that pickling this step (e.g. when the surrounding flow is cached)
        does not attempt to serialise request-specific objects such as the resolver
        match, which are not picklable.
        """
        state = self.__dict__.copy()
        state.pop('request', None)
        state.pop('cfp_session', None)
        return state

    def __setstate__(self, state):
        self.__dict__.update(state)
        self.request = None


class TemplateFlowStep(TemplateResponseMixin, BaseCfPStep):
    template_name = 'cfp/event/submission_base.html'

    def get_context_data(self, **kwargs):
        kwargs.setdefault('step', self)
        kwargs.setdefault('event', self.event)
        kwargs.setdefault('prev_url', self.get_prev_url(self.request))
        kwargs.setdefault('next_url', self.get_next_url(self.request))
        kwargs.setdefault(
            'cfp_flow',
            [step for step in self.event.cfp_flow.steps if step.is_applicable(self.request)],
        )
        return kwargs

    def render(self, **kwargs):
        context = self.get_context_data(**kwargs)
        return self.render_to_response(context)

    def get(self, request):
        self.request = request
        return self.render()

    @property
    def identifier(self):
        raise NotImplementedError()


class FormFlowStep(TemplateFlowStep):
    form_class = None
    file_storage = FileSystemStorage(
        str(Path(settings.MEDIA_ROOT) / 'cfp_uploads'),
        base_url=f'{settings.MEDIA_URL.rstrip("/")}/cfp_uploads/',
    )

    def get_form_initial(self):
        initial_data = self.cfp_session.get('initial', {}).get(self.identifier, {})
        previous_data = self.cfp_session.get('data', {}).get(self.identifier, {})
        form_initial = copy.deepcopy({**initial_data, **previous_data})

        saved_files = self.cfp_session.get('files', {}).get(self.identifier, {})
        for field, file_data in saved_files.items():
            entries = file_data if isinstance(file_data, list) else [file_data]

            is_multiple = field.endswith('_files')

            if is_multiple:
                resources = []
                for entry in entries:
                    resources.append(
                        SimpleNamespace(
                            filename=entry['name'],
                            url=self.file_storage.url(entry['tmp_name']),
                            pk='tmp:' + entry['tmp_name'],
                            link='',
                        )
                    )
                form_initial[field] = resources
            else:
                # Single file field (ImageField, ExtensionFileField)
                entry = entries[0] if entries else None
                if entry:
                    form_initial[field] = SimpleNamespace(
                        name=entry['name'],
                        url=self.file_storage.url(entry['tmp_name']),
                    )

        return form_initial

    def get_form(self, from_storage=False):
        # Process get_files() before rebuilding POST initial data
        # so cleared file values are pruned from session beforehand.
        session_files = self.get_files() if self.request.method == 'POST' else None

        # Cache form initial data to avoid repeated work
        form_initial = self.get_form_initial()

        if self.request.method == 'GET':
            # For initial GET requests, use an unbound form populated from session data
            # This shows saved values but intentionally does not display validation errors
            return self.form_class(
                data=None,
                initial=form_initial,
                files=None,
                **self.get_form_kwargs(),
            )
        if from_storage:
            # Use distinct copies for bound data vs. initial values to avoid
            # in-form mutations (some forms tweak the ``initial`` dict).
            # Sharing the same object caused saved form data to be wiped when
            # a form updated ``initial`` entries, which then also changed the
            # bound data reference.
            form_data = copy.deepcopy(form_initial)
            form_initial = copy.deepcopy(form_initial)
            # For validation checks, create a bound form with session data
            return self.form_class(
                data=form_data,
                initial=form_initial,
                files=session_files or self.get_files(),
                **self.get_form_kwargs(),
            )

        # For POST requests, merge new uploads with existing session files
        # This allows users to navigate back without losing previously uploaded files
        session_files = session_files or MultiValueDict()

        # Preserve MultiValueDict semantics for proper multi-file field support
        files = MultiValueDict()
        # Add session files first
        for field, file_list in session_files.lists():
            files.setlist(field, file_list)
        # For single-file fields, new uploads replace the session file.
        # For multi-file fields (e.g. slides_files), HTML file inputs only
        # submit the newly selected files, so we must *append* them to the
        # existing session files rather than overwriting.
        for field, file_list in self.request.FILES.lists():
            if field.endswith('_files'):
                for f in file_list:
                    existing_files = files.getlist(field)
                    is_dup = False
                    for existing_file in existing_files:
                        if getattr(existing_file, 'name', None) == getattr(f, 'name', None) and \
                           getattr(existing_file, 'size', None) == getattr(f, 'size', None):
                            is_dup = True
                            break

                    if not is_dup:
                        files.appendlist(field, f)
            else:
                files.setlist(field, file_list)

        return self.form_class(
            data=self.request.POST,
            files=files,
            initial=form_initial,
            **self.get_form_kwargs(),
        )

    def is_completed(self, request):
        self.request = request
        return self.get_form(from_storage=True).is_valid()

    def get_context_data(self, **kwargs):
        result = super().get_context_data(**kwargs)
        result.setdefault('form', self.get_form())
        previous_data = self.cfp_session.get('data')
        submission_title = previous_data.get('info', {}).get('title')
        result['submission_title'] = '' if submission_title == AUTO_DRAFT_TITLE else submission_title
        return result

    def store_upload(self, upload: UploadedFile) -> dict:
        entry = {
            'tmp_name': self.file_storage.save(upload.name, upload),
            'name': upload.name,
            'content_type': upload.content_type,
            'size': upload.size,
            'charset': upload.charset,
        }
        # Older web workers pass the entire entry to UploadedFile. Keep it
        # compatible and only persist metadata set by our photo processor.
        if version := getattr(upload, 'speaker_photo_version', None):
            entry['content_type_extra'] = {'speaker_photo_version': version}
        return entry

    def handle_invalid_form_files(self, form):
        """Preserve session files across validation failures and correctly populate form.initial."""
        existing = self.cfp_session.get('files', {}).get(self.identifier, {})
        for field, field_files in list(form.files.lists()):
            new_uploads = []
            new_entries = []
            for field_file in field_files:
                if getattr(field_file, 'is_session_file', False):
                    continue
                new_entries.append(self.store_upload(field_file))
                new_uploads.append(field_file)

            if new_entries:
                if field.endswith('_files'):
                    current = existing.get(field, [])
                    if not isinstance(current, list):
                        current = [current]
                    existing[field] = current + new_entries
                else:
                    old_entry = existing.get(field)
                    if old_entry and isinstance(old_entry, dict) and 'tmp_name' in old_entry:
                        try:
                            self.file_storage.delete(old_entry['tmp_name'])
                        except Exception:
                            pass

                    existing[field] = new_entries if len(new_entries) > 1 else new_entries[0]
                    if hasattr(form, 'initial'):
                        form.initial[field] = SimpleNamespace(
                            name=new_entries[0]['name'],
                            url=self.file_storage.url(new_entries[0]['tmp_name'])
                        )

            if new_uploads:
                form.files.setlist(field, new_uploads)
            else:
                del form.files[field]

            # ALWAYS invalidate the bound field cache so the widget re-renders correctly.
            if hasattr(form, '_bound_fields_cache'):
                form._bound_fields_cache.pop(field, None)

        self.cfp_session['files'][self.identifier] = existing

    def post(self, request):
        self.request = request
        form = self.get_form()
        action = request.POST.get('action', 'submit')

        # For "back" action, only save data if form is valid
        if action == 'back':
            if form.is_valid():
                self.set_data(form.cleaned_data)
            # Always save files if present
            if form.files:
                self.set_files(form.files)
            prev_url = self.get_prev_url(request)
            return redirect(prev_url) if prev_url else redirect_to_local_url(request.path)

        if not form.is_valid():
            # Merge any newly uploaded files into the session and remove session
            # marker files from form.files so they aren't incorrectly accessed later.
            self.handle_invalid_form_files(form)
            warning_messages = getattr(form, 'warning_messages', None) or []
            for warning in filter(None, warning_messages):
                messages.warning(self.request, warning)
            form.hide_top_errors = True
            return self.render(form=form)
        self.set_data(form.cleaned_data)
        self.set_files(form.files)
        next_url = self.get_next_url(request)
        return redirect(next_url) if next_url else redirect_to_local_url(request.path)

    def set_data(self, data):
        self.cfp_session['data'][self.identifier] = json.loads(
            json.dumps(
                {key: value for key, value in data.items() if not getattr(value, 'file', None)},
                default=serialize_value,
            )
        )

    def get_files(self):
        saved_files = self.cfp_session['files'].get(self.identifier, {})
        files = MultiValueDict()

        # Iterate over a list so we can mutate saved_files safely
        for field, field_dict in list(saved_files.items()):
            field_entries = field_dict if isinstance(field_dict, list) else [field_dict]

            is_cleared = False
            clear_ids = []
            if getattr(self, 'request', None) and self.request.method == 'POST':
                if self.request.POST.get(f'{field}-clear'):
                    is_cleared = True
                if field.endswith('_files'):
                    base_field = field[:-6]
                    clear_ids = self.request.POST.getlist(f'{base_field}_clear_ids')

            retained_entries = []
            for entry in field_entries:
                field_entry = entry.copy()
                tmp_name = field_entry.pop('tmp_name')

                if is_cleared or tmp_name in clear_ids or f'tmp:{tmp_name}' in clear_ids:
                    # Prune matching session entries before saving files
                    continue

                retained_entries.append(entry)
                uf = UploadedFile(file=self.file_storage.open(tmp_name), **field_entry)
                uf.is_session_file = True
                files.appendlist(field, uf)

            # If any entries were cleared, update the session record immediately
            if len(retained_entries) != len(field_entries):
                if not retained_entries:
                    del saved_files[field]
                else:
                    saved_files[field] = retained_entries if isinstance(field_dict, list) else retained_entries[0]
                self.cfp_session['files'][self.identifier] = saved_files

        return files or None

    def set_files(self, files, *, preserve=()):
        data = self.cfp_session['files'].get(self.identifier, {})

        # Remove fields that were fully cleared and are no longer in `files`
        for field in list(data.keys()):
            if field not in files and field not in preserve:
                del data[field]

        for field, field_files in files.lists():
            file_entries = []
            existing_field_data = data.get(field, [])
            if not isinstance(existing_field_data, list):
                existing_field_data = [existing_field_data]

            for field_file in field_files:
                if getattr(field_file, 'is_session_file', False):
                    for entry in existing_field_data:
                        if entry['name'] == field_file.name and entry['size'] == field_file.size:
                            file_entries.append(entry)
                            break
                    continue

                file_entries.append(self.store_upload(field_file))

            if file_entries:
                data[field] = file_entries if len(file_entries) > 1 else file_entries[0]
        self.cfp_session['files'][self.identifier] = data


class GenericFlowStep:
    @cached_property
    def config(self):
        return self.event.cfp_flow.config.get('steps', {}).get(self.identifier, {})

    @property
    def title(self):
        return i18n_string(self.config.get('title', self._title), self.event.locales)

    @property
    def text(self):
        return i18n_string(self.config.get('text', self._text), self.event.locales)

    def get_extra_form_kwargs(self):
        # Used for form kwargs that do not depend on the request/event, but should
        # always be used, particularly in the CfP editor
        return {}

    def is_draft_save_action(self):
        return self.request.method == 'POST' and self.request.POST.get('action') == 'draft'

    def should_use_non_strict_validation(self):
        if self.request.method != 'POST':
            return False
        if self.is_draft_save_action():
            return True
        current_step = getattr(getattr(self.request, 'resolver_match', None), 'kwargs', {}).get('step')
        return (
            self.request.POST.get('action') == 'submit'
            and current_step == self.identifier
            and bool(self.get_next_applicable(self.request))
        )

    def get_form_kwargs(self):
        return {
            'event': self.request.event,
            'field_configuration': self.config.get('fields'),
            'not_strict': self.should_use_non_strict_validation(),
            'draft_save': self.is_draft_save_action(),
            **self.get_extra_form_kwargs(),
        }

    def get_context_data(self, **kwargs):
        result = super().get_context_data(**kwargs)
        text = self.text
        if isinstance(getattr(text, 'data', None), dict):
            for lang in (
                get_current_event_language(),
                get_language(),
                settings.LANGUAGE_CODE,
            ):
                if not lang:
                    continue
                matched = (
                    lang
                    if lang in text.data
                    else (
                        lang.split('-')[0]
                        if '-' in lang and lang.split('-')[0] in text.data
                        else None
                    )
                )
                if matched:
                    if text.data[matched] == '':
                        text = ''
                    break
                if text.localize(lang):
                    break
        result['text'] = text
        result['title'] = self.title
        return result


class InfoStep(GenericFlowStep, FormFlowStep):
    identifier = 'info'
    icon = 'paper-plane'
    form_class = InfoForm
    priority = 0

    def get_form_kwargs(self):
        result = super().get_form_kwargs()
        result['access_code'] = getattr(self.request, 'access_code', None)
        return result

    def get_form(self, from_storage=False):
        form = super().get_form(from_storage=from_storage)
        if not getattr(form, 'draft_save', False) or not form.is_bound:
            return form

        form_data = copy.deepcopy(form.data)
        if not form_data.get('title'):
            # Use an internal, language-independent sentinel for empty draft titles.
            form_data['title'] = AUTO_DRAFT_TITLE

        if 'submission_type' in form.fields and not form_data.get('submission_type'):
            # The singular access-code FK is gone. Fill a type the field already
            # offers, so a code that allows several types cannot be given
            # cfp.default_type when that type is not one of them.
            choices = list(form.fields['submission_type'].queryset)
            default_submission_type = None
            if choices:
                default_submission_type = (
                    allowed_choice(
                        choices,
                        form.default_values.get('submission_type'),
                        getattr(getattr(self.event, 'cfp', None), 'default_type', None),
                    )
                    or choices[0]
                )
            if default_submission_type:
                form_data['submission_type'] = str(default_submission_type.pk)

        form.data = form_data
        return form

    def get_form_initial(self):
        result = super().get_form_initial()
        for field, model in (('submission_type', SubmissionType), ('track', Track)):
            request_value = self.request.GET.get(field)
            if request_value:
                with suppress(AttributeError, TypeError):
                    pk = int(request_value.split('-')[0])
                    obj = model.objects.filter(event=self.request.event, pk=pk).first()
                    if obj:
                        result[field] = obj
        return result

    def done(self, request, draft=False):
        self.request = request
        form = self.get_form(from_storage=True)
        form.instance.event = self.event
        form.save()
        submission = form.instance
        submission.speakers.add(request.user)
        if draft:
            submission.state = SubmissionStates.DRAFT
            submission.save()
            messages.success(
                self.request,
                _('Your draft was saved. You can continue to edit it as long as the CfP is open.'),
            )
        else:
            submission.log_action('eventyay.submission.create', person=request.user)
            messages.success(
                self.request,
                _(
                    'Congratulations, you’ve submitted your proposal! You can continue to make changes to it '
                    'up to the submission deadline, and you will be notified of any changes or questions.'
                ),
            )

        access_code = getattr(request, 'access_code', None)
        if access_code:
            submission.access_code = access_code
            submission.save()
            access_code.redeemed = F('redeemed') + 1
            access_code.save(update_fields=['redeemed'])

        request.submission = submission

    @property
    def label(self):
        return phrases.base.general

    @property
    def _title(self):
        return STEP_INTRO_DEFAULTS['info']['title']

    @property
    def _text(self):
        return STEP_INTRO_DEFAULTS['info']['text']


class UserStep(GenericFlowStep, FormFlowStep):
    identifier = 'user'
    icon = 'user-circle-o'
    form_class = UserForm
    template_name = 'cfp/event/submission_user.html'
    priority = 49

    def is_applicable(self, request):
        return not request.user.is_authenticated

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        # Needed for support for external auth providers
        context['success_url'] = context['next_url']
        return context

    def done(self, request, draft=False):
        needs_login = not getattr(request.user, 'is_authenticated', False)
        if needs_login:
            form = self.get_form(from_storage=True)
            form.is_valid()
            uid = form.save()
            request.user = User.objects.filter(pk=uid).first()
        # This should never happen
        if not request.user or not request.user.is_active:  # pragma: no cover
            raise ValidationError(
                _('There was an error when logging in. Please contact the organizer for further help.'),
            )
        if needs_login:
            login(request, request.user, backend='django.contrib.auth.backends.ModelBackend')

    @property
    def label(self):
        return _('Account')

    @property
    def _title(self):
        return _('That’s it about your proposal! We now just need a way to contact you.')

    @property
    def _text(self):
        return _(
            'To create your proposal, you need an account on this page. '
            'This not only gives us a way to contact you, it also gives you the possibility '
            'to edit your proposal or to view its current state.'
        )


class ProfileStep(GenericFlowStep, FormFlowStep):
    identifier = 'profile'
    icon = 'address-card-o'
    form_class = SpeakerProfileForm
    template_name = 'cfp/event/submission_profile.html'
    priority = 75
    social_links_session_key = '_social_links'

    def is_completed(self, request):
        self.request = request
        if not self.get_form(from_storage=True).is_valid():
            return False
        if not request.event.cfp.request_social_links:
            return True
        # Drafts may omit required social links; final submit still enforces them.
        if self.is_draft_save_action():
            return True
        if request.event.cfp.require_social_links:
            stored = self.cfp_session.get('data', {}).get(self.social_links_session_key, [])
            return bool(stored)
        return True

    def get_form_kwargs(self):
        result = super().get_form_kwargs()
        user_data = copy.deepcopy(self.cfp_session.get('data', {}).get('user', {}))
        if user_data and user_data.get('user_id'):
            result['user'] = User.objects.filter(pk=user_data['user_id']).first()
        if not result.get('user') and self.request.user.is_authenticated:
            result['user'] = self.request.user
        user = result.get('user')
        result['name'] = user.fullname if user else user_data.get('register_name')
        result['read_only'] = False
        result['essential_only'] = True
        result['allow_save_as_default'] = True
        return result

    def get_extra_form_kwargs(self):
        return {'add_additional_speaker': True}

    def get_social_links_profile(self):
        user = self.get_form_kwargs().get('user')
        if user:
            return user.event_profile(self.request.event)
        return None

    def get_social_links_initial(self):
        stored = self.cfp_session.get('data', {}).get(self.social_links_session_key)
        if stored is not None:
            initial = []
            for link in stored:
                network = link.get('network', '')
                path = link.get('path')
                if not path and network and link.get('url'):
                    path = get_social_link_value(link.get('url', ''), network)
                initial.append({'network': network, 'path': path or ''})
            return initial
        return social_links_formset_initial(self.get_social_links_profile())

    def get_social_media_formset(self, data=None):
        if not self.request.event.cfp.request_social_links:
            return None
        return build_speaker_social_links_formset(
            profile=self.get_social_links_profile(),
            data=data,
            initial=None if data is not None else self.get_social_links_initial(),
        )

    def social_media_formset_is_valid(self, formset):
        if formset is None:
            return True
        if not formset.is_valid():
            return False
        if (
            self.request.event.cfp.require_social_links
            and not self.is_draft_save_action()
            and not formset_has_social_links(formset)
        ):
            formset.non_form_errors().append(_('Please add at least one social media link.'))
            return False
        return True

    def get_context_data(self, **kwargs):
        result = super().get_context_data(**kwargs)
        formset = kwargs.get('social_media_formset')
        if formset is None:
            formset = self.get_social_media_formset()
        result['social_media_formset'] = formset
        result['social_link_prefixes'] = social_link_prefixes() if formset is not None else {}
        result['show_social_links'] = formset is not None

        field_texts = get_flow_field_texts(self.event, 'social_links', self.request.LANGUAGE_CODE)
        result['social_links_label'] = field_texts.label
        result['social_links_help_text'] = field_texts.help_text
        return result

    def post(self, request):
        self.request = request
        form = self.get_form()
        formset = self.get_social_media_formset(data=request.POST)
        action = request.POST.get('action', 'submit')
        form_valid = form.is_valid()
        # Persist only the validated crop, including on back navigation or
        # unrelated validation errors. Never stage a rejected photo or its EXIF.
        avatar_key = form.add_prefix('avatar')
        if avatar_key in form.files:
            if photo := form.cleaned_data.get('avatar'):
                form.files[avatar_key] = photo
            else:
                del form.files[avatar_key]

        if action == 'back':
            if form_valid and self.social_media_formset_is_valid(formset):
                self.set_data(form.cleaned_data)
                if formset is not None:
                    self.cfp_session['data'][self.social_links_session_key] = cleaned_social_links_from_formset(formset)
            if form.files:
                # Keep the last accepted crop when a replacement failed validation.
                self.set_files(form.files, preserve=(avatar_key,) if 'avatar' in form.errors else ())
            prev_url = self.get_prev_url(request)
            return redirect(prev_url) if prev_url else redirect_to_local_url(request.path)

        formset_valid = self.social_media_formset_is_valid(formset)

        if not form_valid or not formset_valid:
            # Merge any newly uploaded files into the session and remove session
            # marker files from form.files so they aren't incorrectly accessed later.
            self.handle_invalid_form_files(form)
            warning_messages = getattr(form, 'warning_messages', None) or []
            for warning in filter(None, warning_messages):
                messages.warning(self.request, warning)
            form.hide_top_errors = not form.non_field_errors()
            return self.render(form=form, social_media_formset=formset)
        self.set_data(form.cleaned_data)
        if formset is not None:
            self.cfp_session['data'][self.social_links_session_key] = cleaned_social_links_from_formset(formset)
        self.set_files(form.files)
        next_url = self.get_next_url(request)
        return redirect(next_url) if next_url else redirect_to_local_url(request.path)

    def done(self, request, draft=False):
        form = self.get_form(from_storage=True)
        form.is_valid()
        form.user = request.user
        # SubmitWizard undoes a default photo copy if its transaction rolls back later.
        rollback_forms = getattr(request, 'default_photo_rollback_forms', None)
        if rollback_forms is not None:
            rollback_forms.append(form)
        form.save()
        for warning in getattr(form, 'warning_messages', ()):
            messages.warning(request, warning)

        additional_speaker = (form.cleaned_data.get('additional_speaker') or '').strip()
        submission = getattr(request, 'submission', None)
        if not draft and additional_speaker and submission:
            try:
                submission.send_invite(to=additional_speaker, _from=request.user)
            except ValidationError as exception:
                messages.warning(request, exception.message if hasattr(exception, 'message') else str(exception))
            except SendMailException as exception:
                logger.warning('Failed to send co-speaker invite email: %s', exception)
                messages.warning(request, phrases.cfp.submission_email_fail)

        if request.event.cfp.request_social_links:
            profile = request.user.event_profile(request.event)
            stored = self.cfp_session.get('data', {}).get(self.social_links_session_key, [])
            from django.db import transaction

            with transaction.atomic():
                profile.social_links.all().delete()
                if stored:
                    from eventyay.base.models import SpeakerSocialLink

                    SpeakerSocialLink.objects.bulk_create(
                        [
                            SpeakerSocialLink(profile=profile, network=link['network'], url=link['url'])
                            for link in stored
                            if link.get('network') and link.get('url')
                        ]
                    )

    @property
    def label(self):
        return _('Profile')

    @property
    def _title(self):
        return STEP_INTRO_DEFAULTS['profile']['title']

    @property
    def _text(self):
        return STEP_INTRO_DEFAULTS['profile']['text']


DEFAULT_STEPS = (
    InfoStep,
    UserStep,
    ProfileStep,
)


class CfPFlow:
    """An event's CfPFlow contains the list of CfP steps.

    The ``event`` attribute contains the related event and is the only one required
    for instantiation.
    The ``steps`` attribute contains a (linked) list of BaseCfPStep instances.
    The ``steps_dict`` attribute contains an OrderedDict of the same steps.
    The ``config`` attribute contains the additional user configuration, primarily
    from the CfP editor.

    When instantiated with a request during submission time, it will only show
    the forms relevant to the current request. When instantiated without a
    request, for the CfP editor, it will contain all steps.
    """

    def __init__(self, event):
        self.event = event
        data = event.cfp.settings['flow']
        self.config = self.get_config(data)

        steps = [step(event=event) for step in DEFAULT_STEPS]
        for __, response in cfp_steps.send_robust(self.event):
            for step_class in response:
                steps.append(step_class(event=event))
        steps = sorted(steps, key=lambda step: step.priority)
        self.steps_dict = OrderedDict()
        for step in steps:
            self.steps_dict[step.identifier] = step
        previous_step = None
        for step in steps:
            step._previous = previous_step
            if previous_step:
                previous_step._next = step
            previous_step = step

    def get_config(self, data, json_compat=False):
        if isinstance(data, str) and data:
            data = json.loads(data)
        if not isinstance(data, dict):
            return {}

        config = {'steps': {}}
        steps = data.get('steps', {})
        if isinstance(steps, list):  # This is what we get from the editor
            for entry in steps:
                config['steps'][entry['identifier']] = self._get_step_config_from_data(entry)
        else:
            for key, value in steps.items():
                config['steps'][key] = self._get_step_config_from_data(value)
        if json_compat:
            config = json.loads(json.dumps(config, cls=I18nJSONEncoder))
        return config

    def get_editor_config(self, json_compat=False):
        config = self.config
        locales = self.event.locales
        steps = []
        for step in self.steps:
            step_config = config.get('steps', {}).get(step.identifier, {})
            if not isinstance(step, GenericFlowStep) or step.identifier == 'user':
                continue
            steps.append(
                {
                    'icon': step.icon,
                    'icon_label': step.label,
                    'title': i18n_string(step_config.get('title', step.title), locales),
                    'text': i18n_string(step_config.get('text', step.text), locales),
                    'identifier': step.identifier,
                    'fields': [
                        {
                            'widget': field.widget.__class__.__name__,
                            'key': key,
                            'label': i18n_string(field.label, locales),
                            'help_text': i18n_string(
                                getattr(field, 'original_help_text', field.help_text),
                                locales,
                            ),
                            'added_help_text': i18n_string(
                                getattr(field, 'added_help_text', ''),
                                locales,
                            ),
                            'full_help_text': field.help_text,
                            'required': field.required,
                        }
                        for key, field in step.form_class(
                            event=self.event,
                            field_configuration=step_config.get('fields'),
                            **step.get_extra_form_kwargs(),
                        ).fields.items()
                    ],
                }
            )
        if json_compat:
            steps = json.loads(json.dumps(steps, cls=I18nJSONEncoder))
        return steps

    def get_config_json(self):
        return json.dumps(self.config, cls=I18nJSONEncoder)

    def save_config(self, data):
        if isinstance(data, list) or (isinstance(data, dict) and 'steps' not in data):
            data = {'steps': data}
        data = self.get_config(data, json_compat=True)
        with transaction.atomic():
            if self.event.cfp.pk:
                locked_cfp = type(self.event.cfp).objects.select_for_update().get(pk=self.event.cfp.pk)
                self.event.cfp.settings = locked_cfp.settings
            _, existing_sv = get_flow_field_entry(self.event, 'session_videos', create=False)
            if existing_sv and data:
                info_step = data.setdefault('steps', {}).setdefault('info', {})
                info_fields = info_step.setdefault('fields', [])
                if isinstance(info_fields, list) and not any(
                    isinstance(f, dict) and f.get('key') == 'session_videos' for f in info_fields
                ):
                    info_fields.append(json.loads(json.dumps(existing_sv, cls=I18nJSONEncoder)))
            self.event.cfp.settings['flow'] = data
            self.event.cfp.save(update_fields=['settings'] if self.event.cfp.pk else None)
            self.config = data
            _, saved_sv = get_flow_field_entry(self.event, 'session_videos', create=False)
            if saved_sv != existing_sv and self.event.pk:
                # Local import avoids circular import with eventyay.submission.forms.question.
                from eventyay.common.session_video import sync_session_video_question_texts

                sync_session_video_question_texts(self.event)

    def reset(self):
        # Local import avoids circular import with eventyay.submission.forms.question.
        from eventyay.common.session_video import sync_session_video_question_texts

        with transaction.atomic():
            self.save_config(None)
            sync_session_video_question_texts(self.event)

    def _get_step_config_from_data(self, data):
        step_config = {}
        locales = self.event.locales
        for i18n_configurable in ('title', 'text', 'label'):
            if i18n_configurable in data:
                step_config[i18n_configurable] = i18n_string(data[i18n_configurable], locales)
        for configurable in ('icon',):
            if configurable in data:
                step_config[configurable] = data[configurable]

        step_config['fields'] = []
        for config_field in data.get('fields', []):
            field = {}
            for key in ('help_text', 'request', 'required', 'key', 'label'):
                if key in config_field:
                    field[key] = (
                        i18n_string(config_field[key], locales)
                        if key in ('help_text', 'label')
                        else config_field[key]
                    )
            step_config['fields'].append(field)
        return step_config

    @property
    def steps(self):
        return list(self.steps_dict.values())
