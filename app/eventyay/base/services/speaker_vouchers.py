import logging
from collections.abc import Sequence
from contextlib import nullcontext
from datetime import timedelta
from typing import TypedDict
from urllib.parse import urlencode

from django.conf import settings as django_settings
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils.timezone import now
from django.utils.translation import gettext_lazy as _
from django_scopes import scope, scopes_disabled

from eventyay.base.models import Event, QueuedMail, SpeakerProfile, SubmissionStates, User, Voucher
from eventyay.base.models.mail import MailTemplateRoles
from eventyay.base.models.speaker_voucher import (
    SpeakerVoucher,
    SpeakerVoucherSettings,
    SpeakerVoucherStatus,
    usable_batch_vouchers,
)
from eventyay.base.models.vouchers import generate_code
from eventyay.celery_app import app
from eventyay.common.exceptions import SendMailException
from eventyay.core.tasks import EventTask
from eventyay.helpers.models import modelcopy
from eventyay.mail.context import preloaded_speaker_names, speaker_names_for
from eventyay.multidomain.urlreverse import build_absolute_uri


logger = logging.getLogger(__name__)

# If a worker dies after claiming SENDING, allow another send to reclaim it.
SENDING_STALE_AFTER = timedelta(minutes=15)


class SendResult(TypedDict):
    sent: int
    resent: int
    skipped_claimed: int
    skipped_no_email: int
    skipped_ineligible: int
    skipped_unusable: int
    aborted_insufficient: bool
    created: int
    needed: int
    available: int


class SpeakerSummaryCounts(TypedDict):
    sent: int
    claimed: int
    eligible_not_sent: int
    eligible: int
    remaining: int
    total: int


def voucher_redeem_url(event: Event, code: str) -> str:
    redeem_base = build_absolute_uri(event, 'presale:event.redeem')
    return f'{redeem_base}?{urlencode({"voucher": code})}'


def speaker_has_email(profile: SpeakerProfile) -> bool:
    user = profile.user
    return bool(user and (user.email or '').strip())


# Backwards-compatible alias for internal call sites.
_has_email = speaker_has_email


def assignment_needs_replacement(assignment: SpeakerVoucher) -> bool:
    """True when the linked ticket voucher can no longer be emailed/redeemed."""
    voucher = assignment.voucher
    return voucher.valid_until is not None and voucher.valid_until <= now()


def eligible_speaker_profiles(event: Event):
    """Speakers with at least one confirmed session for this event."""
    return (
        SpeakerProfile.objects.filter(event=event)
        .filter(
            user__submissions__event=event,
            user__submissions__state=SubmissionStates.CONFIRMED,
        )
        .select_related('user')
        .distinct()
    )


def profiles_needing_voucher(event: Event):
    """Eligible speakers who still need a first send or a retry of a failed send.

    Includes profiles with no assignment and profiles whose assignment is still
    ``not_sent`` (email failed after allocation). Excludes speakers without email.
    """
    return (
        eligible_speaker_profiles(event)
        .filter(Q(voucher_assignment__isnull=True) | Q(voucher_assignment__status=SpeakerVoucherStatus.NOT_SENT))
        .exclude(user__email='')
        .filter(user__email__isnull=False)
        .select_related('voucher_assignment', 'voucher_assignment__voucher')
    )


def speaker_summary_counts(event: Event, settings: SpeakerVoucherSettings) -> SpeakerSummaryCounts:
    with scope(event=event):
        eligible_ids = set(eligible_speaker_profiles(event).values_list('pk', flat=True))
        assigned = SpeakerVoucher.objects.filter(event=event, speaker_profile_id__in=eligible_ids)
        sent = assigned.exclude(status__in=(SpeakerVoucherStatus.NOT_SENT, SpeakerVoucherStatus.SENDING)).count()
        claimed = (
            assigned.filter(Q(status=SpeakerVoucherStatus.CLAIMED) | Q(voucher__redeemed__gt=0)).distinct().count()
        )
        # Count speakers who still need a successful send (no assignment or not_sent).
        needing = profiles_needing_voucher(event).count()
    return {
        'sent': sent,
        'claimed': claimed,
        'eligible_not_sent': needing,
        'eligible': len(eligible_ids),
        'remaining': settings.batch_remaining_count() if settings.voucher_tag else 0,
        'total': settings.batch_total_count() if settings.voucher_tag else 0,
    }


