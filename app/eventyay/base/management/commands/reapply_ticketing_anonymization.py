"""Apply the current ticketing anonymization rules to data an older version already anonymized.

Earlier versions kept free-text answers, uploaded files, job titles, badge texts, answers printed on
invoices and references to buyer accounts in order logs. This command anonymizes that data on every order
that was anonymized before, alone or by an event-wide run, and on the event-level records of completed
runs. Orders that were never anonymized, and orders restored from an encrypted copy, are not touched.

When an event still has a restorable encrypted copy, the data removed now is added to that copy first, so
run this before the copies expire if they should stay complete. No email is sent and no amounts change.

Expired cart uploads are deleted permanently, even with an encrypted copy.

Usage::

    python manage.py reapply_ticketing_anonymization --dry-run
    python manage.py reapply_ticketing_anonymization --organizer myorg --event myevent
"""

from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError
from django.db.models import Exists, OuterRef
from django_scopes import scopes_disabled

from eventyay.base.anonymizer import ANONYMIZATION_VERSION
from eventyay.base.models import Event, EventAnonymizationRun, Order
from eventyay.base.models.event import AnonymizationFileDeletion
from eventyay.base.services.anonymization_remediation import reapply_ticketing_anonymization


class Command(BaseCommand):
    help = 'Apply the current ticketing anonymization rules to orders and events anonymized by an older version.'

    def add_arguments(self, parser):
        parser.add_argument('--organizer', help='Only events of the organizer with this slug.')
        parser.add_argument('--event', help='Only the event with this slug. Requires --organizer.')
        parser.add_argument('--dry-run', action='store_true', help='Only report what would be anonymized again.')

    def handle(self, *args, **options):
        if options['event'] and not options['organizer']:
            raise CommandError('--event requires --organizer.')
        with scopes_disabled():
            events = Event.objects.select_related('organizer').filter(
                Exists(AnonymizationFileDeletion.objects.filter(event=OuterRef('pk')))
                | Exists(
                    Order.objects.filter(
                        event=OuterRef('pk'), is_anonymized=True, anonymization_version__lt=ANONYMIZATION_VERSION
                    )
                )
                | Exists(
                    EventAnonymizationRun.objects.filter(
                        event=OuterRef('pk'),
                        status=EventAnonymizationRun.Status.COMPLETED,
                        restored_at__isnull=True,
                        records_version__lt=ANONYMIZATION_VERSION,
                    )
                )
            )
            if options['organizer']:
                events = events.filter(organizer__slug=options['organizer'])
            if options['event']:
                events = events.filter(slug=options['event'])
            events = list(events.order_by('pk'))

        if not events:
            self.stdout.write('No anonymized ticketing data needs to be updated.')
            return

        prefix = '[dry run] ' if options['dry_run'] else ''
        total = 0
        failed = []
        for event in events:
            label = f'{event.organizer.slug}/{event.slug}'
            try:
                result = reapply_ticketing_anonymization(event, dry_run=options['dry_run'])
            except (OSError, ValidationError, DatabaseError) as error:
                failed.append(label)
                self.stderr.write(f'{label}: failed with {type(error).__name__}')
                continue
            if result.skipped:
                self.stdout.write(f'{label}: skipped. {result.skipped}')
                continue
            total += result.orders
            records = ', event-level records' if result.event_records else ''
            self.stdout.write(f'{prefix}{label}: {result.orders} orders{records}')
            if result.order_codes:
                self.stdout.write(f'    {", ".join(result.order_codes)}')
        self.stdout.write(f'{prefix}{total} orders in {len(events)} events.')
        if failed:
            raise CommandError(f'Anonymization could not be applied to: {", ".join(failed)}')
