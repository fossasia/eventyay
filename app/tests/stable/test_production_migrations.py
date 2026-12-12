import os
import subprocess
from pathlib import Path

import pytest
from django.core.management import call_command
from django.db import OperationalError

from eventyay.base.management.commands import wait_for_migrations


ENTRYPOINT = Path(__file__).resolve().parents[2] / 'entrypoint.prod.sh'


def test_wait_for_migrations_rechecks_database(mocker):
    connection = mocker.Mock()
    mocker.patch.object(wait_for_migrations, 'connections', {'default': connection})
    pending, ready = mocker.Mock(), mocker.Mock()
    pending.migration_plan.return_value = [object()]
    ready.migration_plan.return_value = []
    executor = mocker.patch.object(
        wait_for_migrations, 'MigrationExecutor', side_effect=[OperationalError, pending, ready]
    )
    sleep = mocker.patch.object(wait_for_migrations, 'sleep')

    call_command('wait_for_migrations')

    connection.close.assert_called_once_with()
    assert executor.call_args_list == [mocker.call(connection)] * 3
    assert sleep.call_args_list == [mocker.call(5)] * 2
    for check in (pending, ready):
        check.loader.check_consistent_history.assert_called_once_with(connection)
        check.migration_plan.assert_called_once_with(check.loader.graph.leaf_nodes.return_value)


@pytest.mark.parametrize(
    ('mode', 'command', 'migration_exit', 'expected_exit', 'expected_output'),
    [
        ((), 'migrate', 42, 42, ['migrate']),
        (('--wait-for-migrations',), 'wait_for_migrations', 42, 42, ['wait_for_migrations']),
        (('--wait-for-migrations',), 'wait_for_migrations', 0, 0, ['wait_for_migrations', 'service']),
    ],
)
def test_production_entrypoint(tmp_path, mode, command, migration_exit, expected_exit, expected_output):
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
    python.write_text(f'#!/bin/sh\nprintf "%s\\n" "$2"\n[ "$2" = "{command}" ] && exit {migration_exit}\n')
    python.chmod(0o755)

    result = subprocess.run(
        ['sh', str(ENTRYPOINT), *mode, 'sh', '-c', 'echo service'],
        check=False,
        capture_output=True,
        text=True,
        env=environment,
        timeout=10,
    )

    assert result.returncode == expected_exit, result.stderr
    assert [line for line in result.stdout.splitlines() if not line.startswith('=')] == expected_output
