from django import forms
from django.conf import settings
from django.core.validators import validate_email
from django.urls import reverse
from django.utils.translation import gettext_lazy as _
from i18nfield.forms import I18nFormField, I18nTextInput

from eventyay.base.forms.widgets import SplitDateTimePickerWidget
from eventyay.base.models import Event, Organizer, User
from eventyay.base.models.admin_mail import AdminRecipientGroup
from eventyay.common.forms.fields import I18nEmailBodyFormField
from eventyay.common.forms.mixins import ScheduledAtValidationMixin
from eventyay.common.forms.renderers import TabularFormRenderer
from eventyay.common.forms.widgets import EnhancedSelect
from eventyay.consts import SizeKey
from eventyay.control.forms import CachedFileField, SplitDateTimeField
from eventyay.control.forms.widgets import Select2Multiple


ACCOUNT_STATUS_CHOICES = [
    ('', _('All')),
    ('verified', _('Verified')),
    ('unverified', _('Unverified')),
    ('active', _('Active')),
    ('banned', _('Banned')),
]

USER_ROLE_CHOICES = [
    ('', _('All')),
    ('user', _('User')),
    ('organiser', _('Organiser')),
    ('staff', _('Staff')),
    ('admin', _('Platform admin')),
]

EVENT_STATUS_CHOICES = [
    ('', _('All')),
    ('live', _('Live')),
    ('draft', _('Draft')),
    ('past', _('Past')),
]

ORGANISER_STATUS_CHOICES = [
    ('', _('All')),
    ('has_active', _('Has active events')),
    ('has_draft', _('Has draft events')),
    ('has_past', _('Has past events')),
    ('no_events', _('Has no events')),
]

BILLING_STATUS_CHOICES = [
    ('', _('All')),
    ('configured', _('Billing configured')),
    ('missing', _('Billing missing')),
    ('pending', _('Billing validation pending')),
]

TICKETING_STATUS_CHOICES = [
    ('', _('All')),
    ('shop_enabled', _('Shop enabled')),
    ('shop_disabled', _('Shop disabled')),
    ('has_paid', _('Has paid tickets')),
    ('has_free', _('Has free tickets')),
]

CFP_STATUS_CHOICES = [
    ('', _('All')),
    ('cfp_open', _('CfP open')),
    ('cfp_closed', _('CfP closed')),
    ('has_pending', _('Has pending proposals')),
]

SETUP_STATUS_CHOICES = [
    ('', _('All')),
    ('missing_ticket', _('Missing ticket setup')),
    ('missing_payment', _('Missing payment setup')),
    ('missing_schedule', _('Missing schedule')),
]

DELIVERY_MODE_CHOICES = [
    ('now', _('Send now')),
    ('later', _('Schedule for later')),
]


