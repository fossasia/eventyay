import random
import time

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django_scopes import scopes_disabled

from eventyay.base.demo_data.event import DemoEventExists, create_demo_event, delete_demo_event
from eventyay.base.demo_data.orders import create_orders
from eventyay.base.demo_data.presets import DEFAULT_PASSWORD, DEMO_EVENT_PREFIX, SIZES
from eventyay.base.demo_data.talks import create_talks
from eventyay.base.demo_data.team import create_organizer_and_team
from eventyay.base.demo_data.tickets import create_tickets
from eventyay.base.models import QueuedMail


try:
    from faker import Faker
except ImportError:  # Faker is only part of the development and test dependencies, not of production images.
    Faker = None


def make_fakers(seed):
    """English text for titles and descriptions; mixed locales for names, so that umlauts and other scripts appear."""
    fake_en = Faker('en_US')
    fake_names = Faker(['en_US', 'de_DE', 'vi_VN', 'ja_JP', 'id_ID', 'hi_IN', 'zh_CN'])
    fake_en.seed_instance(seed)
    fake_names.seed_instance(seed)
    return fake_en, fake_names


def format_counts(counts):
    return ', '.join(f'{key}: {value}' for key, value in counts.items())


class Command(BaseCommand):
    help = (
        'Create a demo event full of fake data (speakers, proposals, reviews, a schedule, tickets, orders, '
        'check-ins) for demos, pull request reviews and load tests. Never runs on production.'
    )

    def add_arguments(self, parser):
        parser.add_argument(
            '--size',
            choices=sorted(SIZES),
            default='small',
            help='How much data to create. small: seconds, for demos. medium and large: for performance checks.',
        )
        parser.add_argument(
            '--slug',
            default=None,
            help=f'Slug of the demo event. Must start with "{DEMO_EVENT_PREFIX}". Default: demo-<size>.',
        )
        parser.add_argument(
            '--reset',
            action='store_true',
            help='Delete the existing demo event with this slug (and its fake users) and create it again.',
        )
        parser.add_argument('--password', default=DEFAULT_PASSWORD, help='Password for all demo accounts.')
        parser.add_argument('--seed', type=int, default=42, help='Random seed. The same seed gives the same data.')

    def handle(self, *args, size='small', slug=None, reset=False, password=DEFAULT_PASSWORD, seed=42, **options):
        if settings.IS_PRODUCTION:
            raise CommandError('seed_demo_event refuses to run in the production environment.')
        if Faker is None:
            raise CommandError('The "faker" package is missing. Run: uv sync --all-extras --all-groups')

        size = SIZES[size]
        slug = slug or f'{DEMO_EVENT_PREFIX}{size.name}'
        if not slug.startswith(DEMO_EVENT_PREFIX):
            raise CommandError(f'The slug must start with "{DEMO_EVENT_PREFIX}".')

        started = time.monotonic()
        with transaction.atomic():
            organizer, admin, reviewers = create_organizer_and_team(password, size.reviewers)
            if reset:
                if delete_demo_event(organizer, slug):
                    self.stdout.write(f'Deleted the existing demo event "{slug}".')
            try:
                event = create_demo_event(organizer, slug, f'Demo Conference ({size.name})')
            except DemoEventExists:
                raise CommandError(f'The demo event "{slug}" already exists. Use --reset to replace it.') from None
            except ValidationError as error:
                raise CommandError(f'"{slug}" cannot be used as an event slug: {" ".join(error.messages)}') from None
            self.stdout.write(f'Created event "{slug}".')

            fake_en, fake_names = make_fakers(seed)
            rng = random.Random(seed)

            ticket_choices = create_tickets(event, size, rng)
            self.stdout.write('Created ticket products, quotas, vouchers and a check-in list.')
            talk_counts = create_talks(event, size, reviewers, fake_names, fake_en, rng)
            self.stdout.write(f'Created {size.speakers} speakers and {size.proposals} proposals with reviews.')
            order_counts = create_orders(event, size, ticket_choices, fake_names, rng)
            self.stdout.write(f'Created {size.orders} orders with {order_counts["positions"]} attendees.')
            # Accepting or rejecting proposals queues e-mails to the (fake) speakers. Drop them, so that nothing is
            # waiting in the outbox and nothing can be sent by accident.
            with scopes_disabled():
                QueuedMail.objects.filter(event=event).delete()

        elapsed = time.monotonic() - started
        self.stdout.write(self.style.SUCCESS(f'Done in {elapsed:.0f} seconds.'))
        self.stdout.write(f'Proposals by state: {format_counts(talk_counts)}')
        self.stdout.write(f'Orders by status: {format_counts(order_counts)}')
        self.stdout.write(f'Organizer: {organizer.slug}, event: {event.slug}')
        base = settings.SITE_URL.rstrip('/')
        self.stdout.write(f'Public page:       {base}/{organizer.slug}/{event.slug}/')
        self.stdout.write(f'Organizer (talks): {base}/orga/event/{organizer.slug}/{event.slug}/')
        self.stdout.write(f'Organizer (shop):  {base}/control/event/{organizer.slug}/{event.slug}/')
        self.stdout.write(f'Log in as {admin.email} with password "{password}".')
        self.stdout.write('Other demo accounts (same password): demo-reviewer-1, demo-support, at the same domain.')
