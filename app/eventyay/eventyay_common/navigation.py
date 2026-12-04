import logging
from collections.abc import Sequence
from typing import List, Optional, TypedDict

from django.http import HttpRequest
from django.urls import NoReverseMatch, reverse
from django.utils.translation import gettext_lazy as _

from eventyay.base.meetup import is_meetup_event
from eventyay.base.models import Event
from eventyay.control.navigation import global_nav_label_key, merge_in
from eventyay.control.signals import nav_event_common, nav_global, nav_organizer
from eventyay.eventyay_common.permissions import get_cached_event_dashboard_access


logger = logging.getLogger(__name__)


class MenuItem(TypedDict, total=False):
    label: str
    url: str
    active: bool
    icon: str
    children: list['MenuItem']


# Pages opened from the event danger zone. They keep "Event settings" open and "General" highlighted in the sidebar.
EVENT_SETTINGS_SUBPAGE_URL_NAMES = ('event.anonymize', 'event.retention', 'event.orders.invoice_downloads')


def get_global_navigation(request: HttpRequest) -> List[MenuItem]:
    """Generate navigation items for global."""
    url = request.resolver_match
    if not url:
        return []
    nav = [
        {
            'label': _('My orders'),
            'url': reverse('eventyay_common:orders'),
            'active': 'orders' in url.url_name,
            'icon': 'shopping-cart',
        },
        {
            'label': _('My sessions'),
            'url': reverse('eventyay_common:sessions'),
            'active': 'sessions' in url.url_name,
            'icon': 'sticky-note-o',
        },
        {
            'label': _('My events'),
            'url': reverse('eventyay_common:events'),
            'active': 'events' in url.url_name,
            'icon': 'calendar',
        },
    ]

    show_organizers = False
    if request.user.is_authenticated:
        if request.user.teams.exists():
            show_organizers = True
        else:
            from eventyay.control.permissions import OrganizerCreationPermissionMixin
            class _PermChecker(OrganizerCreationPermissionMixin):
                def __init__(self, request):
                    self.request = request
            show_organizers = _PermChecker(request)._can_create_organizer(request.user)

    organizers_item = None
    if show_organizers:
        organizers_item = {
            'label': _('Organizers'),
            'url': reverse('eventyay_common:organizers'),
            'active': 'organizers' in url.url_name,
            'icon': 'group',
        }
        nav.append(organizers_item)

    # Merge plugin-provided navigation items
    plugin_responses = nav_global.send(request, request=request)
    plugin_nav_items = []
    for receiver, response in plugin_responses:
        if response:
            plugin_nav_items.extend(response)

    # Sort navigation items, prioritizing non-parent items and alphabetically
    sorted_plugin_items = sorted(
        plugin_nav_items, key=lambda r: (1 if r.get('parent') else 0, global_nav_label_key(r['label']))
    )

    # Merge plugin items into default navigation
    merge_in(nav, sorted_plugin_items)

    if organizers_item is not None:
        nav.remove(organizers_item)
        nav.append(organizers_item)

    return nav


def _event_api_nav_item(request: HttpRequest, event: Event, url) -> Optional[MenuItem]:
    from eventyay.eventyay_common.api_catalog import user_can_access_event_api

    if not user_can_access_event_api(request, event):
        return None
    return {
        'label': _('API'),
        'url': reverse(
            'eventyay_common:event.api',
            kwargs={
                'event': event.slug,
                'organizer': event.organizer.slug,
            },
        ),
        'active': (url.url_name == 'event.api'),
        'icon': 'code',
    }


