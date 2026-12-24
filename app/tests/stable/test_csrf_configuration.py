import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest


LOCAL_ORIGINS = ['http://localhost:8000', 'http://127.0.0.1:8000', 'http://10.0.2.2:8000', 'http://10.0.3.2:8000']


@pytest.mark.parametrize(
    ('environment', 'env_origins', 'dotenv_origins', 'toml_origins', 'expected'),
    [
        ('production', None, None, None, ['https://eventyay.com']),
        ('production', '[]', None, None, []),
        ('production', None, '["https://portal.example.org"]', None, ['https://portal.example.org']),
        ('production', None, None, '["https://toml.example.org"]', ['https://toml.example.org']),
        (
            'development',
            '["https://*.example.org"]',
            '["https://portal.example.org"]',
            '["https://toml.example.org"]',
            ['https://*.example.org', *LOCAL_ORIGINS],
        ),
        ('development', None, None, None, ['https://eventyay.com', *LOCAL_ORIGINS]),
    ],
)
def test_csrf_trusted_origins(tmp_path, environment, env_origins, dotenv_origins, toml_origins, expected):
    app_dir = Path(__file__).resolve().parents[2]
    source_config = app_dir / 'eventyay' / 'config'
    config = tmp_path / 'eventyay' / 'config'
    config.mkdir(parents=True)
    (tmp_path / '.secrets').mkdir()
    # Settings discovers TOML and secrets relative to its own path.
    shutil.copyfile(source_config / 'settings.py', config / 'settings.py')
    filename = f'eventyay.{environment}.toml'
    shutil.copyfile(source_config / filename, config / filename)
    if toml_origins is not None:
        (tmp_path / 'eventyay.local.toml').write_text(f'csrf_trusted_origins = {toml_origins}\n')

    env = {key: value for key, value in os.environ.items() if not key.startswith('EVY_')}
    env.update(PYTHONPATH=str(app_dir), EVY_RUNNING_ENVIRONMENT=environment)
    if env_origins is not None:
        env['EVY_CSRF_TRUSTED_ORIGINS'] = env_origins
    if dotenv_origins is not None:
        (tmp_path / '.env').write_text(f"EVY_CSRF_TRUSTED_ORIGINS='{dotenv_origins}'\n")

    # Load Django settings in a separate process to keep environment selection isolated from pytest.
    result = subprocess.run(
        [
            sys.executable,
            '-c',
            'import json, runpy, sys; settings = runpy.run_path(sys.argv[1]); '
            'print(json.dumps(settings["CSRF_TRUSTED_ORIGINS"]))',
            str(config / 'settings.py'),
        ],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert json.loads(result.stdout) == expected


def test_image_default_max_settings_defined_once():
    settings_path = Path(__file__).resolve().parents[2] / 'eventyay' / 'config' / 'settings.py'
    lines = settings_path.read_text().splitlines()

    for name in ('IMAGE_DEFAULT_MAX_WIDTH', 'IMAGE_DEFAULT_MAX_HEIGHT'):
        matches = [line for line in lines if line.startswith(f'{name} =')]
        assert len(matches) == 1, f'Expected exactly one definition of {name}, got {matches}'

    from django.conf import settings

    assert isinstance(settings.IMAGE_DEFAULT_MAX_WIDTH, int) and settings.IMAGE_DEFAULT_MAX_WIDTH > 0
    assert isinstance(settings.IMAGE_DEFAULT_MAX_HEIGHT, int) and settings.IMAGE_DEFAULT_MAX_HEIGHT > 0