def batch_template_voucher(event: Event, voucher_tag: str) -> Voucher | None:
    """Return any voucher in the batch to copy settings from.

    A non-empty batch is enough to seed missing codes (#7810), including
    multi-use, used, or expired vouchers. Prefer a still-valid single-use
    template when one exists; otherwise fall back to any voucher in the tag.
    ``create_batch_vouchers_from_template`` still writes claimable speaker
    codes (``max_usages=1``, non-expired) so allocation can pick them up.
    """
    if not voucher_tag:
        return None
    # Voucher is organizer-scoped (event__organizer), not event-scoped.
    with scope(organizer=event.organizer, event=event):
        qs = Voucher.objects.filter(event=event, tag=voucher_tag).order_by('pk')
        live_single = (
            qs.filter(max_usages=1)
            .filter(Q(valid_until__isnull=True) | Q(valid_until__gte=now()))
            .first()
        )
        if live_single is not None:
            return live_single
        single = qs.filter(max_usages=1).first()
        if single is not None:
            return single
        return qs.first()


def batch_code_prefix(event: Event, voucher_tag: str) -> str | None:
    """Return the tag prefix casing used by codes in the batch.

    Matches the Tickets → Vouchers "Use tag as voucher code prefix" option.
    Uses the casing from an existing code so auto-created vouchers look the same
    as hand-created bulk codes (``Voucher.save()`` would otherwise uppercase).
    """
    if not voucher_tag:
        return None
    with scope(organizer=event.organizer, event=event):
        codes = list(Voucher.objects.filter(event=event, tag=voucher_tag).values_list('code', flat=True))
    if not codes:
        return None
    tag_upper = voucher_tag.upper()
    if not all(code.upper().startswith(tag_upper) for code in codes):
        return None
    # Prefer the casing already stored on batch codes over the tag string.
    return codes[0][: len(voucher_tag)]


def speaker_voucher_create_valid_until(template: Voucher):
    """Validity to copy onto new speaker codes.

    Past dates would make every new code unclaimable; clear those so an expired
    template can still seed product/price settings.
    """
    if template.valid_until is not None and template.valid_until <= now():
        return None
    return template.valid_until


def validate_batch_voucher_creation(
    event: Event,
    template: Voucher,
    count: int,
    *,
    valid_until=None,
) -> None:
    """Raise ``ValidationError`` when ``count`` new codes cannot be created."""
    if count <= 0:
        return
    if valid_until is None:
        valid_until = speaker_voucher_create_valid_until(template)
    prefix = batch_code_prefix(event, template.tag)
    suffix_len = django_settings.ENTROPY['voucher_code']
    if prefix and len(prefix) + suffix_len > 255:
        raise ValidationError(
            _(
                'The voucher tag is too long to use as a code prefix. '
                'Shorten the tag or turn off “Use tag as voucher code prefix” on the batch.'
            )
        )
    # Quota / product managers are organizer-scoped; keep the whole check in
    # that scope so Celery workers running under event-only scope succeed.
    with scope(organizer=event.organizer, event=event):
        limit_products = list(template.limit_products.all())
        limit_variations = list(template.limit_variations.all())
        quota_data = {
            'block_quota': template.block_quota,
            'valid_until': valid_until,
            'subevent': template.subevent,
            'allow_ignore_quota': template.allow_ignore_quota,
        }
        if Voucher.clean_quota_needs_checking(quota_data, None, product_changed=False, creating=True):
            Voucher.clean_quota_check(
                quota_data,
                count,
                None,
                event,
                template.quota,
                template.product,
                template.variation,
                limit_products=limit_products,
                limit_variations=limit_variations,
            )