def get_meetup_event_navigation(request: HttpRequest, event: Event) -> List[MenuItem]:
    """Generate flat navigation items for a meetup event."""
    url = request.resolver_match
    if not url:
        return []

    nav = []
    try:
        dashboard_url = reverse(
            'eventyay_common:event.index',
            kwargs={
                'event': event.slug,
                'organizer': event.organizer.slug,
            },
        )
        nav.append(
            {
                'label': _('Dashboard'),
                'url': dashboard_url,
                'active': (url.url_name == 'event.index'),
                'icon': 'dashboard',
            }
        )
    except NoReverseMatch:
        pass
    has_settings_perm = request.user.has_event_permission(
        event.organizer,
        event,
        'can_change_event_settings',
        request=request,
    )
    has_items_perm = request.user.has_event_permission(
        event.organizer,
        event,
        'can_change_items',
        request=request,
    )
    has_orders_perm = request.user.has_event_permission(
        event.organizer,
        event,
        'can_view_orders',
        request=request,
    )
    has_mail_perm = request.user.has_event_permission(
        event.organizer,
        event,
        'can_change_orders',
        request=request,
    )

    if has_settings_perm:
        nav.append(
            {
                'label': _('Meetup settings'),
                'url': reverse(
                    'eventyay_common:event.update',
                    kwargs={
                        'event': event.slug,
                        'organizer': event.organizer.slug,
                    },
                ),
                'active': (url.url_name == 'event.update'),
                'icon': 'wrench',
            }
        )

    api_item = _event_api_nav_item(request, event, url)
    if api_item:
        nav.append(api_item)

    if has_orders_perm:
        nav.append(
            {
                'label': _('Registrations'),
                'url': reverse(
                    'control:event.orders',
                    kwargs={
                        'event': event.slug,
                        'organizer': event.organizer.slug,
                    },
                ),
                'active': url.url_name in ('event.orders', 'event.order', 'event.orders.search')
                or 'event.order.' in url.url_name,
                'icon': 'list-alt',
            }
        )

    if has_items_perm:
        nav.append(
            {
                'label': _('Products'),
                'url': reverse(
                    'control:event.products',
                    kwargs={
                        'event': event.slug,
                        'organizer': event.organizer.slug,
                    },
                ),
                'active': url.url_name in ('event.product', 'event.products.add', 'event.products')
                or 'event.product.' in url.url_name,
                'icon': 'ticket',
            }
        )
        nav.append(
            {
                'label': _('Quotas'),
                'url': reverse(
                    'control:event.products.quotas',
                    kwargs={
                        'event': event.slug,
                        'organizer': event.organizer.slug,
                    },
                ),
                'active': 'event.products.quota' in url.url_name,
                'icon': 'tasks',
            }
        )

    if has_settings_perm:
        nav.append(
            {
                'label': _('Payment'),
                'url': reverse(
                    'control:event.settings.payment',
                    kwargs={
                        'event': event.slug,
                        'organizer': event.organizer.slug,
                    },
                ),
                'active': url.url_name == 'event.settings.payment',
                'icon': 'credit-card',
            }
        )

    if 'eventyay.plugins.sendmail' in event.get_plugins() and has_mail_perm:
        nav.append(
            {
                'label': _('Message center'),
                'url': reverse(
                    'control:event.mail.compose',
                    kwargs={
                        'event': event.slug,
                        'organizer': event.organizer.slug,
                    },
                ),
                'active': 'event.mail' in url.url_name,
                'icon': 'envelope',
            }
        )

    return nav


