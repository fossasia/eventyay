import datetime as dt

from django.db import transaction
from django.db.models import Q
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
        event_id = event.pk
        event.delete_all_orders(really=True)
        event.delete_sub_objects()
        event.delete()
        # Someone may have added a demo speaker to another event by hand. Keep such accounts, so that the other
        # event does not lose its speaker.
        used_elsewhere = Q(profiles__isnull=False) & ~Q(profiles__event_id=event_id) | Q(
            submissions__isnull=False
        ) & ~Q(submissions__event_id=event_id)
        demo_users = User.objects.filter(email__endswith=f'@{event_domain(slug)}')
        demo_users.exclude(pk__in=demo_users.filter(used_elsewhere).values('pk')).delete()
    return True


def create_demo_event(organizer, slug: str, name: str) -> Event:
    """Create an empty, public, live demo event that starts in about a month and lasts three days."""
    check_slug(slug)
    # Raises ValidationError for slugs that the event URLs cannot match, for example with a slash.
    Event._meta.get_field('slug').run_validators(slug)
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
            talks_published=True,
            tickets_published=True,
            email=f'info@{event_domain(slug)}',
        )
        # Exporting the schedule as HTML on every release is slow and useless for demo data.
        event.feature_flags['export_html_on_release'] = False
        event.save()
        with scope(event=event):
            event.cfp.fields['biography']['visibility'] = 'optional'
            event.cfp.save(update_fields=['fields'])
    return event
