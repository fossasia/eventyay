import datetime as dt
import hashlib
import json
import logging
from collections.abc import Mapping
from pathlib import Path
from typing import TypedDict
from urllib.parse import urlparse

import requests
from django.conf import settings as django_settings
from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.core.validators import validate_email
from django.db import DataError, IntegrityError, OperationalError, models, transaction
from django.utils.crypto import get_random_string
from django.utils.dateparse import parse_datetime
from django.utils.text import slugify
from django.utils.timezone import is_naive, make_aware, now
from django.utils.translation import gettext as _
from django_scopes import scope, scopes_disabled

from eventyay.base.i18n import language
from eventyay.base.import_utils import normalize_header_value
from eventyay.base.models import (
    Answer,
    AnswerOption,
    CachedFile,
    Event,
    Room,
    SpeakerProfile,
    SpeakerSocialLink,
    Submission,
    Tag,
    Track,
    User,
)
from eventyay.base.models.profile import SPEAKER_PHOTO_FIELDS, give_account_first_name
from eventyay.base.models.question import (
    TalkQuestion,
    TalkQuestionRequired,
    TalkQuestionTarget,
    TalkQuestionVariant,
)
from eventyay.base.models.resource import create_slide_resource, delete_slide_resources
from eventyay.base.models.submission import SpeakerRole, SubmissionStates
from eventyay.base.models.type import SubmissionType
from eventyay.base.operational_logging import OUTCOME_FAILURE, log_event
from eventyay.base.services.email_claims import (
    acquire_email_claim_lock,
    find_email_claim_owner,
    is_email_claimed_by_other_user,
    lock_user_nowait,
)
from eventyay.base.services.orderimport import parse_csv
from eventyay.base.services.tasks import ProfiledEventTask
from eventyay.celery_app import app
from eventyay.common.session_video import activate_imported_session_video_question, import_submission_video_urls
from eventyay.common.social_links import parse_social_links_from_csv
from eventyay.common.text.rich_text import is_empty_rich_text
from eventyay.consts import SizeKey
from eventyay.helpers.countries import CachedCountries
from eventyay.person.photos import MAX_BYTES, prepare_speaker_photo


class AmbiguousTimeError(ValueError):
    pass

class NonExistentTimeError(ValueError):
    pass

logger = logging.getLogger(__name__)

USER_CODE_MAX_LENGTH = User._meta.get_field('code').max_length or 16
USER_FULLNAME_MAX_LENGTH = User._meta.get_field('fullname').max_length or 255
SUBMISSION_CODE_MAX_LENGTH = Submission._meta.get_field('code').max_length or 16
ROOM_NAME_MAX_LENGTH = Room._meta.get_field('name').max_length or 100
TRACK_NAME_MAX_LENGTH = Track._meta.get_field('name').max_length or 200

# A rotating palette of distinct colours used when auto-creating tracks during import.
_TRACK_AUTO_COLORS = [
    '#3498db',
    '#2ecc71',
    '#e67e22',
    '#9b59b6',
    '#e74c3c',
    '#1abc9c',
    '#f39c12',
    '#2980b9',
    '#27ae60',
    '#8e44ad',
]
NORMALIZED_SPEAKER_SETTINGS = {
    key: f'csv:{key}'
    for key in (
        'full_name',
        'first_name',
        'last_name',
        'email',
        'biography',
        'job_title',
        'organization',
        'social_links',
        'identifier',
        'locale',
        'linked_submissions',
        'avatar_url',
        'avatar_source',
        'avatar_license',
        'is_featured',
        'featured_position',
    )
}
NORMALIZED_SUBMISSION_SETTINGS = {
    key: f'csv:{key}'
    for key in (
        'title',
        'code',
        'abstract',
        'description',
        'submission_type',
        'track',
        'state',
        'tags',
        'duration',
        'content_locale',
        'do_not_record',
        'is_featured',
        'notes',
        'internal_notes',
        'start',
        'end',
        'linked_speakers',
        'speakers',
        'room',
        'slides_link',
        'slides_links',
    )
}
LEGACY_IMPORT_KEY_PREFIX = 'legacy-import'
LEGACY_PUBLIC_IMPORT_FIELDS = {'website', 'github', 'linkedin', 'twitter'}
LEGACY_PRIVATE_IMPORT_FIELDS = {
    'phone',
    'address',
    'city',
    'country',
    'location',
    'state',
    'zipcode',
    'zip',
}
LEGACY_IMPORT_QUESTION_DEFINITIONS = {
    TalkQuestionTarget.SPEAKER: {
        'website': {'label': _('Website'), 'variant': TalkQuestionVariant.URL, 'is_public': True},
        'github': {'label': _('GitHub'), 'variant': TalkQuestionVariant.URL, 'is_public': True},
        'linkedin': {'label': _('LinkedIn'), 'variant': TalkQuestionVariant.URL, 'is_public': True},
        'twitter': {'label': _('Twitter'), 'variant': TalkQuestionVariant.URL, 'is_public': True},
        'facebook': {'label': _('Facebook'), 'variant': TalkQuestionVariant.URL, 'is_public': False},
        'instagram': {'label': _('Instagram'), 'variant': TalkQuestionVariant.URL, 'is_public': False},
        'blog': {'label': _('Blog'), 'variant': TalkQuestionVariant.URL, 'is_public': False},
        'company': {'label': _('Company'), 'variant': TalkQuestionVariant.STRING, 'is_public': False},
        'job_title': {'label': _('Job title'), 'variant': TalkQuestionVariant.STRING, 'is_public': False},
        'phone': {'label': _('Phone'), 'variant': TalkQuestionVariant.STRING, 'is_public': False},
        'city': {'label': _('City'), 'variant': TalkQuestionVariant.STRING, 'is_public': False},
        'country': {'label': _('Country'), 'variant': TalkQuestionVariant.COUNTRY, 'is_public': False},
        'location': {'label': _('Location'), 'variant': TalkQuestionVariant.STRING, 'is_public': False},
    },
    TalkQuestionTarget.SUBMISSION: {
        'subtitle': {'label': _('Subtitle'), 'variant': TalkQuestionVariant.STRING, 'is_public': False},
        'level': {'label': _('Level'), 'variant': TalkQuestionVariant.STRING, 'is_public': False},
        'audience_level': {'label': _('Audience level'), 'variant': TalkQuestionVariant.STRING, 'is_public': False},
        'complexity': {'label': _('Complexity'), 'variant': TalkQuestionVariant.STRING, 'is_public': False},
        'room_notes': {'label': _('Room notes'), 'variant': TalkQuestionVariant.TEXT, 'is_public': False},
    },
}

class ImportExecutionError(Exception):
    pass

class ImportResult(TypedDict):
    created: int
    updated: int
    skipped: int
    errors: list[str]

def _sanitize_import_text(value) -> str:
    """Strip surrounding whitespace from imported text values."""
    return str(value or '').strip()

def _resolve_csv(mapping_value, record):
    if not mapping_value:
        return ''
    if mapping_value.startswith('csv:'):
        return _sanitize_import_text(record.get(mapping_value[4:]))
    if mapping_value.startswith('static:'):
        return mapping_value[7:]
    return ''

def _truthy(value):
    return value.lower() in ('yes', 'true', '1', 'ja', 'oui', 'y')

def _normalize_import_value(value, *, key=None):
    if value is None:
        return ''
    if isinstance(value, bool):
        return 'true' if value else 'false'
    if isinstance(value, (list, tuple)):
        normalized_parts = [_normalize_import_value(item, key=key) for item in value]
        separator = '\n' if key == 'slides_links' else ', '
        return separator.join(part for part in normalized_parts if part)
    if isinstance(value, dt.datetime):
        return value.isoformat()
    return str(value).strip()

def _normalize_import_record(record, settings):
    return {key: _normalize_import_value(record.get(key), key=key) for key in settings}

def _normalize_extra_key(key) -> str:
    key_str = str(key or '').strip()
    base = slugify(key_str, allow_unicode=True).replace('-', '_')
    key_hash = hashlib.md5(key_str.encode('utf-8')).hexdigest()[:6]
    if base:
        return f"{base}_{key_hash}"
    return key_hash

def _humanize_import_key(key: str) -> str:
    label_overrides = {
        'github': 'GitHub',
        'linkedin': 'LinkedIn',
        'twitter': 'Twitter',
        'facebook': 'Facebook',
        'instagram': 'Instagram',
    }
    if key in label_overrides:
        return label_overrides[key]
    return key.replace('_', ' ').strip().capitalize()

def _normalize_import_extras(extras) -> dict:
    if not isinstance(extras, dict):
        return {}

    normalized = {}
    for key, value in extras.items():
        normalized_key = _normalize_extra_key(key)
        if not normalized_key or value in (None, '', [], {}):
            continue
        normalized[normalized_key] = value
    return normalized

def _infer_question_variant(key: str, value) -> str:
    key = key.lower()
    if isinstance(value, bool):
        return TalkQuestionVariant.BOOLEAN
    if key in {'country'} or key.endswith('_country'):
        return TalkQuestionVariant.COUNTRY
    if key in {'website', 'github', 'linkedin', 'twitter', 'facebook', 'instagram', 'blog'}:
        return TalkQuestionVariant.URL
    if isinstance(value, str) and (value.strip().startswith('http://') or value.strip().startswith('https://')):
        return TalkQuestionVariant.URL
    if isinstance(value, str) and ('\n' in value or len(value.strip()) > 200):
        return TalkQuestionVariant.TEXT
    return TalkQuestionVariant.STRING

