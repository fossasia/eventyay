import json
import os
import subprocess
import sys
from pathlib import Path

import pytest


LOCAL_ORIGINS = ['http://localhost:8000', 'http://127.0.0.1:8000', 'http://10.0.2.2:8000', 'http://10.0.3.2:8000']


@pytest.mark.parametrize(
    ('environment', 'env_origins', 'dotenv_origins', 'expected'),
    [
        ('production', None, None, ['https://eventyay.com']),
        ('production', '[]', None, []),
        ('production', None, '["https://portal.example.org"]', ['https://portal.example.org']),
        (
            'development',
            '["https://*.example.org"]',
            '["https://portal.example.org"]',
            ['https://*.example.org', *LOCAL_ORIGINS],
        ),
        ('development', None, None, ['https://eventyay.com', *LOCAL_ORIGINS]),
    ],
)
def test_csrf_trusted_origins(tmp_path, environment, env_origins, dotenv_origins, expected):
    app_dir = Path(__file__).resolve().parents[2]
    env = {**os.environ, 'PYTHONPATH': str(app_dir), 'EVY_RUNNING_ENVIRONMENT': environment}
    env.pop('EVY_CSRF_TRUSTED_ORIGINS', None)
    if env_origins is not None:
        env['EVY_CSRF_TRUSTED_ORIGINS'] = env_origins
    if dotenv_origins is not None:
        (tmp_path / '.env').write_text(f"EVY_CSRF_TRUSTED_ORIGINS='{dotenv_origins}'\n")

    # Load Django settings in a separate process to keep environment selection isolated from pytest.
    result = subprocess.run(
        [
            sys.executable,
            '-c',
            'import json; from eventyay.config.settings import CSRF_TRUSTED_ORIGINS; '
            'print(json.dumps(CSRF_TRUSTED_ORIGINS))',
        ],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert json.loads(result.stdout) == expected