def create_batch_vouchers_from_template(
    event: Event,
    template: Voucher,
    count: int,
    *,
    requestor=None,
    valid_until=None,
) -> list[Voucher]:
    """Create ``count`` unused vouchers that match ``template``.

    Copies product/variation/quota limits, price effect, quota flags, tag, and
    related settings from the template. Speaker allocation only claims
    single-use, non-expired codes (``usable_batch_vouchers``), so new codes are
    always ``max_usages=1`` / ``redeemed=0``, and a past template
    ``valid_until`` is cleared. Future/empty validity is copied as-is. Must run
    inside ``transaction.atomic()``. Raises ``ValidationError`` when
    ``block_quota`` cannot cover the new codes, or when the tag prefix is too long.
    """
    if count <= 0:
        return []

    if valid_until is None:
        valid_until = speaker_voucher_create_valid_until(template)

    with scope(organizer=event.organizer, event=event):
        limit_products = list(template.limit_products.all())
        limit_variations = list(template.limit_variations.all())

    prefix = batch_code_prefix(event, template.tag)
    # Caller should hold event.lock() through commit when these codes reserve
    # quota, so concurrent sends cannot overbook the same remaining capacity.
    # Reuse the same valid_until for quota validation and every new code.
    validate_batch_voucher_creation(event, template, count, valid_until=valid_until)
    created: list[Voucher] = []
    for _ in range(count):
        voucher = modelcopy(template)
        voucher.pk = None
        desired_code = generate_code(prefix=prefix)
        voucher.code = desired_code
        # Speaker sends assign personal single-use codes even when the template
        # voucher in the batch is multi-use.
        voucher.max_usages = 1
        voucher.redeemed = 0
        voucher.valid_until = valid_until
        # Seats are unique; never attach the template seat to a new code.
        voucher.seat = None
        voucher.event = event
        with scope(organizer=event.organizer, event=event):
            voucher.save()
            # Voucher.save() uppercases the full code. Tickets → Vouchers bulk
            # create keeps the tag prefix casing; restore that so auto-created
            # codes match the rest of the batch (e.g. speakers_… not SPEAKERS_…).
            if prefix and voucher.code != desired_code:
                Voucher.objects.filter(pk=voucher.pk).update(code=desired_code)
                voucher.code = desired_code
            if limit_products:
                voucher.limit_products.set(limit_products)
            if limit_variations:
                voucher.limit_variations.set(limit_variations)
        voucher.log_action(
            'eventyay.voucher.added',
            person=requestor,
            data={
                'code': voucher.code,
                'bulk': True,
                'source': 'speaker_voucher_auto_create',
                'template_code': template.code,
                'tag': voucher.tag,
                'price_mode': voucher.price_mode,
                'value': str(voucher.value) if voucher.value is not None else None,
            },
        )
        created.append(voucher)
    return created


def _claim_next_voucher(settings: SpeakerVoucherSettings) -> Voucher | None:
    """Pick and lock one unused voucher from the batch.

    Must be called inside a transaction.atomic() block so the row lock
    is held until the caller creates the SpeakerVoucher assignment.
    """
    with scopes_disabled():
        return (
            usable_batch_vouchers(settings.event, settings.voucher_tag)
            .order_by('pk')
            .select_for_update(skip_locked=True, of=('self',))
            .first()
        )


def _send_voucher_email(event: Event, profile: SpeakerProfile, voucher: Voucher, requestor=None) -> QueuedMail | None:
    user = profile.user
    if not user or not user.email:
        return None

    template = event.get_mail_template(MailTemplateRoles.SPEAKER_VOUCHER)
    locale = user.locale or event.locale
    context = {
        'voucher_code': voucher.code,
        'voucher_url': voucher_redeem_url(event, voucher.code),
    }
    mail = None
    try:
        mail = template.to_mail(
            user,
            event=event,
            locale=locale,
            context=context,
            context_kwargs={'event': event, 'user': user},
            skip_queue=False,
            commit=True,
        )
        mail.send(requestor=requestor, synchronous=True)
        return mail
    except SendMailException:
        logger.exception('Failed to send speaker voucher email to user %s', user.pk)
        if mail is not None and mail.pk and mail.sent is None:
            # Drop the unsent outbox row so a retry does not leave a duplicate/stale mail.
            mail.delete()
        return None


def _recover_stale_sending_assignments(event: Event) -> None:
    """Reclaim assignments left in ``sending`` after a crashed worker."""
    SpeakerVoucher.objects.filter(
        event=event,
        status=SpeakerVoucherStatus.SENDING,
        updated__lt=now() - SENDING_STALE_AFTER,
    ).update(status=SpeakerVoucherStatus.NOT_SENT, sent_at=None)


