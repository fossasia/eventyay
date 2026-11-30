import secrets

from django import forms
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.validators import RegexValidator
from django.db.models import Q
from django.forms import inlineformset_factory
from django.urls import reverse_lazy
from django.utils.translation import gettext_lazy as _

from django_scopes import scope, scopes_disabled

from eventyay.api.serializers.stream_schedule import StreamScheduleSerializer
from eventyay.base.models import (
    BBBServer,
    JanusServer,
    JitsiServer,
    LoungeMeshServer,
    Organizer,
    Room,
    StreamSchedule,
    TurnServer,
)
from eventyay.base.models.event import (
    Event,
    FEATURE_FLAGS,
    EventPlannedUsage as PlannedUsage,
    default_feature_flags,
)
from eventyay.base.services.jitsi import normalize_server_url
from eventyay.base.services.loungemesh import validate_loungemesh_server_url
from eventyay.control.forms.widgets import Select2


class StreamingEventChoiceField(forms.ModelChoiceField):
    """Disambiguate selected events from organizers using the same event name."""

    def label_from_instance(self, obj):
        """Include the organizer slug in the selected event label."""
        return f'{obj.name} ({obj.organizer.slug})'


class VideoStreamingSelectionForm(forms.Form):
    """Select the event and optional stream managed by a platform administrator."""
    event = StreamingEventChoiceField(
        queryset=Event.objects.none(),
        required=False,
        empty_label=None,
        label=_('Event'),
        widget=Select2(attrs={
            'data-model-select2': 'event',
            'data-select2-url': reverse_lazy('control:events.typeahead'),
            'data-placeholder': _('Search events…'),
        }),
    )
    stream = forms.IntegerField(required=False, min_value=1, max_value=2**63 - 1, widget=forms.HiddenInput)

    def __init__(self, *args, **kwargs):
        """Validate any selected event while rendering only the selected option."""
        super().__init__(*args, **kwargs)
        event_id = None
        if self.is_bound and self.data:
            event_id = self.data.get('event')
        elif 'event' in self.initial:
            event_id = self.initial.get('event')

        if hasattr(event_id, 'pk'):
            event_id = event_id.pk

        with scopes_disabled():
            if event_id:
                try:
                    self.fields['event'].queryset = (
                        Event.objects.filter(pk=event_id).select_related('organizer')
                    )
                except (ValueError, TypeError):
                    self.fields['event'].queryset = Event.objects.none()
            else:
                self.fields['event'].queryset = Event.objects.none()
        self.fields['event'].widget.choices = self.fields['event'].choices


class VideoStreamScheduleForm(forms.ModelForm):
    """Configure streams with the same timing validation as the room API."""
    class Meta:
        model = StreamSchedule
        fields = ('room', 'title', 'url', 'stream_type', 'start_time', 'end_time', 'config')
        widgets = {
            'start_time': forms.DateTimeInput(
                format='%Y-%m-%dT%H:%M:%S', attrs={'type': 'datetime-local', 'step': '1'},
            ),
            'end_time': forms.DateTimeInput(
                format='%Y-%m-%dT%H:%M:%S', attrs={'type': 'datetime-local', 'step': '1'},
            ),
        }

    def __init__(self, *args, event, **kwargs):
        """Restrict room choices to the selected event and retain existing rooms."""
        super().__init__(*args, **kwargs)
        self.event = event
        available_rooms = Q(deleted=False)
        if self.instance.pk:
            available_rooms |= Q(pk=self.instance.room_id)
        with scope(event=event):
            self.fields['room'].queryset = Room.objects.filter(event=event).filter(available_rooms).order_by('pk')
        self.fields['room'].disabled = bool(self.instance.pk)

    def clean(self):
        """Validate stream timing and overlap through the existing API validator."""
        data = super().clean()
        if self.errors or not data.get('room'):
            return data
        serializer = StreamScheduleSerializer(
            instance=self.instance if self.instance.pk else None,
            data={key: value for key, value in data.items() if key != 'room'},
            context={'room': data['room']},
        )
        with scope(event=self.event):
            if not serializer.is_valid():
                for field, errors in serializer.errors.items():
                    self.add_error(field if field in self.fields else None, [str(error) for error in errors])
        return data

    def clean_config(self):
        """Require stream configuration to be a JSON object."""
        config = self.cleaned_data.get('config')
        if config in (None, ''):
            return {}
        if not isinstance(config, dict):
            raise ValidationError(_('Additional configuration must be a JSON object.'))
        return config

User = get_user_model()
SECRET_REDACTED = "*****"


