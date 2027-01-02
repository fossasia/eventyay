import json
import logging
import string
from datetime import date, datetime, time, timedelta
from urllib.parse import urlencode
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.core.validators import RegexValidator
from django.db import models, transaction
from django.db.models.signals import m2m_changed
from django.dispatch import receiver
from django.urls import reverse
from django.utils.crypto import get_random_string
from django.utils.functional import cached_property
from django.utils.timezone import get_current_timezone, make_aware, now
from django.utils.translation import gettext_lazy as _
from django_scopes import scope, scopes_disabled
from rules.contrib.models import RulesModelBase, RulesModelMixin

from eventyay.base.models.base import LoggedModel
from eventyay.base.operational_logging import emit_logged_action
from eventyay.base.models.mixins import TimestampedModel
from eventyay.base.validators import OrganizerSlugBanlistValidator
from eventyay.common.urls import EventUrls, build_absolute_uri
from eventyay.talk_rules.event import (
    can_change_any_organizer_settings,
    can_change_organizer_settings,
    can_change_teams,
    has_any_organizer_permissions,
    is_any_organizer,
)

from ..settings import settings_hierarkey
from . import BillingInvoice
from .auth import User


logger = logging.getLogger(__name__)

TEAM_INVITE_VALIDITY = timedelta(hours=48)
TEAM_INVITE_REMINDER_AFTER = timedelta(hours=24)

#: Permissions withheld from API tokens of teams without ``all_events``. Both allow granting access beyond the
#: team's events: through teams, or through devices and webhooks managed with the organizer settings permission.
#: The British spelling is included because ``Team.has_permission()`` accepts that alias.
ALL_EVENTS_ONLY_TOKEN_PERMISSIONS = frozenset(
    {'can_change_teams', 'can_change_organizer_settings', 'can_change_organiser_settings'}
)


class TeamPermissionError(PermissionDenied):
    """Raised when team access permission checks fail to preserve administrator access."""

    pass


def check_access_permissions(organizer):
    """We run this method when team permissions are changed, inside a transaction.

    We need to make sure that after the change is made, there is still somebody who has
    administrator access to every event and the organizer itself.
    """
    warnings = []
    teams = organizer.teams.all().annotate(member_count=models.Count('members')).filter(member_count__gt=0)
    if not [t for t in teams if t.can_change_teams]:
        raise TeamPermissionError(
            _(
                'There must be at least one team with the permission to change teams, '
                'as otherwise nobody can create new teams or grant permissions to existing teams.'
            )
        )
    if not [t for t in teams if t.can_create_events]:
        warnings.append(
            (
                'no_can_create_events',
                _('Nobody on your teams has the permission to create new events.'),
            )
        )
    if not [t for t in teams if t.can_change_organizer_settings]:
        warnings.append(
            (
                'no_can_change_organizer_settings',
                _('Nobody on your teams has the permission to change organizer-level settings.'),
            )
        )

    for event in organizer.events.all():
        event_teams = teams.filter(models.Q(limit_events=event) | models.Q(all_events=True)).distinct()
        if not event_teams:
            raise TeamPermissionError(
                str(
                    _(
                        'There must be at least one team with access to every event. '
                        'Currently, nobody has access to {event_name}.'
                    )
                ).format(event_name=event.name)
            )
        if not [t for t in event_teams if t.can_change_event_settings]:
            warnings.append(
                (
                    'no_can_change_event_settings',
                    str(
                        _('Nobody on your teams has the permissions to change settings for the event {event_name}')
                    ).format(event_name=event.name),
                )
            )
    return warnings


