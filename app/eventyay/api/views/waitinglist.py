import django_filters
from django.db import OperationalError, transaction
from django.utils.translation import gettext as _
from django_filters.rest_framework import DjangoFilterBackend, FilterSet
from django_scopes import scopes_disabled
from rest_framework import viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.filters import OrderingFilter
from rest_framework.response import Response

from eventyay.api.serializers.waitinglist import WaitingListSerializer
from eventyay.base.models import WaitingListEntry
from eventyay.base.models.waitinglist import (
    LOCK_CONTENTION_ERRORS,
    RETRY_DELAY,
    WaitingListBusy,
    WaitingListException,
)


with scopes_disabled():

    class WaitingListFilter(FilterSet):
        has_voucher = django_filters.rest_framework.BooleanFilter(method='has_voucher_qs')

        def has_voucher_qs(self, queryset, name, value):
            return queryset.filter(voucher__isnull=not value)

        class Meta:
            model = WaitingListEntry
            fields = ['product', 'variation', 'email', 'locale', 'has_voucher', 'subevent']


def busy_response(detail=None):
    return Response(
        {'detail': str(detail or _('The event is busy. Please try again.'))},
        status=409,
        headers={'Retry-After': str(RETRY_DELAY)},
    )


def run_locked(callback):
    try:
        with transaction.atomic():
            return callback()
    except OperationalError as exc:
        if not isinstance(exc.__cause__, LOCK_CONTENTION_ERRORS):
            raise
        return busy_response()


class WaitingListViewSet(viewsets.ModelViewSet):
    serializer_class = WaitingListSerializer
    queryset = WaitingListEntry.objects.none()
    filter_backends = (DjangoFilterBackend, OrderingFilter)
    ordering = ('created',)
    ordering_fields = ('id', 'created', 'email', 'product')
    filterset_class = WaitingListFilter
    permission = 'can_view_orders'
    write_permission = 'can_change_orders'

    def get_queryset(self):
        queryset = self.request.event.waitinglistentries.all()
        if self.action in ('update', 'partial_update', 'destroy'):
            queryset = queryset.select_for_update()
        return queryset

    def update(self, request, *args, **kwargs):
        """Lock the entry before the serializer reads and validates its current state."""
        return run_locked(lambda: super(WaitingListViewSet, self).update(request, *args, **kwargs))

    def destroy(self, request, *args, **kwargs):
        """Check for an assigned voucher while holding the entry lock."""
        return run_locked(lambda: super(WaitingListViewSet, self).destroy(request, *args, **kwargs))

    def get_serializer_context(self):
        ctx = super().get_serializer_context()
        ctx['event'] = self.request.event
        return ctx

    def perform_create(self, serializer):
        serializer.save(event=self.request.event)
        serializer.instance.log_action(
            'eventyay.event.orders.waitinglist.added',
            user=self.request.user,
            auth=self.request.auth,
        )

    def perform_update(self, serializer):
        if serializer.instance.voucher:
            raise PermissionDenied('This entry can not be changed as it has already been assigned a voucher.')
        serializer.save(event=self.request.event)
        serializer.instance.log_action(
            'eventyay.event.orders.waitinglist.changed',
            user=self.request.user,
            auth=self.request.auth,
        )

    def perform_destroy(self, instance):
        if instance.voucher:
            raise PermissionDenied('This entry can not be deleted as it has already been assigned a voucher.')

        instance.log_action(
            'eventyay.event.orders.waitinglist.deleted',
            user=self.request.user,
            auth=self.request.auth,
        )
        super().perform_destroy(instance)

    @action(detail=True, methods=['POST'])
    def send_voucher(self, *args, **kwargs):
        try:
            self.get_object().send_voucher(
                user=self.request.user,
                auth=self.request.auth,
            )
        except WaitingListBusy as exc:
            return busy_response(exc)
        except WaitingListException as exc:
            raise ValidationError(str(exc)) from exc
        else:
            return Response(status=204)
