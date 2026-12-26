import datetime as dt

from django import forms
from django.utils.timezone import is_aware, localtime
from django.utils.translation import gettext_lazy as _

from eventyay.base.models.announcement import Announcement


SHOW_UNTIL_FORMAT = '%Y-%m-%dT%H:%M'


def event_wall_time(value):
    """Naive event-local time of a stored instant, for display.

    Near the ends of the datetime range the local time can fall outside the years Python
    supports. Show the stored UTC time then, so the page still renders.
    """
    if not isinstance(value, dt.datetime) or not is_aware(value):
        return value
    try:
        return localtime(value).replace(tzinfo=None)
    except OverflowError:
        return value.replace(tzinfo=None)


def utc_offset_minutes(value):
    """Event UTC offset at a stored instant, or '' if there is none to give."""
    if isinstance(value, dt.datetime) and is_aware(value):
        try:
            return int(localtime(value).utcoffset().total_seconds() // 60)
        except OverflowError:
            pass
    return ''


class ShowUntilField(forms.DateTimeField):
    """Event-local date and time, with an optional UTC offset from the quick buttons.

    A wall time in the hour that repeats when clocks go back is ambiguous, and Django rejects
    it. The quick buttons know which instant they computed and send its offset along, so that
    value can be saved. Without an offset, or with one that does not match the event timezone,
    the usual Django handling applies.
    """

    offset_minutes = None

    def prepare_value(self, value):
        return event_wall_time(value)

    def to_python(self, value):
        if self.offset_minutes is not None and isinstance(value, str) and value.strip():
            try:
                naive = dt.datetime.strptime(value.strip(), SHOW_UNTIL_FORMAT)
            except ValueError:
                naive = None
            if naive is not None:
                aware = naive.replace(tzinfo=dt.timezone(dt.timedelta(minutes=self.offset_minutes)))
                try:
                    matches = localtime(aware).replace(tzinfo=None) == naive
                except OverflowError:
                    # Dates at the very end of the range; leave them to the standard validation.
                    matches = False
                if matches:
                    return aware
        return super().to_python(value)


class AnnouncementForm(forms.ModelForm):
    class Meta:
        model = Announcement
        fields = ['text', 'show_until']
        field_classes = {
            'show_until': ShowUntilField,
        }
        widgets = {
            'text': forms.Textarea(attrs={'rows': 8}),
            'show_until': forms.DateTimeInput(attrs={'type': 'datetime-local'}, format=SHOW_UNTIL_FORMAT),
        }
        labels = {
            'text': _('Text'),
            'show_until': _('Show Until'),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['show_until'].required = False
        self.fields['show_until'].input_formats = [SHOW_UNTIL_FORMAT]
        self.fields['show_until'].offset_minutes = self.show_until_offset()
        if self.instance.pk and self.instance.state != Announcement.States.DRAFT:
            for field in self.fields.values():
                field.disabled = True

    def show_until_offset_value(self):
        """Value for the hidden offset input, so a saved or posted instant survives a re-save."""
        if self.is_bound:
            return self.data.get('show_until_offset', '')
        return utc_offset_minutes(self.initial.get('show_until') or self.instance.show_until)

    def clean_show_until(self):
        """Keep an existing instant when the field was not touched.

        The input shows whole minutes only, so saving a text change, or creating a clone
        without editing the expiry, would otherwise drop the seconds. A clone has no stored
        row yet; the create view passes the source expiry as initial data.
        """
        stored = self.instance.show_until or self.initial.get('show_until')
        if (
            stored
            and self.data.get('show_until') == event_wall_time(stored).strftime(SHOW_UNTIL_FORMAT)
            and self.data.get('show_until_offset', '') == str(utc_offset_minutes(stored))
        ):
            return stored
        return self.cleaned_data['show_until']

    def show_until_offset(self):
        """UTC offset in minutes that the quick buttons sent with show_until, if any."""
        try:
            minutes = int(self.data.get('show_until_offset', ''))
        except (TypeError, ValueError):
            return None
        return minutes if -16 * 60 <= minutes <= 16 * 60 else None
