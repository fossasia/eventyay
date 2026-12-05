import shutil
import subprocess
from pathlib import Path

import pytest


JS_TESTS = Path(__file__).resolve().parent / 'js' / 'dragndroplist.test.mjs'


@pytest.mark.skipif(shutil.which('node') is None, reason='Node.js is required for the JavaScript unit tests')
def test_dragndroplist_save_queue():
    """Run the node:test suite for the order-form drag-sort save queue (dragndroplist.js)."""
    result = subprocess.run(
        ['node', '--test', str(JS_TESTS)],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
