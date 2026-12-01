from django import forms
from django.utils.translation import gettext_lazy as _


class DesktopNotificationPreferencesForm(forms.Form):
    desktop_notifications_enabled = forms.BooleanField(
        required=False,
        label=_('Enable desktop notifications'),
    )
    notification_sounds_enabled = forms.BooleanField(
        required=False,
        label=_('Play a sound for notifications'),
    )
