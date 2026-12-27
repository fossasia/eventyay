import json
import logging
import os
from typing import NamedTuple

from django import forms
from django.conf import settings
from django.contrib.auth.hashers import check_password
from django.contrib.auth.password_validation import (
    password_validators_help_texts,
    validate_password,
)
from django.core.files.uploadedfile import SimpleUploadedFile, UploadedFile
from django.utils.crypto import constant_time_compare, salted_hmac
from django.utils.translation import gettext_lazy as _

from eventyay.base.models import User
from eventyay.base.public_profile import VISIBILITY_CHOICES, VISIBILITY_HELP_TEXTS
from eventyay.common.forms.widgets import RichTextWidget
from eventyay.common.image import validate_image
from eventyay.common.text.rich_text import is_empty_rich_text
from eventyay.consts import SizeKey
from eventyay.control.forms import SingleLanguageWidget
from eventyay.helpers.image_optimize import optimize_uploaded_image
from eventyay.helpers.timezone import format_timezone_name
from eventyay.timezones import common_timezones


SPEAKER_DEFAULT_FIELDS = ('default_job_title', 'default_organization', 'default_biography')
SPEAKER_SETTINGS_FIELDS = (*SPEAKER_DEFAULT_FIELDS, 'public_speaker_page')


class UserSettingsForm(forms.ModelForm):
    error_messages = {
        'pw_current': _('Please enter your current password if you want to change your password.'),
        'pw_current_wrong': _('The current password you entered was not correct.'),
        'pw_mismatch': _('Please enter the same password twice'),
        'rate_limit': _('For security reasons, please wait 5 minutes before you try again.'),
    }

    profile_picture = forms.ImageField(
        required=False,
        label=_('Profile picture'),
        validators=[validate_image],
        widget=forms.FileInput(attrs={'data-eventyay-file-wrapper': 'disabled'}),
        help_text=_(
            'We recommend uploading a square image at least 400px wide. '
            'Also used as your default speaker photo for new events.'
        ),
    )
    clear_profile_picture = forms.BooleanField(
        required=False,
        label=_('Remove profile picture'),
    )
    speaker_defaults_snapshot = forms.CharField(required=False, widget=forms.HiddenInput)
    old_pw = forms.CharField(
        max_length=255,
        required=False,
        label=_('Your current password'),
        widget=forms.PasswordInput(),
    )
    new_pw = forms.CharField(
        max_length=255,
        required=False,
        label=_('New password'),
        widget=forms.PasswordInput(),
    )
    new_pw_repeat = forms.CharField(
        max_length=255,
        required=False,
        label=_('Repeat new password'),
        widget=forms.PasswordInput(),
    )
    timezone = forms.ChoiceField(
        choices=((a, format_timezone_name(a)) for a in common_timezones),
        label=_('Default timezone'),
        help_text=_(
            'Only used for views that are not bound to an event. For all '
            'event views, the event timezone is used instead.'
        ),
    )

    class Meta:
        model = User
        fields = [
            'fullname',
            'wikimedia_username',
            'profile_picture',
            *SPEAKER_SETTINGS_FIELDS,
            'locale',
            'timezone',
            'email',
        ]
        widgets = {
            'locale': SingleLanguageWidget,
            'default_biography': RichTextWidget,
        }

    def __init__(self, *args, **kwargs):
        self.user = kwargs.pop('user')
        self.requires_password_reset = kwargs.pop('require_password_reset', False)
        super().__init__(*args, **kwargs)
        snapshot_values = [self.instance.pk, *(self.initial.get(field) or '' for field in SPEAKER_SETTINGS_FIELDS)]
        self.initial['speaker_defaults_snapshot'] = salted_hmac(
            'eventyay.account.speaker_defaults', json.dumps(snapshot_values), algorithm='sha256'
        ).hexdigest()
        if self.is_bound:
            for field in SPEAKER_DEFAULT_FIELDS:
                if self.add_prefix(field) not in self.data:
                    self.fields[field].disabled = True
        # Email addresses are managed via the dedicated email management page (allauth).
        # The account settings page does not submit an email field, so keep it read-only here.
        self.fields['email'].required = False
        self.fields['email'].disabled = True
        self.fields['wikimedia_username'].disabled = True
        for fname in ('locale', 'timezone'):
            if fname in self.fields:
                existing_classes = self.fields[fname].widget.attrs.get('class', '').split()
                if 'form-control' not in existing_classes:
                    existing_classes.append('form-control')
                self.fields[fname].widget.attrs.update(
                    {
                        'class': ' '.join(existing_classes),
                        'data-searchable-select': '',
                        'data-search-placeholder': _('Search'),
                        'data-empty-text': _('No results'),
                    }
                )
        if self.user.auth_backend != 'native':
            del self.fields['old_pw']
            del self.fields['new_pw']
            del self.fields['new_pw_repeat']
        elif self.requires_password_reset:
            for field in ('old_pw', 'new_pw', 'new_pw_repeat'):
                self.fields.pop(field, None)

    def clean_old_pw(self):
        old_pw = self.cleaned_data.get('old_pw')

        if old_pw and settings.HAS_REDIS:
            from django_redis import get_redis_connection

            rc = get_redis_connection('redis')
            cnt = rc.incr('pretix_pwchange_%s' % self.user.pk)
            rc.expire('pretix_pwchange_%s' % self.user.pk, 300)
            if cnt > 10:
                raise forms.ValidationError(
                    self.error_messages['rate_limit'],
                    code='rate_limit',
                )

        if old_pw and not check_password(old_pw, self.user.password):
            raise forms.ValidationError(
                self.error_messages['pw_current_wrong'],
                code='pw_current_wrong',
            )

        return old_pw

    def clean_email(self):
        return self.instance.email

    def clean_default_biography(self):
        value = self.cleaned_data.get('default_biography')
        if is_empty_rich_text(value):
            return ''
        return value

    def clean_new_pw(self):
        password1 = self.cleaned_data.get('new_pw', '')
        if password1 and validate_password(password1, user=self.user) is not None:
            raise forms.ValidationError(_(password_validators_help_texts()), code='pw_invalid')
        return password1

    def clean_new_pw_repeat(self):
        password1 = self.cleaned_data.get('new_pw')
        password2 = self.cleaned_data.get('new_pw_repeat')
        if password1 and password1 != password2:
            raise forms.ValidationError(self.error_messages['pw_mismatch'], code='pw_mismatch')

    def clean_profile_picture(self):
        pic = self.cleaned_data.get('profile_picture')
        if pic and isinstance(pic, UploadedFile):
            try:
                crop_x = float(self.data.get('profile_picture_crop_x', ''))
                crop_y = float(self.data.get('profile_picture_crop_y', ''))
                crop_w = float(self.data.get('profile_picture_crop_w', ''))
                crop_h = float(self.data.get('profile_picture_crop_h', ''))
                if not all(-float('inf') < value < float('inf') for value in (crop_x, crop_y, crop_w, crop_h)):
                    raise ValueError('Invalid crop coordinates')
                if abs(crop_w - crop_h) > 1:
                    raise forms.ValidationError(_('Crop dimensions must be square'))
                crop_x = int(crop_x)
                crop_y = int(crop_y)
                crop_w = round(crop_w)
                crop_h = round(crop_h)
                if crop_w <= 0 or crop_h <= 0:
                    raise ValueError('Invalid crop dimensions')
                # Force a perfect square for the final crop box
                crop_h = crop_w
                crop_box = (crop_x, crop_y, crop_x + crop_w, crop_y + crop_h)
            except (ValueError, TypeError, OverflowError):
                crop_box = None

            try:
                result = optimize_uploaded_image(pic, 'profile_picture', crop_box)
                base_name = os.path.splitext(pic.name)[0]
                pic = SimpleUploadedFile(
                    f"{base_name}.{result.optimized_ext}",
                    result.optimized.read(),
                    content_type=f"image/{result.optimized_ext}"
                )
            except OSError:
                logging.getLogger(__name__).exception("Failed to process profile picture")
                raise forms.ValidationError(_('Failed to process image.'))
        return pic

    def clean(self):
        cleaned_data = super().clean()
        if set(SPEAKER_SETTINGS_FIELDS).intersection(self.changed_data) and not constant_time_compare(
            cleaned_data.get('speaker_defaults_snapshot', ''), self.initial['speaker_defaults_snapshot']
        ):
            # A retry from the error page should use the current saved values.
            data = self.data.copy()
            for field in (*SPEAKER_SETTINGS_FIELDS, 'speaker_defaults_snapshot'):
                data[self.add_prefix(field)] = self.initial.get(field) or ''
            self.data = data
            raise forms.ValidationError(
                _('Your speaker defaults changed while this form was open. Review them and try again.')
            )

        has_new_profile_picture_upload = bool(self.files and self.files.get('profile_picture'))
        if cleaned_data.get('clear_profile_picture') and has_new_profile_picture_upload:
            raise forms.ValidationError(
                _('Cannot upload a new profile picture and remove the existing one at the same time.')
            )

        if cleaned_data.get('clear_profile_picture'):
            cleaned_data['profile_picture'] = None

        password1 = cleaned_data.get('new_pw')
        old_pw = cleaned_data.get('old_pw')

        # A wrong current password already has its own error on the field, so only
        # ask for it when it was left empty, and show that next to the field too.
        if not self.requires_password_reset and password1 and not old_pw and not self.has_error('old_pw'):
            self.add_error('old_pw', forms.ValidationError(self.error_messages['pw_current'], code='pw_current'))

        # The form is bound to the logged-in user, so only change the password once it is valid.
        if password1 and not self.errors:
            self.instance.set_password(password1)

        return cleaned_data


