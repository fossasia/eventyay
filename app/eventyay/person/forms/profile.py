import datetime as dt
import json
import logging
from functools import partial

from django import forms
from django.contrib.auth.hashers import check_password
from django.core.exceptions import SuspiciousFileOperation, ValidationError
from django.db import DatabaseError, transaction
from django.db.models import Count, Q
from django.forms import Textarea
from django.forms.models import construct_instance
from django.utils.crypto import get_random_string
from django.utils.functional import cached_property
from django.utils.html import format_html
from django.utils.timezone import now
from django.utils.translation import gettext_lazy as _
from django_scopes import scope
from django_scopes.forms import SafeModelChoiceField, SafeModelMultipleChoiceField
from i18nfield.forms import I18nModelForm

from eventyay.base.models import Event, SpeakerProfile, TalkQuestion, TalkQuestionTarget, User
from eventyay.base.models.cfp import default_fields
from eventyay.base.models.information import SpeakerInformation
from eventyay.base.models.profile import (
    SPEAKER_PHOTO_FIELDS,
    copy_image_file,
    give_account_first_name,
    preserve_profile_display_names,
)
from eventyay.base.models.submission import SubmissionStates
from eventyay.base.services.email_claims import acquire_email_claim_lock, is_email_claimed_by_other_user
from eventyay.cfp.forms.cfp import CfPFormMixin
from eventyay.common.forms.fields import (
    NewPasswordConfirmationField,
    NewPasswordField,
    SizeFileField,
)
from eventyay.common.forms.mixins import (
    ConfiguredFieldOrderMixin,
    I18nHelpText,
    PublicContent,
    QuestionFieldsMixin,
    ReadOnlyFlag,
    RequestRequire,
    add_word_counter_attrs,
)
from eventyay.common.forms.renderers import InlineFormLabelRenderer, InlineFormRenderer
from eventyay.common.forms.widgets import (
    AvatarInput,
    EnhancedSelect,
    EnhancedSelectMultiple,
    RichTextWidget,
)
from eventyay.common.language import language
from eventyay.common.text.phrases import phrases
from eventyay.common.text.rich_text import is_empty_rich_text
from eventyay.person import photos
from eventyay.schedule.forms import AvailabilitiesFormMixin


AVATAR_LICENSE_TEXT_WORD_LIMIT = 3000
AVATAR_LICENSE_TEXT_VALIDATION_ERROR = _(
    'Please keep this field below %(word_limit)s words. Do not paste image files or encoded image data here.'
) % {'word_limit': AVATAR_LICENSE_TEXT_WORD_LIMIT}


class RequiredSpeakerPhotoCopyError(ValidationError):
    pass


def photo_file_available(photo) -> bool:
    try:
        return bool(photo) and photo.storage.exists(photo.name)
    except (OSError, SuspiciousFileOperation):
        logging.getLogger(__name__).exception('Could not check profile photo storage')
        return False


def get_email_address_error():
    return (
        _('There already exists an account for this email address.')
        + ' '
        + _('Please choose a different email address.')
    )


def validate_avatar_license_text(value):
    if not value:
        return value
    if value.lstrip().startswith('data:image/'):
        raise ValidationError(AVATAR_LICENSE_TEXT_VALIDATION_ERROR)
    words = value.split(maxsplit=AVATAR_LICENSE_TEXT_WORD_LIMIT + 1)
    if len(words) > AVATAR_LICENSE_TEXT_WORD_LIMIT:
        raise ValidationError(AVATAR_LICENSE_TEXT_VALIDATION_ERROR)
    return value


def is_default_cfp_text(value, default):
    """Recognize cached defaults without overwriting organiser custom text."""
    if not value or value is default:
        return True
    translations = getattr(value, 'data', None)
    if not isinstance(translations, dict):
        return False
    with language('en'):
        english = str(default)
    for locale, text in translations.items():
        with language(locale):
            if text and text not in (english, str(default)):
                return False
    return True


