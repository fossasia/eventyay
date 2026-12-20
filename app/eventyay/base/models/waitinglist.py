import logging
from datetime import timedelta

from django.core.exceptions import ValidationError
from django.db import OperationalError, models, transaction
from django.db.models import JSONField
from django.utils.timezone import now
from django.utils.translation import gettext_lazy as _
from django.utils.translation import pgettext_lazy
from django_scopes import ScopedManager, scope
from phonenumber_field.modelfields import PhoneNumberField
from psycopg import errors as pg_errors

from eventyay.base.email import get_email_context
from eventyay.base.i18n import language
from eventyay.base.models import Voucher
from eventyay.base.operational_logging import OUTCOME_FAILURE, log_event
from eventyay.base.services.locking import LockReleaseException, LockTimeoutException
from eventyay.base.services.mail import mail
from eventyay.base.settings import PERSON_NAME_SCHEMES
from eventyay.helpers.anonymization import is_anonymized_email

from .base import LoggedModel
from .event import Event, SubEvent
from .product import Product, ProductVariation


logger = logging.getLogger(__name__)
RETRY_DELAY = 5
LOCK_CONTENTION_ERRORS = (pg_errors.LockNotAvailable, pg_errors.DeadlockDetected, pg_errors.SerializationFailure)


class WaitingListException(Exception):  # NOQA: N818
    log_failure = True

    def __init__(self, *args):
        super().__init__(*args)
        if self.log_failure:
            log_event('tickets', 'waitinglist.error', OUTCOME_FAILURE, error_code='waitinglist_error')


class WaitingListBusy(WaitingListException):  # NOQA: N818
    log_failure = False


class WaitingListUnavailable(WaitingListException):  # NOQA: N818
    log_failure = False


