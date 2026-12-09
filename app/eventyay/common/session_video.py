"""Canonical per-session video link field helpers for organisers and public embeds."""

from __future__ import annotations

import re

from django.db import IntegrityError, transaction
from django.db.models import Prefetch
from django.utils.translation import gettext
from django.utils.translation import gettext_lazy as _
from django_scopes import scope
from i18nfield.strings import LazyI18nString

from eventyay.base.models import (
    Answer,
    TalkQuestion,
    TalkQuestionRequired,
    TalkQuestionTarget,
    TalkQuestionVariant,
)
from eventyay.base.services.stale_cache import bump_schedule_cache_version_on_commit
from eventyay.common.video_embed import get_video_embed_info, parse_video_urls


SESSION_VIDEO_IMPORT_KEY = 'session_video'
DEFAULT_SESSION_VIDEO_QUESTION_LABEL = _('Video')
DEFAULT_SESSION_VIDEO_QUESTION_HELP = _(
    'YouTube, Vimeo, or Wikimedia Commons URLs (one per line). '
    'Publish this field to embed the videos on the public session page.'
)
_IMPORTED_VIDEO_SPLIT_RE = re.compile(r'[,;]\s*(?=https?://)', re.IGNORECASE)
# Each edit-form row is its own POST field. Stay far under Django's
# DATA_UPLOAD_MAX_NUMBER_FIELDS so a long list still saves.
SESSION_VIDEO_URL_LIMIT = 20


def session_videos_enabled(event) -> bool:
    """Return whether session video links are enabled for this event."""
    question = get_session_video_question(event, create=False)
    if question is not None:
        return question.active
    from eventyay.base.models.cfp import default_fields

    visibility = event.cfp.fields.get('session_videos', default_fields()['session_videos']).get(
        'visibility',
        'do_not_ask',
    )
    return visibility != 'do_not_ask'


def exclude_session_video_from_cfp_questions(queryset):
    """Hide organiser-managed session video fields from CfP custom-field UIs."""
    return queryset.exclude(
        import_key=SESSION_VIDEO_IMPORT_KEY,
    ).exclude(
        variant=TalkQuestionVariant.VIDEO,
        target=TalkQuestionTarget.SUBMISSION,
    )


def get_session_video_question(event, *, create: bool = False):
    """Return the event's single submission Video link field, optionally creating it.

    Prefers the field tagged with ``SESSION_VIDEO_IMPORT_KEY``. Otherwise adopts the
    first existing submission ``video`` question. When ``create`` is True and none
    exists, creates a non-public optional Video link field. Extra submission video
    fields are deactivated so only one remains active.
    """
    with scope(event=event):
        questions = TalkQuestion.all_objects.filter(
            event=event,
            target=TalkQuestionTarget.SUBMISSION,
            variant=TalkQuestionVariant.VIDEO,
        ).order_by('position', 'pk')

        tagged = questions.filter(import_key=SESSION_VIDEO_IMPORT_KEY).first()
        question = tagged or questions.first()

        if question:
            update_fields = []
            if not question.import_key:
                question.import_key = SESSION_VIDEO_IMPORT_KEY
                update_fields.append('import_key')
            if update_fields:
                question.save(update_fields=update_fields)
            if create:
                _deactivate_extra_session_video_fields(questions, question)
            return question

        if not create:
            return None

        try:
            with transaction.atomic():
                return _create_session_video_question(event)
        except IntegrityError:
            return questions.get(import_key=SESSION_VIDEO_IMPORT_KEY)


def _to_lazy_i18n(value, fallback):
    if isinstance(value, LazyI18nString):
        return value
    if isinstance(value, dict):
        return LazyI18nString(value)
    if value is not None:
        return LazyI18nString(str(value))
    return LazyI18nString.from_gettext(fallback)


