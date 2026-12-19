from datetime import timedelta
from shutil import copyfileobj
from tempfile import TemporaryFile
from zipfile import ZIP_DEFLATED, ZipFile

from django.db import transaction
from django.utils.timezone import now, override
from django.utils.translation import gettext
from django_scopes import scope

from eventyay.base.exporters.invoices import InvoiceDataExporter, InvoiceExporter
from eventyay.base.i18n import language
from eventyay.base.models import (
    CachedFile,
    Event,
    EventAnonymizationRun,
    InvoiceAddress,
    OrderPosition,
    QuestionAnswer,
)
from eventyay.base.services.export import ExportError
from eventyay.base.services.tasks import ProfiledEventTask
from eventyay.base.shredder import (
    AttendeeInfoShredder,
    EmailAddressShredder,
    InvoiceAddressShredder,
    PhoneNumberShredder,
    QuestionAnswerShredder,
    WaitingListShredder,
)
from eventyay.celery_app import app


MAX_JSON_EXPORT_ROWS = 10_000


class AnonymizationInvoiceDataExporter(InvoiceDataExporter):
    def invoices_queryset(self, form_data: dict):
        return super().invoices_queryset(form_data).filter(shredded=False)


def check_json_size(event: Event, categories: list[str]) -> None:
    queries = {
        'contacts': (event.orders.all(), OrderPosition.all.filter(order__event=event)),
        'billing': (InvoiceAddress.objects.filter(order__event=event),),
        'answers': (
            QuestionAnswer.objects.filter(orderposition__order__event=event),
            OrderPosition.all.filter(order__event=event),
        ),
        'waiting_list': (event.waitinglistentries.all(),),
    }
    for category in categories:
        if any(
            rows.order_by().values('pk')[: MAX_JSON_EXPORT_ROWS + 1].count() > MAX_JSON_EXPORT_ROWS
            for rows in queries.get(category, ())
        ):
            raise ExportError(
                gettext(
                    'A selected category has more than 10,000 records. Download it from the event export page.'
                )
            )


DATA_EXPORTS = {
    'contacts': (PhoneNumberShredder, EmailAddressShredder, AttendeeInfoShredder),
    'billing': (InvoiceAddressShredder,),
    'answers': (QuestionAnswerShredder,),
    'waiting_list': (WaitingListShredder,),
}


@app.task(base=ProfiledEventTask, throws=(ExportError,))
def export_anonymization_data(event: Event, file_id: str, categories: list[str]) -> str:
    saved_storage = None
    saved_name = None
    try:
        with (
            scope(event=event, organizer=event.organizer),
            transaction.atomic(),
            language(event.settings.locale, event.settings.region),
            override(event.settings.timezone),
            TemporaryFile() as output,
        ):
            cached_file = CachedFile.objects.select_for_update().filter(pk=file_id).first()
            if cached_file is None:
                raise ExportError(gettext('This download request expired. Please try again.'))
            if cached_file.file:
                return str(cached_file.pk)

            # The event lock serializes admission. The run lock also covers processing and retries.
            Event.objects.select_for_update(no_key=True).get(pk=event.pk)
            run = EventAnonymizationRun.objects.select_for_update().filter(event=event).first()
            if run and run.status != EventAnonymizationRun.Status.FAILED:
                raise ExportError(gettext('Ticketing data cannot be downloaded once anonymization has started.'))

            check_json_size(event, categories)
            with ZipFile(output, 'w', compression=ZIP_DEFLATED) as archive:
                for category, exporters in DATA_EXPORTS.items():
                    if category in categories:
                        for exporter in exporters:
                            for filename, _, content in exporter(event).generate_files():
                                archive.writestr(filename, content)

                if 'invoice_pdfs' in categories:
                    with TemporaryFile() as invoices:
                        if InvoiceExporter(event).render({}, output_file=invoices):
                            with ZipFile(invoices) as pdfs:
                                for filename in pdfs.namelist():
                                    with pdfs.open(filename) as source, archive.open(filename, 'w') as destination:
                                        copyfileobj(source, destination)

                if 'invoice_spreadsheet' in categories:
                    with TemporaryFile() as workbook:
                        filename, _, _ = AnonymizationInvoiceDataExporter(event).render(
                            {'_format': 'xlsx'}, output_file=workbook
                        )
                        workbook.seek(0)
                        with archive.open(filename, 'w', force_zip64=True) as destination:
                            copyfileobj(workbook, destination)

                if not archive.namelist():
                    raise ExportError(gettext('There are no files for the selected categories.'))

            output.seek(0)
            cached_file.expires = now() + timedelta(hours=1)
            cached_file.file.save(cached_file.filename, output, save=False)
            saved_storage = cached_file.file.storage
            saved_name = cached_file.file.name
            cached_file.save(update_fields=['expires', 'file'])
        return str(cached_file.pk)
    except BaseException:
        if saved_storage is not None and saved_name:
            saved_storage.delete(saved_name)
        raise