def _claim_assignment_for_send(assignment: SpeakerVoucher) -> tuple[SpeakerVoucher, bool] | None:
    """Atomically claim an assignment for delivery.

    Returns ``(locked_assignment, was_already_sent)`` or ``None`` when another
    request already owns delivery for this row.
    """
    with transaction.atomic():
        locked = (
            SpeakerVoucher.objects.select_for_update(of=('self',), skip_locked=True)
            .select_related('voucher')
            .filter(pk=assignment.pk)
            .first()
        )
        if locked is None:
            return None

        locked.refresh_claimed_status()
        if locked.status == SpeakerVoucherStatus.CLAIMED or locked.voucher.redeemed > 0:
            return None
        if locked.status == SpeakerVoucherStatus.SENDING:
            return None

        was_already_sent = locked.status == SpeakerVoucherStatus.SENT
        if locked.status not in (SpeakerVoucherStatus.NOT_SENT, SpeakerVoucherStatus.SENT):
            return None

        locked.status = SpeakerVoucherStatus.SENDING
        locked.updated = now()
        locked.save(update_fields=['status', 'updated'])
        return locked, was_already_sent


def _release_send_claim(assignment: SpeakerVoucher, *, restore_status: str, sent_at=None) -> None:
    SpeakerVoucher.objects.filter(pk=assignment.pk, status=SpeakerVoucherStatus.SENDING).update(
        status=restore_status,
        sent_at=sent_at,
        updated=now(),
    )


