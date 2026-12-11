"""Bulk session status changes for the organiser session list.

Transitions, mail, and history stay in the submission model methods. This
module only decides which sessions may move, which queryset they come from,
and applies one session at a time.
"""

from collections.abc import Sequence
from typing import NamedTuple

from django.db import transaction
from django.db.models import Prefetch
from django.http import HttpRequest
from django.utils.translation import gettext as _
from django.utils.translation import ngettext
from django_scopes import scope

from eventyay.base.models import Submission, SubmissionStates, User
from eventyay.base.models.auth import display_name_sort_key
from eventyay.base.models.mail import MailTemplateRoles
from eventyay.common.exceptions import SubmissionError
from eventyay.common.text.phrases import phrases
from eventyay.submission.forms import SubmissionFilterForm
from eventyay.talk_rules.person import is_only_reviewer
from eventyay.talk_rules.submission import get_reviewer_tracks, limit_for_reviewers
from eventyay.talk_rules.tracks import apply_track_limit, user_has_track_limits


BULK_STATUS_STATES = (
    SubmissionStates.SUBMITTED,
    SubmissionStates.ACCEPTED,
    SubmissionStates.CONFIRMED,
    SubmissionStates.REJECTED,
    SubmissionStates.WITHDRAWN,
    SubmissionStates.CANCELED,
)

SKIP_NAME_LIMIT = 20
_REASON_SEP = '\x1f'

ACTION_CHANGE = 'change'
ACTION_DELETE = 'delete'


def orga_submission_state_label(state: str) -> str:
    """Match orga list badges and filters (e.g. rejected → not accepted)."""
    if state == SubmissionStates.REJECTED:
        return str(phrases.submission.not_accepted)
    return str(SubmissionStates.display_values[state])


def quoted_state(state: str) -> str:
    return f'"{orga_submission_state_label(state)}"'


class TransitionDecision(NamedTuple):
    allowed: bool
    detail: str
    confirmation: str


class BulkPreview(NamedTuple):
    submission: Submission
    skip_text: str


class ApplyResult(NamedTuple):
    changed: bool
    title: str
    reason: str
    stale_mail: bool


def accessible_queryset(request: HttpRequest, *, for_update: bool = False):
    """Sessions this user may bulk-change: this event, no drafts, track limits applied."""
    event = request.event
    user = request.user
    submissions = event.submissions(manager='all_objects').exclude(state=SubmissionStates.DRAFT)
    if for_update:
        queryset = submissions.prefetch_related('speakers')
    else:
        queryset = submissions.select_related('submission_type', 'event', 'track').prefetch_related(
            Prefetch(
                'speakers',
                queryset=User.objects.order_by(display_name_sort_key(), 'pk'),
            )
        )
    if is_only_reviewer(user, event):
        queryset = limit_for_reviewers(queryset, event, user, get_reviewer_tracks(event, user))
    elif user_has_track_limits(event, user):
        queryset = apply_track_limit(queryset, event, user)
    if for_update:
        queryset = queryset.select_for_update()
    return queryset


def list_search_fields(request: HttpRequest) -> set[str]:
    fields = {'code__icontains', 'title__icontains'}
    if request.user.has_perm('base.orga_list_speakerprofile', request.event):
        fields.add('speakers__fullname__icontains')
    return fields


def filtered_queryset(request: HttpRequest):
    """The sessions list queryset: same search, state, speaker, and track filters."""
    queryset = accessible_queryset(request)
    form = SubmissionFilterForm(
        data=request.GET,
        event=request.event,
        search_fields=list_search_fields(request),
    )
    if not form.is_valid():
        return queryset.exclude(state=SubmissionStates.DELETED)
    return form.filter_queryset(queryset)


def resolve_filtered_codes(request: HttpRequest) -> list[str]:
    with scope(event=request.event):
        return list(filtered_queryset(request).distinct().values_list('code', flat=True))


def resolve_posted_codes(request: HttpRequest, posted: Sequence[str]) -> list[str]:
    with scope(event=request.event):
        found = set(accessible_queryset(request).filter(code__in=list(posted)).values_list('code', flat=True))
    return [code for code in posted if code in found]


def suggested_states(current: str, target: str) -> tuple[str, ...]:
    """Legal bulk statuses to mention instead of an illegal move.

    The hint is built from ``valid_next_states`` intersected with the statuses
    the bulk dropdown offers, so it cannot drift from the model. When the
    requested status is terminal, other terminal statuses are preferred. A
    confirmed session therefore cannot be withdrawn, and the hint says to use
    canceled.
    """
    legal = SubmissionStates.valid_next_states.get(current, ())
    offered = [state for state in BULK_STATUS_STATES if state in legal and state != target]
    if target in SubmissionStates.terminal_states:
        terminal = [state for state in offered if state in SubmissionStates.terminal_states]
        if terminal:
            offered = terminal
    return tuple(offered)


