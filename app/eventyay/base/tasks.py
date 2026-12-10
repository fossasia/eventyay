"""
Celery task imports for autodiscovery.

This module imports all Celery tasks from the services package so they can be
registered with the Celery worker via autodiscover_tasks().
"""

from eventyay.base.services import (  # noqa: F401
    anonymization_export,
    auth,
    bulk_refunds,
    cancelevent,
    cart,
    cleanup,
    event_anonymization,
    export,
    invoices,
    mail,
    notifications,
    orderimport,
    orders,
    shredder,
    talkimport,
    teams,
    telemetry,
    ticketing_retention,
    tickets,
    update_check,
    waitinglist,
)