class WaitingListEntry(LoggedModel):
    event = models.ForeignKey(
        Event,
        on_delete=models.CASCADE,
        related_name='waitinglistentries',
        verbose_name=_('Event'),
    )
    subevent = models.ForeignKey(
        SubEvent,
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        verbose_name=pgettext_lazy('subevent', 'Date'),
    )
    created = models.DateTimeField(verbose_name=_('On waiting list since'), auto_now_add=True)
    name_cached = models.CharField(
        max_length=255,
        verbose_name=_('Name'),
        blank=True,
        null=True,
    )
    name_parts = JSONField(blank=True, default=dict)
    email = models.EmailField(verbose_name=_('E-mail address'))
    phone = PhoneNumberField(null=True, blank=True, verbose_name=_('Phone number'))
    voucher = models.ForeignKey(
        'Voucher',
        verbose_name=_('Assigned voucher'),
        null=True,
        blank=True,
        related_name='waitinglistentries',
        on_delete=models.CASCADE,
    )
    product = models.ForeignKey(
        Product,
        related_name='waitinglistentries',
        on_delete=models.CASCADE,
        verbose_name=_('Product'),
        help_text=_('The product the user waits for.'),
    )
    variation = models.ForeignKey(
        ProductVariation,
        related_name='waitinglistentries',
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        verbose_name=_('Product variation'),
        help_text=_('The variation of the product selected above.'),
    )
    locale = models.CharField(max_length=190, default='en')
    priority = models.IntegerField(default=0)

    objects = ScopedManager(organizer='event__organizer')

    class Meta:
        verbose_name = _('Waiting list entry')
        verbose_name_plural = _('Waiting list entries')
        ordering = ('-priority', 'created')

    def __str__(self):
        return '%s waits for %s' % (str(self.email), str(self.product))

    def clean(self):
        WaitingListEntry.clean_duplicate(self.email, self.product, self.variation, self.subevent, self.pk)
        WaitingListEntry.clean_productvar(self.event, self.product, self.variation)
        WaitingListEntry.clean_subevent(self.event, self.subevent)

    def save(self, *args, **kwargs):
        update_fields = kwargs.get('update_fields', [])
        if 'name_parts' in update_fields:
            update_fields.append('name_cached')
        self.name_cached = self.name
        if self.name_parts is None:
            self.name_parts = {}
        super().save(*args, **kwargs)

    @property
    def name(self):
        if not self.name_parts:
            return None
        if '_legacy' in self.name_parts:
            return self.name_parts['_legacy']
        if '_scheme' in self.name_parts:
            scheme = PERSON_NAME_SCHEMES[self.name_parts['_scheme']]
        else:
            scheme = PERSON_NAME_SCHEMES[self.event.settings.name_scheme]
        return scheme['concatenation'](self.name_parts).strip()

    def send_voucher(self, *, user=None, auth=None, eligible=None):
        """Reserve a ticket under the booking lock, then queue the voucher email."""
        event = self.event
        reserved = False
        with scope(event=event):
            try:
                with event.lock():
                    self.reserve_voucher(user, auth, eligible)
                    reserved = True
            except (LockTimeoutException, LockReleaseException, OperationalError) as exc:
                if reserved:
                    logger.warning('Could not release the booking lock for event %s', event.pk, exc_info=True)
                elif isinstance(exc, OperationalError) and not isinstance(exc.__cause__, LOCK_CONTENTION_ERRORS):
                    raise
                else:
                    raise WaitingListBusy(_('The event is busy. Please try again.')) from exc
            self.mail_voucher()

    def reserve_voucher(self, user, auth, eligible):
        """Lock and check the current entry and quotas before creating its voucher."""
        with transaction.atomic():
            entries = WaitingListEntry.objects.select_related('event', 'product', 'variation', 'subevent')
            try:
                self.refresh_from_db(from_queryset=entries.select_for_update(nowait=True, of=('self',)))
            except WaitingListEntry.DoesNotExist as exc:
                raise WaitingListException(_('Waiting list entry not found.')) from exc
            if self.voucher_id:
                raise WaitingListException(_('A voucher has already been sent to this person.'))
            if '@' not in self.email or is_anonymized_email(self.email):
                raise WaitingListException(_('This entry is anonymized and can no longer be used.'))

            # A quota can be linked concurrently. Its foreign key check needs a lock on this product or variation.
            # Lock and reload eligibility inputs before evaluating eligibility and quota capacity.
            self.product = Product.objects.select_for_update(nowait=True).get(pk=self.product_id)
            if self.variation_id:
                self.variation = ProductVariation.objects.select_for_update(nowait=True).get(pk=self.variation_id)
                self.variation.product = self.product
            if eligible is not None and self.subevent_id:
                self.subevent = SubEvent.objects.select_for_update(nowait=True).get(pk=self.subevent_id)
                self.subevent.event = self.event

            target = self.variation or self.product
            quotas = target.quotas.all()
            if self.subevent_id:
                quotas = quotas.filter(subevent_id=self.subevent_id)
            list(quotas.order_by('pk').select_for_update(nowait=True).values_list('pk', flat=True))
            if eligible is not None:
                self.event.refresh_from_db()
                if not eligible(self):
                    raise WaitingListUnavailable(_('This product is currently not available.'))
            remaining = target.check_quotas(count_waitinglist=False, subevent=self.subevent)[1]
            if remaining is not None and remaining < 1:
                raise WaitingListUnavailable(_('This product is currently not available.'))
            v = Voucher.objects.create(
                event=self.event,
                max_usages=1,
                valid_until=now() + timedelta(hours=self.event.settings.waiting_list_hours),
                product=self.product,
                variation=self.variation,
                tag='waiting-list',
                comment=_('Automatically created from waiting list entry for {email}').format(email=self.email),
                block_quota=True,
                subevent=self.subevent,
            )
            v.log_action(
                'eventyay.voucher.added.waitinglist',
                {
                    'product': self.product.pk,
                    'variation': self.variation.pk if self.variation else None,
                    'tag': 'waiting-list',
                    'block_quota': True,
                    'valid_until': v.valid_until.isoformat(),
                    'max_usages': 1,
                    'email': self.email,
                    'waitinglistentry': self.pk,
                    'subevent': self.subevent.pk if self.subevent else None,
                },
                user=user,
                auth=auth,
            )
            self.log_action('eventyay.waitinglist.voucher', user=user, auth=auth)
            self.voucher = v
            self.save(update_fields=['voucher'])

    def mail_voucher(self):
        """Send the notification using the reserved entry's locale."""
        with language(self.locale, self.event.settings.region):
            mail(
                self.email,
                _('You have been selected from the waitinglist for {event}').format(event=str(self.event)),
                self.event.settings.mail_text_waiting_list,
                get_email_context(event=self.event, waiting_list_entry=self),
                self.event,
                locale=self.locale,
            )

    @staticmethod
    def clean_productvar(event, product, variation):
        if event != product.event:
            raise ValidationError(_('The selected product does not belong to this event.'))
        if product.has_variations and (not variation or variation.product != product):
            raise ValidationError(_('Please select a specific variation of this product.'))

    @staticmethod
    def clean_subevent(event, subevent):
        if event.has_subevents:
            if not subevent:
                raise ValidationError(_('Subevent cannot be null for event series.'))
            if event != subevent.event:
                raise ValidationError(_('The subevent does not belong to this event.'))
        else:
            if subevent:
                raise ValidationError(_('The subevent does not belong to this event.'))

    @staticmethod
    def clean_duplicate(email, product, variation, subevent, pk):
        if (
            WaitingListEntry.objects.filter(
                product=product,
                variation=variation,
                email__iexact=email,
                voucher__isnull=True,
                subevent=subevent,
            )
            .exclude(pk=pk)
            .exists()
        ):
            raise ValidationError(
                _(
                    'You are already on this waiting list! We will notify '
                    'you as soon as we have a ticket available for you.'
                )
            )
