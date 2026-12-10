from django import forms
from django.utils.translation import gettext_lazy as _

from eventyay.base.models.announcement import Announcement
from eventyay.control.forms import SplitDateTimeField, SplitDateTimePickerWidget


class AnnouncementForm(forms.ModelForm):
    class Meta:
        model = Announcement
        fields = ['text', 'show_until']
        field_classes = {
            'show_until': SplitDateTimeField,
        }
        widgets = {
            'text': forms.Textarea(attrs={'rows': 4}),
            'show_until': SplitDateTimePickerWidget(),
        }
        labels = {
            'text': _('Text'),
            'show_until': _('Show until'),
        }
        help_texts = {
            'show_until': _('Leave empty to show the announcement until you archive it.'),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['show_until'].required = False
        if self.instance.pk and self.instance.state != Announcement.States.DRAFT:
            for field in self.fields.values():
                field.disabled = True
