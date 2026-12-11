from django import template
from django.core import signing

from eventyay.base.services.event_announcements import MAX_SUBSCRIPTIONS, SUBSCRIPTION_SALT, enabled, session_binding
from eventyay.common.middleware.domains import MultiDomainMiddleware
from eventyay.multidomain.urlreverse import eventreverse


register = template.Library()


@register.inclusion_tag('common/fragment_announcements.html', takes_context=True)
def event_announcements(context, event, load_initializer=True):
    request = context['request']
    if not event or not enabled(event) or (not event.live and not request.session.session_key):
        return {}
    user = getattr(request, 'user', None)
    return {
        'announcement_event': event,
        'announcement_account': user.pk if user and user.is_authenticated else '',
        'announcement_load_initializer': load_initializer,
        'announcement_subscription_limit': MAX_SUBSCRIPTIONS,
        'announcement_subscription': signing.dumps([
            str(event.pk),
            MultiDomainMiddleware.get_host(request).lower(),
            None if event.live else session_binding(request.session.session_key),
        ], salt=SUBSCRIPTION_SALT),
        'announcement_url': eventreverse(event, 'presale:event.index'),
    }