def allocate_and_send_vouchers(
    event: Event,
    settings: SpeakerVoucherSettings,
    profiles: Sequence[SpeakerProfile],
    *,
    requestor=None,
    allow_partial: bool = False,
) -> SendResult:
    """Allocate voucher codes and send emails for selected speaker profiles.

    Behaviour per speaker:
    - No assignment → pick an unused voucher, create assignment, send email
    - Assignment ``not_sent`` with a usable code → retry email with the same code
    - Sent — not claimed with a usable code → resend the same code
    - Assignment whose code expired or was cancelled → replace with a new code, then send
    - Claimed → skip
    - No email / not eligible → skip

    When ``allow_partial`` is False (default), all new vouchers are claimed in one
    transaction before any email is sent. If the batch has fewer unused codes than
    needed, missing codes are created from an existing voucher in the batch. When
    the batch is empty (no template) or quota cannot cover reserved codes, the
    transaction rolls back and nothing is sent.
    """
    result: SendResult = {
        'sent': 0,
        'resent': 0,
        'skipped_claimed': 0,
        'skipped_no_email': 0,
        'skipped_ineligible': 0,
        'skipped_unusable': 0,
        'aborted_insufficient': False,
        'created': 0,
        'needed': 0,
        'available': 0,
    }

    # Feature is on when a batch tag is selected; ignore legacy ``enabled``.
    if not settings.voucher_tag:
        return result

    profile_ids = [p.pk for p in profiles]
    with scope(event=event):
        _recover_stale_sending_assignments(event)
        eligible_ids = set(eligible_speaker_profiles(event).filter(pk__in=profile_ids).values_list('pk', flat=True))
        existing_map: dict[int, SpeakerVoucher] = {
            sv.speaker_profile_id: sv
            for sv in SpeakerVoucher.objects.filter(speaker_profile_id__in=profile_ids).select_related(
                'voucher', 'speaker_profile', 'speaker_profile__user'
            )
            if sv.speaker_profile_id is not None
        }

    new_recipients: list[SpeakerProfile] = []
    retry_or_resend: list[tuple[SpeakerProfile, SpeakerVoucher]] = []
    needs_replacement: list[tuple[SpeakerProfile, SpeakerVoucher]] = []
    for profile in profiles:
        if not _has_email(profile):
            result['skipped_no_email'] += 1
            continue
        if profile.pk not in eligible_ids:
            result['skipped_ineligible'] += 1
            continue

        existing = existing_map.get(profile.pk)
        if existing is None:
            new_recipients.append(profile)
            continue

        existing.refresh_claimed_status()
        if existing.status == SpeakerVoucherStatus.CLAIMED or existing.voucher.redeemed > 0:
            result['skipped_claimed'] += 1
            continue
        if existing.status == SpeakerVoucherStatus.SENDING:
            # Another request owns delivery for this assignment.
            continue
        # Expired/cancelled codes cannot be emailed; claim a replacement below.
        # Active cart reservations do not block the assigned speaker from receiving their code.
        if assignment_needs_replacement(existing):
            needs_replacement.append((profile, existing))
            continue
        retry_or_resend.append((profile, existing))

    result['needed'] = len(new_recipients) + len(needs_replacement)
    result['available'] = settings.batch_remaining_count()
    missing = max(result['needed'] - result['available'], 0)
    template = batch_template_voucher(event, settings.voucher_tag) if missing else None

    if not allow_partial and missing and template is None:
        # No voucher in the batch to copy settings from.
        result['aborted_insufficient'] = True
        return result

    newly_allocated: list[tuple[SpeakerProfile, SpeakerVoucher]] = []
    if new_recipients or needs_replacement:
        needs_quota_lock = False
        create_valid_until = None
        if missing and template is not None:
            create_valid_until = speaker_voucher_create_valid_until(template)
            needs_quota_lock = Voucher.clean_quota_needs_checking(
                {
                    'block_quota': template.block_quota,
                    'valid_until': create_valid_until,
                    'subevent': template.subevent,
                    'allow_ignore_quota': template.allow_ignore_quota,
                },
                None,
                product_changed=False,
                creating=True,
            )
        # Hold the booking lock until this transaction commits so quota reserved
        # by newly created codes is visible to other writers before they check again.
        lock_cm = event.lock() if needs_quota_lock else nullcontext()
        try:
            with scope(event=event), lock_cm, transaction.atomic():
                if missing and template is not None:
                    # Create the shortfall before claiming so the same transaction
                    # either allocates every needed code or rolls back entirely.
                    try:
                        created = create_batch_vouchers_from_template(
                            event,
                            template,
                            missing,
                            requestor=requestor,
                            valid_until=create_valid_until,
                        )
                    except ValidationError as exc:
                        logger.warning(
                            'Could not auto-create speaker vouchers for event %s (needed %s, available %s): %s',
                            event.slug,
                            result['needed'],
                            result['available'],
                            exc,
                        )
                        if not allow_partial:
                            raise _InsufficientVouchers() from None
                    else:
                        result['created'] = len(created)
                        result['available'] = settings.batch_remaining_count()
                elif missing and not allow_partial:
                    raise _InsufficientVouchers()

                for profile in new_recipients:
                    if SpeakerVoucher.objects.filter(speaker_profile=profile).exists():
                        existing = SpeakerVoucher.objects.select_related('voucher').get(speaker_profile=profile)
                        if existing.status == SpeakerVoucherStatus.CLAIMED or existing.voucher.redeemed > 0:
                            continue
                        if existing.status == SpeakerVoucherStatus.SENDING:
                            continue
                        if assignment_needs_replacement(existing):
                            needs_replacement.append((profile, existing))
                        else:
                            retry_or_resend.append((profile, existing))
                        continue
                    voucher = _claim_next_voucher(settings)
                    if voucher is None:
                        if not allow_partial:
                            raise _InsufficientVouchers()
                        break
                    try:
                        # Nested atomic() creates a savepoint so IntegrityError does not
                        # abort the outer allocation transaction on PostgreSQL.
                        with transaction.atomic():
                            speaker_voucher = SpeakerVoucher.objects.create(
                                event=event,
                                speaker_profile=profile,
                                voucher=voucher,
                                status=SpeakerVoucherStatus.NOT_SENT,
                                sent_at=None,
                            )
                    except IntegrityError:
                        # Concurrent request won the race for this speaker or voucher.
                        existing = (
                            SpeakerVoucher.objects.filter(speaker_profile=profile).select_related('voucher').first()
                        )
                        if existing and existing.status not in (
                            SpeakerVoucherStatus.CLAIMED,
                            SpeakerVoucherStatus.SENDING,
                        ):
                            if assignment_needs_replacement(existing):
                                needs_replacement.append((profile, existing))
                            else:
                                retry_or_resend.append((profile, existing))
                        continue
                    newly_allocated.append((profile, speaker_voucher))

                for profile, assignment in list(needs_replacement):
                    voucher = _claim_next_voucher(settings)
                    if voucher is None:
                        if not allow_partial:
                            raise _InsufficientVouchers()
                        result['skipped_unusable'] += 1
                        continue
                    assignment.voucher = voucher
                    assignment.status = SpeakerVoucherStatus.NOT_SENT
                    assignment.sent_at = None
                    assignment.save(update_fields=['voucher', 'status', 'sent_at'])
                    newly_allocated.append((profile, assignment))
        except _InsufficientVouchers:
            result['aborted_insufficient'] = True
            # Creation ran in the same transaction; a rollback means nothing was kept.
            result['created'] = 0
            result['available'] = settings.batch_remaining_count()
            return result

    pending_sends = newly_allocated + retry_or_resend
    with preloaded_speaker_names(speaker_names_for(event, (profile.user_id for profile, _assignment in pending_sends))):
        for profile, assignment in pending_sends:
            claimed = _claim_assignment_for_send(assignment)
            if claimed is None:
                continue
            locked, was_already_sent = claimed
            previous_sent_at = locked.sent_at
            restore_status = SpeakerVoucherStatus.SENT if was_already_sent else SpeakerVoucherStatus.NOT_SENT
            mail = _send_voucher_email(event, profile, locked.voucher, requestor=requestor)
            if mail is None:
                _release_send_claim(
                    locked,
                    restore_status=restore_status,
                    sent_at=previous_sent_at if was_already_sent else None,
                )
                continue
            locked.status = SpeakerVoucherStatus.SENT
            locked.sent_at = now()
            locked.save(update_fields=['status', 'sent_at'])
            action = 'eventyay.speaker.voucher.resent' if was_already_sent else 'eventyay.speaker.voucher.sent'
            locked.log_action(
                action,
                person=requestor,
                orga=True,
                data={
                    'voucher_code': locked.voucher.code,
                    'speaker_user_id': profile.user.pk if profile.user else None,
                },
            )
            if was_already_sent:
                result['resent'] += 1
            else:
                result['sent'] += 1

    return result


