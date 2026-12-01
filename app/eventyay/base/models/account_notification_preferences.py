from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.utils.translation import gettext_lazy as _


class AccountNotificationPreferences(models.Model):
    """Desktop notification preferences for a canonical platform account."""

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='desktop_notification_preferences',
        verbose_name=_('User'),
    )
    desktop_notifications_enabled = models.BooleanField(null=True, blank=True, default=None)
    notification_sounds_enabled = models.BooleanField(null=True, blank=True, default=None)
    updated_at = models.DateTimeField(auto_now=True)

    def clean(self):
        super().clean()
        if self.user_id and self.user.event_id is not None:
            raise ValidationError({'user': _('Preferences must belong to a platform account.')})

    def save(self, *args, **kwargs):
        self.clean()
        return super().save(*args, **kwargs)

    def __str__(self):
        return str(self.user)