def _build_import_question_definition(target: str, key: str, value) -> dict:
    registry = LEGACY_IMPORT_QUESTION_DEFINITIONS.get(target, {})
    definition = registry.get(key, {})
    return {
        'label': definition.get('label') or _humanize_import_key(key),
        'variant': definition.get('variant') or _infer_question_variant(key, value),
        'is_public': definition.get('is_public', key in LEGACY_PUBLIC_IMPORT_FIELDS),
        'contains_personal_data': definition.get(
            'contains_personal_data',
            key in LEGACY_PRIVATE_IMPORT_FIELDS,
        ),
    }

def _build_import_question_key(target: str, key: str) -> str:
    return f'{LEGACY_IMPORT_KEY_PREFIX}:{target}:{key}'

def _next_import_question_position(event: Event, target: str, caches: dict) -> int:
    positions = caches.setdefault('import_question_positions', {})
    if target not in positions:
        positions[target] = (
            TalkQuestion.all_objects.filter(event=event, target=target).aggregate(position=models.Max('position'))[
                'position'
            ]
            or 0
        )
    positions[target] += 1
    return positions[target]

def _upsert_import_question(event: Event, target: str, key: str, value, caches: dict) -> TalkQuestion:
    cache_key = (target, key)
    question_cache = caches.setdefault('import_questions', {})
    if cache_key in question_cache:
        return question_cache[cache_key]

    question = TalkQuestion.all_objects.filter(
        event=event,
        target=target,
        import_key=_build_import_question_key(target, key),
    ).first()
    definition = _build_import_question_definition(target, key, value)

    if question is None:
        question = TalkQuestion.objects.create(
            event=event,
            target=target,
            import_key=_build_import_question_key(target, key),
            is_imported=True,
            active=True,
            question_required=TalkQuestionRequired.OPTIONAL,
            variant=definition['variant'],
            question=definition['label'],
            is_public=definition['is_public'],
            contains_personal_data=definition['contains_personal_data'],
            position=_next_import_question_position(event, target, caches),
        )
    else:
        update_fields = []
        desired_values = {
            'question': definition['label'],
            'variant': definition['variant'],
            'is_imported': True,
            'active': True,
            'question_required': TalkQuestionRequired.OPTIONAL,
            'contains_personal_data': definition['contains_personal_data'],
        }
        if not question.import_key:
            desired_values['import_key'] = _build_import_question_key(target, key)
        for field_name, field_value in desired_values.items():
            if getattr(question, field_name) != field_value:
                setattr(question, field_name, field_value)
                update_fields.append(field_name)
        if update_fields:
            question.save(update_fields=update_fields)

    question_cache[cache_key] = question
    return question

_CHOICE_QUESTION_VARIANTS = frozenset(
    (TalkQuestionVariant.CHOICES, TalkQuestionVariant.MULTIPLE, TalkQuestionVariant.SELECT)
)

def _parse_question_mappings(settings: dict) -> list[tuple[int, str]]:
    question_mappings = []
    for key, value in settings.items():
        if key.startswith('question_') and value:
            try:
                question_id = int(key.split('_', 1)[1])
            except (ValueError, IndexError):
                continue
            question_mappings.append((question_id, value))
    return question_mappings

def _build_question_cache(event: Event, question_ids: set[int], *, target: str) -> dict:
    question_cache = {}
    if not question_ids:
        return question_cache
    questions = TalkQuestion.objects.filter(
        event=event,
        pk__in=question_ids,
        target=target,
        active=True,
    ).prefetch_related('options')
    for question in questions:
        option_lookup = None
        if question.variant in _CHOICE_QUESTION_VARIANTS:
            option_lookup = get_question_option_lookup(question)
        question_cache[question.pk] = (question, option_lookup)
    return question_cache

def _load_mapped_questions(event: Event, settings: dict, *, target: str) -> tuple[list[tuple[int, str]], dict]:
    question_mappings = _parse_question_mappings(settings)
    question_ids = {question_id for question_id, _ in question_mappings}
    question_cache = _build_question_cache(event, question_ids, target=target)
    question_mappings = [
        (question_id, value) for question_id, value in question_mappings if question_id in question_cache
    ]
    return question_mappings, question_cache

def _parse_new_question_specs(settings: dict) -> list[dict]:
    raw_specs = settings.get('new_questions') or []
    if isinstance(raw_specs, str):
        try:
            raw_specs = json.loads(raw_specs)
        except ValueError:
            return []
    if not isinstance(raw_specs, list):
        return []
    specs = []
    allowed_variants = {
        TalkQuestionVariant.STRING,
        TalkQuestionVariant.TEXT,
        TalkQuestionVariant.NUMBER,
        TalkQuestionVariant.BOOLEAN,
        TalkQuestionVariant.URL,
        TalkQuestionVariant.VIDEO,
        TalkQuestionVariant.DATE,
        TalkQuestionVariant.DATETIME,
        TalkQuestionVariant.COUNTRY,
        TalkQuestionVariant.PHONE_NUMBER,
        TalkQuestionVariant.CHOICES,
        TalkQuestionVariant.MULTIPLE,
        TalkQuestionVariant.SELECT,
    }
    for item in raw_specs:
        if not isinstance(item, dict):
            continue
        header = str(item.get('header') or '').strip()
        label = str(item.get('label') or header).strip()
        mapping = str(item.get('mapping') or '').strip()
        variant = str(item.get('variant') or TalkQuestionVariant.STRING).strip()
        if not header or not label:
            continue
        if variant not in allowed_variants:
            variant = TalkQuestionVariant.STRING
        if not mapping:
            mapping = f'csv:{header}'
        if not mapping.startswith('csv:'):
            continue
        specs.append(
            {
                'header': header,
                'label': label[:800],
                'variant': variant,
                'mapping': mapping,
            }
        )
    return specs

def _question_label_keys(question: TalkQuestion) -> set[str]:
    text = question.question
    labels = [str(text)]
    data = getattr(text, 'data', None)
    if isinstance(data, Mapping):
        labels.extend(str(value) for value in data.values() if value)
    return {normalize_header_value(label) for label in labels if label}

def _find_question_by_label(event: Event, target: str, label: str) -> TalkQuestion | None:
    needle = normalize_header_value(label)
    if not needle:
        return None
    matches = []
    for question in TalkQuestion.all_objects.filter(event=event, target=target):
        if needle in _question_label_keys(question):
            matches.append(question)

    active_matches = [q for q in matches if q.active]
    if len(active_matches) == 1:
        return active_matches[0]

    if len(active_matches) > 1 or (not active_matches and len(matches) > 1):
        raise ImportExecutionError(
            _(
                'Ambiguous question mapping for "{label}": multiple active questions match this name. '
                'Please use explicit mapping instead.'
            ).format(label=label)
        )

    if len(matches) == 1:
        return matches[0]
    return None

def _get_or_create_csv_question(event: Event, target: str, spec: dict, caches: dict) -> TalkQuestion:
    if target == TalkQuestionTarget.SUBMISSION and spec.get('variant') == TalkQuestionVariant.VIDEO:
        return activate_imported_session_video_question(event)
    existing = _find_question_by_label(event, target, spec['label'])
    if existing:
        if spec.get('variant') and existing.variant != spec['variant']:
            raise ImportExecutionError(
                _(
                    'Cannot map column "{header}" to existing question "{label}" because the column type '
                    '({new_variant}) does not match the existing question type ({old_variant}).'
                ).format(
                    header=spec['header'],
                    label=spec['label'],
                    new_variant=spec['variant'],
                    old_variant=existing.variant,
                )
            )
        if not existing.active:
            existing.active = True
            existing.save(update_fields=['active'])
            _track_question_setup(caches, existing, reactivated=True)
        return existing
    key = _normalize_extra_key(spec['label']) or 'custom_field'
    cache_key = (target, key)
    created_cache = caches.setdefault('import_questions', {})
    if cache_key in created_cache:
        return created_cache[cache_key]
    import_key = _build_import_question_key(target, key)
    question = TalkQuestion.all_objects.filter(event=event, target=target, import_key=import_key).first()
    created = False
    if question is None:
        try:
            with transaction.atomic():
                question = TalkQuestion.objects.create(
                    event=event,
                    target=target,
                    import_key=import_key,
                    is_imported=False,
                    active=True,
                    question_required=TalkQuestionRequired.OPTIONAL,
                    variant=spec['variant'],
                    question=spec['label'],
                    is_public=False,
                    contains_personal_data=False,
                    is_visible_to_reviewers=True,
                    position=_next_import_question_position(event, target, caches),
                )
            created = True
        except IntegrityError:
            question = TalkQuestion.all_objects.get(event=event, target=target, import_key=import_key)
    if created:
        _track_question_setup(caches, question, created=True)
    else:
        if spec.get('variant') and question.variant != spec['variant']:
            raise ImportExecutionError(
                _(
                    'Cannot map column "{header}" to existing question "{label}" because the column type '
                    '({new_variant}) does not match the existing question type ({old_variant}).'
                ).format(
                    header=spec['header'],
                    label=spec['label'],
                    new_variant=spec['variant'],
                    old_variant=question.variant,
                )
            )
        if not question.active:
            question.active = True
            question.save(update_fields=['active'])
            _track_question_setup(caches, question, reactivated=True)
    created_cache[cache_key] = question
    return question