# We don't subclass PretalxModel because:
# - We want to avoid the `objects = ScopedManager()` (we may use it later, after the making "enext" stable enough).
# - We don't want to inherit the LogMixin (already have LoggedModel).
@settings_hierarkey.add(cache_namespace='organizer')
class Organizer(LoggedModel, TimestampedModel, RulesModelMixin, models.Model, metaclass=RulesModelBase):
    """
    This model represents an entity organizing events, e.g. a company, institution,
    charity, person, …

    :param name: The organizer's name
    :type name: str
    :param slug: A globally unique, short name for this organizer, to be used
                 in URLs and similar places.
    :type slug: str
    """

    settings_namespace = 'organizer'
    name = models.CharField(max_length=200, verbose_name=_('Name'))
    slug = models.CharField(
        max_length=50,
        db_index=True,
        help_text=_(
            'Should be short, only contain lowercase letters, numbers, dots, and dashes. Every slug can only be used '
            'once. This is being used in URLs to refer to your organizer accounts and your events.'
        ),
        validators=[
            RegexValidator(
                regex=r'^[a-zA-Z0-9](?:[a-zA-Z0-9.-]*[a-zA-Z0-9])?\Z',
                message=_('The slug may only contain letters, numbers, dots and dashes.'),
            ),
            OrganizerSlugBanlistValidator(),
        ],
        verbose_name=_('Short form'),
        unique=True,
    )

    class Meta:
        verbose_name = _('Organizer')
        verbose_name_plural = _('Organizers')
        ordering = ('name',)

        # Note: The views which use these permissions need to revisit the permission names.
        # The permission names change when we move the code to a different app.
        rules_permissions = {
            'view': has_any_organizer_permissions,
            'update': can_change_organizer_settings,
            'list': can_change_any_organizer_settings,
            'view_any': is_any_organizer,
        }

    def __str__(self) -> str:
        return self.name

    class orga_urls(EventUrls):
        """URL patterns for organizer panel views of this organizer."""

        base_path = settings.BASE_PATH
        base = '{base_path}/orga/organizer/{self.slug}/'
        settings = '{base_path}/orga/organizer/{self.slug}/settings/'
        delete = '{settings}delete'
        teams = '{base_path}/common/organizer/{self.slug}/teams'
        new_team = '{base_path}/common/organizer/{self.slug}/team/add'
        user_search = '{base}api/users'

    @transaction.atomic
    def shred(self, person=None):
        """Irrevocably deletes the organizer and all related events and their
        data."""
        from eventyay.base.models import LogEntry

        LogEntry.objects.create(
            user=person,
            action_type='eventyay.organizer.delete',
            content_object=self,
            is_orga_action=True,
            data=json.dumps(
                {
                    'slug': self.slug,
                    'name': str(self.name),
                }
            ),
        )
        try:
            emit_logged_action(
                'eventyay.organizer.delete',
                object_id=self.pk,
                user_id=getattr(person, 'pk', None),
                is_orga_action=True,
                model='Organizer',
            )
        except Exception:
            pass
        for event in self.events.all():
            with scope(event=event):
                event.shred(person=person)
        # We keep our logged actions, even with the now-broken content type
        self.delete()

    shred.alters_data = True

    def save(self, *args, **kwargs):
        obj = super().save(*args, **kwargs)
        self.get_cache().clear()
        return obj

    def get_cache(self):
        """
        Returns an :py:class:`ObjectRelatedCache` object. This behaves equivalent to
        Django's built-in cache backends, but puts you into an isolated environment for
        this organizer, so you don't have to prefix your cache keys. In addition, the cache
        is being cleared every time the organizer changes.

        .. deprecated:: 1.9
           Use the property ``cache`` instead.
        """
        return self.cache

    @cached_property
    def cache(self):
        """
        Returns an :py:class:`ObjectRelatedCache` object. This behaves equivalent to
        Django's built-in cache backends, but puts you into an isolated environment for
        this organizer, so you don't have to prefix your cache keys. In addition, the cache
        is being cleared every time the organizer changes.
        """
        from eventyay.base.cache import ObjectRelatedCache

        return ObjectRelatedCache(self)

    @property
    def timezone(self) -> ZoneInfo:
        try:
            return ZoneInfo(key=self.settings.timezone)
        except ZoneInfoNotFoundError:
            logger.warning('Wrong data in organizer timezone setting: %s', self.settings.timezone)
            return ZoneInfo(key='UTC')

    @cached_property
    def all_logentries_link(self):
        return reverse(
            'control:organizer.log',
            kwargs={
                'organizer': self.slug,
            },
        )

    @property
    def has_gift_cards(self):
        return self.cache.get_or_set(
            key='has_gift_cards',
            timeout=15,
            default=self.issued_gift_cards.exists,
        )

    @property
    def accepted_gift_cards(self):
        # Gift cards are only valid within the organizer that issued them. Money paid for a card
        # is held by the issuer's payment account, so redeeming it elsewhere would shift liability.
        return self.issued_gift_cards.all()

    @property
    def default_gift_card_expiry(self):
        if self.settings.giftcard_expiry_years is not None:
            tz = get_current_timezone()
            return make_aware(
                datetime.combine(
                    date(
                        now().astimezone(tz).year + self.settings.get('giftcard_expiry_years', as_type=int),
                        12,
                        31,
                    ),
                    time(hour=23, minute=59, second=59),
                ),
                tz,
            )

    def allow_delete(self):
        from . import Event, Invoice, Order

        return (
            not Order.objects.filter(event__organizer=self).exists()
            and not Invoice.objects.filter(event__organizer=self).exists()
            and not self.devices.exists()
            and not Event.awaiting_file_deletion().filter(organizer=self).exists()
        )

    @scopes_disabled()
    def delete_sub_objects(self):
        from django.db.models import ProtectedError

        from eventyay.base.models.log import LogEntry

        for e in self.events.all():
            e.delete_sub_objects()
            e.delete()
        LogEntry.all.filter(api_token__team__organizer=self).update(api_token=None)
        try:
            self.teams.all().delete()
        except ProtectedError as exc:
            protected_labels = ', '.join(sorted({obj._meta.label for obj in exc.protected_objects})) or 'unknown'
            logger.warning(
                'Team deletion blocked for organizer %s by protected objects: %s', self.slug, protected_labels
            )
            raise

    def has_unpaid_invoice(self):
        # Check if Organizer has unpaid invoices which status is pending or expired
        return BillingInvoice.objects.filter(
            organizer=self,
            status__in=[BillingInvoice.STATUS_PENDING, BillingInvoice.STATUS_EXPIRED],
        ).exists()