class SecretKeyWidget(forms.TextInput):
    def __init__(self, attrs=None):
        if attrs is None:
            attrs = {}
        attrs.update(
            {
                "autocomplete": "new-password"  # see https://bugs.chromium.org/p/chromium/issues/detail?id=370363#c7
            }
        )
        super().__init__(attrs)

    def get_context(self, name, value, attrs):
        if value:
            value = value[:3] + SECRET_REDACTED
        return super().get_context(name, value, attrs)


class SecretKeyField(forms.CharField):
    widget = SecretKeyWidget

    def has_changed(self, initial, data):
        if data.endswith(SECRET_REDACTED):
            return False
        return super().has_changed(initial, data)

    def run_validators(self, value):
        if value.endswith(SECRET_REDACTED):
            return
        return super().run_validators(value)


class HasSecretsMixin:
    def save(self):
        for k in self.cleaned_data.keys():
            if (
                isinstance(self.fields.get(k), SecretKeyField)
                and self.cleaned_data.get(k).endswith(SECRET_REDACTED)
                and k in self.initial
            ):
                self.cleaned_data[k] = self.initial[k]
                setattr(self.instance, k, self.initial[k])
        return super().save()


class PasswordMixin:
    def clean(self):
        super().clean()
        if self.cleaned_data.get("password") != self.cleaned_data.get(
            "repeat_password"
        ):
            raise forms.ValidationError("Passwords do not match!")


class SignupForm(PasswordMixin, forms.ModelForm):
    password = forms.CharField(widget=forms.PasswordInput())
    repeat_password = forms.CharField(widget=forms.PasswordInput())

    def save(self):
        user = User.objects.create(
            email=self.cleaned_data.get("email"),

            is_staff=True,
        )
        user.set_password(self.cleaned_data.get("password"))
        user.save()
        return user

    class Meta:
        model = User
        fields = ("email", "password")


class ProfileForm(forms.ModelForm):
    password = forms.CharField(widget=forms.PasswordInput())
    new_password = forms.CharField(widget=forms.PasswordInput(), required=False)

    def clean_password(self):
        data = self.cleaned_data["password"]
        if not self.instance.check_password(data):
            raise forms.ValidationError("Wrong password!")
        return data

    def save(self, *args, **kwargs):
        instance = super().save(*args, **kwargs)
        if self.cleaned_data.get("new_password"):
            instance.set_password(self.cleaned_data["new_password"])
            instance.save()
        return instance

    class Meta:
        model = User
        fields = ("email", "password")


class EventForm(forms.ModelForm):
    feature_flags = forms.MultipleChoiceField(
        choices=[(a, a) for a in FEATURE_FLAGS],
        widget=forms.CheckboxSelectMultiple,
        required=False,
    )

    class Meta:
        model = Event
        fields = (
            "id",
            "domain",
            "locale",
            "timezone",
            "feature_flags",
            "external_auth_url",
        )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance and self.instance.pk and "id" in self.fields:
            self.fields["id"].disabled = True
        feature_flags = self.instance.feature_flags if self.instance else {}
        if isinstance(feature_flags, dict):
            selected = [
                feature for feature in FEATURE_FLAGS if feature_flags.get(feature)
            ]
        elif isinstance(feature_flags, list):
            selected = [
                feature for feature in FEATURE_FLAGS if feature in feature_flags
            ]
        else:
            selected = []
        self.initial["feature_flags"] = selected

    def clean_id(self):
        d = self.cleaned_data["id"]
        if not self.instance or not self.instance.pk:
            if Event.objects.filter(id__iexact=d).exists():
                raise ValidationError("ID is already in use")
        return d

    def clean_feature_flags(self):
        selected = set(self.cleaned_data["feature_flags"])
        current = self.instance.feature_flags if self.instance else {}
        if isinstance(current, dict):
            flags = dict(current)
        else:
            flags = default_feature_flags()
        for feature in FEATURE_FLAGS:
            if feature in selected:
                flags[feature] = True
            else:
                flags.pop(feature, None)
        return flags


class UserForm(forms.ModelForm):
    class Meta:
        model = User
        fields = (
            "email",
            "is_staff",
            "is_active",
            "is_superuser",
        )


class DateInput(forms.DateInput):
    input_type = "date"


class PlannedUsageForm(forms.ModelForm):
    class Meta:
        model = PlannedUsage
        fields = ("start", "end", "attendees", "notes")
        widgets = {
            "notes": forms.Textarea(attrs={"rows": "1", "placeholder": "Notes"}),
            "attendees": forms.NumberInput(
                attrs={"placeholder": "Number of attendees"}
            ),
            "start": DateInput(attrs={"placeholder": "Start date"}, format="%Y-%m-%d"),
            "end": DateInput(attrs={"placeholder": "End date"}, format="%Y-%m-%d"),
        }


PlannedUsageFormSet = inlineformset_factory(
    Event, PlannedUsage, PlannedUsageForm, can_delete=True, extra=0
)


