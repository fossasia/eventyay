import os
import shlex
import subprocess
from pathlib import Path

import pytest
from celery.signals import worker_init
from django.db import OperationalError, ProgrammingError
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
    mocker.patch.object(
        migration_wait,
        'monotonic',
        side_effect=[0, 10, migration_wait.REPORT_SECONDS + 1, migration_wait.REPORT_SECONDS + 2],
    )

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


def test_celery_worker_waits_before_starting(mocker):
    wait = mocker.patch.object(celery_app, 'wait_for_migrations')

    # Dispatch through the signal so the test fails if the receiver is not connected.
    worker_init.send(sender=None)

    wait.assert_called_once_with('celery worker')


def test_unexpected_migration_check_error_stops_the_process(mocker):
    # Signal.send() would log and swallow an Exception, so the process has to exit instead.
    mocker.patch.object(celery_app, 'wait_for_migrations', side_effect=ProgrammingError('permission denied'))

    with pytest.raises(SystemExit) as exit_info:
        celery_app.wait_for_migrations_or_exit('celery worker')

    assert exit_info.value.code == 1


@pytest.mark.parametrize(
    ('argv0', 'expected'),
    [
        ('/usr/local/bin/daphne', 'daphne'),
        ('/usr/local/lib/python3.12/site-packages/daphne/__main__.py', 'daphne'),
        ('/usr/local/bin/pytest', 'pytest'),
    ],
)
def test_program_name_handles_python_dash_m(argv0, expected):
    assert migration_wait.program_name(argv0) == expected


@pytest.mark.parametrize(
    ('argv', 'expected'),
    [
        (['/usr/local/bin/celery', '-A', 'eventyay', 'beat', '-l', 'info'], True),
        (['/usr/local/bin/celery', '--app=eventyay', 'beat'], True),
        (['/usr/local/bin/celery', '--app', 'eventyay', '-q', 'beat'], True),
        (['/usr/local/bin/celery', 'beat', '-A', 'eventyay'], True),
        (['/usr/local/lib/python3.12/site-packages/celery/__main__.py', '-A', 'eventyay', 'beat'], True),
        (['/usr/local/bin/celery', '-A', 'eventyay', 'worker', '-Q', 'beat'], False),
        (['/usr/local/bin/celery', '-A', 'eventyay', 'worker', '--hostname', 'beat'], False),
        (['/usr/local/bin/celery', '-A', 'beat', 'worker'], False),
        (['/usr/local/lib/python3.12/site-packages/pytest/__main__.py', '-k', 'beat'], False),
        (['/usr/local/bin/pytest', 'tests', '-k', 'beat'], False),
        (['/usr/local/bin/gunicorn', 'eventyay.config.wsgi:application'], False),
        (['/usr/local/bin/celery'], False),
    ],
)
def test_detects_celery_beat_process(mocker, argv, expected):
    mocker.patch.object(migration_wait.sys, 'argv', argv)

    assert migration_wait.is_celery_beat_process() is expected


def run_entrypoint(tmp_path, migrate_results, **extra_environment):
    """Run the web entrypoint with stubbed tools; ``migrate_results`` are the exit codes of successive migrates."""
    environment = {
        **os.environ,
        'PATH': f'{tmp_path}:{os.environ["PATH"]}',
        'POSTGRES_HOST': 'db',
        'POSTGRES_PORT': '5432',
        'MIGRATE_ATTEMPTS': '3',
        **extra_environment,
    }
    for name in ('nc', 'rsync', 'sleep'):
        stub = tmp_path / name
        stub.write_text('#!/bin/sh\nexit 0\n')
        stub.chmod(0o755)
    results = tmp_path / 'results'
    results.write_text('\n'.join(str(code) for code in migrate_results) + '\n')
    quoted = shlex.quote(str(results))
    quoted_next = shlex.quote(f'{results}.next')
    python = tmp_path / 'python'
    python.write_text(
        '#!/bin/sh\n'
        'echo "$2"\n'
        'echo "python $*"\n'
        '[ "$2" = "migrate" ] || exit 0\n'
        'if [ "$FATAL_SYSTEM_CHECK" = 1 ]; then\n'
        '  case " $* " in *" --skip-checks "*) exit 0 ;; esac\n'
        '  echo "SystemCheckError: 4_0.E001" >&2\n'
        '  exit 1\n'
        'fi\n'
        f'code=$(head -n 1 {quoted}); tail -n +2 {quoted} > {quoted_next}; mv {quoted_next} {quoted}\n'
        'exit "${code:-0}"\n'
    )
    python.chmod(0o755)
    result = subprocess.run(
        ['sh', str(ENTRYPOINT), 'sh', '-c', 'echo service'],
        check=False,
        capture_output=True,
        text=True,
        env=environment,
        timeout=10,
    )
    commands = [line for line in result.stdout.splitlines() if line in {'migrate', 'updatestyles', 'service'}]
    return result, commands


def test_production_build_checks_django():
    dockerfile = ENTRYPOINT.with_name('Dockerfile.prod').read_text()
    assert 'RUN EVY_DOCS_BUILD=1 python manage.py check' in dockerfile.splitlines()


def test_fatal_runtime_check_blocks_web_startup(tmp_path):
    result, commands = run_entrypoint(tmp_path, [], FATAL_SYSTEM_CHECK='1')

    assert result.returncode == 1
    assert 'SystemCheckError: 4_0.E001' in result.stderr
    assert commands == ['migrate'] * 3
    assert result.stdout.splitlines().count('python manage.py migrate') == 3


def test_web_entrypoint_stops_after_repeated_migrate_failures(tmp_path):
    result, commands = run_entrypoint(tmp_path, [42, 42, 42, 42])

    assert result.returncode == 42, result.stderr
    assert commands == ['migrate'] * 3


def test_web_entrypoint_retries_a_transient_migrate_failure(tmp_path):
    result, commands = run_entrypoint(tmp_path, [1, 1, 0])

    assert result.returncode == 0, result.stderr
    # updatestyles runs in the background, so it and the service can print in either order.
    assert commands[:3] == ['migrate'] * 3
    assert sorted(commands[3:]) == ['service', 'updatestyles']


@pytest.mark.parametrize('attempts', ['abc', '1.5', '', '0', '-1'])
def test_web_entrypoint_ignores_invalid_attempt_count(tmp_path, attempts):
    # Falls back to 12 attempts instead of retrying forever.
    result, commands = run_entrypoint(tmp_path, [1] * 20, MIGRATE_ATTEMPTS=attempts)

    assert result.returncode == 1, result.stderr
    assert commands == ['migrate'] * 12
