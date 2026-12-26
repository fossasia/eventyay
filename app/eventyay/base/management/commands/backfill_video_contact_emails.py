"""One-time management command to store the contact email of older video users.

THIS COMMAND IS ONE-TIME USE.
It should be run once on existing deployments after upgrading to the version
that sorts the organizer users table by email, then deleted from the codebase.

Background
----------
A video user stores the email resolved from their ticket or platform account in
``profile['contact_email']`` when they join. Users who last joined before that
was added have no stored email. The users table still shows them an email
resolved from their ticket or account after paging, but sorting by email or
ticket code happens before paging, so it cannot place them correctly.

This command resolves the email the users table shows for each of these users,
with the same lookups the table uses, and stores it on their profile.

Usage
-----
Run once on each environment after deploying the feature::

    python manage.py backfill_video_contact_emails

Optional dry-run (prints how many users would be updated without writing)::

    python manage.py backfill_video_contact_emails --dry-run
"""

from django.core.management.base import BaseCommand

from eventyay.base.models import User
from eventyay.base.services.user import (
    admin_public_fields_from_user_row,
    build_admin_ticket_lookups,
    stored_contact_email,
)


BATCH_SIZE = 500


class Command(BaseCommand):
    help = (
        'ONE-TIME USE — store the email the organizer users table shows on older video users. '
        'Delete this command after it has been run on all environments.'
    )

    def add_arguments(self, parser):
        parser.add_argument(
            '--dry-run',
            action='store_true',
            help='Print how many users would be updated without modifying the database.',
        )

    def handle(self, *args, dry_run: bool = False, **options):
        users_missing_email = (
            User.objects.filter(event__isnull=False, deleted=False, type=User.UserType.PERSON)
            .exclude(token_id__isnull=True)
            .exclude(token_id='')
            .annotate(stored_email=stored_contact_email())
            .filter(stored_email__isnull=True)
            .order_by('event_id', 'pk')
        )

        updated = 0
        batch = []
        for user in users_missing_email.iterator(chunk_size=BATCH_SIZE):
            # Ticket lookups are per event, so a batch holds users of one event.
            if batch and (len(batch) >= BATCH_SIZE or batch[0].event_id != user.event_id):
                updated += self._store_emails(batch, dry_run)
                batch = []
            batch.append(user)
        if batch:
            updated += self._store_emails(batch, dry_run)

        if dry_run:
            self.stdout.write(self.style.WARNING(f'Dry run: would store the email of {updated} user(s).'))
        else:
            self.stdout.write(self.style.SUCCESS(f'Stored the email of {updated} user(s).'))

    def _store_emails(self, users, dry_run):
        ticket_by_token, account_by_token = build_admin_ticket_lookups(
            users[0].event_id, [user.token_id for user in users]
        )
        updated = 0
        for user in users:
            # A signed token can create a user whose profile is not an object.
            # The table reads such a profile as empty, so this does too.
            profile = user.profile if isinstance(user.profile, dict) else {}
            row = {
                'token_id': user.token_id,
                'profile': profile,
                'moderation_state': user.moderation_state,
                'email': user.email,
                'wikimedia_username': user.wikimedia_username,
            }
            email = admin_public_fields_from_user_row(row, ticket_by_token, account_by_token)['email']
            if not email:
                continue
            if dry_run:
                updated += 1
                continue
            # Stored in lower case, like the email stored when the user joins. A
            # profile that changed meanwhile is left alone: the next join stores it.
            updated += User.objects.filter(pk=user.pk, profile=user.profile).update(
                profile={**profile, 'contact_email': email.strip().lower()}
            )
        return updated