class SpeakerProfileForm(
    CfPFormMixin,
    ConfiguredFieldOrderMixin,
    QuestionFieldsMixin,
    AvailabilitiesFormMixin,
    ReadOnlyFlag,
    PublicContent,
    RequestRequire,
    forms.ModelForm,
):
    additional_speaker = forms.EmailField(
        label=_('Additional Speaker'),
        help_text=_(
            'If you have a co-speaker, please add their email address here, and we will invite them '
            'to create an account. If you have more than one co-speaker, you can add more speakers '
            'after finishing the proposal process.'
        ),
        required=False,
        widget=forms.EmailInput(attrs={'autocomplete': 'off'}),
    )
    photo_messages = {
        'unsupported': photos.UNSUPPORTED,
        'invalid': photos.INVALID_PHOTO,
        'too_large': photos.TOO_LARGE,
        'too_many_pixels': photos.TOO_MANY_PIXELS,
        'too_small': photos.TOO_SMALL,
        'animated': photos.ANIMATED,
    }
    USER_FIELDS = [
        'fullname',
        'email',
        'avatar',
        'avatar_source',
        'avatar_license',
    ]
    FIRST_TIME_EXCLUDE = ['email']
    # Form fields stored on this event's SpeakerProfile rather than on the account.
    PROFILE_FIELDS = {
        'fullname': 'display_name',
        'avatar': 'photo',
        'avatar_source': 'photo_source',
        'avatar_license': 'photo_license',
    }

    def __init__(self, *args, name=None, **kwargs):
        self.add_additional_speaker = kwargs.pop('add_additional_speaker', False)
        self.user = kwargs.pop('user', None)
        self.event = kwargs.pop('event', None)
        self.with_email = kwargs.pop('with_email', True)
        self.essential_only = kwargs.pop('essential_only', False)
        self.allow_save_as_default = kwargs.pop('allow_save_as_default', False)
        self.warning_messages = []
        self._pending_default_photo_rollback = None
        self.pending_event_photo_copy = None
        # Orga Speakers → Add speaker only. Never enable on public/CFP forms.
        self.allow_no_email = kwargs.pop('allow_no_email', False)
        if self.allow_no_email and self.user and self.user.email:
            self.allow_no_email = False
        self.ignore_first_time_exclude = kwargs.pop('ignore_first_time_exclude', False)
        kwargs['instance'] = None
        if self.user:
            kwargs['instance'] = self.user.event_profile(self.event)
        self.for_reviewers = kwargs.pop('for_reviewers', False)
        super().__init__(*args, **kwargs, event=self.event, limit_to_rooms=True)
        self.speaker = self.user
        read_only = kwargs.get('read_only', False)
        initial = kwargs.get('initial', {})
        initial['name'] = name

        if not self.add_additional_speaker and 'additional_speaker' in self.fields:
            self.fields.pop('additional_speaker')
        if 'additional_speaker' in self.fields:
            self._update_cfp_texts('additional_speaker')

        if self.user:
            initial.update({field: self.get_stored_value(field) for field in self.user_fields})
        for field in self.user_fields:
            model_field = User._meta.get_field(field)
            field_class = self.Meta.field_classes.get(field, model_field.formfield)
            field_kwargs = {
                'initial': initial.get(field),
                'disabled': read_only,
                'help_text': model_field.help_text,
            }
            if field in self.Meta.labels:
                field_kwargs['label'] = model_field.verbose_name
            self.fields[field] = field_class(**field_kwargs)
            custom_widget_class = self.Meta.widgets.get(field)
            if custom_widget_class:
                old_widget = self.fields[field].widget
                new_widget = custom_widget_class()
                # Preserve selected attributes (such as data-maxsize, data-sizewarning, accept)
                # that may have been set on the original widget, without overriding
                # attributes defined by the new custom widget.
                for attr_name in ('data-maxsize', 'data-sizewarning', 'accept'):
                    if attr_name in old_widget.attrs and attr_name not in new_widget.attrs:
                        new_widget.attrs[attr_name] = old_widget.attrs[attr_name]
                self.fields[field].widget = new_widget
            self._update_cfp_texts(field)
            # Resolve cached CfP defaults before applying speaker-specific wording.
            if field in self.Meta.labels and is_default_cfp_text(self.fields[field].label, model_field.verbose_name):
                self.fields[field].label = self.Meta.labels[field]
            if field in self.Meta.help_texts:
                stored_help = (self.field_configuration or {}).get(field, {}).get('help_text')
                if is_default_cfp_text(stored_help, model_field.help_text):
                    self.fields[field].help_text = self.Meta.help_texts[field]
                    self.fields[field].original_help_text = self.Meta.help_texts[field]

        field_names = list(self.fields)
        if 'fullname' in field_names:
            field_names.remove('fullname')
            self.order_fields(['fullname'] + field_names)

        for field_name in ('fullname', 'email'):
            if field_name in self.fields:
                is_req = not self.not_strict
                # Only honour no_email when the orga create form explicitly enables it.
                # Never trust a bare POST flag on public/CFP forms.
                if (
                    field_name == 'email'
                    and self.allow_no_email
                    and self.is_bound
                    and self.data.get(self.add_prefix('no_email'))
                ):
                    is_req = False
                self.fields[field_name].required = is_req
                if hasattr(self.fields[field_name].widget, 'is_required'):
                    self.fields[field_name].widget.is_required = is_req

        cfp_defaults = default_fields()
        _cfp = getattr(self.event, 'cfp', None) if hasattr(self.event, 'cfp') else None
        count_length_in = (_cfp.settings.get('count_length_in', 'chars') if _cfp else 'chars')
        for key in ('avatar_source', 'avatar_license', 'additional_speaker'):
            if key not in self.fields:
                continue
            default_config = cfp_defaults.get(key, {})
            config = (_cfp.fields.get(key, default_config) if _cfp else default_config)
            visibility = config.get('visibility', default_config.get('visibility', 'optional'))
            if visibility == 'do_not_ask':
                self.fields.pop(key, None)
                continue
            field = self.fields[key]
            field.required = visibility == 'required'
            if hasattr(field.widget, 'is_required'):
                field.widget.is_required = field.required
            min_value = config.get('min_length')
            max_value = config.get('max_length')
            if min_value or max_value:
                add_word_counter_attrs(field.widget, min_value, max_value, count_in=count_length_in)
                field.validators.append(
                    partial(
                        self.validate_field_length,
                        min_length=min_value,
                        max_length=max_value,
                        count_in=count_length_in,
                        required=field.required,
                    )
                )
                field.original_help_text = getattr(field, 'original_help_text', field.help_text)
                field.added_help_text = self.get_help_text('', min_value, max_value, count_length_in)
                # The model's help_text is a lazy translation, which str.join() rejects.
                field.help_text = ' '.join(
                    str(part) for part in (field.original_help_text, field.added_help_text) if part
                )

        if not (_cfp and _cfp.request_avatar):
            self.fields.pop('avatar', None)
            self.fields.pop('avatar_source', None)
            self.fields.pop('avatar_license', None)
        else:
            if 'avatar' in self.fields:
                self.fields['avatar'].required = False
                self.fields['avatar'].widget.is_required = _cfp.require_avatar and not self.not_strict
                self.fields['avatar'].widget.attrs['accept'] = 'image/jpeg,image/png,image/webp'
                if self.fields['avatar'].help_text != photos.PHOTO_HELP:
                    self.fields['avatar'].help_text = format_html(
                        '{} {}', self.fields['avatar'].help_text, photos.PHOTO_HELP
                    )

        self.inject_questions_into_fields(
            target=TalkQuestionTarget.SPEAKER,
            event=self.event,
            speaker=self.user,
            readonly=read_only,
            for_reviewers=self.for_reviewers,
        )

        if _cfp and _cfp.request_social_links:
            self.fields['social_links'] = forms.CharField(
                required=False,
                widget=forms.HiddenInput(),
            )

        # Reorder fields based on configuration
        self.order_fields_by_config('speaker')

        if self.allow_save_as_default and not read_only:
            if 'avatar' in self.fields and self.user:
                self.fields['use_default_profile_photo'] = forms.BooleanField(
                    label=_('Use default profile photo'),
                    help_text=_('Copy your account photo to this event when you save.'),
                    required=False,
                    widget=forms.CheckboxInput(attrs={'class': 'form-check-input'}),
                )
                if self.default_photo_selected:
                    self.files = self.files.copy()
                    self.files.pop(self.add_prefix('avatar'), None)
                    self.data = self.data.copy()
                    self.data.pop(self.fields['avatar'].widget.clear_checkbox_name(self.add_prefix('avatar')), None)
                    for field in ('avatar_source', 'avatar_license'):
                        if field in self.fields and not self.fields[field].required:
                            self.data.pop(self.add_prefix(field), None)
            self.fields['save_as_default'] = forms.BooleanField(
                label=_('Save these as my default profile'),
                help_text=_(
                    'Updates your account defaults for future events. '
                    'Existing event profiles are not changed.'
                ),
                required=False,
                initial=False,
            )

        # Orga Speakers create only: keep this off public/CFP forms that iterate `{% for field in form %}`.
        if self.allow_no_email and 'email' in self.fields:
            self.fields['no_email'] = forms.BooleanField(
                label=_('This speaker does not require an email'),
                help_text=_('No account or invitation email will be created for this speaker.'),
                required=False,
            )
            field_order = list(self.fields.keys())
            field_order.remove('no_email')
            field_order.insert(field_order.index('email') + 1, 'no_email')
            self.order_fields(field_order)

        if self.is_bound and not self.is_valid() and 'availabilities' in self.errors:
            # Replace self.data with a version that uses initial["availabilities"]
            # in order to have event and timezone data available
            data = self.data.copy()
            data['availabilities'] = initial.get('availabilities', [])
            self.data = data

    def get_stored_value(self, field):
        """Current value of a form field, read from this event's profile when it has one."""
        profile_field = self.PROFILE_FIELDS.get(field)
        if profile_field and self.instance.pk:
            if self.instance.removed_at:
                return None if field == 'avatar' else ''
            value = getattr(self.instance, profile_field)
            if field == 'avatar':
                return value if self.instance.has_own_photo else None
            if field == 'fullname' and not value:
                return self.user.fullname
            return value
        if field == 'avatar':
            return self.user.default_speaker_photo
        return getattr(self.user, field)

    @property
    def avatar_preview_url(self):
        """URL of the photo shown next to the upload field."""
        if not self.user:
            return ''
        if self.instance.pk:
            return self.instance.get_photo_url()
        return self.user.default_speaker_photo_url

    @property
    def default_photo_selected(self):
        field = self.fields.get('use_default_profile_photo')
        return bool(
            field and self.is_bound and field.to_python(self.data.get(self.add_prefix('use_default_profile_photo')))
        )

    @cached_property
    def user_fields(self):
        if self.user and not self.essential_only:
            return [field for field in self.USER_FIELDS if field != 'email' or self.with_email]
        return [
            field
            for field in self.USER_FIELDS
            if (self.ignore_first_time_exclude or field not in self.FIRST_TIME_EXCLUDE)
            and (field != 'email' or self.with_email)
        ]

    def clean_email(self):
        # email is declared before no_email, so clean_email runs before no_email
        # lands in cleaned_data. Read the submitted checkbox from data instead.
        if self.allow_no_email:
            no_email = self.data.get(self.add_prefix('no_email')) if self.is_bound else None
            if no_email or self.cleaned_data.get('no_email'):
                return None
        if not self.with_email:
            return None
        email = self.cleaned_data.get('email')
        if not email:
            return None
        qs = User.objects.all()
        if self.user:
            qs = qs.exclude(pk=self.user.pk)
        existing_user = qs.filter(email__iexact=email).first()
        if existing_user:
            if self.user:
                raise ValidationError(get_email_address_error())
            # Create path: only reuse users already associated with this event.
            is_associated = (
                existing_user.profiles.filter(event=self.event).exists()
                or existing_user.submissions.filter(event=self.event).exists()
                or existing_user.teams.filter(
                    Q(organizer=self.event.organizer)
                    & (Q(all_events=True) | Q(limit_events=self.event))
                ).exists()
            )
            if not is_associated:
                raise ValidationError(
                    _(
                        'A user with this email address exists but is not associated with this event. '
                        'For privacy reasons, you cannot directly add them. Please ask them to submit '
                        'a proposal or register first.'
                    )
                )
            if existing_user.profiles.filter(event=self.event).exists():
                raise ValidationError(get_email_address_error())
        elif is_email_claimed_by_other_user(email, self.user.pk if self.user else None):
            raise ValidationError(get_email_address_error())
        return email

    def clean_avatar(self):
        avatar = self.cleaned_data.get('avatar')
        if not avatar or self.add_prefix('avatar') not in self.files:
            return avatar
        # Older wizard sessions stored the original, even for files named speaker.webp.
        if (
            getattr(avatar, 'is_session_file', False)
            and (avatar.content_type_extra or {}).get('speaker_photo_version') == photos.SPEAKER_PHOTO_VERSION
        ):
            return avatar
        raw_crop = self.data.get(self.add_prefix('avatar_crop'))
        try:
            crop = json.loads(raw_crop) if raw_crop else None
        except (ValueError, RecursionError) as exc:
            raise forms.ValidationError(photos.INVALID_CROP) from exc
        if raw_crop and crop is None:
            raise forms.ValidationError(photos.INVALID_CROP)
        photo = photos.prepare_speaker_photo(avatar, crop)
        photo.speaker_photo_version = photos.SPEAKER_PHOTO_VERSION
        return photo

    def clean_avatar_source(self):
        return validate_avatar_license_text(self.cleaned_data.get('avatar_source'))

    def clean_avatar_license(self):
        return validate_avatar_license_text(self.cleaned_data.get('avatar_license'))

    def clean_biography(self):
        value = self.cleaned_data.get('biography')
        field = self.fields.get('biography')
        if is_empty_rich_text(value):
            if field and field.required:
                raise ValidationError(_('This field is required.'))
            return ""
        return value

    def clean(self):
        data = super().clean()
        if self.allow_save_as_default and self.instance.pk:
            with scope(event=self.event):
                profiles = SpeakerProfile.objects.filter(pk=self.instance.pk)
                if transaction.get_connection().in_atomic_block:
                    # Account settings lock the account before pinning event names.
                    User.objects.select_for_update().values_list('pk', flat=True).get(pk=self.user.pk)
                    profiles = profiles.select_for_update()
                if profiles.values_list('removed_at', flat=True).first():
                    raise ValidationError(_('Your speaker profile was removed and can no longer be edited.'))
        if (
            self.allow_no_email
            and not data.get('no_email')
            and not data.get('email')
            and not getattr(self, 'not_strict', False)
            and 'email' in self.fields
            and not self.errors.get('email')
        ):
            self.add_error('email', forms.ValidationError(_('This field is required.')))

        _cfp = getattr(self.event, 'cfp', None) if hasattr(self.event, 'cfp') else None
        use_default_photo = data.get('use_default_profile_photo', False)
        if use_default_photo:
            source = self.user.default_speaker_photo
            try:
                if not source:
                    raise FileNotFoundError
                with source.storage.open(source.name, 'rb') as handle:
                    self._prepared_default_photo = photos.prepare_speaker_photo(handle)
            except forms.ValidationError as exc:
                self.add_error('use_default_profile_photo', exc)
            except (OSError, SuspiciousFileOperation):
                self.add_error('use_default_profile_photo', _('Your account profile photo is unavailable.'))
        elif _cfp and _cfp.require_avatar and not self.not_strict and 'avatar' not in self.errors:
            # Django returns the initial file in cleaned_data even without an upload.
            if 'avatar' in self.changed_data:
                available = bool(data.get('avatar'))
            elif self.instance.has_own_photo:
                available = not self.instance.removed_at and photo_file_available(self.instance.photo)
            else:
                available = bool(self.instance.external_photo_url)
            if not available:
                self.add_error('avatar', forms.ValidationError(_('Please provide a speaker photo!')))
        return data

    def save(self, **kwargs):
        if self.errors:
            return super().save(**kwargs)
        self._user_was_preexisting = False
        if not self.user:
            email = self.cleaned_data.get('email')
            existing_user = User.objects.filter(email__iexact=email).first() if email else None
            if existing_user:
                self.user = existing_user
                self._user_was_preexisting = True
            else:
                with transaction.atomic():
                    if email:
                        acquire_email_claim_lock(email)
                        existing_user = User.objects.filter(email__iexact=email).first()
                        if existing_user:
                            self.user = existing_user
                            self._user_was_preexisting = True
                        elif is_email_claimed_by_other_user(email, None):
                            raise ValidationError(get_email_address_error(), code='email_claimed')
                    if not self.user:
                        self.user = User(
                            email=email,
                            locale=self.event.locale,
                            timezone=self.event.timezone,
                        )
                        if email:
                            self.user.pw_reset_token = get_random_string(32)
                            self.user.pw_reset_time = now() + dt.timedelta(days=60)
                        self.user.save()

        # Organizers may attach an existing account, but only fill in a missing name.
        self.save_account_fields(name_only=self._user_was_preexisting)

        if not self.instance.pk and self.user.pk:
            existing = self.user.profiles.filter(event=self.event).first()
            if existing:
                if self.allow_save_as_default and existing.removed_at:
                    raise ValidationError(_('Your speaker profile was removed and can no longer be edited.'))
                # The user was set after the form was built, as in the CfP flow's
                # done(). Update their profile instead of adding a second one.
                construct_instance(self, existing, fields=self._meta.fields, exclude=self._meta.exclude)
                self.instance = existing
        self.instance.event = self.event
        self.instance.user = self.user
        self.speaker = self.user
        photo_changed = self.save_profile_fields()
        commit = kwargs.get('commit', True)
        if self.instance.pk and commit:
            # Write only what this form edits. A form opened earlier must not undo
            # a removal, a featured flag or a photo that changed meanwhile.
            result = super().save(**{**kwargs, 'commit': False})
            result.save(update_fields=self.get_update_fields(photo_changed=photo_changed))
            self.save_m2m()
        else:
            result = super().save(**kwargs)

        if commit and photo_changed and self.instance.has_own_photo:
            self.instance.queue_photo_processing(processed=True)
        if commit and self.allow_save_as_default and self.cleaned_data.get('save_as_default'):
            self.save_default_profile()
        for key, value in self.cleaned_data.items():
            if key.startswith('question_'):
                self.save_questions(key, value)
        return result

    def rollback_default_photo(self):
        """Undo photo copies once the transaction that saved them has rolled back.

        Call this only after that transaction has ended. The copy is kept when the
        committed row still uses it, e.g. when a post-commit callback failed
        after the row was saved.
        """
        event_copy = self.pending_event_photo_copy
        self.pending_event_photo_copy = None
        if event_copy:
            storage, name = event_copy
            try:
                with scope(event=self.event):
                    used = SpeakerProfile.objects.filter(pk=self.instance.pk, photo=name).exists()
                if not used:
                    storage.delete(name)
            except (DatabaseError, OSError):
                logging.getLogger(__name__).warning('Could not clean up copied event photo %s', name, exc_info=True)

        pending = self._pending_default_photo_rollback
        if not pending:
            return
        self._pending_default_photo_rollback = None
        (
            storage,
            copied_photo_name,
            previous_picture_name,
            previous_thumb_name,
            previous_tiny_name,
            previous_photo_cleared,
        ) = pending
        try:
            still_used = User.objects.filter(pk=self.user.pk, profile_picture=copied_photo_name).exists()
        except DatabaseError:
            # Keeping an unused file is safer than deleting one the account may use.
            logging.getLogger(__name__).warning(
                'Could not check whether default profile picture %s is in use; keeping it',
                copied_photo_name,
            )
            return
        if still_used:
            return
        try:
            storage.delete(copied_photo_name)
        except OSError:
            logging.getLogger(__name__).warning(
                'Could not delete rolled-back default profile picture %s',
                copied_photo_name,
            )
        self.user.profile_picture = previous_picture_name
        self.user.profile_picture_thumbnail = previous_thumb_name
        self.user.profile_picture_thumbnail_tiny = previous_tiny_name
        self.user.default_photo_cleared = previous_photo_cleared
        self.user.__dict__.pop('profile_picture_url', None)

    def _clear_default_photo_rollback(self):
        self._pending_default_photo_rollback = None

    def save_default_profile(self):
        """Write this form's values to the account defaults, copying any photo file."""
        update_fields = []
        previous_fullname = None
        if 'fullname' in self.fields and 'fullname' in self.user_fields:
            fullname = self.cleaned_data.get('fullname')
            if fullname:
                current_fullname = (
                    User.objects.filter(pk=self.user.pk)
                    .values_list('fullname', flat=True)
                    .first()
                )
                if current_fullname and current_fullname != fullname:
                    previous_fullname = current_fullname
                self.user.fullname = fullname
                update_fields.append('fullname')
        default_field_map = (
            ('biography', 'default_biography'),
            ('job_title', 'default_job_title'),
            ('organization', 'default_organization'),
        )
        for form_field, user_field in default_field_map:
            if form_field in self.fields:
                setattr(self.user, user_field, self.cleaned_data.get(form_field) or '')
                update_fields.append(user_field)

        copied_photo_name = None
        previous_picture_name = self.user.profile_picture.name if self.user.profile_picture else None
        previous_thumb_name = (
            self.user.profile_picture_thumbnail.name if self.user.profile_picture_thumbnail else None
        )
        previous_tiny_name = (
            self.user.profile_picture_thumbnail_tiny.name if self.user.profile_picture_thumbnail_tiny else None
        )
        previous_photo_cleared = self.user.default_photo_cleared
        if 'avatar' in self.fields and not self.cleaned_data.get('use_default_profile_photo'):
            if self.instance.has_own_photo:
                try:
                    copied = copy_image_file(self.instance.photo, self.user.profile_picture)
                except (OSError, SuspiciousFileOperation):
                    logging.getLogger(__name__).exception('Could not copy the event photo to account defaults')
                    copied = False
                if copied:
                    copied_photo_name = self.user.profile_picture.name
                    self.user.profile_picture_thumbnail = None
                    self.user.profile_picture_thumbnail_tiny = None
                    self.user.default_photo_cleared = False
                    self._pending_default_photo_rollback = (
                        self.user.profile_picture.storage,
                        copied_photo_name,
                        previous_picture_name,
                        previous_thumb_name,
                        previous_tiny_name,
                        previous_photo_cleared,
                    )
                    update_fields.extend(
                        [
                            'profile_picture',
                            'profile_picture_thumbnail',
                            'profile_picture_thumbnail_tiny',
                            'default_photo_cleared',
                        ]
                    )
                else:
                    self.warning_messages.append(
                        _(
                            'Your other default profile details were saved, but your speaker photo '
                            'could not be copied to your account defaults. Please try saving again.'
                        )
                    )
            elif self.cleaned_data.get('avatar') is False:
                self.user.profile_picture = None
                self.user.profile_picture_thumbnail = None
                self.user.profile_picture_thumbnail_tiny = None
                self.user.default_photo_cleared = True
                update_fields.extend(
                    [
                        'profile_picture',
                        'profile_picture_thumbnail',
                        'profile_picture_thumbnail_tiny',
                        'default_photo_cleared',
                    ]
                )

        if not update_fields:
            return
        # Inside a caller's transaction, the caller undoes the copy after it rolls back.
        owns_transaction = not transaction.get_connection().in_atomic_block
        saved = False
        try:
            with transaction.atomic():
                if previous_fullname:
                    preserve_profile_display_names(
                        self.user,
                        previous_fullname,
                        exclude_profile_id=self.instance.pk,
                    )
                self.user.save(update_fields=update_fields)
            saved = True
        finally:
            if not saved and owns_transaction:
                self.rollback_default_photo()
        if copied_photo_name:
            transaction.on_commit(self._clear_default_photo_rollback, robust=True)
            self.user.queue_profile_picture_processing(
                processed_name=copied_photo_name if 'avatar' in self.changed_data else None
            )

    def get_update_fields(self, *, photo_changed):
        """The profile columns this form edits, for saving an existing profile."""
        fields = [name for name in self._meta.fields if name in self.fields]
        fields += [
            profile_field
            for field, profile_field in self.PROFILE_FIELDS.items()
            if field != 'avatar' and field in self.fields and field in self.user_fields
        ]
        if photo_changed:
            fields += SPEAKER_PHOTO_FIELDS
            if self.cleaned_data.get('use_default_profile_photo'):
                fields.extend(field for field in ('photo_source', 'photo_license') if field not in fields)
        return [*fields, 'updated']

    def save_account_fields(self, *, name_only=False):
        """Save the account email, and an account name for accounts that have none.

        With ``name_only`` (an existing account attached by an organizer) the
        email is left alone and only a missing name is filled in.
        """
        if 'email' in self.user_fields and not name_only:
            email = self.cleaned_data.get('email')
            with transaction.atomic():
                if self.user.pk:
                    User.objects.select_for_update().only('pk').get(pk=self.user.pk)
                if email:
                    acquire_email_claim_lock(email)
                    if is_email_claimed_by_other_user(email, self.user.pk):
                        raise ValidationError(get_email_address_error(), code='email_claimed')
                self.user.email = email
                self.user.save(update_fields=['email'])
        if 'fullname' in self.user_fields:
            give_account_first_name(self.user, self.cleaned_data.get('fullname'))

    def save_profile_fields(self):
        """Copy the name and photo fields onto this event's profile.

        Returns whether the photo changed. Replaced files are deleted by
        FileCleanupMixin once the save commits.
        """
        profile = self.instance
        for field, profile_field in self.PROFILE_FIELDS.items():
            if field == 'avatar' or field not in self.fields or field not in self.user_fields:
                continue
            if self.cleaned_data.get('use_default_profile_photo') and field in ('avatar_source', 'avatar_license'):
                continue
            setattr(profile, profile_field, self.cleaned_data.get(field))
        if self.cleaned_data.get('use_default_profile_photo'):
            return self.copy_default_photo_to_event()
        if 'avatar' not in self.fields or 'avatar' not in self.changed_data:
            return False
        value = self.cleaned_data.get('avatar')
        if value is False:
            profile.photo = None
            profile._skip_photo_copy = True
        elif value:
            profile.photo = value
        else:
            return False
        profile.photo_thumbnail = None
        profile.photo_thumbnail_tiny = None
        return True

    def copy_default_photo_to_event(self):
        source = self.user.default_speaker_photo
        profile = self.instance
        try:
            photo = self._prepared_default_photo
            profile.photo.save(photo.name, photo, save=False)
        except (OSError, SuspiciousFileOperation):
            logging.getLogger(__name__).exception('Could not copy the account photo to the event profile')
            message = _('The default profile photo could not be copied. Please try again.')
            if not self.not_strict and self.event.cfp.require_avatar and not profile.has_own_photo:
                raise RequiredSpeakerPhotoCopyError(message)
            self.warning_messages.append(message)
            return False
        self.pending_event_photo_copy = (profile.photo.storage, profile.photo.name)
        profile.photo_thumbnail = None
        profile.photo_thumbnail_tiny = None
        legacy_avatar = source.field.name == 'avatar'
        profile.photo_source = self.cleaned_data.get('avatar_source') or (
            self.user.avatar_source if legacy_avatar else ''
        )
        profile.photo_license = self.cleaned_data.get('avatar_license') or (
            self.user.avatar_license if legacy_avatar else ''
        )
        return True

    class Meta:
        model = SpeakerProfile
        fields = ('biography', 'job_title', 'organization')
        public_fields = ['fullname', 'biography', 'job_title', 'organization', 'avatar']
        labels = {
            'avatar': _('Speaker photo'),
            'avatar_source': _('Speaker photo source'),
            'avatar_license': _('Speaker photo license'),
        }
        help_texts = {'avatar': photos.PHOTO_HELP}
        widgets = {
            'biography': RichTextWidget,
            'avatar': AvatarInput,
            'avatar_source': Textarea,
            'avatar_license': Textarea,
        }
        field_classes = {
            'avatar': forms.FileField,
        }
        request_require = {'biography', 'job_title', 'organization', 'availabilities'}


