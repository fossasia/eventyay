import shlex
import weakref
from pathlib import Path

import yaml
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
    data = yaml.safe_load((REPO_ROOT / relative_path).read_text(encoding='utf-8')) or {}
    queues: set[str] = set()
    for service in (data.get('services') or {}).values():
        if not isinstance(service, dict):
            continue
        args: list[str] = []
        for field in ('entrypoint', 'command'):
            value = service.get(field)
            if isinstance(value, str):
                args.extend(shlex.split(value))
            elif isinstance(value, list):
                args.extend(str(item) for item in value)
        if 'worker' not in args:
            continue
        for idx, arg in enumerate(args):
            if arg in ('-Q', '--queues') and idx + 1 < len(args):
                queues.update(q.strip() for q in args[idx + 1].split(',') if q.strip())
            elif arg.startswith('--queues='):
                queues.update(q.strip() for q in arg.split('=', 1)[1].split(',') if q.strip())
    return queues


def test_celery_entrypoints_export_same_app():
    assert celery_compat_app is app
    assert find_app('eventyay') is app


def test_celery_task_routes_target_declared_queues():
    declared_queues = {q.name for q in settings.CELERY_TASK_QUEUES}
    assert EXPECTED_QUEUES <= declared_queues
    assert settings.CELERY_TASK_DEFAULT_QUEUE in declared_queues
    assert settings.CELERY_TASK_ROUTES, 'CELERY_TASK_ROUTES must not be empty'
    for task_pattern, route in settings.CELERY_TASK_ROUTES.items():
        assert route['queue'] in declared_queues, f'Route {task_pattern!r} targets undeclared queue {route["queue"]!r}'

    for task_name in (
        'eventyay.base.services.event_anonymization.anonymize_event',
        'eventyay.base.services.anonymization_export.export_anonymization_data',
    ):
        routed = app.amqp.router.route({}, task_name)
        queue = routed['queue']
        queue_name = queue.name if hasattr(queue, 'name') else queue
        assert queue_name == 'longrunning', f'Expected {task_name!r} to resolve to "longrunning", got {queue_name!r}'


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
