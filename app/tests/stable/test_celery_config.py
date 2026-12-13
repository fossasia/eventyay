import os
import subprocess
import sys
from pathlib import Path

import pytest
from celery.app.routes import MapRoute, Router
from celery.signals import after_task_publish, task_failure, task_postrun, task_prerun
from django.conf import settings
from django.db import transaction
from django_celery_beat.models import IntervalSchedule, PeriodicTask
from django_celery_beat.schedulers import DatabaseScheduler

from eventyay.base.operational_logging import get_job_id
from eventyay.base.services.tasks import TransactionAwareTask
from eventyay.celery_app import (
    app,
    bind_operational_job_id,
    log_operational_job_enqueue,
    log_operational_task_failure,
    reset_operational_job_id,
)


DEPRECATED_ROUTING_ATTRS = (
    'queue',
    'exchange',
    'exchange_type',
    'routing_key',
    'delivery_mode',
)


def _run_celery_import_probe(extra_code: str = '') -> subprocess.CompletedProcess[str]:
    probe = """
import warnings
from celery.exceptions import CDeprecationWarning, CPendingDeprecationWarning

with warnings.catch_warnings(record=True) as caught:
    warnings.simplefilter('always', CDeprecationWarning)
    warnings.simplefilter('always', CPendingDeprecationWarning)
    import django

    django.setup()
    from eventyay.celery_app import app
    import eventyay.base.services.event_anonymization  # noqa: F401

    app.loader.import_default_modules()
__EXTRA__

deprecations = [
    f'{w.category.__name__}: {w.message} ({w.filename}:{w.lineno})'
    for w in caught
    if issubclass(w.category, (CDeprecationWarning, CPendingDeprecationWarning))
]
if deprecations:
    raise AssertionError('\\n'.join(deprecations))
""".replace('__EXTRA__', extra_code)
    app_dir = Path(__file__).resolve().parents[2]
    env = os.environ.copy()
    env.setdefault('DJANGO_SETTINGS_MODULE', settings.SETTINGS_MODULE)
    return subprocess.run(
        [sys.executable, '-c', probe],
        cwd=str(app_dir),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def test_task_imports_emit_no_celery_deprecation_warnings():
    result = _run_celery_import_probe()
    assert result.returncode == 0, f'{result.stdout}\n{result.stderr}'


def test_celery_deprecation_probe_detects_import_time_warning():
    # Negative control proving CDeprecationWarning and CPendingDeprecationWarning are detected in a fresh subprocess.
    result = _run_celery_import_probe(
        '    from celery.utils.deprecated import warn as celery_deprecated_warn\n'
        "    celery_deprecated_warn('legacy_celery_option', deprecation='5.0', removal='6.0')\n"
        "    warnings.warn('deprecated queue attribute', CDeprecationWarning, stacklevel=1)\n"
    )
    assert result.returncode != 0
    assert 'CPendingDeprecationWarning' in result.stderr
    assert 'CDeprecationWarning' in result.stderr


def test_registered_tasks_have_no_deprecated_decorator_attributes():
    app.loader.import_default_modules()
    offenders = []
    for name, task in sorted(app.tasks.items()):
        if name.startswith('celery.'):
            continue
        task_cls = type(task)
        for attr in DEPRECATED_ROUTING_ATTRS:
            if attr in task.__dict__ or attr in task_cls.__dict__:
                offenders.append((name, attr))
        if getattr(task, 'priority', None) is not None:
            offenders.append((name, 'priority'))
    assert offenders == []


def test_celery_task_queues_and_routes_cover_all_four_queues():
    queue_names = {q.name: q.routing_key for q in settings.CELERY_TASK_QUEUES}
    assert queue_names == {
        'default': 'default.#',
        'longrunning': 'longrunning.#',
        'background': 'background.#',
        'notifications': 'notifications.#',
    }
    assert settings.CELERY_TASK_DEFAULT_QUEUE == 'default'

    app.loader.import_default_modules()
    assert 'eventyay.base.services.anonymization_export.*' not in settings.CELERY_TASK_ROUTES

    expected_routes = {
        'eventyay.base.services.event_anonymization.anonymize_event': 'longrunning',
        'eventyay.base.services.export.export': 'longrunning',
        'eventyay.base.services.export.multiexport': 'longrunning',
        'eventyay.base.services.orderimport.import_orders': 'longrunning',
        'eventyay.features.importers.tasks.conftool_update_schedule': 'longrunning',
        'eventyay.plugins.badges.tasks.badges_create_pdf': 'longrunning',
        'eventyay.base.services.tickets.generate': 'longrunning',
        'eventyay.base.services.tickets.invalidate_cache': 'longrunning',
        'pretalx.agenda.export_schedule_html': 'longrunning',
        'eventyay.person.ensure_avatar_thumbnails': 'longrunning',
        'eventyay.base.services.notifications.notify': 'notifications',
        'eventyay.base.services.notifications.send_notification': 'notifications',
        'eventyay.base.services.notifications.notify_organizer_followers': 'notifications',
        'eventyay.api.webhooks.notify_webhooks': 'notifications',
        'eventyay.api.webhooks.send_webhook': 'notifications',
        'eventyay.common.tasks.send_periodic_signal': 'default',
        'eventyay.base.services.mail.mail_send_task': 'default',
        'eventyay.control.send_admin_email': 'default',
    }
    registered_tasks = set(app.tasks)
    for task_name, expected_queue in expected_routes.items():
        assert task_name in registered_tasks, f'Routed task {task_name} is not registered in Celery app'
        route = app.amqp.router.route({}, task_name, args=(), kwargs={})
        assert route['queue'].name == expected_queue

    for pattern in settings.CELERY_TASK_ROUTES:
        if pattern.endswith('*'):
            prefix = pattern[:-1]
            assert any(name.startswith(prefix) for name in registered_tasks), (
                f'Wildcard route {pattern} does not match any registered Celery task'
            )
        else:
            assert pattern in registered_tasks, f'Explicit route {pattern} is not registered in Celery app'


def test_celery_router_supports_background_queue_route():
    router = Router(
        routes=[MapRoute({'eventyay.tests.background.*': {'queue': 'background'}})],
        queues=app.amqp.queues,
        create_missing=False,
        app=app,
    )
    route = router.route({}, 'eventyay.tests.background.sample_job', args=(), kwargs={})
    assert route['queue'].name == 'background'


def test_celery_6_compatible_settings_are_configured():
    assert settings.CELERY_TASK_SERIALIZER == 'json'
    assert settings.CELERY_RESULT_SERIALIZER == 'json'
    assert settings.CELERY_WORKER_HIJACK_ROOT_LOGGER is False
    assert settings.CELERY_WORKER_REDIRECT_STDOUTS is False
    assert settings.CELERY_BROKER_CONNECTION_RETRY_ON_STARTUP is True
    assert settings.CELERY_WORKER_CANCEL_LONG_RUNNING_TASKS_ON_CONNECTION_LOSS is True
    assert not hasattr(settings, 'CELERY_ALWAYS_EAGER')


def test_anonymize_event_task_options_preserved():
    from eventyay.base.services.event_anonymization import anonymize_event

    assert anonymize_event.acks_late is True
    assert anonymize_event.reject_on_worker_lost is True


def test_beat_schedule_and_database_scheduler_registration(db, monkeypatch):
    assert settings.CELERY_BEAT_SCHEDULER == 'django_celery_beat.schedulers:DatabaseScheduler'
    schedule_entry = settings.CELERY_BEAT_SCHEDULE['eventyay-periodic-task-signal']
    assert schedule_entry['task'] == 'eventyay.common.tasks.send_periodic_signal'
    assert schedule_entry['schedule'] == 60.0
    assert 'eventyay.common.tasks.send_periodic_signal' in app.tasks

    interval, _ = IntervalSchedule.objects.get_or_create(every=60, period=IntervalSchedule.SECONDS)
    PeriodicTask.objects.get_or_create(
        name='test-celery-6-periodic-signal',
        defaults={
            'task': 'eventyay.common.tasks.send_periodic_signal',
            'interval': interval,
        },
    )
    # Keep pytest-django's test transaction connection open when DatabaseScheduler runs.
    monkeypatch.setattr('django_celery_beat.schedulers.close_old_connections', lambda: None)
    scheduler = DatabaseScheduler(app=app)
    try:
        assert 'test-celery-6-periodic-signal' in scheduler.schedule
        assert 'eventyay-periodic-task-signal' in scheduler.schedule
    finally:
        scheduler.close()


def test_task_retry_and_expected_throws_semantics():
    attempts = {'count': 0}

    @app.task(
        bind=True,
        name='tests.celery_config.retrying_task',
        max_retries=2,
        default_retry_delay=0,
        acks_late=True,
        throws=(ValueError,),
    )
    def retrying_task(self, should_throw=False):
        if should_throw:
            raise ValueError('expected domain error')
        attempts['count'] += 1
        if attempts['count'] == 1:
            raise self.retry(exc=RuntimeError('transient error'))
        return 'ok'

    result = retrying_task.apply(args=(False,))
    assert result.get() == 'ok'
    assert attempts['count'] == 2

    thrown_result = retrying_task.apply(args=(True,), throw=False)
    assert thrown_result.failed()
    with pytest.raises(ValueError, match='expected domain error'):
        thrown_result.get()


def test_transaction_aware_task_waits_for_commit(db, django_capture_on_commit_callbacks, monkeypatch):
    dispatched = []

    def fake_parent_apply_async(self, *args, **kwargs):
        dispatched.append((args, kwargs))
        return 'queued'

    monkeypatch.setattr(TransactionAwareTask.__mro__[1], 'apply_async', fake_parent_apply_async)

    @app.task(base=TransactionAwareTask, name='tests.celery_config.tx_aware_task')
    def tx_aware_task(value):
        return value

    with django_capture_on_commit_callbacks(execute=True):
        with transaction.atomic():
            tx_aware_task.apply_async(args=('hello',))
            assert dispatched == []

    assert dispatched == [((), {'args': ('hello',)})]


def test_operational_job_logging_lifecycle(caplog):
    task_id = 'job-lifecycle-test-123'

    class DummyTask:
        name = 'tests.celery_config.logged_task'

    dummy = DummyTask()
    assert get_job_id() is None
    assert log_operational_job_enqueue in after_task_publish._live_receivers(dummy.name)
    assert bind_operational_job_id in task_prerun._live_receivers(dummy)
    assert reset_operational_job_id in task_postrun._live_receivers(dummy)
    assert log_operational_task_failure in task_failure._live_receivers(dummy)

    with caplog.at_level('INFO', logger='eventyay.core'):
        after_task_publish.send(sender=dummy.name, headers={'id': task_id})
        task_prerun.send(sender=dummy, task_id=task_id)
        assert get_job_id() == task_id
        task_postrun.send(sender=dummy, task_id=task_id, state='RETRY')
        assert get_job_id() is None

        task_prerun.send(sender=dummy, task_id=task_id)
        assert get_job_id() == task_id
        task_failure.send(sender=dummy, task_id=task_id, exception=RuntimeError('boom'))
        task_postrun.send(sender=dummy, task_id=task_id, state='SUCCESS')
        assert get_job_id() is None

        observed_job_ids = []

        @app.task(name='tests.celery_config.signal_probe_task')
        def signal_probe_task():
            observed_job_ids.append(get_job_id())
            return 'done'

        result = signal_probe_task.apply(task_id='real-apply-job-456')
        assert result.get() == 'done'
        assert observed_job_ids == ['real-apply-job-456']
        assert get_job_id() is None

    actions = [(getattr(record, 'action', None), getattr(record, 'job_id', None)) for record in caplog.records]
    assert ('job.enqueue', task_id) in actions
    assert ('job.start', task_id) in actions
    assert ('job.retry', task_id) in actions
    assert ('job.fail', task_id) in actions
    assert ('job.finish', task_id) in actions
    assert ('job.start', 'real-apply-job-456') in actions
    assert ('job.finish', 'real-apply-job-456') in actions