class OrgaProfileForm(forms.ModelForm):
    def save(self, commit=True):
        user = super().save(commit=False)
        if commit:
            with transaction.atomic():
                previous_fullname = User.objects.select_for_update().values_list('fullname', flat=True).get(pk=user.pk)
                if previous_fullname != user.fullname:
                    preserve_profile_display_names(user, previous_fullname)
                user.save(update_fields=self.Meta.fields)
            self.save_m2m()
        return user

    class Meta:
        model = User
        fields = ('fullname', 'locale')


class LoginInfoForm(forms.ModelForm):
    error_messages = {'pw_current_wrong': _('The current password you entered was not correct.')}

    old_password = forms.CharField(widget=forms.PasswordInput, label=_('Password (current)'), required=True)
    password = NewPasswordField(label=phrases.base.new_password, required=False)
    password_repeat = NewPasswordConfirmationField(
        label=phrases.base.password_repeat, required=False, confirm_with='password'
    )

    def clean_old_password(self):
        old_pw = self.cleaned_data.get('old_password')
        if not check_password(old_pw, self.user.password):
            raise forms.ValidationError(self.error_messages['pw_current_wrong'], code='pw_current_wrong')
        return old_pw

    def clean_email(self):
        email = self.cleaned_data.get('email')
        if is_email_claimed_by_other_user(email, self.user.pk):
            raise ValidationError(get_email_address_error())
        return email

    def clean(self):
        data = super().clean()
        password = self.cleaned_data.get('password')
        if password and password != self.cleaned_data.get('password_repeat'):
            self.add_error('password_repeat', ValidationError(phrases.base.passwords_differ))
        return data

    def __init__(self, user, *args, **kwargs):
        self.user = user
        kwargs['instance'] = user
        super().__init__(*args, **kwargs)

    def save(self):
        super().save()
        password = self.cleaned_data.get('password')
        if password:
            self.user.change_password(password)

    class Meta:
        model = User
        fields = ('email',)


