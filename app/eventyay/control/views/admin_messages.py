import asyncio
import hashlib
import datetime
import functools
import json
import logging
import re
from types import SimpleNamespace

from allauth.account.models import EmailAddress
from asgiref.sync import async_to_sync
from django.apps import apps
from django.conf import settings as django_settings
from django.contrib import messages
from django.contrib.contenttypes.models import ContentType
from django.db import transaction
from django.db.models import Count, Q
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.template.loader import render_to_string
from django.utils import translation
from django.utils.functional import Promise
from django.utils.html import escape, strip_tags
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.timezone import now as tz_now
from django.utils.translation import gettext_lazy as _
from django.views import View
from django.views.generic import FormView, ListView, TemplateView
from django_scopes import scopes_disabled

from eventyay.base.email import TEST_EMAIL_BODY, TEST_EMAIL_SUBJECT
from eventyay.base.models import Event, LogEntry, Organizer, User
from eventyay.base.models.global_plugin_config import GlobalPluginConfig
from eventyay.base.i18n import LazyI18nString
from eventyay.base.models.admin_mail import (
    AdminEmailQueue,
    AdminEmailQueueFilter,
    AdminEmailQueueRecipient,
    AdminEmailStatus,
    AdminRecipientGroup,
)
from eventyay.base.models.base import CachedFile
from eventyay.base.configurations.default_setting import DEFAULT_SETTINGS
from eventyay.base.models.mail import MailTemplateRoles
from eventyay.base.models.orders import Order, OrderPosition
from eventyay.base.models.organizer import Team
from eventyay.base.models.product import Product
from eventyay.base.models.event import Event_SettingsStore
from eventyay.base.models.submission import Submission, SubmissionStates
from eventyay.base.models.cfp import CfP
from eventyay.base.models.organizer import OrganizerBillingModel
from eventyay.base.services.teams import TEAM_INVITATION_MAIL_TEMPLATES
from eventyay.common.mail import mail_send_task
from eventyay.common.sanitizers import sanitize_email_html
from eventyay.control.forms.admin.admin_messages import (
    AdminComposeForm,
    AdminComposeRecipientsForm,
)
from eventyay.control.permissions import AdministratorPermissionRequiredMixin, StaffMemberRequiredMixin
from eventyay.control.signals import platform_mail_templates
from eventyay.control.tasks import send_admin_email
from eventyay.control.views import PaginationMixin
from eventyay.eventyay_common.tasks import MONTHLY_INVOICE_SUBJECT, MONTHLY_INVOICE_TEXT
from eventyay.mail.default_templates import get_default_template

logger = logging.getLogger(__name__)

HIGH_RECIPIENT_THRESHOLD = 500


def _audience_fingerprint(filters: dict, count: int = 0) -> str:
    payload = json.dumps({'filters': filters, 'count': count}, sort_keys=True, default=str)
    return hashlib.sha256(payload.encode()).hexdigest()[:16]