class AdminComposeForm(ScheduledAtValidationMixin, forms.Form):
    default_renderer = TabularFormRenderer

    # Fields that choose the recipients. A test email ignores them.
    AUDIENCE_FIELDS = (
        'recipient_group', 'account_status', 'user_role', 'language',
        'selected_organisers', 'selected_events', 'selected_users',
        'event_status', 'event_date_from', 'event_date_to',
        'organiser_status', 'billing_status', 'ticketing_status', 'cfp_status', 'setup_status',
        'created_after', 'created_before', 'last_active_after', 'last_active_before',
        'exclude_admins', 'exclude_inactive', 'exclude_unconfirmed_email',
    )

    recipient_group = forms.ChoiceField(
        label=_('Recipient group'),
        choices=[('', _('Select recipient group'))] + list(AdminRecipientGroup.choices),
        widget=EnhancedSelect(attrs={
            'title': _('Recipient group'),
        }),
    )

    account_status = forms.ChoiceField(
        label=_('Account status'),
        choices=ACCOUNT_STATUS_CHOICES,
        required=False,
        widget=EnhancedSelect(attrs={
            'title': _('Account status'),
            'placeholder': _('All'),
        }),
    )

    user_role = forms.ChoiceField(
        label=_('User role'),
        choices=USER_ROLE_CHOICES,
        required=False,
        widget=EnhancedSelect(attrs={
            'title': _('User role'),
            'placeholder': _('All'),
        }),
    )

    language = forms.ChoiceField(
        label=_('Language / locale'),
        required=False,
        choices=[],
        widget=EnhancedSelect(attrs={
            'title': _('Language / locale'),
            'placeholder': _('All'),
        }),
    )

    selected_organisers = forms.ModelMultipleChoiceField(
        queryset=Organizer.objects.none(),
        label=_('Selected organisers'),
        required=False,
        widget=Select2Multiple(attrs={
            'data-model-select2': 'generic',
            'data-select2-url': '',  # set in __init__
            'data-placeholder': _('Search organisers…'),
            # Short names are found by exact match, see control.views.typeahead.
            'data-minimum-input-length': 1,
            'data-delay': 250,
        }),
    )

    selected_events = forms.ModelMultipleChoiceField(
        queryset=Event.objects.none(),
        label=_('Selected events'),
        required=False,
        widget=Select2Multiple(attrs={
            'data-model-select2': 'generic',
            'data-select2-url': '',  # set in __init__
            'data-placeholder': _('Search events…'),
            # Short names are found by exact match, see control.views.typeahead.
            'data-minimum-input-length': 1,
            'data-delay': 250,
        }),
    )

    selected_users = forms.ModelMultipleChoiceField(
        queryset=User.objects.none(),
        label=_('Selected users'),
        required=False,
        widget=Select2Multiple(attrs={
            'data-model-select2': 'generic',
            'data-select2-url': '',  # set in __init__
            'data-placeholder': _('Search by name or email…'),
            'data-minimum-input-length': 3,
            'data-delay': 250,
        }),
    )

    event_status = forms.ChoiceField(
        label=_('Event status'),
        choices=EVENT_STATUS_CHOICES,
        required=False,
        widget=EnhancedSelect(attrs={
            'title': _('Event status'),
            'placeholder': _('All'),
        }),
    )

    event_date_from = forms.DateField(
        label=_('Event starts after'),
        required=False,
        widget=forms.DateInput(attrs={'type': 'date'}),
    )

    event_date_to = forms.DateField(
        label=_('Event starts before'),
        required=False,
        widget=forms.DateInput(attrs={'type': 'date'}),
    )

    organiser_status = forms.ChoiceField(
        label=_('Organiser status'),
        choices=ORGANISER_STATUS_CHOICES,
        required=False,
        widget=EnhancedSelect(attrs={
            'title': _('Organiser status'),
            'placeholder': _('All'),
        }),
    )

    billing_status = forms.ChoiceField(
        label=_('Billing status'),
        choices=BILLING_STATUS_CHOICES,
        required=False,
        widget=EnhancedSelect(attrs={
            'title': _('Billing status'),
            'placeholder': _('All'),
        }),
    )

    ticketing_status = forms.ChoiceField(
        label=_('Ticketing status'),
        choices=TICKETING_STATUS_CHOICES,
        required=False,
        widget=EnhancedSelect(attrs={
            'title': _('Ticketing status'),
            'placeholder': _('All'),
        }),
    )

    cfp_status = forms.ChoiceField(
        label=_('CfP status'),
        choices=CFP_STATUS_CHOICES,
        required=False,
        widget=EnhancedSelect(attrs={
            'title': _('CfP status'),
            'placeholder': _('All'),
        }),
    )

    setup_status = forms.ChoiceField(
        label=_('Event setup status'),
        choices=SETUP_STATUS_CHOICES,
        required=False,
        widget=EnhancedSelect(attrs={
            'title': _('Setup status'),
            'placeholder': _('All'),
        }),
    )

    created_after = forms.DateTimeField(
        label=_('Created after'),
        required=False,
        widget=forms.DateInput(attrs={'type': 'date', 'placeholder': _('mm/dd/yyyy')}),
    )

    created_before = forms.DateTimeField(
        label=_('Created before'),
        required=False,
        widget=forms.DateInput(attrs={'type': 'date', 'placeholder': _('mm/dd/yyyy')}),
    )

    last_active_after = forms.DateTimeField(
        label=_('Last active after'),
        required=False,
        widget=forms.DateInput(attrs={'type': 'date', 'placeholder': _('mm/dd/yyyy')}),
    )

    last_active_before = forms.DateTimeField(
        label=_('Last active before'),
        required=False,
        widget=forms.DateInput(attrs={'type': 'date', 'placeholder': _('mm/dd/yyyy')}),
    )

    exclude_admins = forms.BooleanField(
        label=_('Exclude platform admins'),
        required=False,
    )

    exclude_inactive = forms.BooleanField(
        label=_('Exclude inactive users'),
        required=False,
    )

    exclude_unconfirmed_email = forms.BooleanField(
        label=_('Exclude users without confirmed email'),
        required=False,
    )

    reply_to = forms.EmailField(
        label=_('Reply-To'),
        required=False,
        help_text=_('Change the Reply-To address if you do not want to use the default platform sender address.'),
        widget=forms.EmailInput(attrs={'placeholder': 'name@yourdomain.com'}),
    )

    bcc = forms.CharField(
        label=_('BCC'),
        required=False,
        help_text=_('Enter comma-separated BCC addresses. Recipients will not see each other.'),
        widget=forms.TextInput(attrs={'placeholder': 'bcc1@domain.com, bcc2@domain.com'}),
    )

    # subject and message are created in __init__ with platform locales
    subject = None
    message = None
    attachment = CachedFileField(
        label=_('Attachment'),
        required=False,
        ext_whitelist=(
            '.png', '.jpg', '.gif', '.jpeg', '.webp', '.pdf', '.txt', '.docx',
            '.gif', '.svg', '.pptx', '.ppt', '.doc', '.xlsx', '.xls',
            '.jfif', '.heic', '.heif', '.pages', '.bmp', '.tif', '.tiff',
        ),
        help_text=_(
            'Sending an attachment increases the chance of your email not arriving or being sorted into spam '
            'folders. We recommend only using PDFs of no more than 2 MB in size.'
        ),
        max_size=settings.MAX_SIZE_CONFIG.get(SizeKey.UPLOAD_SIZE_OTHER, 10 * 1024 * 1024),
    )

    test_email = forms.EmailField(
        label=_('Test email address'),
        required=False,
        widget=forms.EmailInput(attrs={'placeholder': 'name@domain.com'}),
    )

    delivery_mode = forms.ChoiceField(
        label=_('Delivery mode'),
        choices=DELIVERY_MODE_CHOICES,
        initial='now',
        required=False,
        widget=forms.RadioSelect(),
    )

    scheduled_at = SplitDateTimeField(
        widget=SplitDateTimePickerWidget(),
        label=_('Schedule for later'),
        required=False,
        help_text=_('Leave empty to add to outbox. If set, the email will be sent at this time.'),
    )

    send_immediately = forms.BooleanField(
        label=_('Send immediately'),
        required=False,
        help_text=_('If checked, the email will be sent immediately instead of being added to the outbox.'),
    )

    def __init__(self, *args, draft_save: bool = False, test_send: bool = False, **kwargs):
        self.draft_save = draft_save
        self.test_send = test_send
        super().__init__(*args, **kwargs)

        for field_name in ('subject', 'message'):
            value = self.initial.get(field_name)
            if value is not None:
                if hasattr(value, 'data'):
                    value = value.data
                if isinstance(value, str) and value:
                    self.initial[field_name] = {settings.LANGUAGE_CODE: value}

        lang_choices = [('', _('All'))]
        lang_choices.extend(settings.LANGUAGES)
        self.fields['language'].choices = lang_choices

        platform_locales = [code for code, _name in settings.LANGUAGES]
        self.fields['subject'] = I18nFormField(
            label=_('Subject'),
            widget=I18nTextInput,
            max_length=500,
            required=not draft_save,
            locales=platform_locales,
        )
        self.fields['message'] = I18nEmailBodyFormField(
            label=_('Message'),
            placeholders=[
                'user_name', 'first_name', 'last_name', 'email', 'account_url',
                'organiser_name', 'organiser_url',
                'event_name', 'event_url', 'event_start_date', 'event_end_date',
                'platform_name', 'platform_url', 'support_email', 'support_url',
            ],
            required=not draft_save,
            locales=platform_locales,
        )

        self.fields['selected_users'].widget.attrs['data-select2-url'] = reverse('eventyay_admin:admin.users.select2')
        self.fields['selected_events'].widget.attrs['data-select2-url'] = (
            reverse('control:events.typeahead') + '?exact_short=1'
        )
        self.fields['selected_organisers'].widget.attrs['data-select2-url'] = (
            reverse('control:organizers.select2') + '?exact_short=1'
        )

        initial = kwargs.get('initial', {})
        data = args[0] if args else kwargs.get('data')

        def _ids_from(source, key):
            if source is None:
                return []
            if hasattr(source, 'getlist'):
                vals = source.getlist(key)
                if vals:
                    try:
                        return [int(v) for v in vals if str(v).strip().isdigit()]
                    except (TypeError, ValueError):
                        pass
            val = source.get(key) if hasattr(source, 'get') else None
            if val is None:
                return []
            if hasattr(val, 'values_list'):
                return list(val.values_list('pk', flat=True))
            if hasattr(val, '__iter__') and not isinstance(val, str):
                try:
                    return [int(v) if not hasattr(v, 'pk') else v.pk for v in val]
                except (TypeError, ValueError):
                    pass
            return []

        organiser_ids = _ids_from(data, 'selected_organisers') or _ids_from(initial, 'selected_organisers')
        event_ids = _ids_from(data, 'selected_events') or _ids_from(initial, 'selected_events')
        user_ids = _ids_from(data, 'selected_users') or _ids_from(initial, 'selected_users')

        self.fields['selected_organisers'].queryset = (
            Organizer.objects.filter(pk__in=organiser_ids) if organiser_ids else Organizer.objects.none()
        )
        self.fields['selected_events'].queryset = (
            Event.objects.filter(pk__in=event_ids) if event_ids else Event.objects.none()
        )
        self.fields['selected_users'].queryset = (
            User.objects.filter(pk__in=user_ids) if user_ids else User.objects.none()
        )

        if draft_save:
            self.fields['subject'].required = False
            self.fields['message'].required = False

        if test_send:
            # A test email only goes to the test address, so the audience, content and delivery settings
            # are optional.
            self._skip_test_send_validation(True)
            self.fields['test_email'].required = True
            self.fields['test_email'].error_messages['required'] = _('Please enter a test email address.')

    def _skip_test_send_validation(self, skip: bool):
        # Disabled fields ignore the submitted value, so a malformed date, a stale event ID or a
        # half-filled schedule cannot fail validation.
        for name in (*self.AUDIENCE_FIELDS, 'scheduled_at'):
            self.fields[name].disabled = skip
        self.fields['recipient_group'].required = not skip
        # The i18n subject/message fields check ``one_required`` instead of ``required``.
        self.fields['subject'].one_required = not skip
        self.fields['message'].one_required = not skip

    def clean_scheduled_at(self):
        if self.test_send:
            return None
        return super().clean_scheduled_at()

    def clean(self):
        cleaned = super().clean()
        if self.test_send:
            # Only skipped while validating, so the page shown afterwards still marks these as required
            # and keeps the audience and schedule the admin entered.
            self._skip_test_send_validation(False)
            return cleaned
        if cleaned is None:
            return cleaned

        if not self.draft_save:
            default_locale = settings.LANGUAGE_CODE
            for field_name in ('subject', 'message'):
                value = cleaned.get(field_name)
                if value and hasattr(value, 'data') and isinstance(value.data, dict):
                    if not value.data.get(default_locale):
                        self.add_error(
                            field_name,
                            _('A %(locale)s translation is required.') % {'locale': default_locale},
                        )

        send_immediately = cleaned.get('send_immediately', False)
        scheduled_at = cleaned.get('scheduled_at')
        delivery_mode = cleaned.get('delivery_mode', 'now')

        if send_immediately and scheduled_at:
            raise forms.ValidationError(
                _('You cannot select "Send immediately" and also specify a scheduled time.')
            )

        if delivery_mode == 'later' and not scheduled_at:
            self.add_error('scheduled_at', _('Please specify a date and time when delivery mode is "Schedule for later".'))

        if delivery_mode == 'now' and scheduled_at:
            cleaned['scheduled_at'] = None

        return cleaned

    def clean_bcc(self):
        bcc = self.cleaned_data.get('bcc', '')
        if bcc:
            for addr in bcc.split(','):
                addr = addr.strip()
                if addr:
                    try:
                        validate_email(addr)
                    except forms.ValidationError:
                        raise forms.ValidationError(
                            _('Invalid email address in BCC: %(addr)s'),
                            params={'addr': addr},
                        )
        return bcc


