"""Celery tasks keep their queues, delivery guarantees, retries and job logging."""

import json
import logging
import subprocess
import sys
from collections.abc import Iterator
from fnmatch import fnmatchcase
from smtplib import SMTPResponseException

import pytest
from celery import Task
from celery.signals import task_retry
from celery.utils import uuid
from django.conf import settings as django_settings
from django.core import mail
from django.core.mail.backends.locmem import EmailBackend
from kombu import Connection

from eventyay.base.operational_logging import get_job_id
from eventyay.base.services.export import ExportError
from eventyay.celery_app import app as celery_app


# Task attributes that Celery 6.0 ignores in favour of the task_routes setting.
TASK_ROUTING_ATTRIBUTES = ('queue', 'exchange', 'exchange_type', 'routing_key', 'delivery_mode', 'priority')

LONGRUNNING_TASKS = frozenset(
    {
        'eventyay.base.services.anonymization_export.export_anonymization_data',
        'eventyay.base.services.bulk_refunds.process_bulk_refund_batch',
        'eventyay.base.services.event_anonymization.anonymize_event',
        'eventyay.base.services.export.export',
        'eventyay.base.services.export.multiexport',
        'eventyay.base.services.orderimport.import_orders',
        'eventyay.base.services.ticketing_retention.process_retention',
        'eventyay.base.services.tickets.generate',
        'eventyay.base.services.tickets.invalidate_cache',
        'eventyay.features.importers.tasks.conftool_update_schedule',
        'eventyay.person.ensure_avatar_thumbnails',
        'eventyay.plugins.badges.tasks.badges_create_pdf',
        'pretalx.agenda.export_schedule_html',
    }
)

NOTIFICATION_TASKS = frozenset(
    {
        'eventyay.api.webhooks.notify_webhooks',
        'eventyay.api.webhooks.send_webhook',
        'eventyay.base.services.notifications.notify',
        'eventyay.base.services.notifications.notify_organizer_followers',
        'eventyay.base.services.notifications.send_notification',
    }
)

# Resumable jobs that are redelivered when their worker process dies.
REDELIVERED_TASKS = frozenset(
    {
        'eventyay.base.services.bulk_refunds.process_bulk_refund_batch',
        'eventyay.base.services.event_anonymization.anonymize_event',
        'eventyay.base.services.ticketing_retention.process_retention',
    }
)

# Every other core task is acknowledged before it runs, so that for example an
# order or a charge is never executed twice.
LATE_ACKNOWLEDGED_TASKS = (
    REDELIVERED_TASKS
    | NOTIFICATION_TASKS
    | {
        'eventyay.base.services.mail.mail_send_task',
        'eventyay.base.services.tickets.invalidate_cache',
        'eventyay.common.send_scheduled_queuedmail',
        'eventyay.control.send_admin_email',
        'eventyay.features.live.tasks.send_chat_webhook',
        'eventyay.plugins.sendmail.tasks.send_queued_mail',
    }
)

# Celery warns only the first time a task is bound, which in this process may have
# happened in an earlier test. The canary proves that warnings are still recorded.
BIND_ALL_TASKS_SCRIPT = """
import json
import warnings

with warnings.catch_warnings(record=True) as caught:
    warnings.simplefilter('always')

    import django
    from celery.exceptions import CDeprecationWarning, CPendingDeprecationWarning

    from eventyay.celery_app import app

    django.setup()
    app.loader.import_default_modules()
    app.finalize()
    tasks = sorted(app.tasks)

    def deprecations():
        categories = (CDeprecationWarning, CPendingDeprecationWarning)
        return [str(entry.message) for entry in caught if issubclass(entry.category, categories)]

    found = deprecations()

    @app.task(name='tests.canary', queue='default')
    def canary_task():
        pass

    canary = deprecations()[len(found):]

print(json.dumps({'tasks': tasks, 'deprecations': found, 'canary': canary}))
"""


class FlakyEmailBackend(EmailBackend):
    """Mail server that answers "try again later" a number of times before accepting mail."""

    temporary_failures = 0
    attempts = 0

    def send_messages(self, messages):
        type(self).attempts += 1
        if self.attempts <= self.temporary_failures:
            raise SMTPResponseException(421, b'Service not available, try again later')
        return super().send_messages(messages)


def is_project_task(name: str) -> bool:
    return not name.startswith(('celery.', 'tests.'))


@pytest.fixture
def registered_tasks() -> dict[str, Task]:
    """Load and bind every core and plugin task, as a worker does on startup."""
    celery_app.loader.import_default_modules()
    celery_app.finalize()
    return {name: task for name, task in celery_app.tasks.items() if is_project_task(name)}


@pytest.fixture
def core_tasks(registered_tasks: dict[str, Task]) -> dict[str, Task]:
    return {name: task for name, task in registered_tasks.items() if task.__module__.startswith('eventyay.')}


@pytest.fixture
def non_eager(monkeypatch) -> None:
    monkeypatch.setattr(celery_app.conf, 'task_always_eager', False)


@pytest.fixture
def memory_broker(non_eager) -> Iterator[Connection]:
    with Connection('memory://') as connection:
        yield connection
        for queue in django_settings.CELERY_TASK_QUEUES:
            queue.bind(connection.default_channel).purge()


@pytest.fixture
def flaky_mail_server(db, settings, monkeypatch) -> type[FlakyEmailBackend]:
    settings.EMAIL_BACKEND = f'{__name__}.{FlakyEmailBackend.__name__}'
    monkeypatch.setattr(FlakyEmailBackend, 'attempts', 0)
    monkeypatch.setattr(FlakyEmailBackend, 'temporary_failures', 0)
    return FlakyEmailBackend