def resolve_admin_recipients(filters: dict) -> tuple[list[dict], int]:
    recipient_group = filters.get('recipient_group', AdminRecipientGroup.ALL_USERS)
    account_status = filters.get('account_status', '')
    user_role = filters.get('user_role', '')
    language = filters.get('language', '')
    event_status = filters.get('event_status', '')
    created_after = filters.get('created_after')
    created_before = filters.get('created_before')
    last_active_after = filters.get('last_active_after')
    last_active_before = filters.get('last_active_before')
    selected_organiser_ids = filters.get('selected_organisers', [])
    selected_event_ids = filters.get('selected_events', [])
    selected_user_ids = filters.get('selected_users', [])
    exclude_admins = filters.get('exclude_admins', False)
    exclude_inactive = filters.get('exclude_inactive', False)
    exclude_unconfirmed = filters.get('exclude_unconfirmed_email', False)
    event_date_from = filters.get('event_date_from')
    event_date_to = filters.get('event_date_to')
    organiser_status = filters.get('organiser_status', '')
    billing_status = filters.get('billing_status', '')
    ticketing_status = filters.get('ticketing_status', '')
    cfp_status = filters.get('cfp_status', '')
    setup_status = filters.get('setup_status', '')

    qs = User.objects.exclude(email__isnull=True).exclude(email='').exclude(deleted=True)

    if exclude_inactive:
        qs = qs.filter(is_active=True)
    if exclude_admins:
        qs = qs.filter(is_staff=False, is_administrator=False)

    if account_status == 'active':
        qs = qs.filter(is_active=True)
    elif account_status == 'banned':
        qs = qs.filter(moderation_state='banned')
    elif account_status == 'verified':
        verified_ids = EmailAddress.objects.filter(
            verified=True, primary=True
        ).values_list('user_id', flat=True)
        qs = qs.filter(pk__in=verified_ids)
    elif account_status == 'unverified':
        verified_ids = EmailAddress.objects.filter(
            verified=True, primary=True
        ).values_list('user_id', flat=True)
        qs = qs.exclude(pk__in=verified_ids)

    if user_role == 'admin':
        qs = qs.filter(Q(is_staff=True) | Q(is_administrator=True))
    elif user_role == 'staff':
        qs = qs.filter(is_staff=True)
    elif user_role == 'organiser':
        qs = qs.filter(teams__isnull=False).distinct()
    elif user_role == 'user':
        qs = qs.filter(teams__isnull=True, is_staff=False, is_administrator=False)

    if language:
        qs = qs.filter(locale=language)

    if created_after:
        qs = qs.filter(date_joined__gte=created_after)
    if created_before:
        qs = qs.filter(date_joined__lte=created_before)
    if last_active_after:
        qs = qs.filter(last_login__gte=last_active_after)
    if last_active_before:
        qs = qs.filter(last_login__lte=last_active_before)

    if exclude_unconfirmed:
        confirmed_ids = EmailAddress.objects.filter(
            verified=True, primary=True
        ).values_list('user_id', flat=True)
        qs = qs.filter(pk__in=confirmed_ids)

    extra_emails: set[str] = set()

    with scopes_disabled():
        if recipient_group == AdminRecipientGroup.ALL_USERS:
            pass

        elif recipient_group == AdminRecipientGroup.ALL_ORGANISERS:
            qs = qs.filter(teams__isnull=False).distinct()

        elif recipient_group == AdminRecipientGroup.EVENT_ORGANISERS:
            if selected_event_ids:
                qs = qs.filter(
                    Q(teams__all_events=True, teams__organizer__events__pk__in=selected_event_ids)
                    | Q(teams__limit_events__pk__in=selected_event_ids)
                ).distinct()
            elif selected_organiser_ids:
                qs = qs.filter(teams__organizer__pk__in=selected_organiser_ids).distinct()
            else:
                qs = qs.filter(teams__isnull=False).distinct()

        elif recipient_group == AdminRecipientGroup.EVENT_TEAM_MEMBERS:
            team_filter = Q(teams__isnull=False)
            if selected_event_ids:
                team_filter = Q(
                    Q(teams__all_events=True, teams__organizer__events__pk__in=selected_event_ids)
                    | Q(teams__limit_events__pk__in=selected_event_ids)
                )
            elif selected_organiser_ids:
                team_filter = Q(teams__organizer__pk__in=selected_organiser_ids)
            qs = qs.filter(team_filter).distinct()

        elif recipient_group == AdminRecipientGroup.SPEAKERS:
            speaker_qs = Submission.objects.all()
            if selected_event_ids:
                speaker_qs = speaker_qs.filter(event__pk__in=selected_event_ids)
            speaker_user_ids = speaker_qs.values_list('speakers__pk', flat=True).distinct()
            qs = qs.filter(pk__in=speaker_user_ids)

        elif recipient_group == AdminRecipientGroup.REVIEWERS:
            qs = qs.filter(teams__is_reviewer=True).distinct()
            if selected_event_ids:
                qs = qs.filter(
                    Q(teams__all_events=True, teams__organizer__events__pk__in=selected_event_ids)
                    | Q(teams__limit_events__pk__in=selected_event_ids)
                ).distinct()

        elif recipient_group == AdminRecipientGroup.ATTENDEES:
            pos_qs = OrderPosition.objects.filter(
                attendee_email__isnull=False,
                order__status__in=['p', 'n'],
            ).exclude(attendee_email='')
            if selected_event_ids:
                pos_qs = pos_qs.filter(order__event__pk__in=selected_event_ids)
            order_qs = Order.objects.filter(
                status__in=['p', 'n']
            ).exclude(email__isnull=True).exclude(email='')
            if selected_event_ids:
                order_qs = order_qs.filter(event__pk__in=selected_event_ids)
            qs = qs.filter(
                Q(email__in=pos_qs.values('attendee_email'))
                | Q(email__in=order_qs.values('email'))
            ).distinct()
            all_user_emails = set(qs.values_list('email', flat=True))
            all_attendee_emails = set(
                pos_qs.values_list('attendee_email', flat=True).distinct()
            ) | set(order_qs.values_list('email', flat=True).distinct())
            extra_emails = {e.strip().lower() for e in all_attendee_emails} - {e.lower() for e in all_user_emails}

        elif recipient_group == AdminRecipientGroup.SELECTED_USERS:
            if selected_user_ids:
                qs = qs.filter(pk__in=selected_user_ids)
            else:
                qs = qs.none()

    if event_status and recipient_group in (
        AdminRecipientGroup.EVENT_ORGANISERS,
        AdminRecipientGroup.EVENT_TEAM_MEMBERS,
        AdminRecipientGroup.SPEAKERS,
        AdminRecipientGroup.REVIEWERS,
        AdminRecipientGroup.ATTENDEES,
    ):
        n = tz_now()
        with scopes_disabled():
            if event_status == 'live':
                event_pks = list(Event.objects.filter(live=True).values_list('pk', flat=True))
            elif event_status == 'draft':
                event_pks = list(Event.objects.filter(live=False).values_list('pk', flat=True))
            elif event_status == 'past':
                event_pks = list(Event.objects.filter(
                    Q(date_to__lt=n) | Q(date_to__isnull=True, date_from__lt=n)
                ).values_list('pk', flat=True))
            else:
                event_pks = None

            if event_pks is not None:
                if recipient_group in (
                    AdminRecipientGroup.EVENT_ORGANISERS,
                    AdminRecipientGroup.EVENT_TEAM_MEMBERS,
                    AdminRecipientGroup.REVIEWERS,
                ):
                    qs = qs.filter(
                        Q(teams__all_events=True, teams__organizer__events__pk__in=event_pks)
                        | Q(teams__limit_events__pk__in=event_pks)
                    ).distinct()

                elif recipient_group == AdminRecipientGroup.SPEAKERS:
                    speaker_ids = Submission.objects.filter(
                        event__pk__in=event_pks
                    ).values_list('speakers__pk', flat=True).distinct()
                    qs = qs.filter(pk__in=speaker_ids)

                elif recipient_group == AdminRecipientGroup.ATTENDEES:
                    filtered_pos_qs = pos_qs.filter(order__event__pk__in=event_pks)
                    filtered_order_qs = order_qs.filter(event__pk__in=event_pks)
                    all_user_emails_evt = set(qs.values_list('email', flat=True))
                    all_event_emails = (
                        set(filtered_pos_qs.values_list('attendee_email', flat=True).distinct())
                        | set(filtered_order_qs.values_list('email', flat=True).distinct())
                    )
                    extra_emails = {e.strip().lower() for e in all_event_emails} - {
                        e.strip().lower() for e in all_user_emails_evt
                    }

    if (event_date_from or event_date_to) and recipient_group not in (
        AdminRecipientGroup.ALL_USERS,
        AdminRecipientGroup.SELECTED_USERS,
    ):
        with scopes_disabled():
            event_date_qs = Event.objects.all()
            if event_date_from:
                event_date_qs = event_date_qs.filter(date_from__date__gte=event_date_from)
            if event_date_to:
                event_date_qs = event_date_qs.filter(date_from__date__lte=event_date_to)
            date_event_pks = list(event_date_qs.values_list('pk', flat=True))
            qs = qs.filter(
                Q(teams__all_events=True, teams__organizer__events__pk__in=date_event_pks)
                | Q(teams__limit_events__pk__in=date_event_pks)
            ).distinct()

    if organiser_status and recipient_group in (
        AdminRecipientGroup.ALL_ORGANISERS,
        AdminRecipientGroup.EVENT_ORGANISERS,
        AdminRecipientGroup.EVENT_TEAM_MEMBERS,
    ):
        with scopes_disabled():
            n = tz_now()
            if organiser_status == 'has_active':
                active_org_ids = Event.objects.filter(live=True).values_list('organizer_id', flat=True).distinct()
                qs = qs.filter(teams__organizer__pk__in=active_org_ids).distinct()
            elif organiser_status == 'has_draft':
                draft_org_ids = Event.objects.filter(live=False).values_list('organizer_id', flat=True).distinct()
                qs = qs.filter(teams__organizer__pk__in=draft_org_ids).distinct()
            elif organiser_status == 'has_past':
                past_org_ids = Event.objects.filter(
                    Q(date_to__lt=n) | Q(date_to__isnull=True, date_from__lt=n)
                ).values_list('organizer_id', flat=True).distinct()
                qs = qs.filter(teams__organizer__pk__in=past_org_ids).distinct()
            elif organiser_status == 'no_events':
                org_with_events = Event.objects.values_list('organizer_id', flat=True).distinct()
                qs = qs.filter(teams__organizer__isnull=False).exclude(
                    teams__organizer__pk__in=org_with_events
                ).distinct()

    if billing_status and recipient_group in (
        AdminRecipientGroup.ALL_ORGANISERS,
        AdminRecipientGroup.EVENT_ORGANISERS,
        AdminRecipientGroup.EVENT_TEAM_MEMBERS,
    ):
        with scopes_disabled():
            if billing_status == 'configured':
                billed_org_ids = OrganizerBillingModel.objects.filter(
                    stripe_customer_id__isnull=False
                ).exclude(stripe_customer_id='').values_list('organizer_id', flat=True)
                qs = qs.filter(teams__organizer__pk__in=billed_org_ids).distinct()
            elif billing_status == 'missing':
                billed_org_ids = OrganizerBillingModel.objects.filter(
                    stripe_customer_id__isnull=False
                ).exclude(stripe_customer_id='').values_list('organizer_id', flat=True)
                qs = qs.filter(teams__organizer__isnull=False).exclude(
                    teams__organizer__pk__in=billed_org_ids
                ).distinct()

    # Ticketing status filter
    if ticketing_status and recipient_group in (
        AdminRecipientGroup.EVENT_ORGANISERS,
        AdminRecipientGroup.EVENT_TEAM_MEMBERS,
    ):
        with scopes_disabled():
            if ticketing_status == 'shop_enabled':
                shop_event_ids = Event.objects.filter(live=True).values_list('pk', flat=True)
            elif ticketing_status == 'shop_disabled':
                shop_event_ids = Event.objects.filter(live=False).values_list('pk', flat=True)
            elif ticketing_status == 'has_paid':
                shop_event_ids = Product.objects.filter(
                    free_price=False
                ).values_list('event_id', flat=True).distinct()
            elif ticketing_status == 'has_free':
                shop_event_ids = Product.objects.filter(
                    free_price=True
                ).values_list('event_id', flat=True).distinct()
            else:
                shop_event_ids = None
            if shop_event_ids is not None:
                qs = qs.filter(
                    Q(teams__all_events=True, teams__organizer__events__pk__in=shop_event_ids)
                    | Q(teams__limit_events__pk__in=shop_event_ids)
                ).distinct()

    if cfp_status and recipient_group in (
        AdminRecipientGroup.EVENT_ORGANISERS,
        AdminRecipientGroup.EVENT_TEAM_MEMBERS,
        AdminRecipientGroup.SPEAKERS,
        AdminRecipientGroup.REVIEWERS,
    ):
        with scopes_disabled():
            if cfp_status == 'cfp_open':
                cfp_event_ids = CfP.objects.filter(
                    deadline__isnull=True
                ).values_list('event_id', flat=True).distinct() | CfP.objects.filter(
                    deadline__gte=tz_now()
                ).values_list('event_id', flat=True).distinct()
            elif cfp_status == 'cfp_closed':
                cfp_event_ids = CfP.objects.filter(
                    deadline__lt=tz_now()
                ).values_list('event_id', flat=True).distinct()
            elif cfp_status == 'has_pending':
                cfp_event_ids = Submission.objects.filter(
                    state=SubmissionStates.SUBMITTED
                ).values_list('event_id', flat=True).distinct()
            else:
                cfp_event_ids = None
            if cfp_event_ids is not None:
                qs = qs.filter(
                    Q(teams__all_events=True, teams__organizer__events__pk__in=cfp_event_ids)
                    | Q(teams__limit_events__pk__in=cfp_event_ids)
                ).distinct()

    if setup_status and recipient_group in (
        AdminRecipientGroup.EVENT_ORGANISERS,
        AdminRecipientGroup.EVENT_TEAM_MEMBERS,
    ):
        with scopes_disabled():
            if setup_status == 'missing_ticket':
                events_with_tickets = Product.objects.values_list('event_id', flat=True).distinct()
                setup_event_ids = Event.objects.exclude(
                    pk__in=events_with_tickets
                ).values_list('pk', flat=True)
            elif setup_status == 'missing_payment':
                events_with_payment = Event_SettingsStore.objects.filter(
                    key__in=['payment_stripe__publishable_key', 'payment_paypal__client_id']
                ).values_list('object_id', flat=True).distinct()
                setup_event_ids = Event.objects.exclude(
                    pk__in=events_with_payment
                ).values_list('pk', flat=True)
            elif setup_status == 'missing_schedule':
                events_with_schedule = Submission.objects.filter(
                    slots__isnull=False
                ).values_list('event_id', flat=True).distinct()
                setup_event_ids = Event.objects.exclude(
                    pk__in=events_with_schedule
                ).values_list('pk', flat=True)
            else:
                setup_event_ids = None
            if setup_event_ids is not None:
                qs = qs.filter(
                    Q(teams__all_events=True, teams__organizer__events__pk__in=setup_event_ids)
                    | Q(teams__limit_events__pk__in=setup_event_ids)
                ).distinct()

    seen: set[str] = set()
    result: list[dict] = []
    reason = str(dict(AdminRecipientGroup.choices).get(recipient_group, recipient_group))
    skipped = 0

    for user in qs.only('pk', 'email', 'fullname', 'wikimedia_username', 'is_active', 'is_staff', 'is_administrator'):
        raw_email = user.email or ''
        if not raw_email.strip():
            skipped += 1
            continue
        email_lower = raw_email.strip().lower()
        if email_lower in seen:
            continue
        seen.add(email_lower)

        role = 'Admin' if (user.is_administrator or user.is_staff) else 'User'
        result.append({
            'user_id': user.pk,
            'email': user.email,
            'name': user.get_full_name() or user.email,
            'status': 'Active' if user.is_active else 'Inactive',
            'role': role,
            'reason': reason,
        })

    for email in extra_emails:
        if email not in seen:
            seen.add(email)
            result.append({
                'user_id': None,
                'email': email,
                'name': email,
                'status': '',
                'role': _('Attendee'),
                'reason': reason,
            })

    if selected_user_ids and recipient_group != AdminRecipientGroup.SELECTED_USERS:
        with scopes_disabled():
            extra_users = (
                User.objects
                .filter(pk__in=selected_user_ids)
                .exclude(email__isnull=True)
                .exclude(email='')
                .exclude(deleted=True)
                .only('pk', 'email', 'fullname', 'wikimedia_username', 'is_active', 'is_staff', 'is_administrator')
            )
            for user in extra_users:
                email_lower = (user.email or '').strip().lower()
                if email_lower and email_lower not in seen:
                    seen.add(email_lower)
                    role = 'Admin' if (user.is_administrator or user.is_staff) else 'User'
                    result.append({
                        'user_id': user.pk,
                        'email': user.email,
                        'name': user.get_full_name() or user.email,
                        'status': 'Active' if user.is_active else 'Inactive',
                        'role': role,
                        'reason': _('Individually selected'),
                    })

    return result, skipped


