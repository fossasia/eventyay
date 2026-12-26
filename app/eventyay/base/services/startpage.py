from django.db.models import Q
from django.utils import timezone

from eventyay.base.models import Event


def header_ticket_events():
    """Public, active events eligible for either start page section, across organizers."""
    return Event.exclude_talks_testmode(
        Event.objects.filter(live=True, is_public=True, testmode=False, date_to__gte=timezone.now())
        .filter(Q(startpage_visible=True) | Q(startpage_featured=True))
        .select_related('organizer')
        .order_by('-startpage_featured', 'date_from', 'pk')
    )
