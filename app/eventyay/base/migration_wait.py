"""Hold long-running services until the database matches the running code.

Only the ``web`` container runs ``migrate``. Celery workers, beat and Daphne are
started independently (for example by Watchtower), so a new release could serve
jobs against the previous schema. The services call :func:`wait_for_migrations`
from code inside the image, which means the protection arrives with the image and
needs no change to the deployment's Compose file.
"""

import logging
import os
import sys
from pathlib import PurePath
from time import monotonic, sleep

import django
from django.db import DEFAULT_DB_ALIAS, OperationalError, connections
from django.db.migrations.exceptions import InconsistentMigrationHistory
from django.db.migrations.executor import MigrationExecutor

logger = logging.getLogger(__name__)

ENABLE_ENV_VAR = 'EVY_WAIT_FOR_MIGRATIONS'
POLL_SECONDS = 5
REPORT_SECONDS = 60


def is_wait_enabled() -> bool:
    return os.environ.get(ENABLE_ENV_VAR, 'true').strip().lower() not in {'0', 'false', 'no', 'off'}


# Global ``celery`` options that consume the next argument.
CELERY_OPTIONS_WITH_VALUE = frozenset(
    {'-A', '--app', '-b', '--broker', '--result-backend', '--loader', '--config', '--workdir'}
)


def celery_subcommand(argv: list[str]) -> str | None:
    """Return the ``celery`` subcommand: the first argument that is not an option or its value."""
    arguments = iter(argv[1:])
    for argument in arguments:
        if argument in CELERY_OPTIONS_WITH_VALUE:
            next(arguments, None)
        elif not argument.startswith('-'):
            return argument
    return None


def program_name(argv0: str) -> str:
    """Name of the program in ``argv[0]``, also for ``python -m <package>`` (``<package>/__main__.py``)."""
    path = PurePath(argv0)
    return path.parent.name if path.name == '__main__.py' else path.name


def is_celery_beat_process() -> bool:
    """Whether this process is the ``celery`` command running its ``beat`` subcommand.

    Celery builds the beat scheduler, which reads the database, before it sends any
    signal, so beat has to wait while its module is imported instead. Only the
    subcommand counts: ``celery worker -Q beat`` or ``pytest -k beat`` are not beat.
    """
    return program_name(sys.argv[0]) == 'celery' and celery_subcommand(sys.argv) == 'beat'


def count_pending_migrations(connection) -> int:
    executor = MigrationExecutor(connection)
    executor.loader.check_consistent_history(connection)
    return len(executor.migration_plan(executor.loader.graph.leaf_nodes()))


def wait_for_migrations(service: str) -> None:
    """Block until every migration shipped in this image is applied.

    Returns immediately when ``EVY_WAIT_FOR_MIGRATIONS`` is set to a false value.
    """
    if not is_wait_enabled():
        logger.info('%s: not waiting for migrations (%s is disabled).', service, ENABLE_ENV_VAR)
        return
    django.setup()
    connection = connections[DEFAULT_DB_ALIAS]
    last_report = None
    while True:
        now = monotonic()
        report = last_report is None or now - last_report >= REPORT_SECONDS
        try:
            pending = count_pending_migrations(connection)
        except OperationalError as error:
            # PostgreSQL may still be starting, or the connection was dropped.
            connection.close()
            if report:
                logger.warning('%s: waiting for database migrations: database unavailable (%s).', service, error)
        except InconsistentMigrationHistory as error:
            # An operator has to fix this; keep the service parked and keep saying why.
            connection.close()
            if report:
                logger.warning(
                    '%s: waiting for database migrations: inconsistent migration history (%s).', service, error
                )
        else:
            if not pending:
                # Do not hand an open connection to forked worker processes.
                connections.close_all()
                logger.info('%s: database migrations are up to date.', service)
                return
            if report:
                logger.warning('%s: waiting for database migrations: %d migration(s) pending.', service, pending)
        if report:
            last_report = now
        sleep(POLL_SECONDS)