def _extract_filter_dict(form_data: dict) -> dict:
    filters = {
        'recipient_group': form_data.get('recipient_group', AdminRecipientGroup.ALL_USERS),
        'account_status': form_data.get('account_status', ''),
        'user_role': form_data.get('user_role', ''),
        'language': form_data.get('language', ''),
        'event_status': form_data.get('event_status', ''),
        'event_date_from': form_data.get('event_date_from'),
        'event_date_to': form_data.get('event_date_to'),
        'organiser_status': form_data.get('organiser_status', ''),
        'billing_status': form_data.get('billing_status', ''),
        'ticketing_status': form_data.get('ticketing_status', ''),
        'cfp_status': form_data.get('cfp_status', ''),
        'setup_status': form_data.get('setup_status', ''),
        'created_after': form_data.get('created_after'),
        'created_before': form_data.get('created_before'),
        'last_active_after': form_data.get('last_active_after'),
        'last_active_before': form_data.get('last_active_before'),
        'exclude_admins': form_data.get('exclude_admins', False),
        'exclude_inactive': form_data.get('exclude_inactive', False),
        'exclude_unconfirmed_email': form_data.get('exclude_unconfirmed_email', False),
    }

    for key in ('selected_organisers', 'selected_events', 'selected_users'):
        val = form_data.get(key)
        if val:
            if hasattr(val, 'values_list'):
                filters[key] = list(val.values_list('pk', flat=True))
            else:
                filters[key] = [int(x) for x in str(val).split(',') if x.strip().isdigit()]
        else:
            filters[key] = []

    return filters


def _save_filters(mail: AdminEmailQueue, filters: dict) -> AdminEmailQueueFilter:
    obj, _created = AdminEmailQueueFilter.objects.update_or_create(
        mail=mail,
        defaults={
            'account_status': filters.get('account_status', ''),
            'user_role': filters.get('user_role', ''),
            'language': filters.get('language', ''),
            'created_after': filters.get('created_after'),
            'created_before': filters.get('created_before'),
            'last_active_after': filters.get('last_active_after'),
            'last_active_before': filters.get('last_active_before'),
            'event_status': filters.get('event_status', ''),
            'event_date_from': filters.get('event_date_from'),
            'event_date_to': filters.get('event_date_to'),
            'event_ids': filters.get('selected_events', []),
            'organiser_ids': filters.get('selected_organisers', []),
            'selected_user_ids': filters.get('selected_users', []),
            'organiser_status': filters.get('organiser_status', ''),
            'billing_status': filters.get('billing_status', ''),
            'ticketing_status': filters.get('ticketing_status', ''),
            'cfp_status': filters.get('cfp_status', ''),
            'setup_status': filters.get('setup_status', ''),
            'exclude_admins': filters.get('exclude_admins', False),
            'exclude_inactive': filters.get('exclude_inactive', False),
            'exclude_unconfirmed_email': filters.get('exclude_unconfirmed_email', False),
        },
    )
    return obj