def _track_question_setup(caches: dict, question: TalkQuestion, *, created=False, reactivated=False) -> None:
    setup = caches.setdefault('question_setup', {'created': [], 'reactivated': []})
    if created and question.pk not in setup['created']:
        setup['created'].append(question.pk)
    if reactivated and question.pk not in setup['reactivated'] and question.pk not in setup['created']:
        setup['reactivated'].append(question.pk)


def _rollback_unused_question_setup(event: Event, caches: dict) -> None:
    setup = caches.get('question_setup') or {}
    created_ids = list(setup.get('created') or [])
    reactivated_ids = list(setup.get('reactivated') or [])
    if created_ids:
        TalkQuestion.all_objects.filter(event=event, pk__in=created_ids).delete()
    if reactivated_ids:
        TalkQuestion.all_objects.filter(event=event, pk__in=reactivated_ids).update(active=False)


def _apply_new_question_mappings(
    event: Event,
    settings: dict,
    question_mappings: list[tuple[int, str]],
    question_cache: dict,
    *,
    target: str,
    caches: dict,
) -> tuple[list[tuple[int, str]], dict]:
    mapped_ids = {question_id for question_id, _mapping in question_mappings}
    for spec in _parse_new_question_specs(settings):
        question = _get_or_create_csv_question(event, target, spec, caches)
        if question.pk in mapped_ids:
            continue
        question_mappings.append((question.pk, spec['mapping']))
        option_lookup = None
        if question.variant in _CHOICE_QUESTION_VARIANTS:
            option_lookup = get_question_option_lookup(question)
        question_cache[question.pk] = (question, option_lookup)
        mapped_ids.add(question.pk)
    return question_mappings, question_cache

def _option_lookup_for_question(question: TalkQuestion, option_lookup: dict | None) -> dict:
    if option_lookup is not None:
        return option_lookup
    return get_question_option_lookup(question)

def _discard_created_choice_options(created_options: list[tuple[dict, str]]) -> None:
    for lookup, key in created_options:
        lookup.pop(key, None)


def _matched_choice_options(
    answer_text: str,
    question: TalkQuestion,
    option_lookup: dict | None,
    *,
    created_options: list[tuple[dict, str]] | None = None,
) -> list:
    lookup = _option_lookup_for_question(question, option_lookup)
    if question.variant == TalkQuestionVariant.MULTIPLE:
        values = [opt.strip() for opt in answer_text.split(',') if opt.strip()]
    else:
        values = [answer_text.strip()] if answer_text.strip() else []

    matched = []
    for value in values:
        option_key = value.casefold()
        if option_key in lookup or not question.import_key:
            matched.extend(resolve_question_options(question, value, lookup))
            continue
        option = AnswerOption.objects.create(question=question, answer=value)
        lookup[option_key] = option
        if created_options is not None:
            created_options.append((lookup, option_key))
        matched.append(option)
    return matched

def _resolve_country_code(value: str) -> str:
    raw = _sanitize_import_text(value)
    if not raw:
        return ''
    countries = CachedCountries().countries
    code = raw.upper()
    if len(code) == 2 and code in countries:
        return code
    needle = raw.casefold()
    for iso, name in countries.items():
        if str(name).casefold() == needle:
            return iso
    return code

def _serialize_answer_value(value, variant: str) -> str:
    if variant == TalkQuestionVariant.BOOLEAN:
        if isinstance(value, bool):
            return 'True' if value else 'False'
        if not str(value).strip():
            return ''
        return 'True' if _truthy(str(value).strip().lower()) else 'False'

    if isinstance(value, dict):
        return json.dumps(value, sort_keys=True)
    if isinstance(value, (list, tuple)):
        return ', '.join(str(item).strip() for item in value if str(item).strip())

    answer_value = _sanitize_import_text(value)
    if variant == TalkQuestionVariant.COUNTRY:
        return _resolve_country_code(answer_value)
    return answer_value

def _split_slide_links(value: str) -> list[str]:
    if not value:
        return []
    slide_links = []
    for line in value.splitlines():
        for item in line.split(','):
            cleaned = item.strip()
            if cleaned:
                slide_links.append(cleaned)
    return slide_links

def _dedupe_preserving_order(values: list[str]) -> list[str]:
    seen = set()
    result = []
    for value in values:
        if value in seen:
            continue
        seen.add(value)
        result.append(value)
    return result

def _is_pdf_link(value: str) -> bool:
    return Path(urlparse(value).path).suffix.lower() == '.pdf'

def import_speaker_records(event: Event, records, acting_user) -> ImportResult:
    created = 0
    updated = 0
    skipped = 0
    errors = []
    caches = {'import_questions': {}, 'import_question_positions': {}}

    with scope(event=event):
        for row_num, record in enumerate(records, start=1):
            try:
                normalized_record = _normalize_import_record(record, NORMALIZED_SPEAKER_SETTINGS)
                normalized_record['speaker_extras'] = record.get('speaker_extras') if isinstance(record, dict) else None
                was_created = _import_speaker_row(
                    event,
                    NORMALIZED_SPEAKER_SETTINGS,
                    normalized_record,
                    acting_user,
                    caches=caches,
                )
                if was_created:
                    created += 1
                else:
                    updated += 1
            except ImportExecutionError as error:
                skipped += 1
                errors.append(_('Row {row}: {error}').format(row=row_num, error=error))
            except (IntegrityError, DataError):
                skipped += 1
                logger.exception('Speaker import database error at row %s for event %s', row_num, event.slug)
                errors.append(
                    _('Row {row}: A database error occurred while importing this speaker.').format(row=row_num)
                )

    return {'created': created, 'updated': updated, 'skipped': skipped, 'errors': errors}

def import_submission_records(event: Event, records, acting_user) -> ImportResult:
    submission_types = list(SubmissionType.objects.filter(event=event))
    tracks = list(Track.objects.filter(event=event))
    rooms = list(Room.objects.filter(event=event))
    caches = {
        'submission_types': submission_types,
        'tracks': tracks,
        'rooms': rooms,
        'valid_states': {choice[0] for choice in SubmissionStates.get_choices()},
        'default_sub_type': submission_types[0] if submission_types else None,
        'question_mappings': [],
        'question_cache': {},
        'import_questions': {},
        'import_question_positions': {},
    }
    speaker_cache = {}
    created = 0
    updated = 0
    skipped = 0
    errors = []

    with scope(event=event):
        for row_num, record in enumerate(records, start=1):
            try:
                normalized_record = _normalize_import_record(record, NORMALIZED_SUBMISSION_SETTINGS)
                if isinstance(record, dict):
                    normalized_record['submission_extras'] = record.get('submission_extras')
                    normalized_record['room_metadata'] = record.get('room_metadata')
                    normalized_record['scheduled_public'] = record.get('scheduled_public')
                was_created = _import_submission_row(
                    event,
                    NORMALIZED_SUBMISSION_SETTINGS,
                    normalized_record,
                    acting_user,
                    speaker_cache,
                    caches,
                )
                if was_created:
                    created += 1
                else:
                    updated += 1
            except ImportExecutionError as error:
                skipped += 1
                errors.append(_('Row {row}: {error}').format(row=row_num, error=error))
            except (IntegrityError, DataError):
                skipped += 1
                logger.exception('Session import database error at row %s for event %s', row_num, event.slug)
                errors.append(
                    _('Row {row}: A database error occurred while importing this session.').format(row=row_num)
                )

    return {'created': created, 'updated': updated, 'skipped': skipped, 'errors': errors}

def _normalize_speaker_identifier(identifier: str) -> str:
    normalized = identifier.strip()
    if not normalized:
        return ''
    if len(normalized) > USER_CODE_MAX_LENGTH:
        return ''
    return normalized

def _find_submission_by_ref(event, ref):
    ref = ref.strip()
    if not ref:
        return None
    qs = Submission.objects.filter(event=event)
    sub = qs.filter(code__iexact=ref).first()
    if sub:
        return sub
    try:
        by_pk = qs.filter(pk=int(ref)).first()
        if by_pk:
            return by_pk
    except (ValueError, TypeError):
        pass
    return qs.filter(title__iexact=ref).first()

def _find_user_for_speaker(event, ref):
    ref = ref.strip()
    if not ref:
        return None
    profile = SpeakerProfile.objects.filter(event=event, user__code__iexact=ref).select_related('user').first()
    if profile:
        return profile.user
    user = User.objects.filter(code__iexact=ref).first()
    if user:
        return user
    user = User.objects.filter(email__iexact=ref).first()
    if user:
        return user
    active = SpeakerProfile.objects.filter(event=event, removed_at__isnull=True).select_related('user')
    # The event name wins. The account name still finds a speaker who goes by
    # another name here, so a re-import does not create a second account.
    profile = (
        active.filter(display_name__iexact=ref).first() or active.filter(user__fullname__iexact=ref).first()
    )
    if profile:
        return profile.user
    return None