def generate_invite_token():
    return get_random_string(length=32, allowed_chars=string.ascii_lowercase + string.digits)


def generate_api_token():
    return get_random_string(length=64, allowed_chars=string.ascii_lowercase + string.digits)


TEAM_PERMISSIONS = {
    'list': can_change_teams,
    'view': can_change_teams,
    'create': can_change_teams,
    'update': can_change_teams,
    'delete': can_change_teams,
    'invite': can_change_teams,
    'delete_invite': can_change_teams,
    'remove_member': can_change_teams,
}


class Team(LoggedModel, TimestampedModel, RulesModelMixin, models.Model, metaclass=RulesModelBase):
    """
    A team is a collection of people given certain access rights to one or more events of an organizer.

    :param name: The name of this team
    :type name: str
    :param organizer: The organizer this team belongs to
    :type organizer: Organizer
    :param members: A set of users who belong to this team
    :param all_events: Whether this team has access to all events of this organizer
    :type all_events: bool
    :param limit_events: A set of events this team has access to. Irrelevant if ``all_events`` is ``True``.
    :param can_create_events: Whether or not the members can create new events with this organizer account.
    :type can_create_events: bool
    :param can_change_teams: If ``True``, the members can change the teams of this organizer account.
    :type can_change_teams: bool
    :param can_change_organizer_settings: If ``True``, the members can change the settings of this organizer account.
    :type can_change_organizer_settings: bool
    :param can_view_event_info: If ``True``, the members can read the public-facing setup of the associated
                                events, e.g. for website integrations. It does not allow any changes.
    :type can_view_event_info: bool
    :param can_change_event_settings: If ``True``, the members can change the settings of the associated events.
    :type can_change_event_settings: bool
    :param can_change_items: If ``True``, the members can change and add items and related objects
                             for the associated events.
    :type can_change_items: bool
    :param can_view_orders: If ``True``, the members can inspect details of all orders of the associated events.
    :type can_view_orders: bool
    :param can_change_orders: If ``True``, the members can change details of orders of the associated events.
    :type can_change_orders: bool
    :param can_manage_bank_transfers: If ``True``, the members can import bank data and manage bank transfer refunds.
    :type can_manage_bank_transfers: bool
    :param can_checkin_orders: If ``True``, the members can perform check-in related actions.
    :type can_checkin_orders: bool
    :param can_view_vouchers: If ``True``, the members can inspect details of all vouchers of the associated events.
    :type can_view_vouchers: bool
    :param can_change_vouchers: If ``True``, the members can change and create vouchers for the associated events.
    :type can_change_vouchers: bool
    """

    organizer = models.ForeignKey(Organizer, related_name='teams', on_delete=models.CASCADE)
    name = models.CharField(max_length=190, verbose_name=_('Team name'))
    members = models.ManyToManyField(User, related_name='teams', verbose_name=_('Team members'))
    all_events = models.BooleanField(default=False, verbose_name=_('All events (including newly created ones)'))
    limit_events = models.ManyToManyField('Event', verbose_name=_('Limit to events'), blank=True)
    is_core_team = models.BooleanField(
        editable=False,
        default=False,
        verbose_name=_('Core Organizing Team'),
        help_text=_(
            'Members of the core team are the owners of the organizer account and can perform owner-only '
            'actions such as anonymizing event data. This designation is permanent.'
        ),
    )

    can_create_events = models.BooleanField(
        default=False,
        verbose_name=_('Can create events'),
    )
    can_change_teams = models.BooleanField(
        default=False,
        verbose_name=_('Can change teams and permissions'),
    )
    can_change_organizer_settings = models.BooleanField(
        default=False,
        verbose_name=_('Can change organizer settings'),
        help_text=_(
            'Someone with this setting can get access to most data of all of your events, i.e. via privacy '
            'reports, so be careful who you add to this team!'
        ),
    )
    can_manage_gift_cards = models.BooleanField(default=False, verbose_name=_('Can manage gift cards'))

    can_view_event_info = models.BooleanField(
        default=False,
        verbose_name=_('Read-only access to event information'),
        help_text=_('For website and other integrations that only display event information'),
    )
    can_change_event_settings = models.BooleanField(default=False, verbose_name=_('Can change event settings'))
    can_change_config = models.BooleanField(
        default=False,
        verbose_name=_('Can change config'),
        help_text=_(
            'Edit in-video Event Config such as theme, connection limits, and BBB defaults.'
        ),
    )
    can_change_items = models.BooleanField(default=False, verbose_name=_('Can change product settings'))
    can_view_orders = models.BooleanField(default=False, verbose_name=_('Can view orders'))
    can_change_orders = models.BooleanField(default=False, verbose_name=_('Can change orders'))
    can_manage_bank_transfers = models.BooleanField(
        default=False,
        verbose_name=_('Can manage bank transfers'),
        help_text=_('Import bank data and export refunds for bank transfer payments.'),
    )
    can_checkin_orders = models.BooleanField(
        default=False,
        verbose_name=_('Can perform check-ins'),
        help_text=_(
            'This includes searching for attendees, which can be used to obtain personal information about '
            'attendees. Users with "can change orders" can also perform check-ins.'
        ),
    )
    can_view_vouchers = models.BooleanField(default=False, verbose_name=_('Can view vouchers'))
    can_change_vouchers = models.BooleanField(default=False, verbose_name=_('Can change vouchers'))

    TEAMSHIFTS_ROLE_CHOICES = [
        ('coordinator', _('Event Coordinator')),
        ('lead', _('Team Lead')),
    ]

    teamshifts_role = models.CharField(
        max_length=20,
        choices=TEAMSHIFTS_ROLE_CHOICES,
        default='',
        blank=True,
        verbose_name=_('TeamShifts role'),
    )
    all_teamshifts_roles = models.BooleanField(default=False, verbose_name=_('All teamshifts roles'))
    limit_teamshifts_roles = models.JSONField(default=list, blank=True, verbose_name=_('Limit teamshifts roles'))
    hide_teamshifts_emails = models.BooleanField(default=False, verbose_name=_('Hide email addresses'))

    def __str__(self) -> str:
        return _('%(name)s on %(object)s') % {
            'name': str(self.name),
            'object': str(self.organizer),
        }

    PERMISSION_IMPLICATIONS = {
        'can_change_orders': ('can_view_orders',),
        'can_change_vouchers': ('can_view_vouchers',),
        'can_manage_bank_transfers': ('can_view_orders',),
    }

    # Boolean ``is_*`` fields that describe the team rather than grant a permission. They must stay out of
    # ``permission_set()`` so that API tokens and devices of the team never inherit them.
    NON_PERMISSION_FLAGS = frozenset({'is_core_team'})

    @classmethod
    def _permission_field_names(cls) -> tuple:
        cached = cls.__dict__.get('_permission_field_names_cache')
        if cached is None:
            cached = tuple(
                field.name
                for field in cls._meta.get_fields()
                if isinstance(field, models.BooleanField)
                and (field.name.startswith('can_') or field.name.startswith('is_'))
                and field.name not in cls.NON_PERMISSION_FLAGS
            )
            cls._permission_field_names_cache = cached
        return cached

    def save(self, *args, **kwargs):
        if self.pk and not self._state.adding:
            previous = Team.objects.values('is_core_team', 'organizer_id').get(pk=self.pk)
            if previous['is_core_team'] != self.is_core_team or (
                self.is_core_team and previous['organizer_id'] != self.organizer_id
            ):
                raise TeamPermissionError(_('The Core Organizing Team designation is permanent.'))
        if self.is_core_team:
            for field in self._permission_field_names():
                setattr(self, field, True)
            self.all_events = True
            self.all_teamshifts_roles = True
            self.teamshifts_role = 'coordinator'
            self.limit_teamshifts_roles = []
            self.force_hide_speaker_names = self.force_hide_speaker_emails = False
            self.hide_exhibition_applicant_emails = self.hide_teamshifts_emails = False
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        if self.is_core_team:
            raise TeamPermissionError(_('The Core Organizing Team cannot be deleted.'))
        return super().delete(*args, **kwargs)

    def _granted_permissions(self) -> set:
        return {name for name in self._permission_field_names() if getattr(self, name) is True}

    def permission_set(self) -> set:
        granted = self._granted_permissions()
        implied = set()
        for perm in granted:
            implied.update(self.PERMISSION_IMPLICATIONS.get(perm, ()))
        return granted | implied

    @property
    def can_change_settings(self):  # Legacy compatiblilty
        return self.can_change_event_settings

    @property
    def can_change_organiser_settings(self):
        """British spelling alias used by Talk code and tests."""
        return self.can_change_organizer_settings

    @can_change_organiser_settings.setter
    def can_change_organiser_settings(self, value):
        self.can_change_organizer_settings = value

    @property
    def organiser(self):
        """British spelling alias used by Talk code and tests."""
        return self.organizer

    @organiser.setter
    def organiser(self, value):
        self.organizer = value

    def has_permission(self, perm_name):
        try:
            if getattr(self, perm_name):
                return True
            for p, implications in self.PERMISSION_IMPLICATIONS.items():
                if perm_name in implications and getattr(self, p):
                    return True
            return False
        except AttributeError:
            raise ValueError('Invalid required permission: %s' % perm_name)

    def permission_for_event(self, event):
        if self.all_events:
            return event.organizer_id == self.organizer_id
        else:
            return self.limit_events.filter(pk=event.pk).exists()

    @property
    def active_tokens(self):
        return self.tokens.filter(active=True)

    class Meta:
        verbose_name = _('Team')
        verbose_name_plural = _('Teams')
        constraints = [
            models.UniqueConstraint(fields=['organizer'], condition=models.Q(is_core_team=True), name='unique_core_team_per_organizer'),
        ]
        rules_permissions = TEAM_PERMISSIONS

    # From Talk
    limit_tracks = models.ManyToManyField(
        to='Track',
        verbose_name=_('Restrict access to tracks'),
        blank=True,
        help_text=_(
            'Limit this team to the selected tracks. Members only see proposals, sessions, '
            'reviews, speakers, schedule data, exports, and API results for those tracks. '
            'Leave empty for access to all tracks in the team’s events. '
            'Configure tracks per event below.'
        ),
    )
    can_change_submissions = models.BooleanField(
        default=False,
        verbose_name=_('Reviewer Manager — can edit and manage submissions'),
        help_text=_(
            'Can edit submission details, change proposal states (accept/reject/waitlist), '
            'manage submission metadata, and oversee the review workflow. '
            'This provides full management permissions beyond standard reviewing.'
        ),
    )
    is_reviewer = models.BooleanField(
        default=False,
        verbose_name=_('Reviewer — can only review submissions'),
        help_text=_(
            'Can review and provide feedback on submissions but cannot edit details or change submission states.'
        ),
    )
    force_hide_speaker_names = models.BooleanField(
        verbose_name=_('Always hide speaker details'),
        help_text=_(
            'Normally, speaker anonymisation follows each event’s review settings. '
            'When enabled, this team <strong>always</strong> hides speaker names and details '
            'in proposal and review views, exports, and API responses — even if the event '
            'review phase would otherwise show them. Applies together with any track limits.'
        ),
        default=False,
    )
    force_hide_speaker_emails = models.BooleanField(
        verbose_name=_('Always hide speaker emails only'),
        help_text=_(
            'When enabled, this team cannot see speaker email addresses in organiser views, '
            'exports, or API responses, but can still see other speaker details (unless '
            '“Always hide speaker details” is also enabled).'
        ),
        default=False,
    )

    can_change_exhibition_proposals = models.BooleanField(
        default=False,
        verbose_name=_('Reviewer Manager — can review and manage exhibitor proposals'),
        help_text=_(
            'Can review proposals and approve or reject exhibitor and sponsor applications. '
            'This provides full proposal-management permissions beyond standard reviewing, '
            'without granting access to the rest of the event setup.'
        ),
    )
    is_exhibition_reviewer = models.BooleanField(
        default=False,
        verbose_name=_('Exhibitor Reviewer — can only review exhibitor proposals'),
        help_text=_(
            'Can review and provide feedback on exhibitor and sponsor proposals but cannot '
            'approve, reject, or otherwise manage them.'
        ),
    )
    hide_exhibition_applicant_emails = models.BooleanField(
        default=False,
        verbose_name=_('Hide emails of applicants'),
        help_text=_(
            'When enabled, Exhibitor Reviewers on this team cannot see the email addresses '
            'of proposal applicants, but can still review the rest of the proposal.'
        ),
    )
    can_manage_social_media = models.BooleanField(
        default=False,
        verbose_name=_('Can manage social media settings'),
        help_text=_(
            'Allows members of this team to connect social media accounts, '
            'manage draft posts, and automate social media publications.'
        ),
    )


    can_video_manage_content = models.BooleanField(
        default=False,
        verbose_name=_('Video: Can manage rooms and content'),
        help_text=_(
            'Create and edit stages and chat/video channels; edit and delete rooms.'
        ),
    )
    can_video_moderate = models.BooleanField(
        default=False,
        verbose_name=_('Video: Can moderate users and engagement'),
        help_text=_(
            'Announce globally and in rooms; list and moderate users; moderate chat; '
            'see room viewers; manage polls and Q&A; access BBB recordings.'
        ),
    )
    can_video_manage_kiosks = models.BooleanField(
        default=False,
        verbose_name=_('Video: Can manage kiosks'),
        help_text=_('Allows creating and editing kiosk displays inside Eventyay Video.'),
    )
    can_video_view_analytics = models.BooleanField(
        default=False,
        verbose_name=_('Video: Can view analytics'),
        help_text=_('Allows viewing Eventyay Video statistics and analytics dashboards.'),
    )

    @cached_property
    def permission_set_display(self) -> set:
        """The same as :meth:`permission_set`, but with human-readable names."""
        return {getattr(self._meta.get_field(attr), 'verbose_name', None) or attr for attr in self.permission_set}

    @cached_property
    def events(self):
        if self.all_events:
            return self.organizer.events.all()
        return self.limit_events.all()

    def get_orga_teams_tab_url(self, next_url=None):
        """Unified organizer teams page with this team selected (permissions)."""
        base = reverse('eventyay_common:organizer.teams', kwargs={'organizer': self.organizer.slug})
        query = [('team', str(self.pk)), ('section', 'permissions')]
        if next_url:
            query.append(('next', next_url))
        return f'{base}?{urlencode(query)}'

    class orga_urls(EventUrls):
        """URL patterns for organizer panel views of this team."""

        base_path = settings.BASE_PATH
        base = '{self.organizer.orga_urls.teams}?team={self.pk}&section=permissions'
        delete = '{base_path}/common/organizer/{self.organizer.slug}/team/{self.pk}/delete'