def _populate_recipients(mail: AdminEmailQueue, recipients: list[dict]) -> int:
    mail.recipients.all().delete()

    objs = []
    seen: set[str] = set()
    for r in recipients:
        email_lower = r['email'].strip().lower()
        if email_lower in seen:
            continue
        seen.add(email_lower)
        objs.append(AdminEmailQueueRecipient(
            mail=mail,
            user_id=r.get('user_id'),
            email=r['email'],
            name=r.get('name', ''),
            reason=r.get('reason', ''),
        ))

    if objs:
        AdminEmailQueueRecipient.objects.bulk_create(objs, ignore_conflicts=True)

    return len(objs)


PLACEHOLDER_GROUPS = {
    'user': [
        {'key': 'user_name', 'label': _('Full name'), 'example': 'Jane Doe'},
        {'key': 'first_name', 'label': _('First name'), 'example': 'Jane'},
        {'key': 'last_name', 'label': _('Last name'), 'example': 'Doe'},
        {'key': 'email', 'label': _('Email address'), 'example': 'jane@example.com'},
        {'key': 'account_url', 'label': _('Account URL'), 'example': 'https://eventyay.com/account/'},
    ],
    'platform': [
        {'key': 'platform_name', 'label': _('Platform name'), 'example': 'Eventyay'},
        {'key': 'platform_url', 'label': _('Platform URL'), 'example': 'https://eventyay.com/'},
        {'key': 'support_email', 'label': _('Support email'), 'example': 'support@eventyay.com'},
        {'key': 'support_url', 'label': _('Support URL'), 'example': 'https://eventyay.com/support/'},
    ],
}

SAMPLE_CONTEXT = {
    'user_name': 'Jane Doe',
    'first_name': 'Jane',
    'last_name': 'Doe',
    'email': 'jane@example.com',
    'account_url': '#',
    'platform_name': 'Eventyay',
    'platform_url': '#',
    'support_email': 'support@eventyay.com',
    'support_url': '#',
}


