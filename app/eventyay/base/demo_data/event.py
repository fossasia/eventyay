import datetime as dt

from django.db import transaction
from django.utils.timezone import now
from django_scopes import scope, scopes_disabled

from eventyay.base.models import Event, User

from .presets import DEMO_EVENT_PREFIX, DEMO_ORGANIZER_SLUG, event_domain


class DemoEventExists(Exception):
    """The demo event is already there and the caller did not ask to replace it."""


def check_slug(slug: str) -> None:
    """Demo tooling only ever touches events whose slug starts with ``demo-``."""
    if not slug.startswith(DEMO_EVENT_PREFIX):
        raise ValueError(f'The slug of a demo event must start with "{DEMO_EVENT_PREFIX}".')


@transaction.atomic
def delete_demo_event(organizer, slug: str) -> bool:
    """Delete one demo event with everything in it and all demo users (speakers, buyers) created for it.

    Returns False if there was nothing to delete.
    """
    check_slug(slug)
    if organizer.slug != DEMO_ORGANIZER_SLUG:
        raise ValueError('Only events of the demo organizer can be deleted by this tool.')
    with scopes_disabled():
        event = Event.objects.filter(organizer=organizer, slug=slug).first()
        if event is None:
            return False
        event.delete_all_orders(really=True)
        event.delete_sub_objects()
        event.delete()
        User.objects.filter(email__endswith=f'@{event_domain(slug)}').delete()
    return True


def create_demo_event(organizer, slug: str, name: str) -> Event:
    """Create an empty, public, live demo event that starts in about a month and lasts three days."""
    check_slug(slug)
    start = (now() + dt.timedelta(days=30)).replace(hour=9, minute=0, second=0, microsecond=0)
    with scopes_disabled():
        if Event.objects.filter(organizer=organizer, slug=slug).exists():
            raise DemoEventExists(slug)
        event = Event.objects.create(
            organizer=organizer,
            name=name,
            slug=slug,
            date_from=start,
            date_to=start + dt.timedelta(days=2, hours=9),
            currency='EUR',
            locale='en',
            is_public=True,
            live=True,
            email=f'info@{event_domain(slug)}',
        )
        # Exporting the schedule as HTML on every release is slow and useless for demo data.
        event.feature_flags['export_html_on_release'] = False
        event.save()
        with scope(event=event):
            event.cfp.fields['biography']['visibility'] = 'optional'
            event.cfp.save(update_fields=['fields'])
    return event
