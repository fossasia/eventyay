from django import template

from eventyay.orga.speaker_names import speaker_name_for_request

register = template.Library()


@register.simple_tag(takes_context=True)
def event_speaker_name(context, user):
    """Event speaker name for an organiser page, or the account name."""
    return speaker_name_for_request(context.get('request'), user)
