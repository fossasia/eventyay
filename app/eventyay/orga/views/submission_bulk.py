import secrets
from typing import NamedTuple

from django.contrib import messages
from django.contrib.messages.storage.base import BaseStorage
from django.core.exceptions import PermissionDenied
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect
from django.utils.translation import gettext as _
from django.views.generic import FormView, View

from eventyay.base.models import SubmissionStates
from eventyay.common.views.mixins import EventPermissionRequired
from eventyay.helpers.http import redirect_to_local_url
from eventyay.orga.forms.submission import SubmissionStateChangeForm
from eventyay.orga.speaker_names import prime_event_speaker_names
from eventyay.orga.submission_bulk import (
    ACTION_CHANGE,
    ACTION_DELETE,
    BULK_STATUS_STATES,
    apply_one,
    changed_message,
    confirmation_heading,
    preview_rows,
    resolve_filtered_codes,
    resolve_posted_codes,
    skip_sentences,
    stale_mail_warning,
    unavailable_message,
    unprocessed_message,
)


SESSION_KEY = 'eventyay_submission_bulk'
CODE_MAX_LENGTH = 16


class BulkSnapshot(NamedTuple):
    action: str
    target: str
    codes: tuple[str, ...]
    query: str
    token: str


class SubmissionBulkPermission(EventPermissionRequired):
    """Organisers who can change sessions. Reviewers get 403, not the orga 404."""

    permission_required = 'base.orga_update_submission'

    def handle_no_permission(self):
        request = self.request
        if (
            request.user.is_authenticated
            and getattr(request.user, 'is_staff', False)
            and not request.user.has_active_staff_session(request.session.session_key)
        ):
            return super().handle_no_permission()
        if request.user.is_authenticated:
            raise PermissionDenied(_('You do not have permission to access this page.'))
        return super().handle_no_permission()


def clean_codes(posted) -> tuple[str, ...]:
    if isinstance(posted, str):
        posted = [posted]
    codes = []
    seen = set()
    for raw in posted:
        code = str(raw).strip()
        if not code or len(code) > CODE_MAX_LENGTH or code in seen:
            continue
        seen.add(code)
        codes.append(code)
    return tuple(codes)


def submissions_list_url(event, query: str) -> str:
    base = str(event.orga_urls.submissions)
    if not query:
        return base
    return f'{base}?{query}'


def load_snapshot(raw, request: HttpRequest) -> BulkSnapshot | None:
    if not isinstance(raw, dict):
        return None
    if raw.get('event_id') != request.event.pk or raw.get('user_id') != request.user.pk:
        return None
    action = raw.get('action')
    if action not in (ACTION_CHANGE, ACTION_DELETE):
        return None
    target = raw.get('target')
    if action == ACTION_DELETE:
        target = SubmissionStates.DELETED
    elif target not in BULK_STATUS_STATES:
        return None
    codes = raw.get('codes')
    if not isinstance(codes, list) or not codes:
        return None
    if not all(isinstance(code, str) and code and len(code) <= CODE_MAX_LENGTH for code in codes):
        return None
    query = raw.get('query')
    if not isinstance(query, str):
        query = ''
    token = raw.get('token')
    if not isinstance(token, str) or not token or len(token) > 64:
        return None
    return BulkSnapshot(action, target, tuple(codes), query, token)


def store_queued_messages(request: HttpRequest) -> None:
    """Write queued flashes into the session before the response leaves the view.

    Confirm saves the session when it consumes the snapshot, before the result
    messages exist. Saving again here keeps those flashes when that earlier save
    is the one the session middleware keeps.
    """
    storage = messages.get_messages(request)
    if not isinstance(storage, BaseStorage):
        return
    storage.update(HttpResponse())
    request.session.save()


def store_snapshot(request: HttpRequest, snapshot: BulkSnapshot) -> None:
    request.session[SESSION_KEY] = {
        'event_id': request.event.pk,
        'user_id': request.user.pk,
        'action': snapshot.action,
        'target': snapshot.target,
        'codes': list(snapshot.codes),
        'query': snapshot.query,
        'token': snapshot.token,
    }


class SubmissionBulkStart(SubmissionBulkPermission, View):
    """POST from the session list: resolve codes, snapshot them, open confirmation."""

    def get(self, request: HttpRequest, *args, **kwargs) -> HttpResponse:
        return redirect(request.event.orga_urls.submissions)

    def post(self, request: HttpRequest, *args, **kwargs) -> HttpResponse:
        action = request.POST.get('action')
        if action == ACTION_DELETE:
            target = SubmissionStates.DELETED
        else:
            target = request.POST.get('target') or ''
            if action != ACTION_CHANGE or target not in BULK_STATUS_STATES:
                messages.error(request, _('Choose a status, then try again.'))
                return redirect_to_local_url(submissions_list_url(request.event, request.GET.urlencode()))

        if request.POST.get('select_all') == '1':
            codes = tuple(resolve_filtered_codes(request))
        else:
            codes = tuple(resolve_posted_codes(request, clean_codes(request.POST.getlist('codes'))))
        if not codes:
            messages.warning(request, _('Select at least one session.'))
            return redirect_to_local_url(submissions_list_url(request.event, request.GET.urlencode()))

        store_snapshot(
            request,
            BulkSnapshot(action, target, codes, request.GET.urlencode(), secrets.token_urlsafe(16)),
        )
        return redirect(request.event.orga_urls.submission_bulk_confirm)