class AdminMessageComposeView(AdministratorPermissionRequiredMixin, FormView):
    template_name = 'pretixcontrol/admin/messages/compose.html'
    form_class = AdminComposeForm

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs['draft_save'] = self.request.POST.get('action') == 'draft'
        kwargs['test_send'] = self.request.POST.get('action') == 'test'
        return kwargs

    def form_invalid(self, form):
        if (
            self.request.POST.get('action') == 'preview'
            and self.request.headers.get('x-requested-with') == 'XMLHttpRequest'
        ):
            errors = form.errors.get_json_data() if hasattr(form.errors, 'get_json_data') else dict(form.errors)
            return JsonResponse({'success': False, 'error': True, 'errors': errors}, status=400)
        return super().form_invalid(form)

    def get_initial(self):
        initial = super().get_initial()
        draft_pk = self.request.GET.get('draft')
        if draft_pk:
            draft = AdminEmailQueue.objects.filter(
                pk=draft_pk,
                status__in=[AdminEmailStatus.DRAFT, AdminEmailStatus.QUEUED],
            ).first()
            if draft:
                self._draft = draft
                initial.update({
                    'recipient_group': draft.recipient_group,
                    'subject': draft.subject,
                    'message': draft.message,
                    'reply_to': draft.reply_to,
                    'bcc': draft.bcc,
                    'scheduled_at': draft.scheduled_at,
                    'delivery_mode': 'later' if draft.scheduled_at else 'now',
                })
                try:
                    f = draft.filters
                    initial.update({
                        'account_status': f.account_status,
                        'user_role': f.user_role,
                        'language': f.language,
                        'event_status': f.event_status,
                        'event_date_from': f.event_date_from,
                        'event_date_to': f.event_date_to,
                        'organiser_status': f.organiser_status,
                        'billing_status': f.billing_status,
                        'ticketing_status': f.ticketing_status,
                        'cfp_status': f.cfp_status,
                        'setup_status': f.setup_status,
                        'created_after': f.created_after,
                        'created_before': f.created_before,
                        'last_active_after': f.last_active_after,
                        'last_active_before': f.last_active_before,
                        'exclude_admins': f.exclude_admins,
                        'exclude_inactive': f.exclude_inactive,
                        'exclude_unconfirmed_email': f.exclude_unconfirmed_email,
                    })
                    if f.organiser_ids:
                        initial['selected_organisers'] = Organizer.objects.filter(pk__in=f.organiser_ids)
                    if f.event_ids:
                        initial['selected_events'] = Event.objects.filter(pk__in=f.event_ids)
                    if f.selected_user_ids:
                        initial['selected_users'] = User.objects.filter(pk__in=f.selected_user_ids)
                except AdminEmailQueueFilter.DoesNotExist:
                    pass
        return initial

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx['draft'] = getattr(self, '_draft', None)
        ctx['output'] = getattr(self, 'output', None)
        ctx['recipient_count'] = getattr(self, 'recipient_count', 0)
        ctx['placeholders'] = PLACEHOLDER_GROUPS
        ctx['platform_locales'] = [code for code, _name in django_settings.LANGUAGES]
        ctx['platform_default_locale'] = django_settings.LANGUAGE_CODE
        draft = ctx['draft']
        ctx['editing_queued'] = draft is not None and draft.status == AdminEmailStatus.QUEUED
        if draft and draft.recipient_count_snapshot is not None:
            current, _skipped = resolve_admin_recipients(_extract_filter_dict(ctx['form'].initial))
            if len(current) != draft.recipient_count_snapshot:
                ctx['recipient_count_changed'] = True
                ctx['old_recipient_count'] = draft.recipient_count_snapshot
                ctx['new_recipient_count'] = len(current)
        return ctx

    def form_valid(self, form):
        action = self.request.POST.get('action')
        cd = form.cleaned_data
        filters = _extract_filter_dict(cd)

        if action == 'test':
            return self._send_test_email(form, cd['test_email'])

        if action == 'preview':
            recipients, _skipped = resolve_admin_recipients(filters)
            self.recipient_count = len(recipients)
            self.output = self._build_preview(cd)
            if self.request.headers.get('x-requested-with') == 'XMLHttpRequest':
                html = render_to_string(
                    'pretixcontrol/admin/messages/_mail_preview.html',
                    {'output': self.output, 'recipient_count': self.recipient_count},
                    request=self.request,
                )
                return JsonResponse({'success': True, 'html': html})
            return self.render_to_response(self.get_context_data(form=form))

        is_draft = action == 'draft'

        draft = getattr(self, '_draft', None)
        draft_pk = self.request.POST.get('draft_id') or self.request.GET.get('draft')
        if draft_pk and not draft:
            draft = AdminEmailQueue.objects.filter(
                pk=draft_pk,
                status__in=[AdminEmailStatus.DRAFT, AdminEmailStatus.QUEUED],
            ).first()

        attachment = cd.get('attachment')

        if draft:
            mail = draft
            mail.recipient_group = cd['recipient_group']
            mail.subject = cd.get('subject', '')
            mail.message = cd.get('message', '')
            mail.reply_to = cd.get('reply_to', '')
            mail.bcc = cd.get('bcc', '')
            mail.attachment = attachment.id if attachment else None
            mail.scheduled_at = cd.get('scheduled_at')
            mail.status = AdminEmailStatus.DRAFT if is_draft else AdminEmailStatus.QUEUED
            mail.user = self.request.user
        else:
            mail = AdminEmailQueue(
                user=self.request.user,
                recipient_group=cd['recipient_group'],
                subject=cd.get('subject', ''),
                message=cd.get('message', ''),
                reply_to=cd.get('reply_to', ''),
                bcc=cd.get('bcc', ''),
                attachment=attachment.id if attachment else None,
                scheduled_at=cd.get('scheduled_at'),
                status=AdminEmailStatus.DRAFT if is_draft else AdminEmailStatus.QUEUED,
            )

        if is_draft:
            resolved, _skipped = resolve_admin_recipients(filters)
            mail.recipient_count_snapshot = len(resolved)
            mail.save()
            _save_filters(mail, filters)
            LogEntry.objects.create(
                content_type=ContentType.objects.get_for_model(AdminEmailQueue),
                object_id=mail.pk,
                user=self.request.user,
                action_type='eventyay.admin.mail.draft_saved',
                data=json.dumps({
                    'admin_email_id': mail.pk,
                    'subject': str(mail.subject),
                    'recipient_group': mail.recipient_group,
                }),
            )
            messages.success(self.request, _('The draft has been saved.'))
            return redirect('eventyay_admin:admin.messages.drafts')

        resolved, _skipped = resolve_admin_recipients(filters)
        count = len(resolved)

        if count >= HIGH_RECIPIENT_THRESHOLD and not self.request.POST.get('confirm_send'):
            self.recipient_count = count
            ctx = self.get_context_data(form=form)
            ctx['confirm_high_count'] = True
            ctx['high_count'] = count
            ctx['confirm_send_token'] = _audience_fingerprint(filters, count)
            return self.render_to_response(ctx)

        if count >= HIGH_RECIPIENT_THRESHOLD:
            if self.request.POST.get('confirm_send') != _audience_fingerprint(filters, count):
                self.recipient_count = count
                ctx = self.get_context_data(form=form)
                ctx['confirm_high_count'] = True
                ctx['high_count'] = count
                ctx['confirm_send_token'] = _audience_fingerprint(filters, count)
                return self.render_to_response(ctx)

        mail.recipient_count_snapshot = count
        with transaction.atomic():
            if draft and draft.status == AdminEmailStatus.QUEUED:
                mail = AdminEmailQueue.objects.select_for_update().filter(
                    pk=draft.pk,
                    status__in=[AdminEmailStatus.DRAFT, AdminEmailStatus.QUEUED],
                ).first()
                if mail is None:
                    messages.error(self.request, _('This email has already been sent and can no longer be edited.'))
                    return redirect('eventyay_admin:admin.messages.outbox')
                mail.recipient_group = cd['recipient_group']
                mail.subject = cd.get('subject', '')
                mail.message = cd.get('message', '')
                mail.reply_to = cd.get('reply_to', '')
                mail.bcc = cd.get('bcc', '')
                attachment = cd.get('attachment')
                mail.attachment = attachment.id if attachment else None
                mail.scheduled_at = cd.get('scheduled_at')
                mail.status = AdminEmailStatus.QUEUED
                mail.user = self.request.user
            mail.recipient_count_snapshot = count
            mail.save()
            _save_filters(mail, filters)
            _populate_recipients(mail, resolved)

        if mail.attachment and mail.scheduled_at:
            CachedFile.objects.filter(id=mail.attachment).update(
                expires=mail.scheduled_at + datetime.timedelta(days=1)
            )

        LogEntry.objects.create(
            content_type=ContentType.objects.get_for_model(AdminEmailQueue),
            object_id=mail.pk,
            user=self.request.user,
            action_type='eventyay.admin.mail.queued',
            data=json.dumps({
                'admin_email_id': mail.pk,
                'recipient_count': count,
                'subject': str(mail.subject),
                'recipient_group': mail.recipient_group,
                'send_immediately': cd.get('send_immediately', False),
                'scheduled_at': mail.scheduled_at.isoformat() if mail.scheduled_at else None,
            }),
        )


        send_immediately = cd.get('send_immediately', False)
        if send_immediately:
            send_admin_email.apply_async(args=[mail.pk])
            messages.success(self.request, _('Your email is being sent to {count} recipients.').format(count=count))
        elif mail.scheduled_at:
            send_admin_email.apply_async(args=[mail.pk], eta=mail.scheduled_at)
            messages.success(
                self.request,
                _('Your email has been scheduled for {count} recipients.').format(count=count),
            )
        else:
            messages.success(
                self.request,
                _('Your email has been added to the outbox with {count} recipients.').format(count=count),
            )

        return redirect('eventyay_admin:admin.messages.outbox')

    def _send_test_email(self, form, test_email: str):
        cd = form.cleaned_data
        default_locale = django_settings.LANGUAGE_CODE
        subject_i18n = cd.get('subject', '')
        message_i18n = cd.get('message', '')
        subject = LazyI18nString(subject_i18n).localize(default_locale) if subject_i18n else ''
        body = LazyI18nString(message_i18n).localize(default_locale) if message_i18n else ''
        # An empty subject or message falls back to the text of the email settings test email, so the
        # test email is never blank. The editor submits "<p></p>" when emptied, so look for visible content.
        subject = subject or str(TEST_EMAIL_SUBJECT)
        if not strip_tags(body).strip() and '<img' not in body:
            body = str(TEST_EMAIL_BODY)

        sample = dict(SAMPLE_CONTEXT)
        sample['email'] = test_email
        for key, value in sample.items():
            subject = subject.replace('{' + key + '}', value)
            body = body.replace('{' + key + '}', value)

        try:
            # Sent right away instead of queued, so the message below tells the admin whether the mail
            # server accepted it.
            mail_send_task(
                to=[test_email],
                subject=f'[TEST] {subject}',
                body=body,
                html=AdminEmailQueue.make_html(body),
                reply_to=[cd.get('reply_to')] if cd.get('reply_to') else [],
                event=None,
            )
            messages.success(
                self.request,
                _('Test email sent successfully to {email}.').format(email=test_email),
            )
        except Exception:
            logger.exception('Failed to send test email')
            messages.error(
                self.request,
                _('Failed to send test email. Please check your mail configuration.'),
            )

        return self.render_to_response(self.get_context_data(form=form))

    @staticmethod
    def _filled_locales(value) -> set[str]:
        data = value.data if isinstance(value, LazyI18nString) else value
        if isinstance(data, dict):
            return {locale for locale, text in data.items() if text}
        return {django_settings.LANGUAGE_CODE} if data else set()

    def _build_preview(self, cd: dict) -> dict:
        subject_i18n = LazyI18nString(cd.get('subject', ''))
        message_i18n = LazyI18nString(cd.get('message', ''))
        active_locales = self._filled_locales(cd.get('subject')) | self._filled_locales(cd.get('message'))
        output: dict[str, dict] = {}
        for locale, _name in django_settings.LANGUAGES:
            if locale not in active_locales:
                continue
            subject = subject_i18n.localize(locale)
            body = message_i18n.localize(locale)
            for key, value in SAMPLE_CONTEXT.items():
                subject = subject.replace('{' + key + '}', value)
                body = body.replace('{' + key + '}', value)
            output[locale] = {
                'subject': subject,
                'html': AdminEmailQueue.make_html(body),
            }
        if not output:
            default_locale = django_settings.LANGUAGE_CODE
            output[default_locale] = {
                'subject': '',
                'html': AdminEmailQueue.make_html(''),
            }
        return output


class AdminMessageOutboxView(AdministratorPermissionRequiredMixin, PaginationMixin, ListView):
    model = AdminEmailQueue
    template_name = 'pretixcontrol/admin/messages/outbox.html'
    context_object_name = 'mails'
    paginate_by = 25

    def get_queryset(self):
        return (
            AdminEmailQueue.objects
            .filter(status=AdminEmailStatus.QUEUED)
            .annotate(recipient_count=Count('recipients'))
            .select_related('user')
            .order_by('-created_at')
        )

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx['pending_count'] = AdminEmailQueue.objects.filter(status=AdminEmailStatus.QUEUED).count()
        return ctx


class AdminMessageDraftsView(AdministratorPermissionRequiredMixin, PaginationMixin, ListView):
    model = AdminEmailQueue
    template_name = 'pretixcontrol/admin/messages/drafts.html'
    context_object_name = 'mails'
    paginate_by = 25

    def get_queryset(self):
        return (
            AdminEmailQueue.objects
            .filter(status=AdminEmailStatus.DRAFT)
            .annotate(recipient_count=Count('recipients'))
            .select_related('user')
            .order_by('-updated_at')
        )


