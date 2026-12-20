import re
import weakref
from pathlib import Path

from celery.app.utils import find_app
from celery.signals import after_task_publish, task_postrun, task_prerun
from django.conf import settings

from eventyay.celery import app as celery_compat_app
from eventyay.celery_app import (
    app,
    bind_operational_job_id,
    log_operational_job_enqueue,
    reset_operational_job_id,
)


REPO_ROOT = Path(__file__).resolve().parents[3]
EXPECTED_QUEUES = {'default', 'longrunning', 'background', 'notifications'}


def _extract_compose_queues(relative_path: str) -> set[str]:
    content = (REPO_ROOT / relative_path).read_text(encoding='utf-8')
    queues: set[str] = set()
    for match in re.finditer(r'\bworker\b[^\n]*-Q\s+([^\s\'"]+)', content):
        queues.update(q.strip() for q in match.group(1).split(',') if q.strip())
    return queues


def test_celery_entrypoints_export_same_app():
    assert celery_compat_app is app
    assert find_app('eventyay') is app


def test_celery_task_routes_target_declared_queues():
    declared_queues = {q.name for q in settings.CELERY_TASK_QUEUES}
    assert EXPECTED_QUEUES <= declared_queues
    assert settings.CELERY_TASK_DEFAULT_QUEUE in declared_queues
    for task_pattern, route in settings.CELERY_TASK_ROUTES.items():
        assert route['queue'] in declared_queues, f'Route {task_pattern!r} targets undeclared queue {route["queue"]!r}'


def test_compose_workers_cover_all_declared_queues():
    declared_queues = {q.name for q in settings.CELERY_TASK_QUEUES}
    assert EXPECTED_QUEUES <= declared_queues
    for compose_file in ('docker-compose.yml', 'deployment/docker-compose.yml'):
        worker_queues = _extract_compose_queues(compose_file)
        assert declared_queues <= worker_queues, (
            f'{compose_file} missing queues: {sorted(declared_queues - worker_queues)}'
        )


def _resolve_receiver(receiver):
    return receiver() if isinstance(receiver, weakref.ReferenceType) else receiver


def test_operational_job_logging_signals_are_connected():
    no_sender_id = id(None)
    for signal, handler in (
        (after_task_publish, log_operational_job_enqueue),
        (task_prerun, bind_operational_job_id),
        (task_postrun, reset_operational_job_id),
    ):
        assert signal.has_listeners(sender=None)
        assert any(r[0][1] == no_sender_id and _resolve_receiver(r[1]) is handler for r in signal.receivers)