def get_event_navigation(request: HttpRequest, event: Event) -> list[MenuItem]:
    """Generate navigation items for an event."""
    if is_meetup_event(event):
        return get_meetup_event_navigation(request, event)

    url = request.resolver_match
    if not url:
        return []

    nav = []
    try:
        dashboard_url = reverse(
            'eventyay_common:event.index',
            kwargs={
                'event': event.slug,
                'organizer': event.organizer.slug,
            },
        )
        nav.append(
            {
                'label': _('Dashboard'),
                'url': dashboard_url,
                'active': (url.url_name == 'event.index'),
                'icon': 'dashboard',
            }
        )
    except NoReverseMatch:
        pass
    access = get_cached_event_dashboard_access(request, request.user, event.organizer, event)
    has_settings_perm = access['can_change_event_settings']

    if access['has_ticket_access']:
        try:
            nav.append(
                {
                    'label': _('Tickets'),
                    'url': reverse(
                        'control:event.index',
                        kwargs={
                            'event': event.slug,
                            'organizer': event.organizer.slug,
                        },
                    ),
                    'active': False,
                    'icon': 'ticket',
                }
            )
        except NoReverseMatch:
            pass

    if access['has_talk_access']:
        try:
            nav.append(
                {
                    'label': _('Talks & Speakers'),
                    'url': reverse(
                        'orga:event.dashboard',
                        kwargs={
                            'event': event.slug,
                            'organizer': event.organizer.slug,
                        },
                    ),
                    'active': False,
                    'icon': 'bullhorn',
                }
            )
        except NoReverseMatch:
            pass
        try:
            nav.append(
                {
                    'label': _('Schedule'),
                    'url': reverse(
                        'orga:schedule.main',
                        kwargs={
                            'event': event.slug,
                            'organizer': event.organizer.slug,
                        },
                    ),
                    'active': False,
                    'icon': 'calendar',
                }
            )
        except NoReverseMatch:
            pass

    if access['has_video_access']:
        try:
            nav.append(
                {
                    'label': _('Video'),
                    'url': reverse(
                        'eventyay_common:event.create_access_to_video',
                        kwargs={
                            'event': event.slug,
                            'organizer': event.organizer.slug,
                        },
                    ),
                    'active': (url.url_name == 'event.create_access_to_video'),
                    'icon': 'video-camera',
                }
            )
        except NoReverseMatch:
            pass

    if access['can_view_orders']:
        try:
            nav.append(
                {
                    'label': _('Reports'),
                    'url': reverse(
                        'control:event.orders.export',
                        kwargs={
                            'event': event.slug,
                            'organizer': event.organizer.slug,
                        },
                    ),
                    'active': False,
                    'icon': 'bar-chart',
                }
            )
        except NoReverseMatch:
            pass

    settings_children = []
    if has_settings_perm:
        settings_children.append(
            {
                'label': _('General'),
                'url': reverse(
                    'eventyay_common:event.update',
                    kwargs={
                        'event': event.slug,
                        'organizer': event.organizer.slug,
                    },
                ),
                'active': (
                    url.url_name in ('event.update', 'event.clone', *EVENT_SETTINGS_SUBPAGE_URL_NAMES)
                    or url.url_name.startswith('event.gmail.')
                ),
            }
        )
        settings_children.append(
            {
                'label': _('Plugins'),
                'url': reverse(
                    'eventyay_common:event.plugins',
                    kwargs={
                        'event': event.slug,
                        'organizer': event.organizer.slug,
                    },
                ),
                'active': (url.url_name == 'event.plugins'),
            }
        )

    api_item = _event_api_nav_item(request, event, url)
    if api_item:
        settings_children.append(
            {
                'label': api_item['label'],
                'url': api_item['url'],
                'active': api_item['active'],
                'icon': api_item.get('icon'),
            }
        )

    if settings_children:
        settings_url = (
            reverse(
                'eventyay_common:event.update',
                kwargs={
                    'event': event.slug,
                    'organizer': event.organizer.slug,
                },
            )
            if has_settings_perm
            else settings_children[0]['url']
        )
        nav.append(
            {
                'label': _('Event settings'),
                'url': settings_url,
                'active': False,
                'icon': 'wrench',
                'children': settings_children,
            }
        )

    if has_settings_perm:
        nav.append(
            {
                'label': _('Event status'),
                'url': reverse(
                    'eventyay_common:event.live',
                    kwargs={
                        'event': event.slug,
                        'organizer': event.organizer.slug,
                    },
                ),
                'active': (url.url_name == 'event.live'),
                'icon': 'tachometer',
            }
        )

    can_change_teams = request.user.has_organizer_permission(
        event.organizer,
        'can_change_teams',
        request=request,
    )
    can_change_org_settings = request.user.has_organizer_permission(
        event.organizer,
        'can_change_organizer_settings',
        request=request,
    )
    if can_change_teams and can_change_org_settings:
        try:
            nav.append(
                {
                    'label': _('Users & roles'),
                    'url': reverse(
                        'eventyay_common:organizer.teams',
                        kwargs={'organizer': event.organizer.slug},
                    )
                    + '?section=permissions',
                    'active': False,
                    'icon': 'group',
                }
            )
        except NoReverseMatch:
            pass

    if can_change_org_settings:
        try:
            nav.append(
                {
                    'label': _('Billing'),
                    'url': reverse(
                        'eventyay_common:organizer.billing',
                        kwargs={'organizer': event.organizer.slug},
                    ),
                    'active': False,
                    'icon': 'credit-card',
                }
            )
        except NoReverseMatch:
            pass

    plugin_responses = nav_event_common.send(event, request=request)
    plugin_nav_items = []
    for receiver, response in plugin_responses:
        if response:
            for item in response:
                normalized_item = (
                    dict(item, label=_('Exhibitors & Sponsors'))
                    if str(item.get('label', '')).lower() == 'exhibition'
                    else item
                )
                plugin_nav_items.append(normalized_item)

    # Sort navigation items, prioritizing non-parent items and alphabetically
    sorted_plugin_items = sorted(plugin_nav_items, key=lambda r: (1 if r.get('parent') else 0, str(r['label'])))

    # Merge plugin items into default navigation
    merge_in(nav, sorted_plugin_items)

    return nav


