from allauth.account.models import EmailAddress
from django.db import IntegrityError, connection
from django.utils.translation import gettext_lazy as _
from psycopg.errors import UniqueViolation

from eventyay.base.models import User


EMAIL_UNAVAILABLE = _('This email address is unavailable.')


def is_email_claimed_elsewhere(email: str, user_id: int | None) -> bool:
    """Sign-in addresses are reserved immediately, additional addresses only after verification."""
    return (
        User.objects.filter(email__iexact=email).exclude(pk=user_id).exists()
        or EmailAddress.objects.filter(email__iexact=email, verified=True).exclude(user_id=user_id).exists()
    )


def lock_email(email: str) -> None:
    """Inside an atomic block, lock the email first, then User and EmailAddress rows in that order."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended('eventyay:email:' || UPPER(%s), 0))",
            [email.strip()],
        )


def is_email_conflict_error(exc: IntegrityError) -> bool:
    cause = exc.__cause__
    return isinstance(cause, UniqueViolation) and cause.diag.constraint_name in (
        'base_user_email_key',
        'unique_verified_email',
    )
