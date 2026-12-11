import warnings

import pytest
from celery.app.routes import MapRoute, Router
from celery.exceptions import CDeprecationWarning, CPendingDeprecationWarning, Retry
from django.conf import settings
from django.db import transaction
from django_celery_beat.models import IntervalSchedule, PeriodicTask
from django_celery_beat.schedulers import DatabaseScheduler

from eventyay.base.operational_logging import get_job_id
from eventyay.base.services.event_anonymization import anonymize_event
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


def test_task_imports_emit_no_celery_deprecation_warnings():
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter('always', CDeprecationWarning)
        warnings.simplefilter('always', CPendingDeprecationWarning)
        app.loader.import_default_modules()

    celery_deprecations = [
        w for w in caught if issubclass(w.category, (CDeprecationWarning, CPendingDeprecationWarning))
    ]
    assert celery_deprecations == []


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

    expected_routes = {
        'eventyay.base.services.event_anonymization.anonymize_event': 'longrunning',
        'eventyay.base.services.anonymization_export.export_anonymization_data': 'longrunning',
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
    for task_name, expected_queue in expected_routes.items():
        route = app.amqp.router.route({}, task_name, args=(), kwargs={})
        assert route['queue'].name == expected_queue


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

    with caplog.at_level('INFO', logger='eventyay.core'):
        log_operational_job_enqueue(sender=dummy.name, headers={'id': task_id})
        bind_operational_job_id(sender=dummy, task_id=task_id)
        assert get_job_id() == task_id
        reset_operational_job_id(sender=dummy, task_id=task_id, state='RETRY')
        assert get_job_id() is None

        bind_operational_job_id(sender=dummy, task_id=task_id)
        assert get_job_id() == task_id
        log_operational_task_failure(sender=dummy, task_id=task_id, exception=Retry('retrying'))
        reset_operational_job_id(sender=dummy, task_id=task_id, state='SUCCESS')
        assert get_job_id() is None

    actions = [getattr(record, 'action', None) for record in caplog.records]
    assert 'job.enqueue' in actions
    assert 'job.start' in actions
    assert 'job.retry' in actions
    assert 'job.fail' in actions
    assert 'job.finish' in actions