def format_suggestions(states: Sequence[str]) -> str:
    labels = [quoted_state(state) for state in states]
    if not labels:
        return ''
    if len(labels) == 1:
        return labels[0]
    if len(labels) == 2:
        return _('{first} or {second}').format(first=labels[0], second=labels[1])
    return _('{choices} or {last}').format(choices=', '.join(labels[:-1]), last=labels[-1])


def already_messages(submission: Submission) -> tuple[str, str]:
    state = quoted_state(submission.state)
    # The result sentence is built later, once we know how many titles share it.
    detail = f'already{_REASON_SEP}{submission.state}'
    confirmation = _('Will be skipped. This session is already {state}.').format(state=state)
    return detail, confirmation


def illegal_messages(submission: Submission, target: str) -> tuple[str, str]:
    current = quoted_state(submission.state)
    wanted = quoted_state(target)
    suggestion = format_suggestions(suggested_states(submission.state, target))
    detail = _REASON_SEP.join(('illegal', submission.state, target, suggestion))
    if suggestion:
        confirmation = _(
            'Will be skipped. This session is {current}, so it cannot be changed to {target}. '
            'Use {suggestion} instead.'
        ).format(current=current, target=wanted, suggestion=suggestion)
    else:
        confirmation = _(
            'Will be skipped. This session is {current}, so it cannot be changed to {target}.'
        ).format(current=current, target=wanted)
    return detail, confirmation


def classify_transition(submission: Submission, target: str) -> TransitionDecision:
    """Whether one session may move, and the skip copy when it may not.

    A session already in the target state with no pending state is skipped, matching
    the early return in ``SubmissionStateChange``. An illegal move is skipped as well.
    Pending does not make an illegal move legal, and it does not apply a session that
    is already in the target state with nothing pending.
    """
    if submission.state == target and not submission.pending_state:
        detail, confirmation = already_messages(submission)
        return TransitionDecision(False, detail, confirmation)
    legal = SubmissionStates.valid_next_states.get(submission.state, ())
    if target not in legal and submission.state != target:
        detail, confirmation = illegal_messages(submission, target)
        return TransitionDecision(False, detail, confirmation)
    return TransitionDecision(True, '', '')


def preview_rows(request: HttpRequest, codes: Sequence[str], target: str) -> list[BulkPreview]:
    with scope(event=request.event):
        found = {
            submission.code: submission for submission in accessible_queryset(request).filter(code__in=list(codes))
        }
    rows = []
    for code in codes:
        submission = found.get(code)
        if submission is None:
            continue
        decision = classify_transition(submission, target)
        rows.append(BulkPreview(submission, '' if decision.allowed else decision.confirmation))
    return rows


def stale_state_mail(event, submission: Submission, previous: str) -> bool:
    """True when a real accepted↔rejected flip leaves an unsent mail for the old template."""
    roles = {
        (SubmissionStates.ACCEPTED, SubmissionStates.REJECTED): MailTemplateRoles.SUBMISSION_ACCEPT,
        (SubmissionStates.REJECTED, SubmissionStates.ACCEPTED): MailTemplateRoles.SUBMISSION_REJECT,
    }
    role = roles.get((previous, submission.state))
    if role is None:
        return False
    template = event.get_mail_template(role)
    return event.queued_mails.filter(
        template=template,
        sent__isnull=True,
        to_users__in=submission.speakers.all(),
    ).exists()


def apply_one(request: HttpRequest, code: str, target: str, *, pending: bool) -> ApplyResult | None:
    """Re-check one snapshotted session and apply it in its own transaction.

    Returns None when the code is no longer in the accessible queryset. Unexpected
    errors propagate so one failure does not hide them; earlier sessions stay saved.
    """
    event = request.event
    with scope(event=event):
        with transaction.atomic():
            submission = accessible_queryset(request, for_update=True).filter(code=code).first()
            if submission is None:
                return None
            decision = classify_transition(submission, target)
            if not decision.allowed:
                return ApplyResult(False, submission.title, decision.detail, False)
            previous = submission.state
            if pending:
                submission.pending_state = target
                submission.save()
                if submission.pending_state in SubmissionStates.accepted_states:
                    submission.update_talk_slots()
                return ApplyResult(True, submission.title, '', False)
            method = getattr(submission, SubmissionStates.method_names[target])
            try:
                method(person=request.user, orga=True, force=False)
            except SubmissionError as exc:
                return ApplyResult(False, submission.title, str(exc), False)
            stale = stale_state_mail(event, submission, previous)
            return ApplyResult(True, submission.title, '', stale)


def sentence_with_names(sentence: str, titles: Sequence[str]) -> str:
    names = format_skip_names(titles)
    if not names:
        return sentence
    if sentence.endswith('.'):
        sentence = sentence[:-1]
    return f'{sentence}: {names}.'