class ProcessedAvatar(NamedTuple):
    content: bytes
    ext: str


class PublicProfileSettingsForm(forms.Form):
    AVATAR_EXTENSIONS = ('png', 'jpg', 'jpeg', 'webp', 'gif')

    display_name = forms.CharField(label=_('Display name'), max_length=200)
    avatar = forms.ImageField(
        required=False,
        label=_('Profile photo'),
        validators=[validate_image],
        widget=forms.FileInput(
            attrs={
                'accept': 'image/png,image/jpeg,image/webp,image/gif',
                'data-eventyay-file-wrapper': 'disabled',
            }
        ),
        help_text=_(
            'Shown next to your name in video, chat and attendee lists. '
            'Your speaker photo is managed separately.'
        ),
    )
    use_default_avatar = forms.BooleanField(
        required=False,
        label=_('Use the default profile icon instead of a photo'),
    )
    visibility = forms.ChoiceField(
        label=_('Profile visibility'),
        choices=VISIBILITY_CHOICES,
        widget=forms.RadioSelect,
    )

    def __init__(self, *args, user=None, **kwargs):
        self.user = user
        super().__init__(*args, **kwargs)
        if user is not None and not self.is_bound:
            # Local import: services.user imports models that import this form module.
            from eventyay.base.services.user import account_public_profile_defaults

            name, visibility = account_public_profile_defaults(user)
            self.fields['display_name'].initial = name
            self.fields['visibility'].initial = visibility

    def visibility_options(self):
        """Radio options with the help text shown under each choice."""
        selected = self['visibility'].value()
        return [
            {
                'value': value,
                'label': label,
                'help_text': VISIBILITY_HELP_TEXTS[value],
                'checked': value == selected,
                'id': f'id_visibility_{index}',
            }
            for index, (value, label) in enumerate(VISIBILITY_CHOICES)
        ]

    def clean_avatar(self):
        upload = self.cleaned_data.get('avatar')
        if not upload or not isinstance(upload, UploadedFile):
            return None
        ext = os.path.splitext(upload.name or '')[1].lstrip('.').lower()
        if ext not in self.AVATAR_EXTENSIONS:
            raise forms.ValidationError(_('Please upload a PNG, JPEG, WebP or GIF image.'))
        if upload.size > settings.MAX_SIZE_CONFIG[SizeKey.UPLOAD_SIZE_IMAGE]:
            raise forms.ValidationError(_('The uploaded image is too large.'))
        try:
            result = optimize_uploaded_image(upload, 'avatar')
        except (OSError, ValueError):
            logging.getLogger(__name__).exception('Failed to process public profile photo')
            raise forms.ValidationError(_('Failed to process image.'))
        if result.optimized_ext not in self.AVATAR_EXTENSIONS:
            raise forms.ValidationError(_('Please upload a PNG, JPEG, WebP or GIF image.'))
        return ProcessedAvatar(result.optimized.read(), result.optimized_ext)

    def clean(self):
        cleaned_data = super().clean()
        if cleaned_data.get('avatar') and cleaned_data.get('use_default_avatar'):
            raise forms.ValidationError(_('Upload a photo or choose the default profile icon, not both.'))
        return cleaned_data


class User2FADeviceAddForm(forms.Form):
    name = forms.CharField(label=_('Device name'), max_length=64)
    devicetype = forms.ChoiceField(
        label=_('Device type'),
        widget=forms.RadioSelect,
        choices=(
            ('totp', _('Smartphone with the Authenticator application')),
            ('webauthn', _('WebAuthn-compatible hardware token (e.g. Yubikey)')),
        ),
    )