def default_team_invite_expiry():
    return now() + TEAM_INVITE_VALIDITY


class TeamInviteQuerySet(models.QuerySet):
    def open(self):
        """Invites that are still pending and have not expired yet."""
        return self.filter(state=TeamInvite.State.PENDING, expires__gt=now())


class TeamInviteManager(models.Manager.from_queryset(TeamInviteQuerySet)):
    """Hides accepted invites; the invitee is a team member from then on."""

    def get_queryset(self):
        return super().get_queryset().exclude(state=TeamInvite.State.ACCEPTED)


class TeamInvite(models.Model):
    """
    A TeamInvite represents someone who has been invited to a team. Team membership is only
    granted once the invitee accepts the invitation.

    :param team: The team the person is invited to
    :type team: Team
    :param email: The email the invite has been sent to
    :type email: str
    :param token: The secret required to redeem the invite
    :type token: str
    :param user: The account the invite is bound to, set when the invitee already has an account,
        registers through the invitation link, or opens that link while logged in with the invited address
    :type user: User
    :param state: Whether the invite is pending, accepted, declined or expired
    :type state: str
    :param expires: After this point in time, the invite can no longer be accepted
    :type expires: datetime
    """

    class State(models.TextChoices):
        PENDING = 'pending', _('Pending')
        ACCEPTED = 'accepted', _('Accepted')
        DECLINED = 'declined', _('Declined')
        EXPIRED = 'expired', _('Expired')

    team = models.ForeignKey(Team, related_name='invites', on_delete=models.CASCADE)
    email = models.EmailField(null=True, blank=True)
    token = models.CharField(default=generate_invite_token, max_length=64, null=True, blank=True)
    user = models.ForeignKey(
        User,
        related_name='team_invites',
        on_delete=models.CASCADE,
        null=True,
        blank=True,
    )
    invited_by = models.ForeignKey(
        User,
        related_name='+',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
    )
    state = models.CharField(max_length=16, choices=State.choices, default=State.PENDING)
    created = models.DateTimeField(default=now)
    expires = models.DateTimeField(default=default_team_invite_expiry)
    reminder_sent = models.DateTimeField(null=True, blank=True)
    responded = models.DateTimeField(null=True, blank=True)

    objects = TeamInviteManager()
    all_objects = models.Manager.from_queryset(TeamInviteQuerySet)()

    def __str__(self) -> str:
        return _("Invite to team '{team}' for '{email}'").format(team=str(self.team), email=self.email)

    @cached_property
    def organizer(self):
        return self.team.organizer

    @cached_property
    def invitation_url(self):
        return build_absolute_uri('eventyay_common:auth.invite', kwargs={'token': self.token})

    @property
    def is_expired(self) -> bool:
        if self.state == self.State.EXPIRED:
            return True
        return self.state == self.State.PENDING and self.expires <= now()

    @property
    def is_open(self) -> bool:
        return self.state == self.State.PENDING and self.expires > now()

    @property
    def display_state(self) -> str:
        return self.State.EXPIRED if self.is_expired else self.state

    @property
    def display_state_label(self) -> str:
        return self.State(self.display_state).label

    @property
    def display_state_css_class(self) -> str:
        return {
            self.State.ACCEPTED: 'label-success',
            self.State.DECLINED: 'label-danger',
            self.State.EXPIRED: 'label-warning',
            self.State.PENDING: 'label-info',
        }.get(self.display_state, 'label-default')

    def send(self):
        from eventyay.base.services.teams import send_team_invite

        return send_team_invite(self)

    send.alters_data = True