def _configured_session_video_question_texts(event):
    # Local import avoids circular import with eventyay.submission.forms.question.
    from eventyay.cfp.flow import get_flow_field_entry

    _, field_entry = get_flow_field_entry(event, 'session_videos', create=False)
    field_entry = field_entry or {}
    label = (
        _to_lazy_i18n(field_entry['label'], DEFAULT_SESSION_VIDEO_QUESTION_LABEL)
        if field_entry.get('label')
        else LazyI18nString.from_gettext(DEFAULT_SESSION_VIDEO_QUESTION_LABEL)
    )
    help_text = (
        _to_lazy_i18n(field_entry['help_text'], DEFAULT_SESSION_VIDEO_QUESTION_HELP)
        if 'help_text' in field_entry and field_entry['help_text'] is not None
        else LazyI18nString.from_gettext(DEFAULT_SESSION_VIDEO_QUESTION_HELP)
    )
    return label, help_text


def sync_session_video_question_texts(event) -> None:
    """Sync canonical session video question texts from CfP field settings."""
    question = get_session_video_question(event, create=False)
    if question is not None:
        label, help_text = _configured_session_video_question_texts(event)
        question.question = label
        question.help_text = help_text
        question.save(update_fields=['question', 'help_text'])
    if event.pk:
        bump_schedule_cache_version_on_commit(event.pk)


def _create_session_video_question(event):
    label, help_text = _configured_session_video_question_texts(event)
    return TalkQuestion.all_objects.create(
        event=event,
        variant=TalkQuestionVariant.VIDEO,
        target=TalkQuestionTarget.SUBMISSION,
        question=label,
        help_text=help_text,
        question_required=TalkQuestionRequired.OPTIONAL,
        is_public=False,
        active=True,
        contains_personal_data=False,
        is_visible_to_reviewers=True,
        import_key=SESSION_VIDEO_IMPORT_KEY,
        is_imported=False,
    )


def _deactivate_extra_session_video_fields(questions, keep):
    """Deactivate all session video questions except the one to keep."""
    extras = [q for q in questions if q.pk != keep.pk and q.active]
    for extra in extras:
        extra.active = False
        extra.save(update_fields=['active'])


def ensure_session_video_question(event):
    """Ensure the canonical session video field exists for organiser editing."""
    return get_session_video_question(event, create=True)


def get_submission_video_answer(submission):
    """Return the Answer object for the canonical session video question, if any."""
    question = get_session_video_question(submission.event, create=False)
    if not question:
        return None
    with scope(event=submission.event):
        return (
            Answer.objects.filter(question=question, submission=submission)
            .select_related('question')
            .first()
        )


def get_submission_video_urls(submission) -> list[str]:
    """Return the list of stored video URLs for the submission."""
    if not session_videos_enabled(submission.event):
        return []
    answer = get_submission_video_answer(submission)
    return parse_video_urls(answer.answer if answer else '')


def get_submission_video_url(submission) -> str:
    """Return stored video URLs as a newline-joined string (empty when none)."""
    return '\n'.join(get_submission_video_urls(submission))


def set_submission_video_urls(
    submission,
    urls: list[str] | None,
    *,
    publish: bool = True,
) -> list[str]:
    """Create/update/clear session video answers.

    Empty ``urls`` clears the answer. Each non-empty value must be an embeddable
    YouTube, Vimeo, or Wikimedia Commons URL. Returns the stored URL list (empty when cleared).
    When ``publish`` is True, storing URLs also marks the canonical field public.
    """
    cleaned: list[str] = []
    seen: set[str] = set()
    for url in urls or []:
        raw = (url or '').strip()
        if not raw or raw in seen:
            continue
        if get_video_embed_info(raw) is None:
            raise ValueError(gettext('Please enter a valid YouTube, Vimeo, or Wikimedia Commons URL.'))
        seen.add(raw)
        cleaned.append(raw)

    if len(cleaned) > SESSION_VIDEO_URL_LIMIT:
        raise ValueError(
            gettext('You can add at most %(limit)s video links.') % {'limit': SESSION_VIDEO_URL_LIMIT}
        )

    stored = '\n'.join(cleaned)
    if not session_videos_enabled(submission.event):
        answer = get_submission_video_answer(submission)
        return parse_video_urls(answer.answer if answer else '')

    question = get_session_video_question(submission.event, create=bool(cleaned))
    if not question:
        return []

    with scope(event=submission.event):
        answer = Answer.objects.filter(question=question, submission=submission).first()
        if not cleaned:
            if answer:
                answer.delete()
            return []

        if answer:
            answer.answer = stored
            answer.save(update_fields=['answer'])
        else:
            Answer.objects.create(question=question, submission=submission, answer=stored)
        if publish and not question.is_public:
            question.is_public = True
            question.save(update_fields=['is_public'])
        return cleaned