def _is_hubspot_nav_item(item: dict) -> bool:
    url = item.get('url', '')
    label = str(item.get('label', '')).lower()
    return 'hubspot' in url or label == 'hubspot'


def _is_social_media_nav_item(item: dict) -> bool:
    url = item.get('url', '')
    label = str(item.get('label', '')).lower()
    return 'socialmedia' in url or 'social_media' in url or 'social-media' in url or label == 'social media accounts'


def get_organizer_navigation(request: HttpRequest) -> List[MenuItem]:
    url = request.resolver_match
    if not url:
        return []
    nav = [
        {
            'label': _('Events'),
            'url': reverse('eventyay_common:organizer.events', kwargs={'organizer': request.organizer.slug}),
            'active': url.url_name == 'organizer.events',
            'icon': 'calendar',
        },
    ]
    orgapermset = getattr(request, 'orgapermset', None)
    if orgapermset is None:
        return get_global_navigation(request)
    if 'can_change_organizer_settings' in orgapermset:
        nav.append(
            {
                'label': _('Settings'),
                'url': reverse(
                    'eventyay_common:organizer.edit',
                    kwargs={'organizer': request.organizer.slug},
                ),
                'icon': 'wrench',
                'children': [
                    {
                        'label': _('General'),
                        'url': reverse(
                            'eventyay_common:organizer.edit',
                            kwargs={'organizer': request.organizer.slug},
                        ),
                        'active': url.url_name == 'organizer.edit',
                    },
                    # Temporary disabled
                    # {
                    #     'label': _('Event metadata'),
                    #     'url': reverse('control:organizer.properties', kwargs={
                    #         'organizer': request.organizer.slug
                    #     }),
                    #     'active': url.url_name.startswith('organizer.propert'),
                    # },
                    # {
                    #     'label': _('Webhooks'),
                    #     'url': reverse('control:organizer.webhooks', kwargs={
                    #         'organizer': request.organizer.slug
                    #     }),
                    #     'active': 'organizer.webhook' in url.url_name,
                    #     'icon': 'bolt',
                    # },
                    {
                        'label': _('Billing settings'),
                        'url': reverse(
                            'eventyay_common:organizer.billing',
                            kwargs={'organizer': request.organizer.slug},
                        ),
                        'active': url.url_name == 'organizer.billing',
                    },
                ],
            }
        )
    if 'can_change_teams' in request.orgapermset:
        nav.append(
            {
                'label': _('Teams'),
                'url': reverse(
                    'eventyay_common:organizer.teams',
                    kwargs={'organizer': request.organizer.slug},
                )
                + '?section=permissions',
                'active': url.url_name == 'organizer.teams',
                'icon': 'group',
            }
        )

    if 'can_manage_gift_cards' in request.orgapermset:
        nav.append({
            'label': _('Gift cards'),
            'url': reverse('control:organizer.giftcards', kwargs={
                'organizer': request.organizer.slug
            }),
            'active': 'organizer.giftcard' in url.url_name,
            'icon': 'credit-card',
        })
    if 'can_change_organizer_settings' in request.orgapermset:
        nav.append(
            {
                'label': _('Devices'),
                'url': reverse(
                    'eventyay_common:organizer.devices',
                    kwargs={'organizer': request.organizer.slug},
                ),
                'icon': 'tablet',
                'children': [
                    {
                        'label': _('Devices'),
                        'url': reverse(
                            'eventyay_common:organizer.devices',
                            kwargs={'organizer': request.organizer.slug},
                        ),
                        'active': 'organizer.device' in url.url_name,
                    },
                    {
                        'label': _('Gates'),
                        'url': reverse(
                            'eventyay_common:organizer.gates',
                            kwargs={'organizer': request.organizer.slug},
                        ),
                        'active': 'organizer.gate' in url.url_name,
                    },
                ],
            }
        )

    nav.append(
        {
            'label': _('Export'),
            'url': reverse(
                'eventyay_common:organizer.export',
                kwargs={
                    'organizer': request.organizer.slug,
                },
            ),
            'active': 'organizer.export' in url.url_name,
            'icon': 'download',
        }
    )

    plugin_responses = nav_organizer.send(
        request.organizer,
        request=request,
        organizer=request.organizer,
    )
    plugin_nav_items = []
    for receiver, response in plugin_responses:
        if response:
            plugin_nav_items.extend(response)

    hubspot_item = None
    social_media_item = None
    other_plugin_items = []

    for item in plugin_nav_items:
        if _is_hubspot_nav_item(item):
            hubspot_item = item
        elif _is_social_media_nav_item(item):
            social_media_item = item
        else:
            other_plugin_items.append(item)

    settings_url = reverse(
        'eventyay_common:organizer.edit',
        kwargs={'organizer': request.organizer.slug},
    )
    settings_item = next((n for n in nav if n.get('url') == settings_url), None)

    if settings_item is not None:
        if hubspot_item:
            settings_item['children'].append(hubspot_item)
        if social_media_item:
            settings_item['children'].append(social_media_item)

    # Sort remaining navigation items, prioritizing non-parent items and alphabetically
    sorted_plugin_items = sorted(
        other_plugin_items,
        key=lambda r: (1 if r.get('parent') else 0, r['label']),
    )

    # Merge plugin items into default navigation
    merge_in(nav, sorted_plugin_items)
    return nav


