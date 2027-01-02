from django.utils.translation import gettext_lazy as _
from django.utils.translation import override

from eventyay.base.models import SubmissionStates


def build_withdraw_orga_extra_context(event, submission, withdrawing_user, *, remaining_speaker_names=''):
    """Context for the editable organizer withdraw template (#8208)."""
    schedule_link = event.orga_urls.schedule.full()
    in_published_schedule = bool(submission.current_slots)
    with override(event.locale):
        state_display = str(SubmissionStates.display_values.get(submission.state, submission.state))
        if in_published_schedule:
            schedule_paragraph = _(
                'If this session was in the public schedule, please release a new schedule version '
                'so the public schedule is up to date:\n{schedule_link}'
            ).format(schedule_link=schedule_link)
        else:
            schedule_paragraph = ''
        if remaining_speaker_names:
            other_speakers_line = _('Remaining speakers: {other_speakers}').format(
                other_speakers=remaining_speaker_names
            )
        else:
            other_speakers_line = ''
    return {
        'speaker': submission.speaker_event_name(withdrawing_user),
        'state': state_display,
        'title': submission.title,
        'session_link': submission.orga_urls.base.full(),
        'schedule_link': schedule_link,
        'schedule_paragraph': schedule_paragraph,
        'other_speakers_line': other_speakers_line,
    }