class AdminMessageSentView(AdministratorPermissionRequiredMixin, PaginationMixin, ListView):
    model = AdminEmailQueue
    template_name = 'pretixcontrol/admin/messages/sent.html'
    context_object_name = 'mails'
    paginate_by = 25

    def get_queryset(self):
        return (
            AdminEmailQueue.objects
            .filter(status=AdminEmailStatus.SENT)
            .annotate(recipient_count=Count('recipients'))
            .select_related('user')
            .order_by('-sent_at')
        )


PLACEHOLDER_PATTERN = re.compile(r'\{(\w+)\}')


def fill_preview_placeholders(html: str, samples: dict, *, in_tags: bool) -> str:
    title = escape(_('This value will be replaced based on dynamic parameters.'))
    parts = []
    start = 0
    while (tag_start := html.find('<', start)) != -1:
        tag_end = html.find('>', tag_start + 1)
        if tag_end == -1:
            break
        parts.extend((html[start:tag_start], html[tag_start:tag_end + 1]))
        start = tag_end + 1
    parts.append(html[start:])
    for index, part in enumerate(parts):
        is_tag = index % 2 == 1
        if is_tag != in_tags:
            continue
        for key, value in samples.items():
            token = '{' + key + '}'
            if token not in part:
                continue
            filled = escape(str(value))
            if not is_tag:
                filled = f'<span class="placeholder" title="{title}">{filled}</span>'
            part = part.replace(token, filled)
        parts[index] = part
    return ''.join(parts)

TEMPLATE_PREVIEW_CONTEXT = {
    **SAMPLE_CONTEXT,
    'platform_url': 'https://eventyay.com',
    'account_url': 'https://eventyay.com/common/account/',
    'activate_url': 'https://eventyay.com/accounts/confirm-email/demo-key/',
    'all_submissions_url': 'https://eventyay.com/fossasia/summit-2026/me/submissions/',
    'changes': '- Email address changed',
    'code': 'ABC12',
    'confirmation_link': 'https://eventyay.com/fossasia/summit-2026/me/submissions/ABC12/confirm',
    'detail': 'A new order has been placed.',
    'disable_url': 'https://eventyay.com/common/account/notifications/off/',
    'event': 'FOSSASIA Summit 2026',
    'event_dashboard': 'https://eventyay.com/orga/event/fossasia/summit-2026/',
    'event_name': 'FOSSASIA Summit 2026',
    'event_review': 'https://eventyay.com/orga/event/fossasia/summit-2026/reviews/',
    'event_schedule': 'https://eventyay.com/orga/event/fossasia/summit-2026/schedule/',
    'event_submissions': 'https://eventyay.com/orga/event/fossasia/summit-2026/submissions/',
    'event_team': 'https://eventyay.com/orga/event/fossasia/summit-2026/settings/team/',
    'event_url': 'https://eventyay.com/fossasia/summit-2026/',
    'expire_date': 'October 15, 2026',
    'full_submission_content': 'Title: Building Open Source Communities; Abstract: A practical proposal about collaboration.',
    'instance': 'eventyay',
    'invitation_link': 'https://eventyay.com/invite/demo-token/',
    'mail_count': '120',
    'month': 'September',
    'name': 'Jane Doe',
    'organizer': 'FOSSASIA',
    'other_speakers_line': 'Remaining speakers: Fred Jones',
    'payment_info': 'Please transfer the full amount to the bank account shown on your order page.',
    'prefix': 'SUMMIT',
    'proposal_title': 'Building Open Source Communities',
    'proposal_url': 'https://eventyay.com/fossasia/summit-2026/me/submissions/ABC12/',
    'questions': '- What is your T-shirt size?',
    'review_count': '85',
    'schedule_count': '3',
    'schedule_link': 'https://eventyay.com/orga/event/fossasia/summit-2026/schedule/',
    'schedule_paragraph': (
        'If this session was in the public schedule, please release a new schedule version '
        'so the public schedule is up to date: https://eventyay.com/orga/event/fossasia/summit-2026/schedule/'
    ),
    'session_link': 'https://eventyay.com/orga/event/fossasia/summit-2026/submissions/ABC12/',
    'settings_url': 'https://eventyay.com/common/account/notifications/',
    'speaker': 'Jane Doe',
    'speaker_schedule_new': 'Building Open Source Communities: Saturday, 10:00, Main Hall',
    'speakers': 'Jane Doe',
    'state': 'confirmed',
    'submission_count': '42',
    'submission_title': 'Building Open Source Communities',
    'submission_url': 'https://eventyay.com/fossasia/summit-2026/me/submissions/ABC12/',
    'talk_count': '20',
    'team': 'Organisers',
    'title': 'New order placed',
    'orga_url': 'https://eventyay.com/orga/event/fossasia/summit-2026/submissions/ABC12/',
    'total_with_currency': 'EUR 49.00',
    'url': 'https://eventyay.com/fossasia/summit-2026/order/ABC12/',
    'voucher_code': 'SPEAKER-EXAMPLE',
    'voucher_url': 'https://eventyay.com/fossasia/summit-2026/redeem/?voucher=SPEAKER-EXAMPLE',
}


class _PlaceholderUser:
    def __str__(self):
        return '{user_name}'


def _render_mail_template(template_name: str, context: dict) -> str:
    return render_to_string(template_name, context).strip()


def _talk_mail(role):
    def load():
        subject, text = get_default_template(role)
        return str(subject), str(text)

    return load


def _setting_mail(subject, setting_key):
    def load():
        return str(subject) % {'code': '{code}'}, str(DEFAULT_SETTINGS[setting_key]['default'])

    return load


def _account_confirmation_mail():
    site = SimpleNamespace(name='{platform_name}', domain='{platform_url}')
    subject = _render_mail_template('account/email/email_confirmation_signup_subject.txt', {'current_site': site})
    body = _render_mail_template(
        'account/email/email_confirmation_signup_message.txt',
        {'user': _PlaceholderUser(), 'current_site': site, 'activate_url': '{activate_url}'},
    )
    return subject, body


def _password_reset_mail():
    return str(_('Password recovery')), _render_mail_template('eventyay/email/forgot.txt.jinja', {'url': '{url}'})


def _security_notice_mail():
    body = _render_mail_template(
        'pretixcontrol/email/security_notice.txt', {'messages': '{changes}', 'url': '{url}'}
    )
    return str(_('Account information changed')), body


def _team_invitation_mail(template):
    def load():
        return str(template['subject']), str(template['text'])

    return load


def _monthly_invoice_mail():
    return MONTHLY_INVOICE_SUBJECT, MONTHLY_INVOICE_TEXT


def _notification_mail():
    notification = SimpleNamespace(title='{title}', detail='{detail}', url='{url}', attributes=[], actions=[])
    body = _render_mail_template(
        'pretixbase/email/notification.txt',
        {'notification': notification, 'settings_url': '{settings_url}', 'disable_url': '{disable_url}'},
    )
    return '[{instance}] {prefix}: {title}', body


def _send_enabled_platform_mail_template_receivers(disabled_modules):
    """Dispatch the template signal without invoking disabled plugins."""
    sync_receivers, async_receivers = platform_mail_templates._live_receivers(None)

    def is_enabled(receiver):
        func = receiver
        while isinstance(func, functools.partial):
            func = func.func
        receiver_app = apps.get_containing_app_config(func.__module__)
        return not receiver_app or receiver_app.name not in disabled_modules

    sync_receivers = [receiver for receiver in sync_receivers if is_enabled(receiver)]
    async_receivers = [receiver for receiver in async_receivers if is_enabled(receiver)]
    responses = []
    for receiver in sync_receivers:
        try:
            response = receiver(signal=platform_mail_templates, sender=None)
        except Exception as exc:
            platform_mail_templates._log_robust_failure(receiver, exc)
            responses.append((receiver, exc))
        else:
            responses.append((receiver, response))

    if async_receivers:

        async def call_receiver(receiver):
            try:
                return await receiver(signal=platform_mail_templates, sender=None)
            except Exception as exc:
                platform_mail_templates._log_robust_failure(receiver, exc)
                return exc

        async def call_receivers():
            results = await asyncio.gather(
                *(call_receiver(receiver) for receiver in async_receivers)
            )
            return zip(async_receivers, results)

        responses.extend(async_to_sync(call_receivers)())
    return responses


