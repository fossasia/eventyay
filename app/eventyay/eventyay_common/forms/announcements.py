from django import forms
from django.utils.translation import gettext_lazy as _

from eventyay.base.models import Announcement


class AnnouncementForm(forms.ModelForm):
    show_until = forms.DateTimeField(
        label=_('Show until'),
        required=False,
        widget=forms.DateTimeInput(attrs={'type': 'datetime-local'}, format='%Y-%m-%dT%H:%M'),
    )

    class Meta:
        model = Announcement
        fields = ('text', 'show_until')
