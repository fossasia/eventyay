from time import sleep

from django.core.management.base import BaseCommand
from django.db import DEFAULT_DB_ALIAS, OperationalError, connections
from django.db.migrations.executor import MigrationExecutor


class Command(BaseCommand):
    help = 'Wait for the database to apply the migrations required by this image.'
    requires_system_checks = []

    def handle(self, **options: object) -> None:
        connection = connections[DEFAULT_DB_ALIAS]
        self.stdout.write('Waiting for database migrations.')
        self.stdout.flush()
        while True:
            try:
                executor = MigrationExecutor(connection)
                executor.loader.check_consistent_history(connection)
                if not executor.migration_plan(executor.loader.graph.leaf_nodes()):
                    self.stdout.write('Database migrations are up to date.')
                    return
            except OperationalError:
                # PostgreSQL can still be starting when Compose launches this container.
                connection.close()
            sleep(5)
