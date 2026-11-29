from tempfile import TemporaryFile
from zipfile import ZIP_DEFLATED, ZipFile

from django.utils.timezone import override
from django.utils.translation import gettext
from django_scopes import scope

from eventyay.base.exporters.invoices import InvoiceDataExporter, InvoiceExporter
from eventyay.base.i18n import language
from eventyay.base.models import CachedFile, Event
from eventyay.base.services.export import ExportError
from eventyay.base.services.tasks import ProfiledEventTask
from eventyay.base.shredder import (
    AttendeeInfoShredder,
    EmailAddressShredder,
    InvoiceAddressShredder,
    PhoneNumberShredder,
    WaitingListShredder,
)
from eventyay.celery_app import app


DATA_EXPORTS = {
    'contacts': (PhoneNumberShredder, EmailAddressShredder, AttendeeInfoShredder),
    'billing': (InvoiceAddressShredder,),
    'waiting_list': (WaitingListShredder,),
}


@app.task(base=ProfiledEventTask, throws=(ExportError,), queue='longrunning')
def export_anonymization_data(event: Event, file_id: str, categories: list[str]) -> str:
    cached_file = CachedFile.objects.get(pk=file_id)
    with (
        scope(event=event, organizer=event.organizer),
        language(event.settings.locale, event.settings.region),
        override(event.settings.timezone),
        TemporaryFile() as output,
    ):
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
                                archive.writestr(filename, pdfs.read(filename))

            if 'invoice_spreadsheet' in categories:
                filename, _, content = InvoiceDataExporter(event).render({'_format': 'xlsx'})
                archive.writestr(filename, content)

            if not archive.namelist():
                raise ExportError(gettext('There are no files for the selected categories.'))

        output.seek(0)
        cached_file.type = 'application/zip'
        cached_file.filename = f'{event.slug}-ticketing-data.zip'
        cached_file.file.save(cached_file.filename, output)
    return str(cached_file.pk)
