import urllib.parse

from django.contrib.syndication.views import Feed
from django.http import Http404
from django.utils import feedgenerator

from eventyay.common.utils.language import localize_event_text

XML_REPLACE = str.maketrans(
    {
        '<': '&lt;',
        '>': '&gt;',
        '&': '&amp;',
        "'": '&apos;',
        '"': '&quot;',
    }
)


def sanitize_xml(text):
    return str(text or '').translate(XML_REPLACE)


class ScheduleFeed(Feed):
    feed_type = feedgenerator.Atom1Feed
    description_template = 'agenda/feed/description.html'

    def get_object(self, request, *args, **kwargs):
        if not request.user.has_perm('base.list_schedule', request.event):
            raise Http404()
        return request.event

    def title(self, obj):
        return f'{sanitize_xml(localize_event_text(obj.name))} schedule updates'

    def link(self, obj):
        return obj.urls.schedule.full()

    def feed_url(self, obj):
        return obj.urls.feed.full()

    def feed_guid(self, obj):
        return obj.urls.feed.full()

    def description(self, obj):
        return f'Updates to the {sanitize_xml(localize_event_text(obj.name))} schedule.'

    def items(self, obj):
        return obj.schedules.filter(version__isnull=False).select_related('event', 'event__organizer').order_by('-published')

    def item_title(self, item):
        return (
            f'New {sanitize_xml(localize_event_text(item.event.name))} schedule released '
            f'({sanitize_xml(item.version)})'
        )

    def item_link(self, item):
        url = item.event.urls.changelog.full()
        return f'{url}#{urllib.parse.quote(item.version, safe="")}'

    def item_pubdate(self, item):
        return item.published