class SpeakerInformationForm(I18nHelpText, I18nModelForm):
    def __init__(self, *args, event=None, **kwargs):
        self.event = event
        super().__init__(*args, **kwargs)
        self.fields['limit_types'].queryset = event.submission_types.all()
        if not event.tracks.exists():
            self.fields.pop('limit_tracks')
        else:
            self.fields['limit_tracks'].queryset = event.tracks.all()

    def save(self, *args, **kwargs):
        self.instance.event = self.event
        return super().save(*args, **kwargs)

    class Meta:
        model = SpeakerInformation
        fields = (
            'title',
            'text',
            'target_group',
            'limit_types',
            'limit_tracks',
            'resource',
        )
        field_classes = {
            'limit_tracks': SafeModelMultipleChoiceField,
            'limit_types': SafeModelMultipleChoiceField,
            'resource': SizeFileField,
        }
        widgets = {
            'limit_tracks': EnhancedSelectMultiple(color_field='color'),
            'limit_types': EnhancedSelectMultiple,
        }


class SpeakerFilterForm(forms.Form):
    default_renderer = InlineFormLabelRenderer

    role = forms.ChoiceField(
        label=_('Role'),
        choices=(
            ('', phrases.base.all_choices),
            ('true', phrases.schedule.speakers if phrases.schedule else _('Speakers')),
            ('false', _('Non-accepted submitters')),
        ),
        required=False,
        widget=EnhancedSelect,
    )
    arrived = forms.ChoiceField(
        label=_('Arrival'),
        choices=(
            ('', phrases.base.all_choices),
            ('true', _('Marked as arrived')),
            ('false', _('Not yet arrived')),
        ),
        required=False,
        widget=EnhancedSelect,
    )
    readiness = forms.ChoiceField(
        required=False,
        label=_('Readiness'),
        choices=(
            ('', _('All states')),
            ('featured', _('Featured')),
            ('confirmed', _('Confirmed speakers')),
            ('missing_biography', _('Missing biography')),
            ('missing_profile_image', _('Missing speaker photo')),
            ('missing_affiliation', _('Missing affiliation')),
            ('without_session', _('Without session')),
        ),
        widget=EnhancedSelect,
    )
    question = SafeModelChoiceField(queryset=TalkQuestion.objects.none(), required=False, widget=forms.HiddenInput())

    def __init__(self, *args, event=None, filter_arrival=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.event = event
        self.fields['question'].queryset = event.talkquestions.all()
        if not filter_arrival:
            self.fields.pop('arrived')

    def filter_queryset(self, queryset):
        data = self.cleaned_data
        if data.get('role') == 'true':
            queryset = queryset.filter(
                user__submissions__in=self.event.submissions.filter(state__in=SubmissionStates.accepted_states)
            )
        elif data.get('role') == 'false':
            queryset = queryset.exclude(
                user__submissions__in=self.event.submissions.filter(state__in=SubmissionStates.accepted_states)
            )
        if has_arrived := data.get('arrived'):
            queryset = queryset.filter(has_arrived=(has_arrived == 'true'))

        if readiness := data.get('readiness'):
            if readiness == 'featured':
                queryset = queryset.filter(is_featured=True)
            elif readiness == 'confirmed':
                queryset = queryset.filter(user__submissions__state=SubmissionStates.CONFIRMED, user__submissions__event=self.event)
            elif readiness == 'missing_biography':
                import html
                from django.utils.html import strip_tags
                def is_empty(text):
                    if not text:
                        return True
                    return not html.unescape(strip_tags(text)).strip()
                empty_ids = [p.id for p in queryset if is_empty(p.biography)]
                queryset = queryset.filter(id__in=empty_ids)
            elif readiness == 'missing_profile_image':
                queryset = queryset.filter(Q(user__avatar__isnull=True) | Q(user__avatar=''))
            elif readiness == 'missing_affiliation':
                import html
                from django.utils.html import strip_tags
                def is_empty(text):
                    if not text:
                        return True
                    return not html.unescape(strip_tags(text)).strip()
                empty_ids = [p.id for p in queryset if is_empty(p.organization)]
                queryset = queryset.filter(id__in=empty_ids)
            elif readiness == 'without_session':
                queryset = queryset.exclude(
                    user__submissions__in=self.event.submissions.filter(state__in=SubmissionStates.accepted_states)
                )

        return queryset


class UserSpeakerFilterForm(forms.Form):
    default_renderer = InlineFormRenderer

    role = forms.ChoiceField(
        choices=(
            ('speaker', phrases.schedule.speakers if phrases.schedule else _('Speakers')),
            ('submitter', _('Non-accepted submitters')),
            ('all', phrases.base.all_choices),
        ),
        required=False,
        widget=EnhancedSelect,
    )
    events = SafeModelMultipleChoiceField(
        queryset=Event.objects.none(),
        required=False,
        widget=EnhancedSelectMultiple,
    )

    def __init__(self, *args, events=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.events = events
        if events.count() > 1:
            self.fields['events'].queryset = events
        else:
            self.fields.pop('events')

    def filter_queryset(self, queryset):
        data = self.cleaned_data
        events = data.get('events') or self.events
        role = data.get('role') or 'speaker'

        qs = (
            queryset.filter(profiles__event__in=events)
            .prefetch_related('profiles', 'profiles__event')
            .annotate(
                submission_count=Count(
                    'submissions',
                    filter=Q(
                        submissions__event__in=events,
                        submissions__state__in=SubmissionStates.valid_submission_states,
                    ),
                    distinct=True,
                ),
                accepted_submission_count=Count(
                    'submissions',
                    filter=Q(submissions__event__in=events)
                    & Q(submissions__state__in=SubmissionStates.accepted_states),
                    distinct=True,
                ),
            )
        )
        if role == 'speaker':
            qs = qs.filter(accepted_submission_count__gt=0)
        elif role == 'submitter':
            qs = qs.filter(accepted_submission_count=0)
        qs = qs.order_by('id').distinct()
        return qs
