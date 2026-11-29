from django import forms
from django.utils.translation import gettext_lazy as _
from django.utils.translation import ngettext_lazy

from eventyay.base.models import EventDataRetention


KEEP_TRASH_LABEL = ngettext_lazy(
    'Keep an encrypted copy in trash for %(days)d day',
    'Keep an encrypted copy in trash for %(days)d days',
    'days',
)


class EventRetentionForm(forms.ModelForm):
    enabled = forms.BooleanField(label=_('Automatically anonymize ticketing data'), required=False)
    days = forms.TypedChoiceField(label=_('Days to keep ticketing data after the event'), coerce=int)

    keep_trash = forms.BooleanField(
        required=False,
        help_text=_('Only a platform administrator can restore this copy before it expires.'),
    )

    class Meta:
        model = EventDataRetention
        fields = ('enabled', 'days', 'keep_trash')

    def __init__(self, *args, platform_settings, **kwargs):
        super().__init__(*args, **kwargs)
        if not platform_settings.ticketing_retention_allow_trash:
            self.fields.pop('keep_trash')
        else:
            self.fields['keep_trash'].label = KEEP_TRASH_LABEL % {
                'days': platform_settings.ticketing_retention_trash_days
            }
        periods = set(platform_settings.ticketing_retention_periods)
        if self.instance.pk:
            periods.add(self.instance.days)
        elif self.instance.days not in periods:
            self.initial['days'] = min(periods)
        self.fields['days'].choices = [(days, days) for days in sorted(periods)]


class PostponeRetentionForm(forms.Form):
    def __init__(self, *args, max_days: int | None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['days'] = forms.IntegerField(label=_('Additional days'), min_value=1, max_value=max_days)