class AdminComposeRecipientsForm(forms.Form):
    recipient_group = forms.ChoiceField(
        choices=AdminRecipientGroup.choices,
        required=True,
    )
    account_status = forms.ChoiceField(choices=ACCOUNT_STATUS_CHOICES, required=False)
    user_role = forms.ChoiceField(choices=USER_ROLE_CHOICES, required=False)
    language = forms.ChoiceField(choices=[], required=False)
    event_status = forms.ChoiceField(choices=EVENT_STATUS_CHOICES, required=False)
    event_date_from = forms.DateField(required=False)
    event_date_to = forms.DateField(required=False)
    organiser_status = forms.ChoiceField(choices=ORGANISER_STATUS_CHOICES, required=False)
    billing_status = forms.ChoiceField(choices=BILLING_STATUS_CHOICES, required=False)
    ticketing_status = forms.ChoiceField(choices=TICKETING_STATUS_CHOICES, required=False)
    cfp_status = forms.ChoiceField(choices=CFP_STATUS_CHOICES, required=False)
    setup_status = forms.ChoiceField(choices=SETUP_STATUS_CHOICES, required=False)
    created_after = forms.DateTimeField(required=False)
    created_before = forms.DateTimeField(required=False)
    last_active_after = forms.DateTimeField(required=False)
    last_active_before = forms.DateTimeField(required=False)
    selected_organisers = forms.CharField(required=False)
    selected_events = forms.CharField(required=False)
    selected_users = forms.CharField(required=False)
    exclude_admins = forms.BooleanField(required=False)
    exclude_inactive = forms.BooleanField(required=False)
    exclude_unconfirmed_email = forms.BooleanField(required=False)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        lang_choices = [('', _('All'))]
        lang_choices.extend(settings.LANGUAGES)
        self.fields['language'].choices = lang_choices

    def _clean_id_list(self, field_name: str) -> str:
        if hasattr(self.data, 'getlist'):
            vals = self.data.getlist(field_name)
            if vals:
                value = ','.join(vals)
            else:
                value = ''
        else:
            value = self.cleaned_data.get(field_name, '')
        if not value:
            return value
        for part in str(value).split(','):
            part = part.strip()
            if part and not part.isdigit():
                raise forms.ValidationError(
                    _('Invalid ID in %(field)s: %(value)s'),
                    params={'field': field_name, 'value': part},
                )
        return value

    def clean_selected_organisers(self):
        return self._clean_id_list('selected_organisers')

    def clean_selected_events(self):
        return self._clean_id_list('selected_events')

    def clean_selected_users(self):
        return self._clean_id_list('selected_users')