class _InsufficientVouchers(Exception):
    """Internal signal to roll back a partial voucher allocation transaction."""


def cancel_speaker_voucher(speaker_voucher: SpeakerVoucher, *, requestor=None) -> None:
    """Expire the linked voucher so it cannot be redeemed; keep the assignment for audit.

    Raises ``ValueError('claimed')`` when the voucher was already redeemed.
    Raises ``ValueError('already_expired')`` when the voucher is already past its
    validity window (nothing to cancel).
    """
    outcome = 'cancelled'
    with transaction.atomic():
        # Voucher rows are organizer-scoped; lock them the same way allocation does.
        with scopes_disabled():
            voucher = Voucher.objects.select_for_update().get(pk=speaker_voucher.voucher_id)
        speaker_voucher.voucher = voucher
        if speaker_voucher.status == SpeakerVoucherStatus.CLAIMED or voucher.redeemed > 0:
            if speaker_voucher.status != SpeakerVoucherStatus.CLAIMED and voucher.redeemed > 0:
                speaker_voucher.status = SpeakerVoucherStatus.CLAIMED
                speaker_voucher.save(update_fields=['status'])
            outcome = 'claimed'
        elif assignment_needs_replacement(speaker_voucher):
            outcome = 'already_expired'
        else:
            # Expire strictly in the past so shop filters (`valid_until__gte=now()`) and
            # assignment_needs_replacement agree immediately.
            voucher.valid_until = now() - timedelta(seconds=1)
            with scopes_disabled():
                voucher.save(update_fields=['valid_until'])
            speaker_user = speaker_voucher.speaker_profile.user if speaker_voucher.speaker_profile else None
            speaker_voucher.log_action(
                'eventyay.speaker.voucher.cancelled',
                person=requestor,
                orga=True,
                data={
                    'voucher_code': voucher.code,
                    'speaker_user_id': speaker_user.pk if speaker_user else None,
                },
            )
    # Raise after the atomic block so claim sync commits instead of rolling back.
    if outcome == 'claimed':
        raise ValueError('claimed')
    if outcome == 'already_expired':
        raise ValueError('already_expired')


