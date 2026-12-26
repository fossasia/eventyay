from __future__ import annotations

import hashlib

from allauth.account.models import EmailAddress
from django.db import IntegrityError, connection, transaction
from django.db.models import Q

from eventyay.base.models import User


def normalize_email_claim(email: str | None) -> str:
    """Return a canonical lowercase representation for email ownership checks."""
    return (email or '').strip().lower()


def acquire_email_claim_lock(email: str | None) -> None:
    """Acquire a transaction-scoped PostgreSQL advisory lock for ``email``."""
    normalized = normalize_email_claim(email)
    if not normalized or connection.vendor != 'postgresql':
        return
    if not connection.in_atomic_block:
        raise RuntimeError('acquire_email_claim_lock must be called inside transaction.atomic()')
    digest = hashlib.blake2b(
        f'eventyay:email-claim:{normalized}'.encode(),
        digest_size=8,
    ).digest()
    lock_key = int.from_bytes(digest, 'big', signed=True)
    with connection.cursor() as cursor:
        cursor.execute('SELECT pg_advisory_xact_lock(%s)', [lock_key])


def lock_user_nowait(user_id: int) -> User | None:
    """Acquire a non-blocking row lock for ``user_id`` inside a savepoint."""
    with transaction.atomic():
        return User.objects.select_for_update(nowait=True).only('pk').filter(pk=user_id).first()


def find_email_claim_owner(email: str | None) -> User | None:
    """Return the account owning ``email`` as primary or verified, if any."""
    normalized = normalize_email_claim(email)
    if not normalized:
        return None
    owner = User.objects.filter(email__iexact=normalized).first()
    if owner is not None:
        return owner
    address = (
        EmailAddress.objects.filter(email__iexact=normalized)
        .filter(Q(primary=True) | Q(verified=True))
        .select_related('user')
        .first()
    )
    return address.user if address is not None else None


def is_email_claimed_by_other_user(email: str | None, user_id: int | None) -> bool:
    """Return True if another account owns ``email`` as primary or verified."""
    normalized = normalize_email_claim(email)
    if not normalized:
        return False
    user_qs = User.objects.filter(email__iexact=normalized)
    email_qs = EmailAddress.objects.filter(email__iexact=normalized).filter(Q(primary=True) | Q(verified=True))
    if user_id is not None:
        user_qs = user_qs.exclude(pk=user_id)
        email_qs = email_qs.exclude(user_id=user_id)
    return user_qs.exists() or email_qs.exists()


def is_email_uniqueness_integrity_error(exc: IntegrityError) -> bool:
    """Return True if ``exc`` is from a cross-user email uniqueness constraint."""
    diag = getattr(exc.__cause__, 'diag', None)
    constraint_name = (getattr(diag, 'constraint_name', None) or '').lower()
    if constraint_name:
        return constraint_name == 'unique_verified_email' or constraint_name.startswith('base_user_email')
    message = str(exc).lower()
    return 'unique_verified_email' in message or 'base_user.email' in message or 'base_user_email' in message