def get_platform_mail_templates() -> list[dict]:
    """Return valid core and active-plugin templates for the global catalogue."""
    listed_separately = {
        MailTemplateRoles.NEW_SUBMISSION,
        MailTemplateRoles.SUBMISSION_ACCEPT,
        MailTemplateRoles.SUBMISSION_REJECT,
        MailTemplateRoles.NEW_SCHEDULE,
    }
    templates = [
        {
            'key': role_value,
            'name': str(role_label),
            'category': _('System'),
            'trigger': str(role_label),
            'recipient_type': _('User'),
            'load': _talk_mail(role_value),
        }
        for role_value, role_label in MailTemplateRoles.choices
        if role_value not in listed_separately
    ]
    templates.extend([
        {'key': 'account-registration', 'name': _('Account registration'), 'category': _('Account'),
         'trigger': _('User registers'), 'load': _account_confirmation_mail},
        {'key': 'email-confirmation', 'name': _('Email confirmation'), 'category': _('Account'),
         'trigger': _('Email verification sent'), 'load': _account_confirmation_mail},
        {'key': 'password-reset', 'name': _('Password reset'), 'category': _('Account'),
         'trigger': _('Password reset requested'), 'load': _password_reset_mail},
        {'key': 'account-notification', 'name': _('Account notification'), 'category': _('Account'),
         'trigger': _('Account status changed'), 'load': _security_notice_mail},
        *[
            {'key': template['key'], 'name': template['name'], 'category': _('Team'),
             'trigger': template['trigger'], 'load': _team_invitation_mail(template),
             'preview': {'team': 'Program committee', 'expires': 'October 15, 2026, 10:00 (UTC)'}}
            for template in TEAM_INVITATION_MAIL_TEMPLATES
        ],
        {'key': 'platform-fee-notification', 'name': _('Platform fee notification'), 'category': _('Billing'),
         'trigger': _('Fee invoiced'), 'load': _monthly_invoice_mail},
        {'key': 'ticket-order-confirmation', 'name': _('Ticket order confirmation'), 'category': _('Ticketing'),
         'trigger': _('Order placed'),
         'load': _setting_mail(_('Your order: %(code)s'), 'mail_text_order_placed')},
        {'key': 'ticket-confirmation', 'name': _('Ticket confirmation'), 'category': _('Ticketing'),
         'trigger': _('Ticket confirmed'),
         'load': _setting_mail(_('Payment received for your order: %(code)s'), 'mail_text_order_paid')},
        {'key': 'ticket-cancellation', 'name': _('Ticket cancellation'), 'category': _('Ticketing'),
         'trigger': _('Order cancelled'),
         'load': _setting_mail(_('Order canceled: %(code)s'), 'mail_text_order_canceled')},
        {'key': MailTemplateRoles.NEW_SUBMISSION, 'name': _('CfP submission confirmation'), 'category': _('CfP'),
         'trigger': _('Proposal submitted'), 'load': _talk_mail(MailTemplateRoles.NEW_SUBMISSION)},
        {'key': MailTemplateRoles.SUBMISSION_ACCEPT, 'name': _('Proposal acceptance'), 'category': _('CfP'),
         'trigger': _('Proposal accepted'), 'load': _talk_mail(MailTemplateRoles.SUBMISSION_ACCEPT)},
        {'key': MailTemplateRoles.SUBMISSION_REJECT, 'name': _('Proposal rejection'), 'category': _('CfP'),
         'trigger': _('Proposal rejected'), 'load': _talk_mail(MailTemplateRoles.SUBMISSION_REJECT)},
        {'key': MailTemplateRoles.NEW_SCHEDULE, 'name': _('Speaker schedule update'), 'category': _('Schedule'),
         'trigger': _('Schedule updated'), 'load': _talk_mail(MailTemplateRoles.NEW_SCHEDULE)},
        {'key': 'system-notification', 'name': _('System notification'), 'category': _('System'),
         'trigger': _('System event'), 'load': _notification_mail},
    ])
    known_keys = {template['key'] for template in templates}
    disabled_modules = GlobalPluginConfig.get_disabled_modules()
    for receiver, response in _send_enabled_platform_mail_template_receivers(disabled_modules):
        if isinstance(response, Exception):
            continue
        if response is None:
            continue
        plugin_templates = [response] if isinstance(response, dict) else response
        if not isinstance(plugin_templates, (list, tuple)):
            logger.warning(
                'Receiver %r returned %r instead of a mail template dictionary or list',
                receiver,
                type(response),
            )
            continue
        for plugin_template in plugin_templates:
            if not isinstance(plugin_template, dict):
                logger.warning(
                    'Receiver %r returned a non-dictionary mail template entry',
                    receiver,
                )
                continue
            key = plugin_template.get('key')
            name = plugin_template.get('name')
            load = plugin_template.get('load')
            preview = plugin_template.get('preview', {})
            if (
                not isinstance(key, str)
                or not key
                or '/' in key
                or not isinstance(name, (str, Promise))
                or not str(name).strip()
                or not callable(load)
                or not isinstance(preview, dict)
                or not all(isinstance(preview_key, str) for preview_key in preview)
            ):
                logger.warning(
                    'Receiver %r returned a mail template with invalid key, name, or load fields',
                    receiver,
                )
                continue
            if key in known_keys:
                logger.warning('Receiver %r returned duplicate mail template key %r', receiver, key)
                continue

            validated_template = plugin_template.copy()
            url = validated_template.get('url')
            if url is not None and (
                not isinstance(url, str)
                or not url.startswith('/')
                or not url_has_allowed_host_and_scheme(url, allowed_hosts=set())
            ):
                logger.warning('Receiver %r returned unsafe mail template URL %r', receiver, url)
                validated_template.pop('url', None)
            templates.append(validated_template)
            known_keys.add(key)
    for template in templates:
        template.setdefault('recipient_type', _('User'))
        template.setdefault('preview', {})
    return templates


def text_to_editor_html(text: str) -> str:
    paragraphs = []
    for block in re.split(r'\n\s*\n', text.strip()):
        html = '<br>'.join(escape(line) for line in block.split('\n'))
        html = PLACEHOLDER_PATTERN.sub(r'<span data-variable="\1">{\1}</span>', html)
        paragraphs.append(f'<p>{html}</p>')
    return ''.join(paragraphs)


def get_mail_template_versions(load) -> list[dict]:
    versions = []
    seen = set()
    for code, name in django_settings.LANGUAGES:
        with translation.override(code):
            subject, body = load()
        if (subject, body) in seen:
            continue
        seen.add((subject, body))
        versions.append({
            'locale': code,
            'language': str(name),
            'subject': subject,
            'body': body,
            'body_html': text_to_editor_html(body),
        })
    return versions


class AdminMessageTemplatesView(AdministratorPermissionRequiredMixin, TemplateView):
    template_name = 'pretixcontrol/admin/messages/templates.html'

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx['templates'] = get_platform_mail_templates()
        return ctx