def _split_imported_video_urls(text: str | None) -> tuple[list[str], list[str]]:
    urls: list[str] = []
    invalid: list[str] = []
    seen: set[str] = set()
    for line in parse_video_urls(text):
        parts = _IMPORTED_VIDEO_SPLIT_RE.split(line) if line.lower().count('http') > 1 else [line]
        for part in parts:
            raw = part.strip()
            if not raw or raw in seen:
                continue
            seen.add(raw)
            if get_video_embed_info(raw) is None:
                invalid.append(raw)
            else:
                urls.append(raw)
    return urls, invalid


def parse_imported_video_urls(text: str | None) -> list[str]:
    """Parse exported session-video cells (newlines or comma-separated URLs)."""
    return _split_imported_video_urls(text)[0]


def activate_imported_session_video_question(event):
    """Enable the canonical session video field, keeping a reactivated field private."""
    question = ensure_session_video_question(event)
    if not question.active:
        question.active = True
        question.is_public = False
        question.save(update_fields=['active', 'is_public'])
    return question


def import_submission_video_urls(submission, raw: str | None) -> list[str]:
    """Enable the canonical session video field and store imported URLs.

    Raises ``ValueError`` when the cell contains a link that cannot be embedded.
    """
    urls, invalid = _split_imported_video_urls(raw)
    if invalid:
        raise ValueError(
            gettext('Invalid session video URL "{url}". Use a YouTube, Vimeo, or Wikimedia Commons link.').format(
                url=invalid[0]
            )
        )
    if not urls:
        return get_submission_video_urls(submission)

    activate_imported_session_video_question(submission.event)
    return set_submission_video_urls(submission, urls, publish=False)


def set_submission_video_url(submission, url: str | None) -> str:
    """Create/update/clear the session video answer from a single string.

    Multiple URLs may be separated by newlines. Empty ``url`` clears the answer.
    Returns the stored value as a newline-joined string (empty when cleared).
    """
    raw = (url or '').strip()
    if not raw:
        return '\n'.join(set_submission_video_urls(submission, []))
    return '\n'.join(set_submission_video_urls(submission, parse_video_urls(raw)))


def prefetch_submission_video_urls(queryset, event):
    """Prefetch canonical video answers onto a submission queryset for list views."""
    if not session_videos_enabled(event):
        return queryset
    question = get_session_video_question(event, create=False)
    if not question:
        return queryset
    with scope(event=event):
        return queryset.prefetch_related(
            Prefetch(
                'answers',
                queryset=Answer.objects.filter(question=question).select_related('question'),
                to_attr='_session_video_answers',
            )
        )


def video_urls_from_prefetched_submission(submission) -> list[str]:
    """Return the list of video URLs using prefetched answers if available."""
    if not session_videos_enabled(submission.event):
        return []
    answers = getattr(submission, '_session_video_answers', None)
    if answers is None:
        return get_submission_video_urls(submission)
    if not answers:
        return []
    return parse_video_urls(answers[0].answer or '')


def video_url_from_prefetched_submission(submission) -> str:
    """Return stored video URLs as newline-joined string using prefetched answers."""
    return '\n'.join(video_urls_from_prefetched_submission(submission))