class TeamAPIToken(models.Model):
    """
    A TeamAPIToken represents an API token that has the same access level as the team it belongs to.

    :param team: The team the person is invited to
    :type team: Team
    :param name: A human-readable name for the token
    :type name: str
    :param active: Whether or not this token is active
    :type active: bool
    :param token: The secret required to submit to the API
    :type token: str
    """

    team = models.ForeignKey(Team, related_name='tokens', on_delete=models.CASCADE)
    name = models.CharField(max_length=190)
    active = models.BooleanField(default=True)
    token = models.CharField(default=generate_api_token, max_length=64)

    def get_event_permission_set(self, organizer, event) -> set:
        """
        Gets a set of permissions (as strings) that a token holds for a particular event

        :param organizer: The organizer of the event
        :param event: The event to check
        :return: set of permissions
        """
        has_event_access = (self.team.all_events and organizer == self.team.organizer) or (
            event in self.team.limit_events.all()
        )
        return self.team.permission_set() if has_event_access else set()

    def get_organizer_permission_set(self, organizer) -> set:
        """
        Gets a set of permissions (as strings) that a token holds for a particular organizer

        :param organizer: The organizer of the event
        :return: set of permissions
        """
        if self.team.organizer != organizer:
            return set()
        if not self.team.all_events:
            return set()
        return self.team.permission_set()

    def has_event_permission(self, organizer, event, perm_name=None, request=None) -> bool:
        """
        Checks if this token is part of a team that grants access of type ``perm_name``
        to the event ``event``.

        :param organizer: The organizer of the event
        :param event: The event to check
        :param perm_name: The permission, e.g. ``can_change_teams``
        :param request: This parameter is ignored and only defined for compatibility reasons.
        :return: bool
        """
        has_event_access = (self.team.all_events and organizer == self.team.organizer) or (
            event in self.team.limit_events.all()
        )
        if isinstance(perm_name, (tuple, list)):
            return has_event_access and any(self.team.has_permission(p) for p in perm_name)
        return has_event_access and (not perm_name or self.team.has_permission(perm_name))

    def has_organizer_permission(self, organizer, perm_name=None, request=None):
        """
        Checks if this token is part of a team that grants access of type ``perm_name``
        to the organizer ``organizer``.

        :param organizer: The organizer to check
        :param perm_name: The permission, e.g. ``can_change_teams``
        :param request: This parameter is ignored and only defined for compatibility reasons.
        :return: bool
        """
        if organizer != self.team.organizer:
            return False
        if not self.team.all_events:
            if not perm_name:
                return False
            if isinstance(perm_name, (tuple, list)):
                return any(self.has_organizer_level_permission(p) for p in perm_name)
            return self.has_organizer_level_permission(perm_name)
        if isinstance(perm_name, (tuple, list)):
            return any(self.has_organizer_level_permission(p) for p in perm_name)
        return not perm_name or self.has_organizer_level_permission(perm_name)

    def has_organizer_level_permission(self, perm_name: str) -> bool:
        if not self.team.all_events:
            return False
        return self.team.has_permission(perm_name)

    def get_events_with_any_permission(self):
        """
        Returns a queryset of events the token has any permissions to.

        :return: Iterable of Events
        """
        if self.team.all_events:
            return self.team.organizer.events.all()
        else:
            return self.team.limit_events.all()

    def get_events_with_permission(self, permission, request=None):
        """
        Returns a queryset of events the token has a specific permissions to.

        :param request: Ignored, for compatibility with User model
        :return: Iterable of Events
        """
        if (isinstance(permission, (list, tuple)) and any(getattr(self.team, p, False) for p in permission)) or (
            isinstance(permission, str) and getattr(self.team, permission, False)
        ):
            return self.get_events_with_any_permission()
        else:
            return self.team.organizer.events.none()


