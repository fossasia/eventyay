import shutil
import subprocess
from pathlib import Path

import pytest


def test_ajax_filter_node_suite():
    node = shutil.which('node')
    if node is None:
        pytest.skip('Node.js is not available to run ajax-filter.test.mjs')

    test_file = Path(__file__).with_name('ajax-filter.test.mjs')
    try:
        result = subprocess.run(
            [node, '--test', str(test_file)],
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
    except subprocess.TimeoutExpired as exc:
        pytest.fail(
            f'node --test timed out after {exc.timeout}s\nstdout:\n{exc.stdout or ""}\nstderr:\n{exc.stderr or ""}'
        )
    assert result.returncode == 0, f'node --test failed:\n{result.stdout}\n{result.stderr}'


def test_ajax_filter_node_suite_skips_when_node_missing(monkeypatch):
    monkeypatch.setattr(shutil, 'which', lambda _name: None)

    with pytest.raises(pytest.skip.Exception, match='Node.js is not available'):
        test_ajax_filter_node_suite()


def test_ajax_filter_node_suite_fails_cleanly_on_timeout(monkeypatch):
    monkeypatch.setattr(shutil, 'which', lambda _name: '/usr/bin/node')

    def raise_timeout(*_args, **kwargs):
        assert kwargs.get('timeout') == 60
        raise subprocess.TimeoutExpired(
            cmd=['/usr/bin/node', '--test'],
            timeout=60,
            output='partial stdout',
            stderr='partial stderr',
        )

    monkeypatch.setattr(subprocess, 'run', raise_timeout)

    with pytest.raises(pytest.fail.Exception, match='timed out after 60s'):
        test_ajax_filter_node_suite()
