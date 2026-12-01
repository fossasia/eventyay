from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.utils import timezone

from eventyay.base.models import AccountNotificationPreferences, User


def validate_platform_account(user: User) -> None:
    if not user.is_authenticated or user.event_id is not None:
        raise PermissionDenied('Desktop preferences require an authenticated platform account.')


def get_account_notification_preferences(user: User) -> dict:
    validate_platform_account(user)
    preferences = AccountNotificationPreferences.objects.filter(user=user).first()
    enabled = preferences.desktop_notifications_enabled if preferences else None
    sounds_enabled = preferences.notification_sounds_enabled if preferences else None
    return {
        'available': True,
        'enabled': True if enabled is None else enabled,
        'play_sounds': False if sounds_enabled is None else sounds_enabled,
        'has_preferences': enabled is not None or sounds_enabled is not None,
        'updated_at': preferences.updated_at.isoformat() if preferences else None,
    }


@transaction.atomic
def save_account_notification_preferences(user: User, *, enabled: bool, play_sounds: bool) -> dict:
    validate_platform_account(user)
    preferences, _ = AccountNotificationPreferences.objects.get_or_create(user=user)
    AccountNotificationPreferences.objects.filter(pk=preferences.pk).update(
        desktop_notifications_enabled=enabled,
        notification_sounds_enabled=play_sounds,
        updated_at=timezone.now(),
    )
    return get_account_notification_preferences(user)


@transaction.atomic
def import_legacy_account_notification_preferences(
    user: User, *, enabled: bool, play_sounds: bool
) -> dict:
    validate_platform_account(user)
    preferences, _ = AccountNotificationPreferences.objects.get_or_create(user=user)
    imported = AccountNotificationPreferences.objects.filter(
        pk=preferences.pk,
        desktop_notifications_enabled__isnull=True,
        notification_sounds_enabled__isnull=True,
    ).update(
        desktop_notifications_enabled=enabled,
        notification_sounds_enabled=play_sounds,
        updated_at=timezone.now(),
    ) == 1
    return {
        'decision_confirmed': True,
        'imported': imported,
        'preferences': get_account_notification_preferences(user),
    }
