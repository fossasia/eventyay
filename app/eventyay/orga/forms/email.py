from django import forms
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.utils.translation import gettext_lazy as _
from i18nfield.forms import I18nFormField, I18nTextarea

from eventyay.base.forms import SecretKeySettingsField, SecretKeySettingsWidget, SettingsForm
from eventyay.helpers.http import resolve_smtp_host


def multimail_validate(val):
    if not val:
        return
    for addr in val.split(','):
        addr = addr.strip()
        if addr:
            validate_email(addr)

SMTP_VENDOR_CHOICES = (
    ('smtp', _('SMTP server')),
    ('sendgrid', _('SendGrid')),
    ('gmail_api', _('Gmail / Google Workspace API')),
)

SMTP_HOST_NOT_PUBLIC = _(
    'This SMTP hostname could not be found or points to a private or local network. '
    'Enter the hostname of a publicly reachable SMTP server.'
)


class CentralMailSettingsForm(SettingsForm):
    """
    Central email settings form covering:
    - General email settings (sender, reply-to, BCC, prefix, signature)
    - Email design (HTML renderer)
    - Email gateway (custom SMTP / SendGrid)
    Saves all fields to event.settings via hierarkey.
    """

    auto_fields = [
        'mail_from',
        'mail_from_name',
        'mail_reply_to',
        'mail_prefix',
    ]

    mail_bcc = forms.CharField(
        label=_('BCC address'),
        help_text=_('All outgoing event emails (Tickets and Talks) will be sent to this address as a blind copy.'),
        validators=[multimail_validate],
        required=False,
        max_length=255,
    )
    mail_text_signature = I18nFormField(
        label=_('Email signature'),
        help_text=_(
            'This text will be appended to every outgoing email (both Tickets and Talks). '
            'You can use Markdown.'
        ),
        required=False,
        widget=I18nTextarea,
        widget_kwargs={'attrs': {'rows': '4'}},
    )
    mail_html_renderer = forms.ChoiceField(
        label=_('HTML mail renderer'),
        required=True,
        choices=[],
    )

    smtp_use_custom = forms.BooleanField(
        label=_('Use custom email gateway'),
        help_text=_(
            'When enabled, all event-related emails (Tickets and Talks) are sent via '
            'the gateway configured below instead of the platform default.'
        ),
        required=False,
    )
    email_vendor = forms.ChoiceField(
        label=_('Email gateway type'),
        choices=SMTP_VENDOR_CHOICES,
        widget=forms.RadioSelect,
        required=False,
        initial='smtp',
    )
    smtp_host = forms.CharField(
        label=_('SMTP hostname'),
        required=False,
        widget=forms.TextInput(attrs={
            'placeholder': 'mail.example.org',
            'data-display-dependency': '#id_email-email_vendor_0',
        }),
    )
    smtp_port = forms.IntegerField(
        label=_('SMTP port'),
        required=False,
        widget=forms.TextInput(attrs={
            'placeholder': 'e.g. 587, 465, 25 …',
            'data-display-dependency': '#id_email-email_vendor_0',
        }),
    )
    smtp_username = forms.CharField(
        label=_('SMTP username'),
        required=False,
        widget=forms.TextInput(attrs={
            'placeholder': 'myuser@example.org',
            'data-display-dependency': '#id_email-email_vendor_0',
        }),
    )
    smtp_password = SecretKeySettingsField(
        label=_('SMTP password'),
        required=False,
        widget=SecretKeySettingsWidget(attrs={
            'data-display-dependency': '#id_email-email_vendor_0',
        }),
    )
    smtp_use_tls = forms.BooleanField(
        label=_('Use STARTTLS'),
        help_text=_('Commonly enabled on port 587.'),
        required=False,
        widget=forms.CheckboxInput(attrs={
            'data-display-dependency': '#id_email-email_vendor_0',
        }),
    )
    smtp_use_ssl = forms.BooleanField(
        label=_('Use SSL'),
        help_text=_('Commonly enabled on port 465.'),
        required=False,
        widget=forms.CheckboxInput(attrs={
            'data-display-dependency': '#id_email-email_vendor_0',
        }),
    )
    send_grid_api_key = SecretKeySettingsField(
        label=_('SendGrid API key'),
        required=False,
        widget=SecretKeySettingsWidget(attrs={
            'data-display-dependency': '#id_email-email_vendor_1',
        }),
    )
    test_email = forms.CharField(
        label=_('Send test email to'),
        help_text=_('Enter one or more addresses (comma-separated) to send a test message.'),
        validators=[multimail_validate],
        required=False,
    )

    def __init__(self, *args, **kwargs):
        kwargs.pop('read_only', None)
        super().__init__(*args, **kwargs)
        if self.obj:
            self.fields['mail_html_renderer'].choices = [
                (r.identifier, r.verbose_name)
                for r in self.obj.get_html_mail_renderers().values()
            ]
            if isinstance(self.fields.get('mail_text_signature'), I18nFormField):
                self.fields['mail_text_signature'].widget.enabled_locales = self.locales

    def save(self, *args, **kwargs):
        f = self.fields.pop('test_email', None)
        try:
            result = super().save(*args, **kwargs)
        finally:
            if f:
                self.fields['test_email'] = f
        return result

    @property
    def changed_data(self):
        data = super().changed_data
        return [d for d in data if d != 'test_email']

    _GATEWAY_FIELDS = (
        'email_vendor', 'send_grid_api_key', 'smtp_host', 'smtp_port',
        'smtp_username', 'smtp_password', 'smtp_use_tls', 'smtp_use_ssl',
    )

    def clean(self):
        data = super().clean()

        if not data.get('smtp_use_custom'):
            for field in self._GATEWAY_FIELDS:
                stored = self.initial.get(field)
                if stored is not None:
                    data[field] = stored
            return data

        if not data.get('mail_from'):
            self.add_error(
                'mail_from',
                ValidationError(_('A sender email address is required when using a custom email gateway.')),
            )

        vendor = data.get('email_vendor') or 'smtp'

        if vendor == 'sendgrid':
            for field in ('smtp_host', 'smtp_port', 'smtp_username', 'smtp_password',
                          'smtp_use_tls', 'smtp_use_ssl'):
                stored = self.initial.get(field)
                if stored is not None:
                    data[field] = stored
            if not data.get('send_grid_api_key'):
                self.add_error(
                    'send_grid_api_key',
                    ValidationError(_('An API key is required when using SendGrid.')),
                )
        elif vendor == 'gmail_api':
            for field in ('smtp_host', 'smtp_port', 'smtp_username', 'smtp_password',
                          'smtp_use_tls', 'smtp_use_ssl', 'send_grid_api_key'):
                stored = self.initial.get(field)
                if stored is not None:
                    data[field] = stored
        else:
            stored_api_key = self.initial.get('send_grid_api_key')
            if stored_api_key is not None:
                data['send_grid_api_key'] = stored_api_key
            username = data.get('smtp_username')
            if not username:
                data['smtp_password'] = ''
            if not data.get('smtp_host'):
                self.add_error(
                    'smtp_host',
                    ValidationError(_('A hostname is required when using a custom SMTP server.')),
                )
            if not data.get('smtp_port'):
                self.add_error(
                    'smtp_port',
                    ValidationError(_('A port number is required when using a custom SMTP server.')),
                )
            if data.get('smtp_use_tls') and data.get('smtp_use_ssl'):
                self.add_error(
                    'smtp_use_tls',
                    ValidationError(
                        _('You can activate either SSL or STARTTLS, but not both at the same time.')
                    ),
                )
            host, port = data.get('smtp_host'), data.get('smtp_port')
            # This form is submitted with every save of the event settings. Only check a new or
            # changed server, so a stored one or a DNS outage cannot block unrelated changes.
            # Delivery and the test email enforce the same restriction in any case.
            server_changed = (
                not self.initial.get('smtp_use_custom')
                or (self.initial.get('email_vendor') or 'smtp') != 'smtp'
                or host != self.initial.get('smtp_host')
                or port != self.initial.get('smtp_port')
            )
            uses_encryption = data.get('smtp_use_tls') or data.get('smtp_use_ssl')
            # Only reachable for unchanged servers stored before local hosts were refused.
            localhost_names = {'127.0.0.1', '::1', '[::1]', 'localhost', 'localhost.localdomain'}
            if host and port and server_changed and not resolve_smtp_host(host, port):
                self.add_error('smtp_host', ValidationError(SMTP_HOST_NOT_PUBLIC))
            elif not uses_encryption and host not in localhost_names:
                self.add_error(
                    'smtp_host',
                    ValidationError(
                        _(
                            'You must enable SSL or STARTTLS when using a non-local SMTP server '
                            'to protect credentials and email content in transit.'
                        )
                    ),
                )

        return data
