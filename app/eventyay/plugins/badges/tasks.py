from django.core.files.base import ContentFile
from django.db import transaction
from django.utils.translation import gettext_lazy as _
from django_scopes import scope

from eventyay.base.models import (
    CachedFile,
    Event,
    OrderPosition,
)
from eventyay.base.services.orders import OrderError
from eventyay.base.services.tasks import EventTask
from eventyay.celery_app import app

from .exporters import OPTIONS, render_pdf


@app.task(base=EventTask, throws=(OrderError,))
def badges_create_pdf(event: Event, fileid: int, positions: list[int]) -> int:
    with scope(event=event):
        qs = (
            OrderPosition.objects.filter(order__event=event, id__in=positions)
            .select_related(
                'order', 'order__event', 'order__invoice_address', 'product', 'variation', 'addon_to',
                'subevent', 'seat', 'voucher',
            )
            .prefetch_related('answers', 'answers__question', 'answers__options')
        )

        pdfcontent = render_pdf(event, qs, opt=OPTIONS['one'])
    # Anonymization may have invalidated the download while the PDF was rendering.
    with transaction.atomic():
        try:
            file = CachedFile.objects.select_for_update().get(pk=fileid)
        except CachedFile.DoesNotExist:
            raise OrderError(_('This badge download is no longer available.')) from None
        file.file.save(file.filename, ContentFile(pdfcontent.read()), save=False)
        file.save(update_fields=['file'])
    return file.pk