class OrganizerBillingModel(models.Model):
    """
    Billing model - support billing information for organizer
    """

    organizer = models.ForeignKey('Organizer', on_delete=models.CASCADE, related_name='billing')

    primary_contact_name = models.CharField(
        max_length=255,
        verbose_name=_('Primary Contact Name'),
    )

    primary_contact_email = models.EmailField(
        max_length=255,
        verbose_name=_('Primary Contact Email'),
    )

    company_or_organization_name = models.CharField(
        max_length=255,
        verbose_name=_('Company or Organization Name'),
    )

    address_line_1 = models.CharField(
        max_length=255,
        verbose_name=_('Address Line 1'),
    )

    address_line_2 = models.CharField(
        max_length=255,
        verbose_name=_('Address Line 2'),
    )

    city = models.CharField(
        max_length=255,
        verbose_name=_('City'),
    )

    zip_code = models.CharField(
        max_length=255,
        verbose_name=_('Zip Code'),
    )

    country = models.CharField(
        max_length=255,
        verbose_name=_('Country'),
    )

    preferred_language = models.CharField(
        max_length=255,
        verbose_name=_('Preferred Language'),
    )

    tax_id = models.CharField(
        max_length=255,
        verbose_name=_('Tax ID'),
    )

    invoice_voucher = models.ForeignKey(
        'base.InvoiceVoucher',
        on_delete=models.CASCADE,
        related_name='billing',
        null=True,
    )

    stripe_customer_id = models.CharField(
        max_length=255,
        verbose_name=_('Stripe Customer ID'),
        blank=True,
        null=True,
    )

    stripe_payment_method_id = models.CharField(
        max_length=255,
        verbose_name=_('Payment Method'),
        blank=True,
        null=True,
    )

    stripe_setup_intent_id = models.CharField(
        max_length=255,
        verbose_name=_('Setup Intent ID'),
        blank=True,
        null=True,
    )

    def delete(self, *args, **kwargs):
        super().delete(*args, **kwargs)
        self.organizer.cache.clear()

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        self.organizer.cache.clear()


@receiver(m2m_changed, sender=Team.members.through)
@scopes_disabled()
def handle_team_members_changed(sender, instance, action, reverse, pk_set, **kwargs):
    if action in ('post_remove', 'post_clear'):
        if reverse:
            user = instance
            if user.default_organizer_id and not user.teams.filter(organizer_id=user.default_organizer_id).exists():
                User.objects.filter(pk=user.pk).update(default_organizer=None)
        else:
            team = instance
            users_to_check = (
                User.objects.filter(pk__in=pk_set, default_organizer=team.organizer)
                if pk_set
                else User.objects.filter(default_organizer=team.organizer)
            )
            users_with_other_teams = set(
                Team.objects.filter(organizer=team.organizer, members__in=users_to_check)
                .values_list('members', flat=True)
            )
            users_to_clear = [u.pk for u in users_to_check if u.pk not in users_with_other_teams]
            if users_to_clear:
                User.objects.filter(pk__in=users_to_clear).update(default_organizer=None)