def get_account_navigation(request: HttpRequest) -> List[MenuItem]:
    """Generate navigation items for account."""
    resolver_match = request.resolver_match
    if not resolver_match:
        return []
    # Note that it does not include the "eventyay_common" namespace.
    visiting_url_name = resolver_match.url_name
    return [
        {
            'label': _('General'),
            'url': reverse('eventyay_common:account.general'),
            'active': is_url_matched(visiting_url_name, ('account.general', 'account.email')),
            'icon': 'user',
        },
        {
            'label': _('Notifications'),
            'url': reverse('eventyay_common:account.notifications'),
            'active': is_url_matched(visiting_url_name, ('account.notifications',)),
            'icon': 'bell',
        },
        {
            'label': _('Two-factor authentication'),
            'url': reverse('eventyay_common:account.2fa'),
            'active': is_url_matched(visiting_url_name, ('account.2fa',)),
            'icon': 'lock',
        },
        {
            'label': _('OAuth applications'),
            'url': reverse('eventyay_common:account.oauth.authorized-apps'),
            'active': is_url_matched(visiting_url_name, ('account.oauth',)),
            'icon': 'key',
        },
        {
            'label': _('History'),
            'url': reverse('eventyay_common:account.history'),
            'active': is_url_matched(visiting_url_name, ('account.history',)),
            'icon': 'history',
        },
    ]


def is_url_matched(url_name: str | None, prefixes: Sequence[str]) -> bool:
    """Check if the current URL name matches the given prefix."""
    return bool(url_name) and any(url_name.startswith(prefix) for prefix in prefixes)