def _normalize_email_address(value: str) -> str:
    normalized = value.strip().lower()
    if not normalized:
        return ''
    try:
        validate_email(normalized)
    except ValidationError:
        return ''
    return normalized

def _split_csv_values(raw_value: str) -> list[str]:
    if not raw_value:
        return []
    values = []
    for value in raw_value.split(','):
        stripped = value.strip()
        if stripped:
            values.append(stripped)
    return values

def _zip_speaker_refs_and_names(linked_speakers: str, speakers_val: str) -> list[tuple[str, str]]:
    refs = _split_csv_values(linked_speakers)
    names = _split_csv_values(speakers_val)
    if refs and names and len(refs) == len(names):
        return list(zip(refs, names, strict=True))
    pairs: list[tuple[str, str]] = []
    pairs.extend((ref, '') for ref in refs)
    pairs.extend(('', name) for name in names)
    return pairs

def _speaker_cache_key(speaker_ref: str, speaker_name: str) -> str:
    normalized_ref = speaker_ref.strip().lower()
    if normalized_ref:
        return f'ref:{normalized_ref}'
    normalized_name = speaker_name.strip().lower()
    if normalized_name:
        return f'name:{normalized_name}'
    return ''

def _lock_user_nowait_or_raise(user_id: int) -> User | None:
    try:
        return lock_user_nowait(user_id)
    except OperationalError as exc:
        raise ImportExecutionError(
            _('The account for this email address is currently being updated. Please try again.')
        ) from exc


def _upsert_session_speaker(
    event,
    speaker_ref: str,
    speaker_name: str,
    locked_user_ids: set[int] | None = None,
):
    normalized_ref = speaker_ref.strip()
    normalized_name = speaker_name.strip()[:USER_FULLNAME_MAX_LENGTH] if speaker_name else ''

    user = None
    if normalized_ref:
        user = _find_user_for_speaker(event, normalized_ref)
    if not user and normalized_name:
        user = _find_user_for_speaker(event, normalized_name)

    normalized_email = _normalize_email_address(normalized_ref) if normalized_ref else ''
    if not user and normalized_email:
        user = find_email_claim_owner(normalized_email)
    normalized_identifier = ''
    if normalized_ref and not normalized_email:
        normalized_identifier = _normalize_speaker_identifier(normalized_ref)

    with transaction.atomic():
        locked_user_id = None
        if user:
            if locked_user_ids is None or user.pk in locked_user_ids:
                locked_user = User.objects.select_for_update().only('pk').filter(pk=user.pk).first()
            else:
                locked_user = _lock_user_nowait_or_raise(user.pk)
            if locked_user is not None:
                locked_user_id = locked_user.pk
                user.refresh_from_db()
            else:
                user = None
        if normalized_email:
            acquire_email_claim_lock(normalized_email)
        if not user and normalized_email:
            user = find_email_claim_owner(normalized_email)
            if user is not None and user.pk != locked_user_id:
                locked_user = _lock_user_nowait_or_raise(user.pk)
                if locked_user is None:
                    user = None
                else:
                    user.refresh_from_db()
        if user:
            update_fields = []
            if (
                normalized_email
                and not user.email
                and not is_email_claimed_by_other_user(normalized_email, user.pk)
            ):
                user.email = normalized_email
                update_fields.append('email')
            if (
                normalized_identifier
                and not user.code
                and not User.objects.filter(code__iexact=normalized_identifier).exclude(pk=user.pk).exists()
            ):
                user.code = normalized_identifier
                update_fields.append('code')
            if update_fields:
                user.save(update_fields=update_fields)
            give_account_first_name(user, normalized_name)
        else:
            fallback_name = normalized_name
            if not fallback_name:
                fallback_name = normalized_identifier or (normalized_email.split('@', 1)[0] if normalized_email else '')
            if not fallback_name:
                return None
            create_email = normalized_email or None
            existing_user = find_email_claim_owner(create_email) if create_email else None
            if existing_user:
                user = existing_user
            else:
                create_code = normalized_identifier or None
                if create_code and User.objects.filter(code__iexact=create_code).exists():
                    create_code = None
                user = User.objects.create_user(
                    password=get_random_string(32),
                    email=create_email,
                    fullname=fallback_name[:USER_FULLNAME_MAX_LENGTH],
                    code=create_code,
                    pw_reset_token=get_random_string(32),
                    pw_reset_time=now() + dt.timedelta(days=60),
                )

    profile, _created = SpeakerProfile.objects.get_or_create(user=user, event=event)
    if normalized_name and not profile.removed_at and profile.display_name != normalized_name:
        profile.display_name = normalized_name
        profile.save(update_fields=['display_name'])
    return user

