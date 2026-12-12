import os
import subprocess
from pathlib import Path

import pytest
from django.db import OperationalError
from django.db.migrations.exceptions import InconsistentMigrationHistory

from eventyay import celery_app
from eventyay.base import migration_wait

ENTRYPOINT = Path(__file__).resolve().parents[2] / 'entrypoint.prod.sh'


@pytest.fixture
def waiter(mocker):
    mocker.patch.dict(os.environ, {migration_wait.ENABLE_ENV_VAR: 'true'})
    mocker.patch.object(migration_wait.django, 'setup')
    mocker.patch.object(migration_wait, 'connections')
    return mocker.patch.object(migration_wait, 'sleep')


def test_wait_returns_when_no_migrations_are_pending(mocker, waiter):
    count = mocker.patch.object(migration_wait, 'count_pending_migrations', return_value=0)

    migration_wait.wait_for_migrations('worker')

    assert count.call_count == 1
    waiter.assert_not_called()
    migration_wait.connections.close_all.assert_called_once_with()


def test_wait_polls_until_database_is_ready(mocker, waiter):
    mocker.patch.object(
        migration_wait,
        'count_pending_migrations',
        side_effect=[OperationalError('starting'), 2, InconsistentMigrationHistory('broken'), 1, 0],
    )

    migration_wait.wait_for_migrations('worker')

    assert waiter.call_args_list == [mocker.call(migration_wait.POLL_SECONDS)] * 4
    assert migration_wait.connections.__getitem__.return_value.close.call_count == 2


def test_wait_reports_progress_once_per_interval(mocker, waiter, caplog):
    mocker.patch.object(migration_wait, 'count_pending_migrations', side_effect=[3, 3, 3, 0])
    mocker.patch.object(migration_wait, 'monotonic', side_effect=[0, 10, migration_wait.REPORT_SECONDS + 1])

    with caplog.at_level('WARNING', logger=migration_wait.logger.name):
        migration_wait.wait_for_migrations('worker')

    assert [record.getMessage() for record in caplog.records] == [
        'worker: waiting for database migrations: 3 migration(s) pending.',
        'worker: waiting for database migrations: 3 migration(s) pending.',
    ]


@pytest.mark.parametrize('value', ['0', 'false', 'No', 'OFF'])
def test_wait_can_be_disabled(mocker, value):
    mocker.patch.dict(os.environ, {migration_wait.ENABLE_ENV_VAR: value})
    count = mocker.patch.object(migration_wait, 'count_pending_migrations')

    migration_wait.wait_for_migrations('worker')

    count.assert_not_called()


@pytest.mark.parametrize(
    ('handler', 'service'),
    [
        (celery_app.wait_for_migrations_before_worker, 'celery worker'),
        (celery_app.wait_for_migrations_before_beat, 'celery beat'),
    ],
)
def test_celery_services_wait_before_starting(mocker, handler, service):
    wait = mocker.patch.object(celery_app, 'wait_for_migrations')

    handler(sender=object())

    wait.assert_called_once_with(service)


def test_web_entrypoint_stops_when_migrate_fails(tmp_path):
    environment = {
        **os.environ,
        'PATH': f'{tmp_path}:{os.environ["PATH"]}',
        'POSTGRES_HOST': 'db',
        'POSTGRES_PORT': '5432',
    }
    for name in ('nc', 'rsync'):
        stub = tmp_path / name
        stub.write_text('#!/bin/sh\nexit 0\n')
        stub.chmod(0o755)
    python = tmp_path / 'python'
    python.write_text('#!/bin/sh\nprintf "%s\\n" "$2"\n[ "$2" = "migrate" ] && exit 42\nexit 0\n')
    python.chmod(0o755)

    result = subprocess.run(
        ['sh', str(ENTRYPOINT), 'sh', '-c', 'echo service'],
        check=False,
        capture_output=True,
        text=True,
        env=environment,
        timeout=10,
    )

    assert result.returncode == 42, result.stderr
    assert [line for line in result.stdout.splitlines() if not line.startswith('=')] == ['migrate']
