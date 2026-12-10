from django import forms
from django.utils.translation import gettext_lazy as _

from eventyay.base.models.announcement import Announcement


class AnnouncementForm(forms.ModelForm):
    class Meta:
        model = Announcement
        fields = ['text', 'show_until']
        widgets = {
            'text': forms.Textarea(attrs={'rows': 8}),
            'show_until': forms.DateTimeInput(attrs={'type': 'datetime-local'}, format='%Y-%m-%dT%H:%M'),
        }
        labels = {
            'text': _('Text'),
            'show_until': _('Show Until'),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['show_until'].required = False
        self.fields['show_until'].input_formats = ['%Y-%m-%dT%H:%M']
        if self.instance.pk and self.instance.state != Announcement.States.DRAFT:
            for field in self.fields.values():
                field.disabled = True
