from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db.models import BooleanField, Case, Value, When
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils.timezone import now
from django.utils.translation import gettext_lazy as _
from django.views import View
from django_scopes import scopes_disabled

from eventyay.base.models import EventAnonymizationRun
from eventyay.base.services.event_anonymization import restore_snapshot
from eventyay.base.services.locking import LockTimeoutException
from eventyay.control.permissions import AdministratorPermissionRequiredMixin


def ticketing_retention_url():
    return reverse('eventyay_admin:admin.global.ticketing') + '#tab-data-retention'


@scopes_disabled()
def get_anonymization_runs():
    return (
        EventAnonymizationRun.objects.select_related('event__organizer')
        .defer('snapshot_key', 'snapshot_path', 'counts', 'pending_file_deletions', 'error')
        .annotate(
            can_restore=Case(
                When(
                    status=EventAnonymizationRun.Status.COMPLETED,
                    restored_at__isnull=True,
                    snapshot_expires__gt=now(),
                    snapshot_key__gt='',
                    then=Value(True),
                ),
                default=Value(False),
                output_field=BooleanField(),
            )
        )
        .order_by('-started', '-pk')
    )


class AnonymizationRunRestore(AdministratorPermissionRequiredMixin, View):
    def post(self, request, pk: int):
        with scopes_disabled():
            run = get_object_or_404(
                EventAnonymizationRun.objects.select_related('event__organizer').only('event', 'event__organizer'),
                pk=pk,
            )
        try:
            restore_snapshot(run.event, run.pk, request.user)
        except EventAnonymizationRun.DoesNotExist:
            messages.error(request, _('This anonymization run no longer exists.'))
        except ValidationError as exc:
            for message in exc.messages:
                messages.error(request, message)
        except LockTimeoutException:
            messages.error(request, _('This event is busy. Try restoring it again in a few minutes.'))
        else:
            messages.success(request, _('The original ticketing data has been restored.'))
        return redirect(ticketing_retention_url())
