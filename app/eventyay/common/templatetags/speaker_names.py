from django import template

register = template.Library()


@register.filter
def event_speaker_name(user, submission):
    """The speaker's name for the submission's event, falling back to the account name."""
    return submission.speaker_event_name(user)