@pytest.fixture
def retry_countdowns() -> Iterator[list[int]]:
    countdowns = []

    def record_countdown(reason, **kwargs):
        countdowns.append(reason.when)

    task_retry.connect(record_countdown, weak=False)
    yield countdowns
    task_retry.disconnect(record_countdown)


def job_events(caplog, job_id: str) -> list[str]:
    return [
        record.action
        for record in caplog.records
        if getattr(record, 'action', '').startswith('job.') and record.job_id == job_id
    ]


def send_mail():
    return celery_app.tasks['pretalx.common.send_mail'].apply_async(
        kwargs={'to': ['attendee@eventyay.test'], 'subject': 'Your ticket', 'body': 'See you there', 'html': None}
    )


def test_every_task_runs_on_its_intended_queue(registered_tasks: dict[str, Task]):
    expected = {
        name: 'longrunning'
        if name in LONGRUNNING_TASKS
        else 'notifications'
        if name in NOTIFICATION_TASKS
        else 'default'
        for name in registered_tasks.keys() | LONGRUNNING_TASKS | NOTIFICATION_TASKS
    }
    assert {name: celery_app.amqp.router.route({}, name)['queue'].name for name in registered_tasks} == expected


def test_every_route_matches_a_registered_task(registered_tasks: dict[str, Task]):
    unmatched_routes = [
        pattern
        for pattern in django_settings.CELERY_TASK_ROUTES
        if not any(fnmatchcase(name, pattern) for name in registered_tasks)
    ]
    assert unmatched_routes == []


def test_tasks_do_not_set_routing_attributes(registered_tasks: dict[str, Task]):
    # Celery only warns about attributes set directly on a task, not about inherited ones.
    offenders = [
        f'{name}.{attribute}'
        for name, task in registered_tasks.items()
        for attribute in TASK_ROUTING_ATTRIBUTES
        if getattr(task, attribute, None) is not None
    ]
    assert offenders == []


def test_loading_all_tasks_raises_no_celery_deprecation_warning(registered_tasks: dict[str, Task]):
    process = subprocess.run(
        [sys.executable, '-c', BIND_ALL_TASKS_SCRIPT], capture_output=True, text=True, timeout=120, check=False
    )
    assert process.returncode == 0, process.stderr
    report = json.loads(process.stdout.splitlines()[-1])

    assert len(report['canary']) == 1, 'Celery deprecation warnings are not being recorded'
    assert {name for name in report['tasks'] if is_project_task(name)} == set(registered_tasks)
    assert report['deprecations'] == []


def test_only_resumable_core_tasks_can_be_delivered_again(core_tasks: dict[str, Task]):
    assert {name for name, task in core_tasks.items() if task.acks_late} == LATE_ACKNOWLEDGED_TASKS
    assert {name for name, task in core_tasks.items() if task.reject_on_worker_lost} == REDELIVERED_TASKS


@pytest.mark.parametrize(
    ('task_name', 'kwargs', 'queue_name'),
    [
        ('eventyay.common.tasks.send_periodic_signal', {}, 'default'),
        (
            'eventyay.api.webhooks.send_webhook',
            {'logentry_id': 1, 'action_type': 'eventyay.event.order.paid', 'webhook_id': 1},
            'notifications',
        ),
        ('eventyay.person.ensure_avatar_thumbnails', {'user_ids': []}, 'longrunning'),
    ],
)
def test_published_task_reaches_its_queue_and_is_logged(
    memory_broker, registered_tasks, caplog, task_name, kwargs, queue_name
):
    with caplog.at_level(logging.INFO):
        result = registered_tasks[task_name].apply_async(kwargs=kwargs, connection=memory_broker, ignore_result=True)

    messages = {
        queue.name: queue.bind(memory_broker.default_channel).get(no_ack=True)
        for queue in django_settings.CELERY_TASK_QUEUES
    }
    delivered = {name: message.headers['id'] for name, message in messages.items() if message is not None}
    assert delivered == {queue_name: result.id}
    assert job_events(caplog, result.id) == ['job.enqueue']


def test_mail_is_retried_until_the_mail_server_accepts_it(flaky_mail_server, retry_countdowns, caplog):
    flaky_mail_server.temporary_failures = 2

    with caplog.at_level(logging.INFO):
        result = send_mail()

    assert result.successful()
    assert [message.to for message in mail.outbox] == [['attendee@eventyay.test']]
    assert sorted(retry_countdowns) == [1, 4]
    events = job_events(caplog, result.id)
    assert (events.count('job.start'), events.count('job.retry'), events.count('job.finish')) == (3, 2, 1)
    assert get_job_id() is None


def test_mail_fails_once_retries_are_exhausted(flaky_mail_server, retry_countdowns, caplog):
    flaky_mail_server.temporary_failures = 100

    with caplog.at_level(logging.INFO):
        result = send_mail()

    assert result.failed()
    assert mail.outbox == []
    assert flaky_mail_server.attempts == 6
    assert sorted(retry_countdowns) == [1, 4, 16, 64, 256]
    events = job_events(caplog, result.id)
    assert (events.count('job.fail'), events.count('job.finish')) == (1, 0)
    assert get_job_id() is None


def test_result_backend_returns_results_and_errors_to_the_polling_view(non_eager):
    finished = celery_app.AsyncResult(uuid())
    failed = celery_app.AsyncResult(uuid())
    try:
        celery_app.backend.mark_as_done(finished.id, {'file': 'export.csv'})
        celery_app.backend.mark_as_failure(failed.id, ExportError('No data to export'))

        assert finished.get(timeout=5) == {'file': 'export.csv'}
        assert failed.failed()
        assert isinstance(failed.result, ExportError)
    finally:
        finished.forget()
        failed.forget()
