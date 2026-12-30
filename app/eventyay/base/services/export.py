import logging
from typing import Any, Dict

from django.conf import settings
from django.core.files.base import ContentFile
from django.db.models import QuerySet
from django.http import HttpRequest
from django.utils.timezone import override
from django.utils.translation import gettext
from reportlab.platypus.doctemplate import LayoutError

from eventyay.base.exporter import BaseExporter
from eventyay.base.i18n import LazyLocaleException, language
from eventyay.base.operational_logging import OUTCOME_FAILURE, log_event
from eventyay.base.models import (
    CachedFile,
    Device,
    Event,
    Organizer,
    TeamAPIToken,
    User,
    cachedfile_name,
)
from eventyay.base.services.tasks import (
    ProfiledEventTask,
    ProfiledOrganizerUserTask,
)
from eventyay.base.signals import (
    register_data_exporters,
    register_multievent_data_exporters,
)
from eventyay.celery_app import app

logger = logging.getLogger(__name__)

def get_multievent_exporters(
    organizer: Organizer,
    events: QuerySet[Event],
    perm_holder: User | TeamAPIToken | Device,
    request: HttpRequest,
) -> list[BaseExporter]:
    """
    Returns the multi-event exporters ``perm_holder`` may use for ``organizer``, sorted by name.
    Every entry point that offers or starts multi-event exports has to go through this function.

    ``giftcardlist`` ignores ``events`` and lists the codes of all gift cards of the organizer, so it requires
    the gift card permission. ``giftcardredemptionlist`` only covers orders in ``events``, whose gift card codes
    are visible with ``can_view_orders`` anyway.
    """
    can_manage_gift_cards = perm_holder.has_organizer_permission(organizer, 'can_manage_gift_cards', request=request)
    responses = register_multievent_data_exporters.send(organizer)
    exporters = [response(events) for receiver, response in responses if response]
    gated = ('giftcardlist', 'giftcardredemptionlist')
    return sorted(
        (ex for ex in exporters if can_manage_gift_cards or ex.identifier not in gated),
        key=lambda ex: str(ex.verbose_name),
    )


class ExportError(LazyLocaleException):
    def __init__(self, *args):
        super().__init__(*args)
        log_event('tickets', 'export.error', OUTCOME_FAILURE, error_code='export_error')


@app.task(base=ProfiledEventTask, throws=(ExportError,), bind=True)
def export(self, event: Event, fileid: str, provider: str, form_data: Dict[str, Any]) -> None:
    def set_progress(val):
        if not self.request.called_directly:
            self.update_state(state='PROGRESS', meta={'value': val})

    file = CachedFile.objects.get(id=fileid)
    with (
        language(event.settings.locale, event.settings.region),
        override(event.settings.timezone),
    ):
        responses = register_data_exporters.send(event)
        for receiver, response in responses:
            ex = response(event, set_progress)
            if ex.identifier == provider:
                try:
                    d = ex.render(form_data)
                except LayoutError as e:
                    logger.exception('Error while making PDF.')
                    msg = gettext(
                        'Your data table is too big for a PDF page. Please reduce the amount of data you are exporting.'
                    )
                    raise ExportError(msg) from e
                except ExportError:
                    raise
                except Exception as e:
                    logger.exception('Error during export with provider %s.', provider)
                    msg = gettext(
                        'An error occurred while generating your export. Please try again or contact support if the problem persists.'
                    )
                    raise ExportError(msg) from e
                if d is None:
                    raise ExportError(gettext('Your export did not contain any data.'))
                file.filename, file.type, data = d
                file.file.save(cachedfile_name(file, file.filename), ContentFile(data))
                file.save()
    return file.pk


@app.task(base=ProfiledOrganizerUserTask, throws=(ExportError,), bind=True)
def multiexport(
    self,
    organizer: Organizer,
    user: User,
    device: int,
    token: int,
    fileid: str,
    provider: str,
    form_data: Dict[str, Any],
) -> None:
    if device:
        device = Device.objects.get(pk=device)
    if token:
        device = TeamAPIToken.objects.get(pk=token)
    allowed_events = (device or token or user).get_events_with_permission('can_view_orders')

    def set_progress(val):
        if not self.request.called_directly:
            self.update_state(state='PROGRESS', meta={'value': val})

    file = CachedFile.objects.get(id=fileid)
    if user:
        locale = user.locale
        timezone = user.timezone
        region = None  # todo: add to user?
    else:
        e = allowed_events.first()
        if e:
            locale = e.settings.locale
            timezone = e.settings.timezone
            region = e.settings.region
        else:
            locale = settings.LANGUAGE_CODE
            timezone = settings.TIME_ZONE
            region = None
    with language(locale, region), override(timezone):
        if isinstance(form_data['events'][0], str):
            events = allowed_events.filter(slug__in=form_data.get('events'), organizer=organizer)
        else:
            events = allowed_events.filter(pk__in=form_data.get('events'))
        responses = register_multievent_data_exporters.send(organizer)

        for receiver, response in responses:
            if not response:
                continue
            ex = response(events, set_progress)
            if ex.identifier == provider:
                try:
                    d = ex.render(form_data)
                except LayoutError as e:
                    logger.exception('Error while making PDF.')
                    msg = gettext(
                        'Your data table is too big for a PDF page. Please reduce the amount of data you are exporting.'
                    )
                    raise ExportError(msg) from e
                except ExportError:
                    raise
                except Exception as e:
                    logger.exception('Error during multi-event export with provider %s.', provider)
                    msg = gettext(
                        'An error occurred while generating your export. Please try again or contact support if the problem persists.'
                    )
                    raise ExportError(msg) from e
                if d is None:
                    raise ExportError(gettext('Your export did not contain any data.'))
                file.filename, file.type, data = d
                file.file.save(cachedfile_name(file, file.filename), ContentFile(data))
                file.save()
    return file.pk