@app.task(base=ProfiledEventTask, bind=True, throws=(ImportExecutionError,))
def import_speakers(self, event: Event, fileid: str, settings: dict, locale: str, user_id) -> ImportResult:
    try:
        cf = CachedFile.objects.get(id=fileid)
    except CachedFile.DoesNotExist:
        log_event(
            'talk',
            'import.error',
            OUTCOME_FAILURE,
            error_code='file_missing',
            event_id=getattr(event, 'pk', None),
        )
        raise ImportExecutionError(
            _('The uploaded speaker file could not be found. Please upload it again and restart the import.')
        )
    imported_any = False
    caches = {}
    try:
        acting_user = User.objects.get(pk=user_id)
        with language(locale, event.settings.region):
            with scope(event=event):
                parsed = parse_csv(cf.file, django_settings.MAX_SIZE_CONFIG[SizeKey.UPLOAD_SIZE_CSV])
                if parsed is None:
                    raise ImportExecutionError(_('Could not parse the CSV file.'))
                parsed = list(parsed)

                total = len(parsed)

                question_mappings, question_cache = _load_mapped_questions(
                    event, settings, target=TalkQuestionTarget.SPEAKER
                )
                caches = {
                    'question_mappings': question_mappings,
                    'question_cache': question_cache,
                    'import_questions': {},
                    'import_question_positions': {},
                }
                question_mappings, question_cache = _apply_new_question_mappings(
                    event,
                    settings,
                    question_mappings,
                    question_cache,
                    target=TalkQuestionTarget.SPEAKER,
                    caches=caches,
                )
                caches['question_mappings'] = question_mappings
                caches['question_cache'] = question_cache

                created = 0
                updated = 0
                skipped = 0
                errors = []

                for row_num, record in enumerate(parsed, start=2):
                    if total > 0 and (row_num - 2) % max(1, total // 10) == 0:
                        self.update_state(state='PROGRESS', meta={'value': round((row_num - 2) / total * 100)})
                    try:
                        was_created = _import_speaker_row(event, settings, record, acting_user, caches=caches)
                        imported_any = True
                        if was_created:
                            created += 1
                        else:
                            updated += 1
                    except ImportExecutionError as e:
                        skipped += 1
                        errors.append(_('Row {row}: {error}').format(row=row_num, error=e))
                    except (IntegrityError, DataError):
                        skipped += 1
                        logger.exception('Speaker import database error at row %s for event %s', row_num, event.slug)
                        errors.append(
                            _('Row {row}: A database error occurred while importing this speaker.').format(row=row_num)
                        )

                logger.info(
                    'Speaker import for event %s: created=%d, updated=%d, skipped=%d',
                    event.slug,
                    created,
                    updated,
                    skipped,
                )
    finally:
        if not imported_any and caches.get('question_setup'):
            with scope(event=event):
                _rollback_unused_question_setup(event, caches)
        cf.delete()
    return {'created': created, 'updated': updated, 'skipped': skipped, 'errors': errors}

def _apply_user_optional_fields(user, *, locale_val, identifier):
    """Apply optional field updates to a User instance and return changed field names."""
    update_fields = []
    if locale_val:
        user.locale = locale_val
        update_fields.append('locale')
    if identifier:
        if (
            identifier
            and not user.code
            and not User.objects.filter(
                code__iexact=identifier,
            )
            .exclude(pk=user.pk)
            .exists()
        ):
            user.code = identifier
            update_fields.append('code')
    return update_fields

def _normalize_avatar_url(value: str) -> str:
    avatar_url = (value or '').strip()
    if avatar_url.startswith('//'):
        avatar_url = f'https:{avatar_url}'
    parsed = urlparse(avatar_url)
    if parsed.scheme in {'http', 'https'} and parsed.netloc:
        return avatar_url
    return ''

def _set_external_avatar_url(profile: SpeakerProfile, avatar_url: str) -> list[str]:
    """Download ``avatar_url`` as this event's speaker photo.

    Returns the profile fields to save. An existing event photo is kept. If the
    download fails, the URL is stored on an account that has no photo and no other
    event, which the event falls back to. Other accounts are left unchanged.
    """
    avatar_url = _normalize_avatar_url(avatar_url)
    if not avatar_url or profile.has_own_photo:
        return []
    user = profile.user

    try:
        # Disable redirects so we can validate the final destination URL before
        # following it; this prevents open-redirect-assisted SSRF.
        response = requests.get(
            avatar_url,
            timeout=(5, 10),  # (connect, read) seconds
            allow_redirects=False,
            stream=True,
        )
        # Follow at most one redirect, but re-validate the Location header.
        if response.is_redirect:
            location = response.headers.get('Location', '')
            location = _normalize_avatar_url(location)
            if not location:
                raise ValueError(f'Redirect to disallowed URL: {response.headers.get("Location")}')
            response = requests.get(location, timeout=(5, 10), allow_redirects=False, stream=True)

        response.raise_for_status()

        # Guard against huge files (10 MB cap)
        chunks = []
        total = 0
        for chunk in response.iter_content(chunk_size=65536):
            total += len(chunk)
            if total > MAX_BYTES:
                raise ValueError('Avatar image exceeds 10 MB limit')
            chunks.append(chunk)
        content = b''.join(chunks)
    except (requests.exceptions.RequestException, ValueError):
        log_event('talk', 'connection.get', OUTCOME_FAILURE, error_code='avatar_download', backend='talkimport')
        logger.warning('Could not download avatar for user %s', user.pk)
        # Fall back: store the external URL in profile so it can still be displayed
        # The account URL shows on every event without its own photo.
        with scopes_disabled():
            in_other_events = SpeakerProfile.objects.filter(user=user).exclude(event=profile.event).exists()
        if user.has_avatar or in_other_events:
            return []
        account_data = dict(user.profile or {})
        avatar = account_data.get('avatar')
        avatar = dict(avatar) if isinstance(avatar, dict) else {}
        avatar['url'] = avatar_url
        account_data['avatar'] = avatar
        user.profile = account_data
        user.save(update_fields=['profile'])
        return []

    try:
        photo = prepare_speaker_photo(ContentFile(content))
    except ValidationError:
        # A photo that fails the speaker photo rules is skipped like a failed
        # download; the speaker row itself is still imported.
        logger.warning('Skipping avatar for user %s: photo does not meet the speaker photo rules', user.pk)
        return []
    # Both callers save these fields inside the same transaction. Lock only
    # after downloading, so a photo saved during the request takes precedence.
    with scope(event=profile.event):
        current = (
            SpeakerProfile.objects.select_for_update()
            .filter(pk=profile.pk, removed_at__isnull=True)
            .only('photo')
            .first()
        )
    if not current or current.has_own_photo:
        return []
    profile.photo.save(photo.name, photo, save=False)
    profile.photo_thumbnail = None
    profile.photo_thumbnail_tiny = None
    return list(SPEAKER_PHOTO_FIELDS)


def apply_imported_photo_if_missing(profile: SpeakerProfile, avatar_url: str) -> None:
    with scope(event=profile.event), transaction.atomic():
        current = SpeakerProfile.objects.filter(pk=profile.pk, removed_at__isnull=True).first()
        if current and (fields := _set_external_avatar_url(current, avatar_url)):
            current.save(update_fields=fields)
            current.queue_photo_processing(processed=True)


def _parse_featured_position(value: str) -> int | None:
    if not value:
        return None
    try:
        position = int(value)
    except (TypeError, ValueError):
        return None
    return position if position >= 0 else None

def _sync_speaker_social_links(profile: SpeakerProfile, raw_value: str):
    pairs = parse_social_links_from_csv(raw_value)
    if not pairs:
        return
    existing = {(link.network, link.url) for link in profile.social_links.all()}
    for network, url in pairs:
        if (network, url) in existing:
            continue
        SpeakerSocialLink.objects.create(profile=profile, network=network, url=url)
        existing.add((network, url))

def _sync_import_answers(
    *,
    event: Event,
    target: str,
    extras,
    caches: dict,
    submission=None,
    person=None,
    created_options: list[tuple[dict, str]] | None = None,
):
    if extras is None:
        return

    normalized_extras = _normalize_import_extras(extras)
    import_keys = set()
    for key, value in normalized_extras.items():
        question = _upsert_import_question(event, target, key, value, caches)
        import_keys.add(question.import_key)
        _set_question_answer(
            question.pk,
            value,
            question_cache=caches.get('question_cache'),
            submission=submission,
            person=person,
            event=event,
            created_options=created_options,
        )

    if target == TalkQuestionTarget.SPEAKER and person is not None:
        stale_answers = person.answers.filter(
            question__event=event,
            question__target=target,
            question__is_imported=True,
        )
    elif target == TalkQuestionTarget.SUBMISSION and submission is not None:
        stale_answers = submission.answers.filter(
            question__event=event,
            question__target=target,
            question__is_imported=True,
        )
    else:
        return

    if import_keys:
        stale_answers = stale_answers.exclude(question__import_key__in=import_keys)

    mapped_question_ids = {q_id for q_id, _ in caches.get('question_mappings', [])}
    if mapped_question_ids:
        stale_answers = stale_answers.exclude(question_id__in=mapped_question_ids)

    for answer in stale_answers:
        answer.remove(force=True)

def _normalize_room_metadata(metadata) -> dict:
    if not isinstance(metadata, dict):
        return {}
    return {key: value for key, value in metadata.items() if value not in (None, '', [], {})}

def _build_room_description(metadata: dict) -> str:
    parts = []
    legacy_name = str(metadata.get('name') or '').strip()
    legacy_room = str(metadata.get('room') or '').strip()
    floor = str(metadata.get('floor') or '').strip()
    if legacy_name and legacy_name != legacy_room:
        parts.append(_('Legacy microlocation: {name}').format(name=legacy_name))
    if floor:
        parts.append(_('Floor: {floor}').format(floor=floor))
    return '\n'.join(parts)

def _apply_room_metadata(room: Room, room_metadata: dict):
    metadata = _normalize_room_metadata(room_metadata)
    if not metadata:
        return

    update_fields = []
    import_id = str(metadata.get('import_id') or metadata.get('id') or '').strip()
    if import_id and room.import_id != import_id:
        room.import_id = import_id
        update_fields.append('import_id')

    description = _build_room_description(metadata)
    if description and not room.description:
        room.description = description
        update_fields.append('description')

    speaker_info = str(metadata.get('speaker_info') or '').strip()
    if speaker_info and not room.speaker_info:
        room.speaker_info = speaker_info
        update_fields.append('speaker_info')

    schedule_data = dict(room.schedule_data or {})
    if schedule_data.get('legacy_microlocation') != metadata:
        schedule_data['legacy_microlocation'] = metadata
        room.schedule_data = schedule_data
        update_fields.append('schedule_data')

    if update_fields:
        room.save(update_fields=update_fields)

def _append_internal_note(existing: str, line: str) -> str:
    existing_text = (existing or '').strip()
    if line in existing_text.splitlines():
        return existing
    if not existing_text:
        return line
    return f'{existing_text}\n{line}'

def _import_speaker_row(event, settings, record, acting_user, caches=None):
    full_name = _resolve_csv(settings.get('full_name'), record)
    first_name = _resolve_csv(settings.get('first_name'), record)
    last_name = _resolve_csv(settings.get('last_name'), record)
    email = _resolve_csv(settings.get('email'), record)
    biography = _resolve_csv(settings.get('biography'), record)
    job_title = _resolve_csv(settings.get('job_title'), record)
    organization = _resolve_csv(settings.get('organization'), record)
    social_links_val = _resolve_csv(settings.get('social_links'), record)
    identifier = _resolve_csv(settings.get('identifier'), record)
    locale_val = _resolve_csv(settings.get('locale'), record)
    linked_submissions = _resolve_csv(settings.get('linked_submissions'), record)
    avatar_url = _resolve_csv(settings.get('avatar_url'), record)
    avatar_source = _resolve_csv(settings.get('avatar_source'), record)
    avatar_license = _resolve_csv(settings.get('avatar_license'), record)
    is_featured = _resolve_csv(settings.get('is_featured'), record)
    featured_position = _resolve_csv(settings.get('featured_position'), record)
    speaker_extras = record.get('speaker_extras') if isinstance(record, dict) else None

    if not email:
        raise ImportExecutionError(_('Missing email address.'))
    normalized_email = _normalize_email_address(email)
    if not normalized_email:
        raise ImportExecutionError(_('Invalid email address.'))

    name = full_name or f'{first_name} {last_name}'.strip()
    if not name:
        raise ImportExecutionError(_('Missing speaker name.'))
    if len(name) > USER_FULLNAME_MAX_LENGTH:
        raise ImportExecutionError(
            _('Speaker name is too long (maximum {max} characters).').format(max=USER_FULLNAME_MAX_LENGTH)
        )

    normalized_identifier = _normalize_speaker_identifier(identifier) if identifier else ''
    if identifier and identifier.strip() and not normalized_identifier:
        raise ImportExecutionError(
            _('Speaker identifier is too long (maximum {max} characters).').format(max=USER_CODE_MAX_LENGTH)
        )

    optional_kwargs = dict(
        locale_val=locale_val,
        identifier=normalized_identifier,
    )

    # Upsert user: try by identifier/code first, then by email
    user = None
    if normalized_identifier:
        profile = (
            SpeakerProfile.objects.filter(event=event, user__code__iexact=normalized_identifier)
            .select_related('user')
            .first()
        )
        if profile:
            user = profile.user
        else:
            user = User.objects.filter(code__iexact=normalized_identifier).first()

    if not user:
        user = User.objects.filter(email__iexact=normalized_email).first()
    if not user:
        profiles = list(
            SpeakerProfile.objects.filter(event=event, user__fullname__iexact=name)
            .select_related('user')[:2]
        )
        if len(profiles) == 1:
            user = profiles[0].user

    if not user and normalized_email:
        user = find_email_claim_owner(normalized_email)

    existing_profile = None
    if user:
        existing_profile = SpeakerProfile.objects.filter(user=user, event=event).first()

    clean_biography = biography if not (biography and is_empty_rich_text(biography)) else None
    existing_biography = existing_profile.biography if existing_profile else None
    final_biography = clean_biography if clean_biography else existing_biography
    if event.cfp.require_biography and is_empty_rich_text(final_biography):
        raise ImportExecutionError(_('Biography is required.'))

    created_choice_options: list[tuple[dict, str]] = []
    finalized = False
    try:
        with transaction.atomic():
            locked_user_id = None
            if user:
                locked_user = User.objects.select_for_update().only('pk').filter(pk=user.pk).first()
                if locked_user is not None:
                    locked_user_id = locked_user.pk
                    user.refresh_from_db()
                else:
                    user = None
            if normalized_email:
                acquire_email_claim_lock(normalized_email)
            if not user and normalized_email:
                user = find_email_claim_owner(normalized_email)
                if user is not None and user.pk != locked_user_id:
                    locked_user = _lock_user_nowait_or_raise(user.pk)
                    if locked_user is None:
                        user = None
                    else:
                        user.refresh_from_db()
            if user:
                # The imported name belongs to this event. An account only takes its first one.
                give_account_first_name(user, name)
                update_fields = _apply_user_optional_fields(user, **optional_kwargs)
                if (
                    normalized_email
                    and not user.email
                    and not is_email_claimed_by_other_user(normalized_email, user.pk)
                ):
                    user.email = normalized_email
                    update_fields.append('email')
                if update_fields:
                    user.save(update_fields=update_fields)
            else:
                user = User.objects.create_user(
                    password=get_random_string(32),
                    email=normalized_email,
                    fullname=name,
                    code=normalized_identifier or None,
                    pw_reset_token=get_random_string(32),
                    pw_reset_time=now() + dt.timedelta(days=60),
                )
                extra = _apply_user_optional_fields(user, **optional_kwargs)
                if extra:
                    user.save(update_fields=extra)

            profile, profile_created = SpeakerProfile.objects.get_or_create(
                user=user,
                event=event,
            )
            profile_update_fields = []
            if not profile.removed_at:
                profile.display_name = name
                profile_update_fields.append('display_name')
                if avatar_source:
                    profile.photo_source = avatar_source
                    profile_update_fields.append('photo_source')
                if avatar_license:
                    profile.photo_license = avatar_license
                    profile_update_fields.append('photo_license')
                if profile_created and avatar_url and profile.default_photo_source()[1]:
                    # The profile's earlier commit callback attempts the default copy first.
                    transaction.on_commit(lambda: apply_imported_photo_if_missing(profile, avatar_url), robust=True)
                else:
                    profile_update_fields += _set_external_avatar_url(profile, avatar_url)
            if clean_biography:
                profile.biography = clean_biography
                profile_update_fields.append('biography')
            if job_title:
                profile.job_title = job_title[:255]
                profile_update_fields.append('job_title')
            if organization:
                profile.organization = organization[:255]
                profile_update_fields.append('organization')
            if is_featured:
                profile.is_featured = _truthy(is_featured)
                profile_update_fields.append('is_featured')
            if featured_position:
                position = _parse_featured_position(featured_position)
                if position is not None:
                    profile.position = position
                    profile_update_fields.append('position')
            if profile_update_fields:
                profile.save(update_fields=profile_update_fields)
            if 'photo' in profile_update_fields:
                profile.queue_photo_processing(processed=True)
            if social_links_val:
                _sync_speaker_social_links(profile, social_links_val)

            # Link to submissions
            if linked_submissions:
                for ref in linked_submissions.split(','):
                    sub = _find_submission_by_ref(event, ref)
                    if sub:
                        SpeakerRole.objects.get_or_create(submission=sub, user=user)

            # Question answers
            question_mappings = (caches or {}).get('question_mappings', [])
            question_cache = caches.get('question_cache') if caches else None
            for question_id, mapping_value in question_mappings:
                answer_text = _resolve_csv(mapping_value, record)
                if answer_text:
                    _set_question_answer(
                        question_id,
                        answer_text,
                        question_cache=question_cache,
                        person=user,
                        event=event,
                        created_options=created_choice_options,
                    )

            _sync_import_answers(
                event=event,
                target=TalkQuestionTarget.SPEAKER,
                extras=speaker_extras,
                caches=caches or {},
                person=user,
                created_options=created_choice_options,
            )

            event.log_action(
                'eventyay.speaker.imported',
                data={'email': email, 'name': name},
                user=acting_user,
            )
        finalized = True
    finally:
        if not finalized:
            _discard_created_choice_options(created_choice_options)

    return profile_created

@app.task(base=ProfiledEventTask, bind=True, throws=(ImportExecutionError,))
def import_submissions(self, event: Event, fileid: str, settings: dict, locale: str, user_id) -> ImportResult:
    """Import session rows, rejecting ambiguous choice labels before saving a row."""
    try:
        cf = CachedFile.objects.get(id=fileid)
    except CachedFile.DoesNotExist:
        log_event(
            'talk',
            'import.error',
            OUTCOME_FAILURE,
            error_code='file_missing',
            event_id=getattr(event, 'pk', None),
        )
        raise ImportExecutionError(
            _('The uploaded session file could not be found. Please upload it again and restart the import.')
        )
    imported_any = False
    caches = {}
    try:
        acting_user = User.objects.get(pk=user_id)
        with language(locale, event.settings.region):
            with scope(event=event):
                parsed = parse_csv(cf.file, django_settings.MAX_SIZE_CONFIG[SizeKey.UPLOAD_SIZE_CSV])
                if parsed is None:
                    raise ImportExecutionError(_('Could not parse the CSV file.'))
                parsed = list(parsed)

                total = len(parsed)

                # Pre-fetch per-event lookups once to avoid N+1 queries inside the row loop
                submission_types = list(SubmissionType.objects.filter(event=event))
                tracks = list(Track.objects.filter(event=event))
                rooms = list(Room.objects.filter(event=event))
                caches.update(
                    {
                        'submission_types': submission_types,
                        'tracks': tracks,
                        'rooms': rooms,
                        'valid_states': {choice[0] for choice in SubmissionStates.get_choices()},
                        'default_sub_type': submission_types[0] if submission_types else None,
                    }
                )

                question_mappings, question_cache = _load_mapped_questions(
                    event, settings, target=TalkQuestionTarget.SUBMISSION
                )
                caches.setdefault('import_questions', {})
                caches.setdefault('import_question_positions', {})
                question_mappings, question_cache = _apply_new_question_mappings(
                    event,
                    settings,
                    question_mappings,
                    question_cache,
                    target=TalkQuestionTarget.SUBMISSION,
                    caches=caches,
                )
                caches['question_mappings'] = question_mappings
                caches['question_cache'] = question_cache

                created = 0
                updated = 0
                skipped = 0
                errors = []
                speaker_cache = {}

                for row_num, record in enumerate(parsed, start=2):
                    if total > 0 and (row_num - 2) % max(1, total // 10) == 0:
                        self.update_state(state='PROGRESS', meta={'value': round((row_num - 2) / total * 100)})
                    try:
                        for question_id, mapping_value in question_mappings:
                            cached_question = question_cache.get(question_id)
                            if cached_question:
                                question, option_lookup = cached_question
                                resolve_question_options(question, _resolve_csv(mapping_value, record), option_lookup)
                        was_created = _import_submission_row(
                            event, settings, record, acting_user, speaker_cache, caches
                        )
                        imported_any = True
                        if was_created:
                            created += 1
                        else:
                            updated += 1
                    except ImportExecutionError as e:
                        skipped += 1
                        errors.append(_('Row {row}: {error}').format(row=row_num, error=e))
                    except (IntegrityError, DataError):
                        skipped += 1
                        logger.exception('Session import database error at row %s for event %s', row_num, event.slug)
                        errors.append(
                            _('Row {row}: A database error occurred while importing this session.').format(row=row_num)
                        )

                logger.info(
                    'Session import for event %s: created=%d, updated=%d, skipped=%d',
                    event.slug,
                    created,
                    updated,
                    skipped,
                )
    finally:
        if not imported_any and caches.get('question_setup'):
            with scope(event=event):
                _rollback_unused_question_setup(event, caches)
        cf.delete()
    return {'created': created, 'updated': updated, 'skipped': skipped, 'errors': errors}

def _apply_submission_fields(
    sub,
    *,
    abstract,
    description,
    track,
    duration_val,
    content_locale,
    do_not_record,
    is_featured,
    notes,
    internal_notes,
):
    """Apply optional field values to a Submission instance (new or existing)."""
    if abstract:
        sub.abstract = abstract
    if description:
        sub.description = description
    if track:
        sub.track = track
    if duration_val:
        try:
            sub.duration = int(duration_val)
        except (ValueError, TypeError):
            pass
    if content_locale:
        sub.content_locale = content_locale[:32]
    if do_not_record:
        sub.do_not_record = _truthy(do_not_record)
    if is_featured:
        sub.is_featured = _truthy(is_featured)
    if notes:
        sub.notes = notes
    if internal_notes:
        sub.internal_notes = internal_notes

def _import_submission_row(event, settings, record, acting_user, speaker_cache=None, caches=None):
    title = _resolve_csv(settings.get('title'), record)
    code = _resolve_csv(settings.get('code'), record)
    abstract = _resolve_csv(settings.get('abstract'), record)
    description = _resolve_csv(settings.get('description'), record)
    sub_type_val = _resolve_csv(settings.get('submission_type'), record)
    track_val = _resolve_csv(settings.get('track'), record)
    state_val = _resolve_csv(settings.get('state'), record)
    tags_val = _resolve_csv(settings.get('tags'), record)
    duration_val = _resolve_csv(settings.get('duration'), record)
    content_locale = _resolve_csv(settings.get('content_locale'), record)
    do_not_record = _resolve_csv(settings.get('do_not_record'), record)
    is_featured = _resolve_csv(settings.get('is_featured'), record)
    notes = _resolve_csv(settings.get('notes'), record)
    internal_notes = _resolve_csv(settings.get('internal_notes'), record)
    start_val = _resolve_csv(settings.get('start'), record)
    end_val = _resolve_csv(settings.get('end'), record)
    linked_speakers = _resolve_csv(settings.get('linked_speakers'), record)
    speakers_val = _resolve_csv(settings.get('speakers'), record)
    room_val = _resolve_csv(settings.get('room'), record)
    slides_link = _resolve_csv(settings.get('slides_link'), record)
    slides_links_val = _resolve_csv(settings.get('slides_links'), record)
    session_videos_val = _resolve_csv(settings.get('session_videos'), record)
    submission_extras = record.get('submission_extras') if isinstance(record, dict) else None
    room_metadata = record.get('room_metadata') if isinstance(record, dict) else None
    scheduled_public = bool(record.get('scheduled_public')) if isinstance(record, dict) else False

    if not title:
        raise ImportExecutionError(_('Missing session title.'))
    title = title[:200]

    slide_links = []
    if slides_link:
        slide_links.append(slides_link)
    slide_links.extend(_split_slide_links(slides_links_val))
    slide_links = _dedupe_preserving_order(slide_links)
    for slide_link in slide_links:
        if not _is_pdf_link(slide_link):
            raise ImportExecutionError(_('Slides links must point to PDF files.'))

    normalized_code = code.strip().upper() if code else ''
    if normalized_code and len(normalized_code) > SUBMISSION_CODE_MAX_LENGTH:
        normalized_code = ''

    # Resolve submission type (use pre-fetched cache to avoid per-row DB queries)
    sub_type = _resolve_submission_type(sub_type_val, caches) if sub_type_val and caches else None
    if not sub_type:
        sub_type = caches['default_sub_type'] if caches else event.submission_types.first()
    if not sub_type:
        raise ImportExecutionError(_('No session type found for this event.'))

    # Resolve track (auto-create if not found)
    track = _resolve_or_create_track(track_val, event, caches) if track_val else None

    # Resolve state (use pre-fetched valid_states set)
    valid_states = caches['valid_states'] if caches else {choice[0] for choice in SubmissionStates.get_choices()}
    normalized_state = state_val.strip().lower() if state_val else ''
    state = normalized_state if normalized_state in valid_states else SubmissionStates.SUBMITTED

    # Upsert by code
    optional_fields = dict(
        abstract=abstract,
        description=description,
        track=track,
        duration_val=duration_val,
        content_locale=content_locale,
        do_not_record=do_not_record,
        is_featured=is_featured,
        notes=notes,
        internal_notes=internal_notes,
    )
    if scheduled_public and state == SubmissionStates.ACCEPTED:
        optional_fields['internal_notes'] = _append_internal_note(
            internal_notes,
            _('Legacy original state: accepted'),
        )
    # Upsert: match by code within this event first, then fall back to title.
    # The title fallback handles cross-event imports where the CSV carries codes
    # from a different event (those codes exist globally, so the first import
    # silently gets new auto-generated codes; subsequent imports must still deduplicate).
    submission = None
    if normalized_code:
        submission = Submission.objects.filter(event=event, code__iexact=normalized_code).first()
    if submission is None:
        submission = Submission.objects.filter(event=event, title__iexact=title).first()
    was_created = submission is None

    if was_created:
        submission = Submission(
            event=event,
            title=title,
            submission_type=sub_type,
            state=state,
            code=normalized_code or None,
        )
        if not submission.code:
            # assign_code() must run outside any transaction: its IntegrityError retry loop
            # issues DB queries after catching the error, which triggers
            # TransactionManagementError inside an enclosing PostgreSQL transaction.
            submission.assign_code()
    else:
        submission.title = title
        submission.submission_type = sub_type
        submission.state = state

    _apply_submission_fields(submission, **optional_fields)

    # submission.save() must stay OUTSIDE atomic(): GenerateCode's retry loop issues DB queries
    # after catching IntegrityError, which poisons any enclosing PostgreSQL transaction.
    try:
        submission.save()
    except (IntegrityError, DataError) as exc:
        logger.exception('Failed to save imported session "%s" for event %s', title, event.slug)
        raise ImportExecutionError(_('A database error occurred while saving this session.')) from exc

    created_choice_options: list[tuple[dict, str]] = []
    finalized = False
    # Wrap all post-save writes atomically so a failure in tags/speakers/questions rolls back
    # those side effects without affecting the already-committed submission row.
    # If the atomic block fails for a newly created submission, delete it so the DB stays
    # consistent with what the result counters report.
    try:
        with transaction.atomic():
            # Ensure TalkSlot exists in WIP schedule (required for schedule editor visibility)
            submission.update_talk_slots()

            # Tags
            if tags_val:
                for tag_name in tags_val.split(','):
                    stripped_tag = tag_name.strip()[:50]
                    if stripped_tag:
                        tag, _created = Tag.objects.get_or_create(event=event, tag=stripped_tag)
                        submission.tags.add(tag)

            # Room assignment (via slot if schedule exists; use pre-fetched cache)
            slot = submission.slots.filter(schedule=event.wip_schedule).first()

            # Schedule start/end import (best effort; only applied if a slot exists)
            start_dt = _parse_schedule_datetime(start_val, event)
            end_dt = _parse_schedule_datetime(end_val, event)
            if slot and (start_dt or end_dt):
                update_fields = []
                if start_dt:
                    slot.start = start_dt
                    update_fields.append('start')
                if end_dt:
                    slot.end = end_dt
                    update_fields.append('end')
                if update_fields:
                    slot.save(update_fields=update_fields)

            if room_val:
                room = _resolve_or_create_room(room_val, event, caches, room_metadata=room_metadata)
                if room and slot and slot.room_id != room.pk:
                    slot.room = room
                    slot.save(update_fields=['room'])

            # Link speakers
            if speaker_cache is None:
                speaker_cache = {}
            speaker_pairs = _zip_speaker_refs_and_names(linked_speakers, speakers_val)
            speaker_emails = sorted(
                {
                    normalized
                    for speaker_ref, _speaker_name in speaker_pairs
                    if (normalized := _normalize_email_address(speaker_ref.strip()) if speaker_ref else '')
                }
            )
            speaker_user_ids = set()
            for speaker_ref, speaker_name in speaker_pairs:
                normalized_ref = speaker_ref.strip()
                normalized_name = speaker_name.strip()[:USER_FULLNAME_MAX_LENGTH] if speaker_name else ''
                existing_user = None
                if normalized_ref:
                    existing_user = _find_user_for_speaker(event, normalized_ref)
                if not existing_user and normalized_name:
                    existing_user = _find_user_for_speaker(event, normalized_name)
                if not existing_user and normalized_ref:
                    normalized_email = _normalize_email_address(normalized_ref)
                    if normalized_email:
                        existing_user = find_email_claim_owner(normalized_email)
                if existing_user is not None:
                    speaker_user_ids.add(existing_user.pk)
            for user_id in sorted(speaker_user_ids):
                User.objects.select_for_update().only('pk').filter(pk=user_id).first()
            for speaker_email in speaker_emails:
                acquire_email_claim_lock(speaker_email)
            for speaker_ref, speaker_name in speaker_pairs:
                cache_key = _speaker_cache_key(speaker_ref, speaker_name)
                if not cache_key:
                    continue
                if cache_key not in speaker_cache:
                    speaker_cache[cache_key] = _upsert_session_speaker(
                        event=event,
                        speaker_ref=speaker_ref,
                        speaker_name=speaker_name,
                        locked_user_ids=speaker_user_ids,
                    )
                speaker_user = speaker_cache[cache_key]
                if speaker_user:
                    SpeakerRole.objects.get_or_create(submission=submission, user=speaker_user)

            if slide_links:
                delete_slide_resources(submission)
                for slide_link in slide_links:
                    create_slide_resource(submission, link=slide_link)

            if session_videos_val:
                _import_video_urls(submission, session_videos_val)

            # Question answers
            question_mappings = caches.get('question_mappings') if caches else []
            question_cache = caches.get('question_cache') if caches else None
            for question_id, mapping_value in question_mappings:
                answer_text = _resolve_csv(mapping_value, record)
                if answer_text:
                    _set_question_answer(
                        question_id,
                        answer_text,
                        question_cache=question_cache,
                        submission=submission,
                        event=event,
                        created_options=created_choice_options,
                    )

            _sync_import_answers(
                event=event,
                target=TalkQuestionTarget.SUBMISSION,
                extras=submission_extras,
                caches=caches or {},
                submission=submission,
                created_options=created_choice_options,
            )

            if scheduled_public and submission.state == SubmissionStates.ACCEPTED and slot and slot.start:
                submission.confirm(person=acting_user, orga=True)

            event.log_action(
                'eventyay.submission.imported',
                data={'title': title, 'code': submission.code},
                user=acting_user,
            )
        finalized = True
    except ImportExecutionError:
        if was_created and submission.pk:
            try:
                submission.delete(force=True)
            except (IntegrityError, OperationalError):
                logger.exception('Failed to clean up submission after import error: %s', submission.pk)
        raise
    except (IntegrityError, DataError) as exc:
        if was_created and submission.pk:
            try:
                submission.delete(force=True)
            except (IntegrityError, OperationalError):
                logger.exception('Failed to clean up submission after import error: %s', submission.pk)
        logger.exception('Failed to finalize imported session "%s" for event %s', title, event.slug)
        raise ImportExecutionError(_('A database error occurred while finalizing this session.')) from exc
    finally:
        if not finalized:
            _discard_created_choice_options(created_choice_options)

    return was_created

def _import_video_urls(submission, raw: str) -> None:
    try:
        import_submission_video_urls(submission, raw)
    except ValueError as exc:
        raise ImportExecutionError(str(exc)) from exc

def _resolve_submission_type(sub_type_val: str, caches: dict) -> 'SubmissionType | None':
    """Find a SubmissionType by name (case-insensitive contains) or pk using pre-fetched list."""
    normalized_value = sub_type_val.strip()
    if not normalized_value:
        return None
    val_lower = normalized_value.lower()
    for st in caches['submission_types']:
        if str(st.name).strip().lower() == val_lower:
            return st
    for st in caches['submission_types']:
        if val_lower in str(st.name).lower():
            return st
    try:
        pk = int(normalized_value)
        for st in caches['submission_types']:
            if st.pk == pk:
                return st
    except (ValueError, TypeError):
        pass
    return None

def _resolve_track(track_val: str, caches: dict) -> 'Track | None':
    """Find a Track by name (case-insensitive contains) or pk using pre-fetched list."""
    normalized_value = track_val.strip()
    if not normalized_value:
        return None
    val_lower = normalized_value.lower()
    for t in caches['tracks']:
        if str(t.name).strip().lower() == val_lower:
            return t
    for t in caches['tracks']:
        if val_lower in str(t.name).lower():
            return t
    try:
        pk = int(normalized_value)
        for t in caches['tracks']:
            if t.pk == pk:
                return t
    except (ValueError, TypeError):
        pass
    return None

def _resolve_or_create_track(
    track_val: str,
    event: Event,
    caches: dict | None,
) -> 'Track | None':
    """Find an existing Track by name or pk, or create one when not found."""
    normalized_name = track_val.strip() if track_val else ''
    if not normalized_name:
        return None
    normalized_name = str(normalized_name)[:TRACK_NAME_MAX_LENGTH]

    track = _resolve_track(normalized_name, caches) if caches else None
    if not track:
        track = Track.objects.filter(event=event, name__iexact=normalized_name).first()

    if track:
        return track

    # Auto-create the track with a colour from the rotating palette.
    existing_count = len(caches['tracks']) if caches else Track.objects.filter(event=event).count()
    color = _TRACK_AUTO_COLORS[existing_count % len(_TRACK_AUTO_COLORS)]
    track = Track.objects.create(event=event, name=normalized_name, color=color)
    if caches is not None:
        caches['tracks'].append(track)
    return track

def _resolve_room(room_val: str, caches: dict) -> 'Room | None':
    """Find a Room by name (case-insensitive contains) or pk using pre-fetched list."""
    normalized_value = room_val.strip()
    if not normalized_value:
        return None
    val_lower = normalized_value.lower()
    for r in caches['rooms']:
        if str(r.name).strip().lower() == val_lower:
            return r
    try:
        pk = int(normalized_value)
        for r in caches['rooms']:
            if r.pk == pk:
                return r
    except (ValueError, TypeError):
        pass
    for r in caches['rooms']:
        if val_lower in str(r.name).lower():
            return r
    return None

def _resolve_or_create_room(
    room_val: str,
    event: Event,
    caches: dict | None,
    room_metadata: dict | None = None,
) -> Room | None:
    normalized_name = room_val.strip()
    if not normalized_name:
        return None
    normalized_name = normalized_name[:ROOM_NAME_MAX_LENGTH]

    room = _resolve_room(normalized_name, caches) if caches else None
    if not room:
        room = Room.objects.filter(event=event, name__iexact=normalized_name).first()

    if room:
        if room.deleted:
            room.deleted = False
            room.save(update_fields=['deleted'])
        _apply_room_metadata(room, room_metadata)
        return room

    room = Room.objects.create(event=event, name=normalized_name, description='')
    _apply_room_metadata(room, room_metadata)
    if caches is not None:
        caches['rooms'].append(room)
    return room

def _parse_schedule_datetime(value: str, event: Event) -> dt.datetime | None:
    if not value:
        return None
    parsed = parse_datetime(value.strip())
    if not parsed:
        return None
    try:
        if is_naive(parsed):
            return make_aware(parsed, event.tz)
        return parsed.astimezone(event.tz)
    except (AmbiguousTimeError, NonExistentTimeError, OverflowError, ValueError):
        logger.warning('Skipping invalid schedule datetime "%s" for event %s', value, event.slug)
        return None


def get_question_option_lookup(question):
    """Keep ambiguous localized labels distinct from unique options and unknown labels."""
    lookup = {}
    for option in question.options.all():
        key = str(option.answer).strip().casefold()
        lookup[key] = None if key in lookup else option
    return lookup


def resolve_question_options(question, answer_text, option_lookup=None):
    """Resolve choice labels without silently selecting among localized duplicates."""
    if question.variant not in (TalkQuestionVariant.CHOICES, TalkQuestionVariant.MULTIPLE, TalkQuestionVariant.SELECT):
        return []
    if option_lookup is None:
        option_lookup = get_question_option_lookup(question)
    labels = answer_text.split(',') if question.variant == TalkQuestionVariant.MULTIPLE else [answer_text]
    options = []
    for label in labels:
        key = label.strip().casefold()
        if not key:
            continue
        if key not in option_lookup:
            if question.import_key:
                continue
            raise ImportExecutionError(
                _('Unknown choice "{value}" for custom field "{question}".').format(
                    value=label.strip(), question=question,
                )
            )
        option = option_lookup[key]
        if option is None:
            raise ImportExecutionError(
                _(
                    'Choice "{value}" is ambiguous for custom field "{question}". '
                    'Rename the choices or select a different import language.'
                ).format(value=label.strip(), question=question)
            )
        options.append(option)
    return options


def _set_question_answer(
    question_id,
    answer_value,
    question_cache=None,
    *,
    submission=None,
    person=None,
    event=None,
    created_options: list[tuple[dict, str]] | None = None,
):
    """Save an imported answer only after its choice labels are unambiguous."""
    question = None
    option_lookup = None

    if question_cache is not None:
        cached_question = question_cache.get(question_id)
        if not cached_question:
            return
        question, option_lookup = cached_question
    else:
        try:
            question = TalkQuestion.objects.get(pk=question_id, event=event or submission.event)
        except TalkQuestion.DoesNotExist:
            return

    answer_text = _serialize_answer_value(answer_value, question.variant)
    if not answer_text:
        return
    if (
        question.variant == TalkQuestionVariant.VIDEO
        and question.target == TalkQuestionTarget.SUBMISSION
        and submission is not None
    ):
        _import_video_urls(submission, answer_text)
        return

    lookup = {'question': question}
    defaults = {'answer': answer_text}
    if question.target == TalkQuestionTarget.SPEAKER:
        if person is None:
            return
        lookup['person'] = person
        defaults['person'] = person
        defaults['submission'] = None
    elif question.target == TalkQuestionTarget.SUBMISSION:
        if submission is None:
            return
        lookup['submission'] = submission
        defaults['submission'] = submission
        defaults['person'] = None
    else:
        return

    matched_options = None
    if question.variant in _CHOICE_QUESTION_VARIANTS:
        matched_options = _matched_choice_options(
            answer_text,
            question,
            option_lookup,
            created_options=created_options,
        )
        if not matched_options:
            return

    answer, _ = Answer.objects.update_or_create(
        **lookup,
        defaults=defaults,
    )
    if matched_options is not None:
        answer.options.set(matched_options)