class SubmissionBulkConfirm(SubmissionBulkPermission, FormView):
    """GET shows the snapshot. POST consumes it and applies each allowed session."""

    form_class = SubmissionStateChangeForm
    template_name = 'orga/submission/bulk_state_change.html'

    def get(self, request: HttpRequest, *args, **kwargs) -> HttpResponse:
        self.snapshot = load_snapshot(request.session.get(SESSION_KEY), request)
        if self.snapshot is None:
            messages.error(
                request,
                _('This change was already applied, or it is no longer available.'),
            )
            return redirect(request.event.orga_urls.submissions)
        self.rows = preview_rows(request, self.snapshot.codes, self.snapshot.target)
        if not self.rows:
            messages.error(
                request,
                _('This change was already applied, or it is no longer available.'),
            )
            return redirect(request.event.orga_urls.submissions)
        # Confirm applies this snapshot. Drop codes the preview did not list so a
        # session that was inaccessible here cannot be changed if access returns later.
        previewed = tuple(row.submission.code for row in self.rows)
        if previewed != self.snapshot.codes:
            self.snapshot = self.snapshot._replace(codes=previewed)
            store_snapshot(request, self.snapshot)
        return super().get(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        delete = self.snapshot.action == ACTION_DELETE
        count = len(self.rows)
        prime_event_speaker_names(
            self.request,
            [speaker.pk for row in self.rows for speaker in row.submission.speakers.all()],
        )
        context.update(
            {
                'rows': self.rows,
                'count': count,
                'target': self.snapshot.target,
                'heading': confirmation_heading(count, delete=delete),
                'is_delete': delete,
                'back_url': submissions_list_url(self.request.event, self.snapshot.query),
                'snapshot_token': self.snapshot.token,
            }
        )
        return context

    def post(self, request: HttpRequest, *args, **kwargs) -> HttpResponse:
        # A confirmation applies only the snapshot it previewed. A later preview in
        # another tab keeps its own snapshot when this token does not match.
        raw = request.session.get(SESSION_KEY)
        snapshot = load_snapshot(raw, request)
        posted_token = request.POST.get('snapshot') or ''
        if snapshot is None:
            messages.error(
                request,
                _('This change was already applied, or it is no longer available.'),
            )
            return redirect(request.event.orga_urls.submissions)
        if posted_token != snapshot.token:
            messages.error(
                request,
                _('This confirmation is out of date. Nothing was changed.'),
            )
            return redirect(request.event.orga_urls.submissions)

        form = self.get_form()
        if not form.is_valid():
            messages.error(request, _('This change could not be applied. Nothing was changed.'))
            return redirect(request.event.orga_urls.submissions)

        request.session.pop(SESSION_KEY, None)
        request.session.modified = True
        request.session.save()

        pending = bool(form.cleaned_data.get('pending'))
        delete = snapshot.action == ACTION_DELETE
        changed_titles: list[str] = []
        unavailable = 0
        groups: dict[str, list[str]] = {}
        stale = False
        done = 0
        finished = False
        try:
            for code in snapshot.codes:
                result = apply_one(request, code, snapshot.target, pending=pending)
                done += 1
                if result is None:
                    unavailable += 1
                    continue
                if result.changed:
                    changed_titles.append(result.title)
                    stale = stale or result.stale_mail
                else:
                    groups.setdefault(result.reason, []).append(result.title)
            finished = True
        finally:
            # Each session commits on its own. Say what finished before any
            # unexpected error propagates.
            remaining = snapshot.codes[done:]
            if changed_titles:
                messages.success(
                    request,
                    changed_message(
                        len(changed_titles),
                        snapshot.target,
                        pending=pending,
                        delete=delete,
                        titles=changed_titles,
                    ),
                )
            sentences = skip_sentences(groups)
            if sentences:
                messages.warning(request, ' '.join(sentences))
            if unavailable:
                messages.warning(request, unavailable_message(unavailable))
            if remaining:
                messages.warning(request, unprocessed_message(request, remaining))
            if stale:
                messages.warning(request, stale_mail_warning())
            if not changed_titles and not sentences and not unavailable and not remaining:
                messages.info(request, _('No sessions were changed.'))
            if not finished:
                store_queued_messages(request)
        response = redirect(request.event.orga_urls.submissions)
        store_queued_messages(request)
        return response
