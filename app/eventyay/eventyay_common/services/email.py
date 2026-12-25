from django.utils.translation import gettext_lazy as _

from eventyay.base.models import User


EMAIL_UNAVAILABLE = _('This email address is unavailable.')


def is_primary_email_elsewhere(email: str, user_id: int) -> bool:
    """The sign-in address belongs to its account even before allauth verifies it."""
    return User.objects.filter(email__iexact=email).exclude(pk=user_id).exists()
