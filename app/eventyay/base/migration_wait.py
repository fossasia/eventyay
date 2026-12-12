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


def is_celery_beat_process() -> bool:
    """Whether this process is ``celery ... beat``.

    Celery builds the beat scheduler, which reads the database, before it sends any
    signal, so beat has to wait while its module is imported instead.
    """
    return os.path.basename(sys.argv[0]) in {'celery', '__main__.py'} and 'beat' in sys.argv[1:]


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
        try:
            pending = count_pending_migrations(connection)
        except OperationalError as error:
            # PostgreSQL may still be starting, or the connection was dropped.
            connection.close()
            problem, problem_args = 'database unavailable (%s)', (error,)
        except InconsistentMigrationHistory as error:
            # An operator has to fix this; keep the service parked and keep saying why.
            connection.close()
            problem, problem_args = 'inconsistent migration history (%s)', (error,)
        else:
            if not pending:
                # Do not hand an open connection to forked worker processes.
                connections.close_all()
                logger.info('%s: database migrations are up to date.', service)
                return
            problem, problem_args = '%d migration(s) pending', (pending,)
        now = monotonic()
        if last_report is None or now - last_report >= REPORT_SECONDS:
            logger.warning('%s: waiting for database migrations: ' + problem + '.', service, *problem_args)
            last_report = now
        sleep(POLL_SECONDS)