class AdminMessageTemplateDetailView(AdministratorPermissionRequiredMixin, TemplateView):
    template_name = 'pretixcontrol/admin/messages/template_detail.html'

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        key = self.kwargs.get('role', '')
        meta = next((t for t in get_platform_mail_templates() if t['key'] == key), None)
        if meta is None:
            raise Http404(_('Unknown email template.'))

        versions = get_mail_template_versions(meta['load'])
        default = versions[0]
        placeholder_keys = sorted(set(PLACEHOLDER_PATTERN.findall(default['subject'] + default['body'])))

        ctx['key'] = key
        ctx['role_label'] = meta['name']
        ctx['category'] = meta['category']
        ctx['trigger'] = meta['trigger']
        ctx['recipient_type'] = meta['recipient_type']
        ctx['versions'] = versions
        ctx['placeholder_keys'] = placeholder_keys
        ctx['placeholders_json'] = json.dumps(placeholder_keys)
        return ctx


class AdminMessageSendView(AdministratorPermissionRequiredMixin, View):
    def post(self, request, pk):
        mail = get_object_or_404(AdminEmailQueue, pk=pk)

        if mail.status == AdminEmailStatus.SENT:
            messages.warning(request, _('This email has already been sent.'))
        elif mail.status == AdminEmailStatus.DRAFT:
            messages.warning(request, _('Drafts cannot be sent directly. Move to outbox first.'))
        else:
            # Clear scheduled_at so the worker doesn't see a future time and re-delay.
            if mail.scheduled_at:
                mail.scheduled_at = None
                mail.save(update_fields=['scheduled_at'])
            send_admin_email.apply_async(args=[mail.pk])
            LogEntry.objects.create(
                content_type=ContentType.objects.get_for_model(AdminEmailQueue),
                object_id=mail.pk,
                user=request.user,
                action_type='eventyay.admin.mail.sent',
                data=json.dumps({'admin_email_id': mail.pk, 'subject': str(mail.subject)}),
            )
            messages.success(request, _('The email has been queued for sending.'))

        return redirect('eventyay_admin:admin.messages.outbox')


class AdminMessageCancelView(AdministratorPermissionRequiredMixin, View):
    def post(self, request, pk):
        with transaction.atomic():
            mail = (
                AdminEmailQueue.objects
                .select_for_update()
                .filter(pk=pk, status=AdminEmailStatus.QUEUED)
                .first()
            )
            if mail is None:
                messages.warning(request, _('This email could not be cancelled (not found or already processed).'))
                return redirect('eventyay_admin:admin.messages.outbox')

            mail.status = AdminEmailStatus.CANCELLED
            mail.save(update_fields=['status'])

        LogEntry.objects.create(
            content_type=ContentType.objects.get_for_model(AdminEmailQueue),
            object_id=mail.pk,
            user=request.user,
            action_type='eventyay.admin.mail.cancelled',
            data=json.dumps({'admin_email_id': mail.pk, 'subject': str(mail.subject)}),
        )

        messages.success(request, _('The email has been cancelled.'))
        return redirect('eventyay_admin:admin.messages.outbox')


class AdminMessageDeleteView(AdministratorPermissionRequiredMixin, View):
    def post(self, request, pk):
        mail = get_object_or_404(AdminEmailQueue, pk=pk, status=AdminEmailStatus.DRAFT)
        LogEntry.objects.create(
            content_type=ContentType.objects.get_for_model(AdminEmailQueue),
            object_id=pk,
            user=request.user,
            action_type='eventyay.admin.mail.deleted',
            data=json.dumps({'admin_email_id': pk, 'subject': str(mail.subject)}),
        )
        mail.delete()
        messages.success(request, _('The draft has been deleted.'))
        return redirect('eventyay_admin:admin.messages.drafts')


class AdminMessageDuplicateView(AdministratorPermissionRequiredMixin, View):
    def post(self, request, pk):
        mail = get_object_or_404(AdminEmailQueue, pk=pk)
        new_mail = mail.duplicate()
        LogEntry.objects.create(
            content_type=ContentType.objects.get_for_model(AdminEmailQueue),
            object_id=new_mail.pk,
            user=request.user,
            action_type='eventyay.admin.mail.duplicated',
            data=json.dumps({'source_id': pk, 'new_id': new_mail.pk, 'subject': str(new_mail.subject)}),
        )
        messages.success(request, _('The email has been duplicated as a draft.'))
        return redirect(new_mail.get_edit_url())


class AdminMessagePreviewView(StaffMemberRequiredMixin, View):
    """AJAX endpoint — sanitises and renders admin email preview HTML."""

    def post(self, request):
        content_type = request.content_type or ''
        if 'application/json' not in content_type:
            logger.debug('AdminMessagePreviewView: unexpected content_type %r', content_type)
            return JsonResponse({'html': AdminEmailQueue.make_html('')})

        try:
            payload = json.loads(request.body)
        except (ValueError, UnicodeDecodeError):
            return JsonResponse({'html': ''}, status=400)

        raw_html = payload.get('html', '')
        if not isinstance(raw_html, str):
            return JsonResponse({'html': ''}, status=400)

        safe_html = sanitize_email_html(raw_html)
        template_key = request.GET.get('template')
        template = None
        if template_key:
            template = next((t for t in get_platform_mail_templates() if t['key'] == template_key), None)
        if template:
            samples = {**TEMPLATE_PREVIEW_CONTEXT, **template['preview']}
            preview_html = fill_preview_placeholders(safe_html, samples, in_tags=True)
            html = AdminEmailQueue.make_html(preview_html)
            return JsonResponse({'html': fill_preview_placeholders(html, samples, in_tags=False)})

        samples = SAMPLE_CONTEXT
        preview_html = safe_html
        for key, value in samples.items():
            preview_html = preview_html.replace('{' + key + '}', str(value))

        return JsonResponse({'html': AdminEmailQueue.make_html(preview_html)})


class AdminMessageRecipientsView(AdministratorPermissionRequiredMixin, View):
    def get(self, request):
        data = request.GET.copy()
        if not data.get('recipient_group'):
            return JsonResponse({'count': 0, 'recipients': [], 'skipped': 0})
        form = AdminComposeRecipientsForm(data=data)
        if not form.is_valid():
            return JsonResponse({'count': 0, 'recipients': [], 'errors': form.errors}, status=400)

        filters = _extract_filter_dict(form.cleaned_data)
        recipients, skipped = resolve_admin_recipients(filters)

        preview = [
            {
                'name': r['name'],
                'email': r['email'],
                'status': r.get('status', ''),
                'role': r.get('role', ''),
                'reason': r.get('reason', ''),
            }
            for r in recipients[:100]
        ]

        return JsonResponse({
            'count': len(recipients),
            'skipped': skipped,
            'recipients': preview,
        })


class AdminMessageSentDetailView(AdministratorPermissionRequiredMixin, TemplateView):
    template_name = 'pretixcontrol/admin/messages/sent_detail.html'

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        mail = get_object_or_404(AdminEmailQueue, pk=self.kwargs['pk'], status=AdminEmailStatus.SENT)
        ctx['mail'] = mail
        default_locale = django_settings.LANGUAGE_CODE
        ctx['html_body'] = AdminEmailQueue.make_html(LazyI18nString(mail.message).localize(default_locale))
        return ctx


class AdminMessageSentRecipientsView(AdministratorPermissionRequiredMixin, View):
    def get(self, request, pk):
        mail = get_object_or_404(AdminEmailQueue, pk=pk, status=AdminEmailStatus.SENT)
        try:
            page = max(1, int(request.GET.get('page', '1')))
        except ValueError:
            page = 1
        pagesize = 50
        qs = mail.recipients.select_related('user').order_by('email')
        total = qs.count()
        offset = (page - 1) * pagesize
        rows = [
            {
                'email': r.email,
                'name': r.name or '',
                'sent': r.sent,
                'error': r.error or '',
            }
            for r in qs[offset: offset + pagesize]
        ]
        return JsonResponse({
            'count': total,
            'recipients': rows,
            'has_more': total > (offset + pagesize),
        })