def speaker_voucher_needs_new_code(profile: SpeakerProfile) -> bool:
    """True when a send would consume a new unused code from the configured batch."""
    try:
        assignment = profile.voucher_assignment
    except SpeakerVoucher.DoesNotExist:
        return True
    return assignment_needs_replacement(assignment)


def speaker_voucher_row_state(profile: SpeakerProfile) -> str:
    """Return the Speakers-list voucher display state for a profile.

    One of: ``dash``, ``not_sent``, ``sending``, ``sent``, ``claimed``, ``withdrawn``, ``cancelled``.

    Uses already-loaded ``voucher_assignment`` / ``voucher`` fields (via
    ``select_related``) so the Speakers list stays O(1) queries per page.
    Claim sync to the database happens in action paths, not on every list render.
    """
    try:
        assignment = profile.voucher_assignment
    except SpeakerVoucher.DoesNotExist:
        assignment = None
    confirmed_count = getattr(profile, 'confirmed_submission_count', None)
    if confirmed_count is None:
        confirmed_count = profile.user.submissions.filter(event=profile.event, state=SubmissionStates.CONFIRMED).count()

    if assignment is not None:
        voucher = assignment.voucher
        if assignment.status == SpeakerVoucherStatus.CLAIMED or (voucher.redeemed or 0) > 0:
            return 'claimed'
        if assignment_needs_replacement(assignment):
            # Expired/cancelled code: confirmed speakers can receive a replacement.
            return 'not_sent' if confirmed_count else 'cancelled'
        if assignment.status == SpeakerVoucherStatus.SENDING:
            return 'sending' if confirmed_count else 'withdrawn'
        if assignment.status == SpeakerVoucherStatus.NOT_SENT:
            return 'not_sent' if confirmed_count else 'withdrawn'
        if confirmed_count:
            return 'sent'
        return 'withdrawn'

    if confirmed_count:
        return 'not_sent'
    return 'dash'


@app.task(base=EventTask, max_retries=0, ignore_result=True)
def send_speaker_vouchers_task(event, settings_pk, profile_pks, user_pk=None):
    """Background Celery task: allocate voucher codes and email speakers.

    Called after the HTTP request has already returned.  Runs the same
    ``allocate_and_send_vouchers`` logic but inside a worker so the
    organiser does not wait for SMTP delivery.

    Args:
        event: ``Event`` instance resolved by :class:`EventTask`.
        settings_pk: Primary key of the ``SpeakerVoucherSettings`` row.
        profile_pks: List of ``SpeakerProfile`` primary keys to process.
        user_pk: Optional primary key of the ``User`` who initiated the send.
    """
    from django_scopes import scope  # local import to avoid circular deps at module level

    with scope(event=event):
        try:
            settings_obj = SpeakerVoucherSettings.objects.get(pk=settings_pk)
        except SpeakerVoucherSettings.DoesNotExist:
            logger.warning(
                'send_speaker_vouchers_task: SpeakerVoucherSettings %s not found, skipping.',
                settings_pk,
            )
            return

        profiles = list(SpeakerProfile.objects.filter(pk__in=profile_pks).select_related('user'))
        if not profiles:
            logger.info('send_speaker_vouchers_task: no profiles to process, skipping.')
            return

        requestor = None
        if user_pk:
            try:
                requestor = User.objects.get(pk=user_pk)
            except User.DoesNotExist:
                requestor = None

        result = allocate_and_send_vouchers(event, settings_obj, profiles, requestor=requestor)

    if result['aborted_insufficient']:
        logger.warning(
            'send_speaker_vouchers_task: insufficient vouchers for event %s — needed %s, available %s.',
            event.slug,
            result['needed'],
            result['available'],
        )
    else:
        logger.info(
            'send_speaker_vouchers_task: event %s — sent=%s resent=%s created=%s '
            'skipped_claimed=%s skipped_no_email=%s skipped_ineligible=%s.',
            event.slug,
            result['sent'],
            result['resent'],
            result['created'],
            result['skipped_claimed'],
            result['skipped_no_email'],
            result['skipped_ineligible'],
        )
