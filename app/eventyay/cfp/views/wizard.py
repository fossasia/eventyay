import logging

from django.contrib import messages
from django.db import transaction
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.crypto import get_random_string
from django.utils.translation import gettext_lazy as _
from django.utils.translation import ngettext
from django.views import View
from django_scopes import scope

from eventyay.base.models import SubmissionStates
from eventyay.cfp.views.event import EventPageMixin
from eventyay.common.exceptions import SendMailException
from eventyay.common.text.phrases import phrases
from eventyay.person.forms.profile import RequiredSpeakerPhotoCopyError


logger = logging.getLogger(__name__)


def proposal_limit_message(cfp, user):
    limit = cfp.max_proposals_per_speaker
    states = cfp.own_proposal_states(user)
    count = len(states)
    withdrawable = sum(
        SubmissionStates.WITHDRAWN in SubmissionStates.valid_next_states.get(state, ()) for state in states
    )
    if count > limit:
        # The organizer lowered the limit after the speaker had submitted more.
        status = ngettext(
            'You have already submitted {count} proposal. The maximum for this event is {limit}.',
            'You have already submitted {count} proposals. The maximum for this event is {limit}.',
            count,
        ).format(count=count, limit=limit)
    else:
        status = ngettext(
            'You have already submitted {count} proposal, the maximum for this event.',
            'You have already submitted {count} proposals, the maximum for this event.',
            count,
        ).format(count=count)
    if withdrawable < count - limit + 1:
        # Rejected, confirmed and canceled proposals cannot be withdrawn by the speaker.
        advice = _('To submit a new one, please contact the organizers.')
    elif count > limit:
        advice = _('To submit a new one, withdraw proposals until you have fewer than {limit}.').format(limit=limit)
    else:
        advice = ngettext(
            'To submit a new one, withdraw your existing proposal first.',
            'To submit a new one, withdraw one of your existing proposals first.',
            count,
        )
    return f'{status} {advice}'


class SubmitStartView(EventPageMixin, View):
    @staticmethod
    def get(request, *args, **kwargs):
        url = reverse(
            'cfp:event.submit',
            kwargs={
                'organizer': request.event.organizer.slug,
                'event': request.event.slug,
                'step': list(request.event.cfp_flow.steps_dict.keys())[0],
                'tmpid': get_random_string(length=6),
            },
        )
        if request.GET:
            url += f'?{request.GET.urlencode()}'
        return redirect(url)


class SubmitWizard(EventPageMixin, View):
    def dispatch(self, request, *args, **kwargs):
        # Profile forms that copied a default photo; undone if the transaction rolls back.
        request.default_photo_rollback_forms = []
        committed = False
        try:
            response = self.dispatch_atomic(request, *args, **kwargs)
            committed = True
        except RequiredSpeakerPhotoCopyError as exc:
            messages.error(request, exc.messages[0])
            profile_step = request.event.cfp_flow.steps_dict['profile']
            query = {'draft': 1} if request.POST.get('action') == 'draft' else None
            response = redirect(profile_step.get_step_url(request, query=query))
        finally:
            if not committed:
                for form in request.default_photo_rollback_forms:
                    form.rollback_default_photo()
        return response

    @transaction.atomic
    def dispatch_atomic(self, request, *args, **kwargs):
        self.event = self.request.event
        request.access_code = None
        if access_code := request.GET.get('access_code'):
            with scope(event=request.event):
                access_code = (
                    request.event.submitter_access_codes.select_for_update()
                    .filter(code__iexact=access_code)
                    .first()
                )
            if not access_code or not access_code.is_valid:
                messages.error(request, _('This access code is invalid or has already been used.'))
                return redirect(
                    reverse(
                        'cfp:event.start',
                        kwargs={'organizer': request.event.organizer.slug, 'event': request.event.slug},
                    )
                )
            request.access_code = access_code
        if not request.event.cfp.is_open and not request.access_code:
            messages.error(request, _('Proposals are closed'))
            return redirect(reverse('cfp:event.start', kwargs={'organizer': request.event.organizer.slug, 'event': request.event.slug}))
        if request.event.cfp.proposal_limit_reached(request.user):
            return self.limit_reached(request)
        step = None
        for step in request.event.cfp_flow.steps:
            if not step.is_applicable(request):
                continue
            if step.identifier == kwargs['step']:
                break
            step.is_before = True
            step.resolved_url = step.get_step_url(request)
        if getattr(step, 'is_before', False):  # The current step URL is incorrect
            raise Http404()
        handler = getattr(step, request.method.lower(), self.http_method_not_allowed)
        logger.debug('Handler: %s', handler)
        result = handler(request)

        if request.method == 'POST' and request.POST.get('action', 'submit') == 'draft':
            if getattr(result, 'status_code', 200) != 302:
                return result
            return self.done(
                request,
                draft=True,
                steps=[
                    step
                    for step in request.event.cfp_flow.steps
                    if getattr(step, 'is_before', False)
                    or step.identifier == kwargs['step']
                    or step.identifier == 'user'
                ],
            )
        if request.method == 'POST' and request.POST.get('action') == 'back':
            # When clicking Back, the step's POST handler has already saved the data
            # Now redirect to the previous step
            return result
        if request.method == 'GET' or (step.get_next_applicable(request) or not step.is_completed(request)):
            if result and (csp_change := step.get_csp_update(request)):
                result._csp_update = csp_change
            return result
        return self.done(request)

    def done(self, request, draft=False, steps=None):
        # We are done, or at least we finished the last step. Time to check results.
        valid_steps = []
        steps = steps or request.event.cfp_flow.steps
        for step in steps:
            if step.is_applicable(request):
                if not step.is_completed(request):
                    query = {'draft': 1} if draft else None
                    return redirect(step.get_step_url(request, query=query))
                valid_steps.append(step)

        # We are done, or at least the data checks out. Time to save results.
        request.event.cfp_flow.steps_dict['user'].done(request)
        if not draft:
            # Check again now that we know who is submitting.
            request.event.cfp.lock_speaker_for_limit(request.user)
            if request.event.cfp.proposal_limit_reached(request.user):
                return self.limit_reached(request)
        for step in valid_steps:
            if step.identifier != 'user':
                step.done(request, draft=draft)

        if not draft:
            try:
                request.submission.send_initial_mails(person=request.user)
            except SendMailException as exception:
                logging.getLogger('').warning(str(exception))
                messages.warning(request, phrases.cfp.submission_email_fail)

        return redirect(reverse('cfp:event.user.submissions', kwargs={'organizer': request.event.organizer.slug, 'event': request.event.slug}))

    @staticmethod
    def limit_reached(request):
        return render(
            request,
            'cfp/event/submission_limit_reached.html',
            {'message': proposal_limit_message(request.event.cfp, request.user)},
        )