class VideoServerScopeMixin:
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if "organizers" in self.fields:
            self.fields["organizers"].queryset = Organizer.objects.all().order_by("name")
            self.fields["organizers"].required = False
            self.fields["organizers"].widget.attrs.update({
                "class": "form-control select2-multi",
                "data-placeholder": _("Search and select organizers..."),
                "multiple": "multiple",
            })
            self.fields["organizers"].label = _("Organizers")
            self.fields["organizers"].help_text = _(
                "Optional: Restrict usage of this server to all events under selected organizers."
            )

        if "events" in self.fields:
            with scopes_disabled():
                self.fields["events"].queryset = Event.objects.all().order_by("name")
            self.fields["events"].required = False
            self.fields["events"].widget.attrs.update({
                "class": "form-control select2-multi",
                "data-placeholder": _("Search and select events..."),
                "multiple": "multiple",
            })
            self.fields["events"].label = _("Events")
            self.fields["events"].help_text = _(
                "Optional: Restrict usage of this server to specific events."
            )

        if "event_exclusive" in self.fields:
            with scopes_disabled():
                self.fields["event_exclusive"].queryset = Event.objects.all().order_by("name")
            self.fields["event_exclusive"].required = False
            self.fields["event_exclusive"].label = _("Legacy Exclusive Event")
            self.fields["event_exclusive"].help_text = _(
                "Optional legacy single-event constraint. Use 'Events' above for multiple events."
            )


class BBBServerForm(VideoServerScopeMixin, HasSecretsMixin, forms.ModelForm):
    class Meta:
        model = BBBServer
        fields = (
            "url",
            "active",
            "disable_ssl",
            "organizers",
            "events",
            "event_exclusive",
            "secret",
        )
        field_classes = {"secret": SecretKeyField}


class JanusServerForm(VideoServerScopeMixin, HasSecretsMixin, forms.ModelForm):
    class Meta:
        model = JanusServer
        fields = (
            "url",
            "active",
            "disable_ssl",
            "room_create_key",
            "organizers",
            "events",
            "event_exclusive",
        )
        field_classes = {"room_create_key": SecretKeyField}


class JitsiServerForm(VideoServerScopeMixin, HasSecretsMixin, forms.ModelForm):
    def clean_url(self):
        url_val = self.cleaned_data.get("url")
        disable_ssl = bool(
            self.cleaned_data.get("disable_ssl")
            or self.data.get("disable_ssl") in (True, "true", "True", "1", 1, "on")
        )
        normalized = normalize_server_url(url_val)
        if not normalized:
            raise ValidationError(_("Enter a valid Jitsi server URL."))
        if not disable_ssl and normalized["protocol"] != "https:":
            raise ValidationError(_("HTTPS is required unless 'Disable SSL enforcement' is checked."))
        return normalized["url"]

    class Meta:
        model = JitsiServer
        fields = (
            "url",
            "active",
            "disable_ssl",
            "app_id",
            "key_id",
            "app_secret",
            "organizers",
            "events",
            "event_exclusive",
        )
        field_classes = {"app_secret": SecretKeyField}


class TurnServerForm(VideoServerScopeMixin, HasSecretsMixin, forms.ModelForm):
    class Meta:
        model = TurnServer
        fields = (
            "active",
            "hostname",
            "disable_ssl",
            "auth_secret",
            "organizers",
            "events",
            "event_exclusive",
        )
        field_classes = {"auth_secret": SecretKeyField}


class LoungeMeshServerForm(VideoServerScopeMixin, HasSecretsMixin, forms.ModelForm):
    class Meta:
        model = LoungeMeshServer
        fields = (
            "url",
            "active",
            "api_secret",
            "organizers",
            "events",
            "event_exclusive",
        )
        field_classes = {
            "api_secret": SecretKeyField,
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["api_secret"].required = True
        self.fields["api_secret"].label = _("Eventyay Service Secret (EVENTYAY_SERVICE_SECRET)")
        self.fields["api_secret"].help_text = _(
            "Shared secret matching EVENTYAY_SERVICE_SECRET in the LoungeMesh server's .env file."
        )
        if not self.instance.pk and not self.initial.get("api_secret"):
            self.initial["api_secret"] = f"lms_sec_{secrets.token_urlsafe(24)}"

    def clean_url(self):
        url = self.cleaned_data.get("url")
        if url:
            url = url.strip().rstrip("/")
            valid, err = validate_loungemesh_server_url(url)
            if not valid:
                raise ValidationError(err)
        return url



class BBBMoveRoomForm(forms.Form):
    room = forms.ModelChoiceField(
        label=_('Room ID'), queryset=Room.objects.all(), widget=forms.TextInput
    )
    server = forms.ModelChoiceField(
        label=_('Target Server'),
        queryset=BBBServer.objects.filter(active=True).order_by("url"),
    )