def changed_message(
    count: int,
    target: str,
    *,
    pending: bool,
    delete: bool,
    titles: Sequence[str] = (),
) -> str:
    if delete and not pending:
        sentence = ngettext(
            'Deleted %(count)s session.',
            'Deleted %(count)s sessions.',
            count,
        ) % {'count': count}
    elif pending:
        sentence = ngettext(
            'Marked %(count)s session as pending %(state)s.',
            'Marked %(count)s sessions as pending %(state)s.',
            count,
        ) % {'count': count, 'state': quoted_state(target)}
    else:
        sentence = ngettext(
            'Changed %(count)s session to %(state)s.',
            'Changed %(count)s sessions to %(state)s.',
            count,
        ) % {'count': count, 'state': quoted_state(target)}
    return sentence_with_names(sentence, titles)


def format_skip_names(titles: Sequence[str]) -> str:
    shown = [f'"{title}"' for title in titles[:SKIP_NAME_LIMIT]]
    extra = len(titles) - len(shown)
    if not shown:
        return ''
    if extra > 0:
        return _('%(names)s and %(extra)s more') % {'names': ', '.join(shown), 'extra': extra}
    if len(shown) == 1:
        return shown[0]
    if len(shown) == 2:
        return _('{first} and {second}').format(first=shown[0], second=shown[1])
    return _('{names}, and {last}').format(names=', '.join(shown[:-1]), last=shown[-1])


def skip_sentences(groups: dict[str, list[str]]) -> list[str]:
    """Name the skipped sessions, then say why in the same breath."""
    sentences = []
    for reason, titles in groups.items():
        sentences.append(_skip_sentence(reason, titles))
    return sentences


def _skip_sentence(reason: str, titles: Sequence[str]) -> str:
    count = len(titles)
    values = {'count': count, 'names': format_skip_names(titles)}
    kind, _sep, rest = reason.partition(_REASON_SEP)
    if kind == 'already' and rest:
        values['state'] = quoted_state(rest)
        return ngettext(
            'Skipped %(names)s. It is already %(state)s.',
            'Skipped %(count)s sessions: %(names)s. They are already %(state)s.',
            count,
        ) % values
    if kind == 'illegal':
        current, target, suggestion = (rest.split(_REASON_SEP, 2) + ['', ''])[:3]
        values['current'] = quoted_state(current)
        values['target'] = quoted_state(target)
        values['suggestion'] = suggestion
        if suggestion:
            return ngettext(
                'Skipped %(names)s. It is %(current)s and cannot be changed to %(target)s. '
                'Use %(suggestion)s instead.',
                'Skipped %(count)s sessions: %(names)s. They are %(current)s and cannot be changed to %(target)s. '
                'Use %(suggestion)s instead.',
                count,
            ) % values
        return ngettext(
            'Skipped %(names)s. It is %(current)s and cannot be changed to %(target)s.',
            'Skipped %(count)s sessions: %(names)s. They are %(current)s and cannot be changed to %(target)s.',
            count,
        ) % values
    values['reason'] = reason
    if reason.endswith('.'):
        return ngettext(
            'Skipped %(names)s. %(reason)s',
            'Skipped %(count)s sessions: %(names)s. %(reason)s',
            count,
        ) % values
    return ngettext(
        'Skipped %(names)s: %(reason)s.',
        'Skipped %(count)s sessions (%(names)s): %(reason)s.',
        count,
    ) % values


def confirmation_heading(count: int, *, delete: bool) -> str:
    if delete:
        return ngettext(
            'Delete %(count)s session',
            'Delete %(count)s sessions',
            count,
        ) % {'count': count}
    return ngettext(
        'Change status of %(count)s session',
        'Change status of %(count)s sessions',
        count,
    ) % {'count': count}


def stale_mail_warning() -> str:
    return _(
        'Some speakers may still have an unsent email for the previous status. '
        'Check the outbox before those emails go out.'
    )


def unprocessed_message(request: HttpRequest, codes: Sequence[str]) -> str:
    """Name sessions that were not reached, without titles the organiser cannot access."""
    with scope(event=request.event):
        found = {
            submission.code: submission.title
            for submission in accessible_queryset(request).filter(code__in=list(codes))
        }
    titles = [found[code] for code in codes if code in found]
    count = len(codes)
    sentence = ngettext(
        'Left %(count)s session unchanged because the update stopped.',
        'Left %(count)s sessions unchanged because the update stopped.',
        count,
    ) % {'count': count}
    return sentence_with_names(sentence, titles)


def unavailable_message(count: int) -> str:
    return ngettext(
        'Left %(count)s session unchanged. It is no longer available.',
        'Left %(count)s sessions unchanged. They are no longer available.',
        count,
    ) % {'count': count}
