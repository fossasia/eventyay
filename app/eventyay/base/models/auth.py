from __future__ import annotations

import binascii
import json
import logging
import os
import time
import uuid
from datetime import timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Self
from urllib.parse import urlencode, urljoin

from channels.db import database_sync_to_async
from django.conf import settings
from django.contrib.auth.models import (
    AbstractBaseUser,
    BaseUserManager,
    PermissionsMixin,
)
from django.contrib.auth.tokens import default_token_generator
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ObjectDoesNotExist
from django.db import models, transaction
from django.db.models import JSONField, Q, Value
from django.db.models.functions import Cast, Coalesce, Concat, Lower, NullIf, Trim
from django.http import HttpRequest
from django.urls import reverse
from django.utils.crypto import get_random_string, salted_hmac
from django.utils.functional import cached_property
from django.utils.timezone import now
from django.utils.translation import gettext_lazy as _
from django.utils.translation import override
from django_otp.models import Device
from django_scopes import scopes_disabled
from rest_framework.authtoken.models import Token
from rules.contrib.models import RulesModelBase, RulesModelMixin
from webauthn.helpers.structs import PublicKeyCredentialDescriptor

from eventyay.base.i18n import language
from eventyay.base.models.cache import VersionedModel
from eventyay.base.operational_logging import emit_logged_action
from eventyay.common.image import (
    create_thumbnail,
    get_thumbnail,
    get_thumbnail_field_name,
    is_svg_filename,
)
from eventyay.common.text.path import path_with_hash
from eventyay.common.urls import EventUrls
from eventyay.helpers.json import CustomJSONEncoder
from eventyay.helpers.urls import build_absolute_uri
from eventyay.person.photos import PROCESSED_PHOTO_HEADER
from eventyay.talk_rules.person import is_administrator

from ...helpers.u2f import pub_key_from_der, websafe_decode
from .base import LoggingMixin
from .mixins import FileCleanupMixin, GenerateCode


def public_image_url(image, event=None) -> str:
    """Absolute URL for a stored image without filesystem access.

    Cache-busting uses the already-unique stored name so list views do not
    ``stat()`` every avatar on every request.
    """
    if not image or not getattr(image, 'name', None):
        return ''
    try:
        url = image.url
    except ValueError:
        return ''
    image_url = f'{url}?v={Path(image.name).stem}'
    if event and getattr(event, 'custom_domain', None):
        return urljoin(event.custom_domain, image_url)
    return urljoin(settings.SITE_URL, image_url)


def public_url_for_path(path, event=None) -> str:
    """Absolute URL for a site-relative path, on the event's domain if it has one."""
    if event and getattr(event, 'custom_domain', None):
        return urljoin(event.custom_domain, path)
    return urljoin(settings.SITE_URL, path)


def list_avatar_urls(user, event=None, *, include=True) -> dict:
    """Avatar URLs for public lists without generating missing thumbnails."""
    empty = {
        'avatar': None,
        'avatar_thumbnail_default': None,
        'avatar_thumbnail_tiny': None,
    }
    if not include or not user.has_avatar:
        return empty
    return {
        'avatar': user.get_avatar_url(event=event, generate_missing=False) or None,
        'avatar_thumbnail_default': user.get_avatar_url(
            event=event, thumbnail='default', generate_missing=False
        )
        or None,
        'avatar_thumbnail_tiny': user.get_avatar_url(
            event=event, thumbnail='tiny', generate_missing=False
        )
        or None,
    }


def needs_avatar_thumbnails(user, avatar_payload=None) -> bool:
    if not user.has_avatar:
        return False
    if avatar_payload and avatar_payload.get('avatar_thumbnail_tiny') and avatar_payload.get(
        'avatar_thumbnail_default'
    ):
        return False
    return not is_svg_filename(getattr(user.avatar, 'name', '') or '')


if TYPE_CHECKING:
    from .event import Event
    from .profile import SpeakerProfile


# from eventyay.person.signals import delete_user as delete_user_signal

logger = logging.getLogger(__name__)


def avatar_path(instance, filename):
    if instance.code:
        extension = Path(filename).suffix
        filename = f'{instance.code}{extension}'
    return path_with_hash(filename, base_path='avatars')


def profile_picture_path(instance, filename):
    if instance.code:
        extension = Path(filename).suffix
        filename = f'{instance.code}{extension}'
    return path_with_hash(filename, base_path='profile_pictures')


class UserQuerySet(models.QuerySet):
    def with_profiles(self, event):
        from django.db.models import Prefetch

        from eventyay.base.models.profile import SpeakerProfile

        return self.prefetch_related(
            Prefetch(
                'profiles',
                queryset=SpeakerProfile.objects.filter(event=event).select_related('event'),
                to_attr='_event_profiles',
            ),
        ).distinct()


class UserManager(BaseUserManager):
    """
    This is the user manager for our custom user model. See the User
    model documentation to see what's so special about our user model.
    """

    def create_user(self, email: str, password: str = None, **kwargs):
        user = self.model(email=email, **kwargs)
        user.set_password(password)
        user.save()
        return user

    def create_superuser(self, email: str, password: str = None):  # NOQA
        # Not used in the software but required by Django
        if password is None:
            raise Exception('You must provide a password')
        user = self.model(email=email)
        user.is_staff = True
        user.is_administrator = True
        user.is_superuser = True
        user.set_password(password)
        user.save()
        return user

    def create_adminuser(self, email: str, password: str = None):
        """
        Command: python manage.py create_admin_user
        Create an admin user without setting is_superuser to True.
        """
        if password is None:
            raise ValueError("You must provide a password")

        user = self.model(email=email)
        user.is_staff = True
        user.is_administrator = True
        user.set_password(password)
        user.save(using=self._db)
        return user


def generate_notifications_token():
    return get_random_string(length=32)


def generate_session_token():
    return get_random_string(length=32)


def generate_short_token():
    return get_random_string(length=24)

class SuperuserPermissionSet:
    def __contains__(self, item):
        return True


def display_name_sort_key(prefix: str = '') -> Lower:
    """Case-insensitive SQL version of ``User.get_display_name``, for ordering users.

    Follows the same fallbacks as ``User.__str__``. ``prefix`` points at the user
    from a related model, e.g. ``'user__'``.
    """
    return Lower(
        Coalesce(
            *(NullIf(Trim(f'{prefix}{field}'), Value('')) for field in ('fullname', 'email', 'nick', 'client_id')),
            Concat(Value('user:'), Cast(f'{prefix}pk', models.CharField())),
            output_field=models.CharField(),
        )
    )


# Profile keys only visible to admins (exposed via admin fields, not the public profile).
# video_show_publicly is the account-level copy of the video visibility flag.
# video_profile_revision is an internal monotonic counter for ordering client updates.
# video_display_name_override keeps an organizer's name for this event across account sync.
PRIVATE_PROFILE_KEYS = frozenset({
    'contact_email',
    'video_show_publicly',
    'video_profile_revision',
    'video_display_name_override',
})


def public_profile(profile):
    """Return the profile without server-only keys; non-dict values are returned unchanged."""
    if not isinstance(profile, dict):
        return profile
    return {k: v for k, v in profile.items() if k not in PRIVATE_PROFILE_KEYS}


class User(
    PermissionsMixin,
    LoggingMixin,
    RulesModelMixin,
    VersionedModel,
    GenerateCode,
    FileCleanupMixin,
    AbstractBaseUser,
    metaclass=RulesModelBase,
):
    """
    This is the unified user model used by eventyay for both authentication and video/event functionality.


    :param email: The user's email address, used for identification.
    :type email: str
    :param fullname: The user's full name. May be empty or null.
    :type fullname: str
    :param is_active: Whether this user account is activated.
    :type is_active: bool
    :param is_staff: ``True`` for system operators.
    :type is_staff: bool
    :param date_joined: The datetime of the user's registration.
    :type date_joined: datetime.datetime
    :param locale: The user's preferred locale code.
    :type locale: str
    :param timezone: The user's preferred timezone.
    :type timezone: str
    """

    delete_replaced_files_on_commit = frozenset(
        ('profile_picture', 'profile_picture_thumbnail', 'profile_picture_thumbnail_tiny')
    )
    account_photo_fields = delete_replaced_files_on_commit | {'default_photo_cleared'}

    class ModerationState(models.TextChoices):
        NONE = ""
        SILENCED = "silenced"
        BANNED = "banned"

    class UserType(models.TextChoices):
        PERSON = "person"
        KIOSK = "kiosk"
        ANONYMOUS = "anon"

    USERNAME_FIELD = 'email'
    EMAIL_FIELD = 'email'
    REQUIRED_FIELDS = []

    # Original ticketing fields
    email = models.EmailField(
        unique=True, db_index=True, null=True, blank=True, verbose_name=_('E-mail'), max_length=190
    )
    fullname = models.CharField(max_length=255, blank=True, null=True, verbose_name=_('Full name'))
    wikimedia_username = models.CharField(max_length=255, blank=True, null=True, verbose_name=('Wikimedia username'))
    is_active = models.BooleanField(default=True, verbose_name=_('Is active'))
    is_staff = models.BooleanField(default=False, verbose_name=_('Is site admin'))
    is_spam = models.BooleanField(
        default=False,
        verbose_name=_('Is marked as spam'),
        help_text=_('Spam accounts are blocked from logging in but remain in the database.'),
    )
    date_joined = models.DateTimeField(auto_now_add=True, verbose_name=_('Date joined'))
    locale = models.CharField(
        max_length=50, choices=settings.LANGUAGES, default=settings.LANGUAGE_CODE, verbose_name=_('Language')
    )
    timezone = models.CharField(max_length=100, default=settings.TIME_ZONE, verbose_name=_('Timezone'))
    require_2fa = models.BooleanField(default=False, verbose_name=_('Two-factor authentication is required to log in'))
    notifications_send = models.BooleanField(
        default=True,
        verbose_name=_('Receive notifications according to my settings below'),
        help_text=_('If turned off, you will not get any notifications.'),
    )
    desktop_notifications_enabled = models.BooleanField(
        null=True,
        blank=True,
        default=None,
        verbose_name=_('Enable desktop notifications'),
    )
    desktop_notification_sounds = models.BooleanField(
        null=True,
        blank=True,
        default=None,
        verbose_name=_('Play a sound for desktop notifications'),
    )
    notifications_token = models.CharField(max_length=255, default=generate_notifications_token)
    auth_backend = models.CharField(max_length=255, default='native')
    session_token = models.CharField(max_length=32, default=generate_session_token)

    # Video/Event fields
    client_id = models.CharField(max_length=200, db_index=True, null=True, blank=True)
    token_id = models.CharField(max_length=200, db_index=True, null=True, blank=True)
    event = models.ForeignKey(to="Event", db_index=True, on_delete=models.CASCADE, null=True, blank=True)
    moderation_state = models.CharField(
        max_length=8,
        default=ModerationState.NONE,
        choices=ModerationState.choices,
    )
    type = models.CharField(
        max_length=8, default=UserType.PERSON, choices=UserType.choices
    )
    show_publicly = models.BooleanField(default=False)
    profile = JSONField(default=dict)
    client_state = JSONField(default=dict)
    traits = JSONField(blank=True, default=list)
    pretalx_id = models.CharField(max_length=200, null=True, blank=True)
    blocked_users = models.ManyToManyField(
        "self", related_name="blocked_by", symmetrical=False
    )
    last_login = models.DateTimeField(null=True, blank=True)
    deleted = models.BooleanField(default=False)
    social_login_id_twitter = models.CharField(
        null=True, blank=True, max_length=190, db_index=True
    )
    social_login_id_linkedin = models.CharField(
        null=True, blank=True, max_length=190, db_index=True
    )

    # Cache attributes for video functionality
    _grant_cache = None
    _membership_cache = None
    _block_cache = {}

    # From Talk
    code = models.CharField(max_length=16, unique=True, null=True)
    nick = models.CharField(max_length=60, null=True, blank=True)
    is_administrator = models.BooleanField(
        default=False,
        help_text='Should only be ``True`` for people with administrative access to the server eventyay runs on.',
    )
    avatar = models.ImageField(
        null=True,
        blank=True,
        verbose_name=_('Profile picture'),
        help_text=_(
            'We recommend uploading an image at least 400px wide. '
            'A square image works best, as we display it in a circle in several places.'
        ),
        upload_to=avatar_path,
    )
    avatar_thumbnail = models.ImageField(null=True, blank=True, upload_to='avatars/')
    avatar_thumbnail_tiny = models.ImageField(null=True, blank=True, upload_to='avatars/')
    profile_picture = models.ImageField(
        null=True,
        blank=True,
        verbose_name=_('Account profile picture'),
        help_text=_(
            'We recommend uploading a square image at least 400px wide.'
        ),
        upload_to=profile_picture_path,
    )
    profile_picture_thumbnail = models.ImageField(null=True, blank=True, upload_to='profile_pictures/')
    profile_picture_thumbnail_tiny = models.ImageField(null=True, blank=True, upload_to='profile_pictures/')
    default_biography = models.TextField(
        null=True,
        blank=True,
        verbose_name=_('Default biography'),
        help_text=_('Used as your starting biography when submitting to a new event.'),
    )
    default_job_title = models.CharField(
        max_length=255,
        null=True,
        blank=True,
        verbose_name=_('Default job title/role'),
        help_text=_('Used as your starting job title when submitting to a new event.'),
    )
    default_organization = models.CharField(
        max_length=255,
        null=True,
        blank=True,
        verbose_name=_('Default organization'),
        help_text=_('Used as your starting organization when submitting to a new event.'),
    )
    default_photo_cleared = models.BooleanField(default=False)
    public_speaker_page = models.BooleanField(
        default=False,
        verbose_name=_('Publish my speaker page'),
        help_text=_(
            'Anyone with the link can see your name, default speaker photo, biography, job title, '
            'organization and sessions from public event schedules.'
        ),
    )
    default_organizer = models.ForeignKey(
        'Organizer',
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='default_for_users',
        verbose_name=_('Default organizer'),
    )
    avatar_source = models.TextField(
        null=True,
        blank=True,
        verbose_name=_('Profile Picture Source'),
        help_text=_('Please enter the name of the author or source of image and a link if applicable.'),
    )
    avatar_license = models.TextField(
        null=True,
        blank=True,
        verbose_name=_('Profile Picture License'),
        help_text=_('Please enter the name of the license of the photo and link to it if applicable.'),
    )
    pw_reset_token = models.CharField(null=True, max_length=160, verbose_name='Password reset token')
    pw_reset_time = models.DateTimeField(null=True, verbose_name='Password reset time')

    if TYPE_CHECKING:
        from django.db.models import QuerySet

        from eventyay.base.models import NotificationSetting

        notification_settings: QuerySet[NotificationSetting]

    objects: UserManager = UserManager.from_queryset(UserQuerySet)()

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._saved_account_photo = self.account_photo_state()
        self._teamcache = {}
        self.permission_cache = {}
        self.event_profile_cache = {}
        self.event_permission_cache = {}

        self._grant_cache = None
        self._membership_cache = None
        self._block_cache = {}


    def account_photo_state(self) -> dict[str, str]:
        return {
            field: str(self.__dict__[field] or '')
            for field in self.account_photo_fields
            if field in self.__dict__
        }

    def __setstate__(self, state):
        super().__setstate__(state)
        if '_saved_account_photo' not in self.__dict__:
            self._saved_account_photo = self.account_photo_state()

    def refresh_from_db(self, using=None, fields=None, from_queryset=None):
        if fields is not None:
            fields = tuple(fields)
        super().refresh_from_db(using=using, fields=fields, from_queryset=from_queryset)
        self._saved_account_photo.update(
            (field, value) for field, value in self.account_photo_state().items()
            if fields is None or field in fields
        )

    class Meta:
        verbose_name = _('User')
        verbose_name_plural = _('Users')
        ordering = ('email',)
        indexes = [
            models.Index(Coalesce('last_login', 'date_joined'), name='user_last_accessed_idx'),
        ]
        rules_permissions = {
            'administrator': is_administrator,
        }

    def save(self, *args, **kwargs):
        # In some flows (e.g., anonymous/kiosk or external auth), users can be created
        # without an email. Guard against calling lower() on None.
        if self.email:
            self.email = self.email.lower()
        is_new = not self.pk
        update_fields = kwargs.get('update_fields')

        # Invalidate avatar_url / profile_picture_url cache if images might have changed
        if not is_new:
            if update_fields is None or 'avatar' in update_fields:
                if 'avatar_url' in self.__dict__:
                    del self.__dict__['avatar_url']
            if update_fields is None or 'profile_picture' in update_fields:
                if 'profile_picture_url' in self.__dict__:
                    del self.__dict__['profile_picture_url']

        # Platform accounts back Video JWT uids via email hash. Refresh cached
        # hash→account entries when identity fields change (or on create, so a
        # prior negative miss cannot hide a newly registered account).
        account_hash_refresh = None
        account_hash_invalidate = None
        if self.event_id is None:
            identity_fields = ('email', 'wikimedia_username')
            touches_identity = update_fields is None or any(
                field in update_fields for field in identity_fields
            )
            if touches_identity:
                new_email = (self.email or '').strip()
                new_wiki = (self.wikimedia_username or '').strip()
                if is_new:
                    if new_email:
                        account_hash_refresh = (new_email, new_wiki)
                else:
                    old = (
                        type(self)
                        .objects.filter(pk=self.pk)
                        .values_list('email', 'wikimedia_username')
                        .first()
                    )
                    if old:
                        old_email = (old[0] or '').strip()
                        old_wiki = (old[1] or '').strip()
                        if old_email != new_email or old_wiki != new_wiki:
                            stale = set()
                            if old_email and old_email != new_email:
                                stale.add(old_email)
                            account_hash_invalidate = stale or None
                            if new_email:
                                account_hash_refresh = (new_email, new_wiki)
                            elif stale:
                                account_hash_invalidate = stale

        should_invalidate_avatar_caches = not is_new and (
            update_fields is None
            or {'avatar', 'avatar_thumbnail', 'avatar_thumbnail_tiny'} & set(update_fields)
        )
        if update_fields is None and not self._state.adding and not kwargs.get('force_insert'):
            # An unrelated full save must not put deleted image names back in the row.
            unchanged_photo_fields = {
                field for field, value in self.account_photo_state().items()
                if self._saved_account_photo.get(field) == value
            }
            kwargs['update_fields'] = {
                field.attname for field in self._meta.concrete_fields
                if not field.primary_key and not field.generated and field.attname in self.__dict__
                and field.attname not in unchanged_photo_fields
            }
        super().save(*args, **kwargs)
        saved_fields = kwargs.get('update_fields')
        self._saved_account_photo.update(
            (field, value) for field, value in self.account_photo_state().items()
            if saved_fields is None or field in saved_fields
        )
        if should_invalidate_avatar_caches:
            from eventyay.common.image import invalidate_speaker_avatar_caches

            invalidate_speaker_avatar_caches(self)
        if account_hash_invalidate or account_hash_refresh:
            from eventyay.base.services.user import (
                invalidate_account_hash_cache_for_emails,
                refresh_account_hash_cache,
            )

            if account_hash_invalidate:
                invalidate_account_hash_cache_for_emails(account_hash_invalidate)
            if account_hash_refresh:
                refresh_account_hash_cache(*account_hash_refresh)
        if is_new and self.email:  # only create notifications if an email-backed account
            self.notification_settings.create(
                action_type='eventyay.event.order.refund.requested',
                event=None,
                method='mail',
                enabled=True,
            )

    def __str__(self):
        # Ensure __str__ always returns a string. In some flows (anon/kiosk/external),
        # users may be created without an email/fullname. Returning None breaks
        # Django debug toolbar (and logging) JSON serialization when it calls str().
        return (
            (self.fullname or "").strip()
            or (self.email or "").strip()
            or (self.nick or "").strip()
            or (self.client_id or "").strip()
            or f"user:{self.pk}"
        )

    # @property
    # def is_superuser(self):
    #    return False

    def get_short_name(self) -> str:
        """
        Returns the first of the following user properties that is found to exist:

        * Full name
        * Email address

        Only present for backwards compatibility
        """
        if self.fullname:
            return self.fullname
        else:
            return self.email

    def desktop_notification_settings(self) -> dict[str, bool] | None:
        """Return saved desktop notification settings, or None if never saved."""
        enabled = self.desktop_notifications_enabled
        sounds = self.desktop_notification_sounds
        if enabled is None and sounds is None:
            return None
        return {
            'notify': True if enabled is None else bool(enabled),
            'playSounds': False if sounds is None else bool(sounds),
        }

    def desktop_notification_scope(self) -> str:
        """Opaque, stable account identifier that keeps browser caches of these settings apart."""
        key_salt = 'eventyay.base.models.User.desktop_notification_scope'
        return salted_hmac(key_salt, str(self.pk), algorithm='sha256').hexdigest()[:20]

    def get_full_name(self) -> str:
        """
        Returns the first of the following user properties that is found to exist:

        * Full name
        * Wikimedia username
        * Email address
        """
        if self.fullname:
            return self.fullname
        elif self.wikimedia_username:
            return self.wikimedia_username
        else:
            return self.email

    def send_security_notice(self, messages, email=None):
        from eventyay.base.services.mail import SendMailException, mail


        try:
            with language(self.locale):
                msg = '- ' + '\n- '.join(str(m) for m in messages)

            mail(
                email or self.email,
                _('Account information changed'),
                'pretixcontrol/email/security_notice.txt',
                {'user': self, 'messages': msg, 'url': build_absolute_uri('eventyay_common:account.general')},
                event=None,
                user=self,
                locale=self.locale,
            )
        except SendMailException:
            pass  # Already logged

    def send_password_reset(self, request: HttpRequest, *, sync_send: bool = False):
        from eventyay.base.services.mail import mail

        subject = _('Password recovery')
        security_token = default_token_generator.make_token(self)
        base_action_url = reverse('eventyay_common:auth.forgot.recover')
        params = {
            'id': self.id,
            'token': security_token,
        }
        action_url = request.build_absolute_uri(f'{base_action_url}?{urlencode(params)}')
        if settings.DEBUG:
            # The link is a credential, so only print it for local development.
            logger.info('Action URL for %s to reset password: %s', self.email, action_url)
        context = {'user': self, 'url': action_url}
        mail(
            self.email,
            subject,
            'eventyay/email/forgot.txt.jinja',
            context,
            None,
            locale=self.locale,
            user=self,
            sync_send=sync_send,
            html_template='eventyay/email/forgot.html.jinja',
        )

    @property
    def top_logentries(self):
        return self.all_logentries

    @property
    def all_logentries(self):
        from eventyay.base.models import LogEntry

        return LogEntry.objects.filter(content_type=ContentType.objects.get_for_model(User), object_id=self.pk)

    def _get_teams_for_organizer(self, organizer):
        if f'o{organizer.pk}' not in self._teamcache:
            self._teamcache[f'o{organizer.pk}'] = list(self.teams.filter(organizer=organizer))
        return self._teamcache[f'o{organizer.pk}']

    def _get_teams_for_event(self, organizer, event):
        if f'e{event.pk}' not in self._teamcache:
            self._teamcache[f'e{event.pk}'] = list(
                self.teams.filter(organizer=organizer).filter(Q(all_events=True) | Q(limit_events=event))
            )
        return self._teamcache[f'e{event.pk}']

    def get_event_permission_set(self, organizer, event) -> set:
        """
        Gets a set of permissions (as strings) that a user holds for a particular event

        :param organizer: The organizer of the event
        :param event: The event to check
        :return: set
        """
        teams = self._get_teams_for_event(organizer, event)
        sets = [t.permission_set() for t in teams]
        if sets:
            return set.union(*sets)
        else:
            return set()

    def get_organizer_permission_set(self, organizer) -> set:
        """
        Gets a set of permissions (as strings) that a user holds for a particular organizer

        :param organizer: The organizer of the event
        :return: set
        """
        teams = self._get_teams_for_organizer(organizer)
        sets = [t.permission_set() for t in teams]
        if sets:
            return set.union(*sets)
        else:
            return set()

    def has_event_permission(self, organizer, event, perm_name=None, request=None) -> bool:
        """
        Checks if this user is part of any team that grants access of type ``perm_name``
        to the event ``event``.

        :param organizer: The organizer of the event
        :param event: The event to check
        :param perm_name: The permission, e.g. ``can_change_teams``
        :param request: The current request (optional). Required to detect staff sessions properly.
        :return: bool
        """
        if request and self.has_active_staff_session(request.session.session_key):
            return True
        teams = self._get_teams_for_event(organizer, event)
        if teams:
            self._teamcache[f'e{event.pk}'] = teams
            if isinstance(perm_name, (tuple, list)):
                return any([any(team.has_permission(p) for team in teams) for p in perm_name])
            if not perm_name or any([team.has_permission(perm_name) for team in teams]):
                return True
        return False

    def has_organizer_permission(self, organizer, perm_name=None, request=None):
        """
        Checks if this user is part of any team that grants access of type ``perm_name``
        to the organizer ``organizer``.

        :param organizer: The organizer to check
        :param perm_name: The permission, e.g. ``can_change_teams``
        :param request: The current request (optional). Required to detect staff sessions properly.
        :return: bool
        """
        if request and self.has_active_staff_session(request.session.session_key):
            return True
        teams = self._get_teams_for_organizer(organizer)
        if teams:
            if isinstance(perm_name, (tuple, list)):
                return any([any(team.has_permission(p) for team in teams) for p in perm_name])
            if not perm_name or any([team.has_permission(perm_name) for team in teams]):
                return True
        return False

    @scopes_disabled()
    def get_events_with_any_permission(self, request=None):
        """
        Returns a queryset of events the user has any permissions to.

        :param request: The current request (optional). Required to detect staff sessions properly.
        :return: Iterable of Events
        """
        from .event import Event

        if request and self.has_active_staff_session(request.session.session_key):
            return Event.objects.all()

        return Event.objects.filter(
            Q(organizer_id__in=self.teams.filter(all_events=True).values_list('organizer', flat=True))
            | Q(id__in=self.teams.values_list('limit_events__id', flat=True))
        )

    @scopes_disabled()
    def get_events_with_permission(self, permission, request=None):
        """
        Returns a queryset of events the user has a specific permissions to.

        :param request: The current request (optional). Required to detect staff sessions properly.
        :return: Iterable of Events
        """
        from .event import Event

        if request and self.has_active_staff_session(request.session.session_key):
            return Event.objects.all()

        from .organizer import Team
        implying_perms = [
            p for p, implied in Team.PERMISSION_IMPLICATIONS.items() if permission in implied
        ]
        q = Q(**{permission: True})
        for p in implying_perms:
            q |= Q(**{p: True})

        return Event.objects.filter(
            Q(organizer_id__in=self.teams.filter(q, all_events=True).values_list('organizer', flat=True))
            | Q(id__in=self.teams.filter(q).values_list('limit_events__id', flat=True))
        )

    @scopes_disabled()
    def get_organizers_with_permission(self, permission, request=None):
        """
        Returns a queryset of organizers the user has a specific permissions to.

        :param request: The current request (optional). Required to detect staff sessions properly.
        :return: Iterable of Organizers
        """
        from .event import Organizer

        if request and self.has_active_staff_session(request.session.session_key):
            return Organizer.objects.all()

        from .organizer import Team
        implying_perms = [
            p for p, implied in Team.PERMISSION_IMPLICATIONS.items() if permission in implied
        ]
        q = Q(**{permission: True})
        for p in implying_perms:
            q |= Q(**{p: True})

        return Organizer.objects.filter(id__in=self.teams.filter(q).values_list('organizer', flat=True))

    @scopes_disabled()
    def get_default_organizer(self, can_create_events=False):
        """
        Returns the user's default organizer.
        If default_organizer is set and valid (the user still belongs to it), returns it.
        If default_organizer is invalid or unset, dynamically returns the first organizer the user
        was added to (or None if the user belongs to no organizers), without mutating the database.
        """
        if not self.pk:
            return None

        if self.default_organizer_id:
            if self.teams.filter(organizer_id=self.default_organizer_id).exists():
                if not can_create_events or self.teams.filter(
                    organizer_id=self.default_organizer_id, can_create_events=True
                ).exists():
                    return self.default_organizer

        # Fallback to the first organizer the user was added to
        teams_qs = self.teams.all()
        if can_create_events:
            teams_qs = teams_qs.filter(can_create_events=True)

        first_team = teams_qs.order_by('created', 'id').select_related('organizer').first()
        return first_team.organizer if first_team else None


    def has_active_staff_session(self, session_key=None):
        """
        Returns whether or not a user has an active staff session (formerly known as superuser session)
        with the given session key.
        """
        return self.get_active_staff_session(session_key) is not None

    def get_active_staff_session(self, session_key=None):
        if not self.is_staff:
            return None
        if not hasattr(self, '_staff_session_cache'):
            self._staff_session_cache = {}
        if session_key not in self._staff_session_cache:
            qs = StaffSession.objects.filter(user=self, date_end__isnull=True)
            if session_key:
                qs = qs.filter(session_key=session_key)
            sess = qs.first()
            if sess:
                if sess.date_start < now() - timedelta(seconds=settings.EVENTYAY_SESSION_TIMEOUT_ABSOLUTE):
                    sess.date_end = now()
                    sess.save()
                    sess = None

            self._staff_session_cache[session_key] = sess
        return self._staff_session_cache[session_key]

    def get_session_auth_hash(self):
        """
        Return an HMAC that needs to
        """
        key_salt = 'eventyay.base.models.User.get_session_auth_hash'
        payload = self.password
        payload += self.email
        payload += self.session_token
        return salted_hmac(key_salt, payload).hexdigest()

    def update_session_token(self):
        self.session_token = generate_session_token()
        self.save(update_fields=['session_token'])

    # From talk
    def get_display_name(self) -> str:
        """Returns a user's name or 'Unnamed user'."""
        return str(self.fullname) if self.fullname else str(self)

    # Override to add caching.
    def has_perm(self, perm: str, obj: Self | None = None) -> bool:
        cached_result = self.permission_cache.get((perm, obj))
        if cached_result is not None:
            return cached_result
        result = super().has_perm(perm, obj)
        self.permission_cache[(perm, obj)] = result
        return result

    def event_profile(self, event: Event) -> SpeakerProfile:
        """Retrieve (and/or create) the event.

        :class:`~eventyay.base.models.profile.SpeakerProfile` for this user.

        :type event: :class:`eventyay.base.models.event.Event`
        :retval: :class:`eventyay.base.models.profile.SpeakerProfile`
        """
        if profile := self.event_profile_cache.get(event.pk):
            return profile

        if hasattr(self, '_event_profiles') and len(self._event_profiles) == 1:
            profile = self._event_profiles[0]
            if profile.event_id == event.pk:
                self.event_profile_cache[event.pk] = profile
                return profile

        try:
            profile = self.profiles.select_related('event').get(event=event)
        except ObjectDoesNotExist:
            from eventyay.base.models.profile import SpeakerProfile

            profile = SpeakerProfile(event=event, user=self)
            if self.pk:
                profile.save()

        self.event_profile_cache[event.pk] = profile
        return profile

    def get_locale_for_event(self, event):
        if self.locale in event.locales:
            return self.locale
        return event.locale

    def log_action(self, action: str, data: dict = None, user=None, person=None, orga: bool = False):
        """Create a log entry for this user.

        :param action: The log action that took place.
        :param data: Addition data to be saved.
        :param person: The person modifying this user. Defaults to this user.
        :type person: :class:`~pretalx.person.models.user.User`
        :param orga: Was this action initiated by a privileged user?
        """
        from eventyay.base.models.log import LogEntry

        if data is None:
            data = {}
        payload = data if isinstance(data, dict) else None
        serialized_data = (
            json.dumps(data, cls=CustomJSONEncoder, sort_keys=True) if isinstance(data, dict) else (data or '{}')
        )

        LogEntry.objects.create(
            user=user or person or self,
            content_object=self,
            action_type=action,
            data=serialized_data,
            is_orga_action=orga,
        )
        actor = user or person or self
        try:
            emit_logged_action(
                action,
                object_id=getattr(self, 'pk', None),
                user_id=getattr(actor, 'pk', None),
                is_orga_action=orga,
                model='User',
                data=payload,
            )
        except Exception:
            pass

    def logged_actions(self):
        """Returns all log entries that were made about this user."""
        from eventyay.base.models.log import LogEntry

        return LogEntry.objects.filter(
            content_type=ContentType.objects.get_for_model(type(self)),
            object_id=self.pk,
        )

    def own_actions(self):
        """Returns all log entries that were made by this user."""
        from eventyay.base.models.log import LogEntry

        return LogEntry.objects.filter(user=self)

    def get_password_reset_url(self, event=None, orga=False):
        if event:
            path = 'orga:event.auth.recover' if orga else 'cfp:event.recover'
            kwargs = {'token': self.pw_reset_token, 'event': event.slug}
            if not orga:
                kwargs['organizer'] = event.organizer.slug
            url = build_absolute_uri(
                path,
                kwargs=kwargs,
            )
        else:
            url = build_absolute_uri('orga:auth.recover', kwargs={'token': self.pw_reset_token})
        return url

    @transaction.atomic
    def reset_password(self, event, user=None, mail_text=None, orga=False):
        from eventyay.base.models.mail import QueuedMail

        self.pw_reset_token = get_random_string(32)
        self.pw_reset_time = now()
        self.save()

        context = {
            'name': self.fullname or '',
            'url': self.get_password_reset_url(event=event, orga=orga),
        }
        if not mail_text:
            mail_text = _(
                """Hi {name},

you have requested a new password for your eventyay account.
To reset your password, click on the following link:

  {url}

If this wasn’t you, you can just ignore this email.

All the best,
the eventyay robot"""
            )

        with override(self.locale):
            QueuedMail(
                subject=_('Password recovery'),
                text=str(mail_text).format(**context),
                locale=self.locale,
                to=self.email,
            ).send()
        self.log_action(action='eventyay.user.password.reset', user=user)

    reset_password.alters_data = True

    class orga_urls(EventUrls):
        """URL patterns for organizer panel views related to this user."""
        admin = '/orga/admin/users/{self.code}/'

    @transaction.atomic
    def change_password(self, new_password):
        from eventyay.base.models.mail import QueuedMail

        self.set_password(new_password)
        self.pw_reset_token = None
        self.pw_reset_time = None
        self.save()

        context = {
            'name': self.fullname or '',
        }
        mail_text = _(
            """Hi {name},

Your eventyay account password was just changed.

If you did not change your password, please contact the site administration immediately.

All the best,
the eventyay team"""
        )

        with override(self.locale):
            QueuedMail(
                subject=_('[eventyay] Password changed'),
                text=str(mail_text).format(**context),
                locale=self.locale,
                to=self.email,
            ).send()

        self.log_action(action='eventyay.user.password.changed', user=self)

    change_password.alters_data = True

    # @transaction.atomic
    # def deactivate(self):
    #     """Delete the user by unsetting all of their information."""
    #     import random
    #     from eventyay.base.models import Answer

    #     self.email = f"deleted_user_{random.randint(0, 999)}@localhost"
    #     while self.__class__.objects.filter(
    #         email__iexact=self.email
    #     ).exists():  # pragma: no cover
    #         self.email = f"deleted_user_{random.randint(0, 99999)}"
    #     self.name = "Deleted User"
    #     self.is_active = False
    #     self.is_superuser = False
    #     self.is_administrator = False
    #     self.locale = "en"
    #     self.timezone = "UTC"
    #     self.pw_reset_token = None
    #     self.pw_reset_time = None
    #     self.set_unusable_password()
    #     self._delete_files()
    #     self.save()
    #     self.profiles.all().update(biography="")
    #     for answer in Answer.objects.filter(
    #         person=self, question__contains_personal_data=True
    #     ):
    #         answer.delete()  # Iterate to delete answer files, too
    #     for team in self.teams.all():
    #         team.members.remove(self)
    #     delete_user_signal.send(None, user=self, db_delete=True)

    # deactivate.alters_data = True

    # @transaction.atomic
    # def shred(self):
    #     """Actually remove the user account."""
    #     from eventyay.base.models import Submission

    #     with scopes_disabled():
    #         if (
    #             Submission.all_objects.filter(speakers__in=[self]).count()
    #             or self.teams.count()
    #             or self.answers.count()
    #         ):
    #             raise Exception(
    #                 f"Cannot delete user <{self.email}> because they have submissions, answers, or teams. "
    #                 "Please deactivate this user instead."
    #             )
    #         self.logged_actions().delete()
    #         self.own_actions().update(person=None)
    #         self._delete_files()
    #         delete_user_signal.send(None, user=self, db_delete=True)
    #         self.delete()

    # shred.alters_data = True

    @cached_property
    def guid(self) -> str:
        identifier = (self.email or '').strip() or (self.code or str(self.pk))
        return str(uuid.uuid5(uuid.NAMESPACE_URL, f'acct:{identifier}'))

    @cached_property
    def has_avatar(self) -> bool:
        return (bool(self.avatar) and self.avatar != 'False') or bool(self.external_avatar_url)

    @property
    def external_avatar_url(self) -> str:
        profile = self.profile if isinstance(self.profile, dict) else {}
        avatar = profile.get('avatar')
        if not isinstance(avatar, dict):
            return ''
        avatar_url = avatar.get('url')
        if not isinstance(avatar_url, str):
            return ''
        return avatar_url.strip()

    @cached_property
    def avatar_url(self) -> str:
        """Returns avatar URL with a stable cache-busting parameter."""
        if self.avatar and self.avatar != 'False':
            return public_image_url(self.avatar)
        return self.external_avatar_url

    def get_avatar_url(self, event=None, thumbnail=None, *, generate_missing=True):
        """Returns the full avatar URL with cache-busting parameter.

        Args:
            event: Optional event for custom domain support
            thumbnail: Optional thumbnail size ('tiny' or 'default')
            generate_missing: When False, never create thumbnails or ``stat()``
                files. List and schedule JSON should pass False so page loads
                cannot enqueue ``pretalx.cleanup_file`` storms.

        Returns:
            URL string with cache-busting query parameter
        """
        if not self.avatar or self.avatar == 'False':
            external_avatar_url = self.external_avatar_url
            if not external_avatar_url:
                return ''
            if external_avatar_url.startswith(('http://', 'https://')):
                return external_avatar_url
            return public_url_for_path(external_avatar_url, event)

        if not thumbnail:
            image = self.avatar
        elif str(self.avatar.name).lower().endswith('.svg'):
            image = self.avatar
        else:
            thumbnail_field_name = get_thumbnail_field_name(self.avatar, thumbnail)
            stored = getattr(self, thumbnail_field_name, None)
            if stored and stored.name and Path(stored.name).suffix.lower() == '.webp':
                image = stored
            elif generate_missing:
                image = get_thumbnail(self.avatar, thumbnail)
            else:
                return ''

        if not image:
            return ''

        if generate_missing and not thumbnail and image.name and not image.storage.exists(image.name):
            for size in ('default', 'tiny'):
                fallback = get_thumbnail(self.avatar, size)
                if fallback and fallback.name and fallback.storage.exists(fallback.name):
                    image = fallback
                    break
            else:
                return ''

        return public_image_url(image, event)

    @property
    def has_profile_picture(self) -> bool:
        return bool(self.profile_picture) and self.profile_picture != 'False'

    def get_profile_picture_url(self, event=None, thumbnail=None):
        """Returns the profile picture URL with cache-busting timestamp."""
        if not self.profile_picture or self.profile_picture == 'False':
            return ''

        if not thumbnail:
            image = self.profile_picture
        else:
            image = (
                self.profile_picture_thumbnail_tiny
                if thumbnail == 'tiny'
                else self.profile_picture_thumbnail
            )
            if not image:
                image = create_thumbnail(self.profile_picture, thumbnail)

        if not image:
            return ''

        try:
            file_path = image.path
            file_mtime = os.path.getmtime(file_path)
            timestamp = int(file_mtime * 1000)
        except (OSError, ValueError, AttributeError, NotImplementedError):
            timestamp = int(time.time() * 1000)

        image_url = f"{image.url}?v={timestamp}"

        if event and event.custom_domain:
            return urljoin(event.custom_domain, image_url)
        return urljoin(settings.SITE_URL, image_url)

    @cached_property
    def profile_picture_url(self) -> str:
        return self.get_profile_picture_url()

    @property
    def default_speaker_photo(self):
        """Account photo copied onto new speaker profiles.

        Uses ``profile_picture`` first, falling back to legacy ``avatar``
        unless the account photo was explicitly cleared.
        """
        if self.has_profile_picture:
            return self.profile_picture
        if self.default_photo_cleared:
            return None
        if self.avatar and self.avatar.name and self.avatar.name != 'False':
            return self.avatar
        return None

    @property
    def default_speaker_photo_url(self) -> str:
        if self.has_profile_picture:
            return self.get_profile_picture_url()
        if self.default_photo_cleared:
            return ''
        return self.avatar_url

    def queue_profile_picture_processing(self, *, processed_name: str | None = None):
        """Compress a newly saved profile picture and build its thumbnails on commit."""
        # Celery task module; imported here because it imports this module.
        from eventyay.person.tasks import process_user_profile_picture

        # Keep the one-argument task contract for workers from the previous release.
        user_id = self.pk
        headers = {PROCESSED_PHOTO_HEADER: processed_name} if processed_name else {}
        transaction.on_commit(
            lambda: process_user_profile_picture.apply_async(args=[user_id], headers=headers),
            robust=True,
        )

    def regenerate_token(self) -> Token:
        """Generates a new API access token, deleting the old one."""
        self.log_action(action='eventyay.user.token.reset')
        Token.objects.filter(user=self).delete()
        return Token.objects.create(user=self)

    regenerate_token.alters_data = True

    def get_permissions_for_event(self, event) -> set:
        """Returns a set of all permission a user has for the given event.

        :type event: :class:`~eventyay.base.models.event.Event`
        """
        if getattr(self, 'admin_mode_active', False):
            return {
                'can_create_events',
                'can_change_teams',
                'can_change_organiser_settings',
                'can_change_event_settings',
                'can_change_submissions',
                'is_reviewer',
            }
        if permissions := self.event_permission_cache.get(event.pk):
            return permissions
        permissions = set()
        teams = event.teams.filter(members__in=[self])
        if teams:
            permissions = set().union(*[team.permission_set() for team in teams])
        self.event_permission_cache[event.pk] = permissions
        return permissions

    # Video/Event methods
    def soft_delete(self):
        """Soft delete for video/event functionality"""
        from eventyay.base.models.storage_model import StoredFile

        self.bbb_invites.clear()
        self.room_grants.all().delete()
        self.event_grants.all().delete()
        self.audit_logs.filter(
            type__startswith="auth.user.profile",
            data__object=str(self.pk),
        ).update(
            data={
                "object": str(self.pk),
                "old": {"__redacted": True},
                "new": {"__redacted": True},
            }
        )
        self.chat_channels.filter(channel__room__isnull=False).delete()

        for dm_channel in self.chat_channels.filter(channel__room__isnull=True):
            if dm_channel.channel.members.filter(user__deleted=False).count() == 1:
                # Last one standing, delete DM channel including all messages as well as shared pictures
                for event in dm_channel.channel.chat_events.filter(
                    event_type="channel.message"
                ):
                    if event.content.get("files", []):
                        for file in event.content.get("files", []):
                            basename = os.path.basename(file["url"])
                            fileid = basename.split(".")[0]
                            sf = StoredFile.objects.filter(id=fileid, user=self).first()
                            if sf:
                                sf.full_delete()
                dm_channel.channel.delete()

        if "avatar" in self.profile and "url" in self.profile["avatar"]:
            basename = os.path.basename(self.profile["avatar"]["url"])
            fileid = basename.split(".")[0]
            sf = StoredFile.objects.filter(id=fileid, user=self).first()
            if sf:
                sf.full_delete()

        self.deleted = True
        self.client_id = None
        self.token_id = None
        self.show_publicly = False
        self.profile = {}
        self.save()

    def serialize_public(
        self,
        include_admin_info=False,
        trait_badges_map=None,
        include_client_state=False,
        include_personal_data=False,
    ):
        """Serialize user for public display in video/event context"""
        # Important: If this is updated, eventyay.base.services.user.get_public_users also needs to be updated!
        # For performance reasons, it does not use this method directly.
        d = {
            "id": str(self.id),
            "profile": public_profile(self.profile),
            "pretalx_id": self.pretalx_id,
            "deleted": self.deleted,
            "badges": (
                sorted(
                    list(
                        {
                            badge
                            for trait, badge in trait_badges_map.items()
                            if trait in self.traits
                        }
                    )
                )
                if trait_badges_map
                else []
            ),
        }
        d["inactive"] = self.last_login is None or self.last_login < now() - timedelta(
            hours=36
        )
        if include_admin_info:
            d["moderation_state"] = self.moderation_state
            d["token_id"] = self.token_id
            contact_email = (
                str(self.profile.get("contact_email") or "").strip()
                if isinstance(self.profile, dict)
                else ""
            )
            d["email"] = contact_email or self.email
            d["wikimedia_username"] = self.wikimedia_username
        if include_client_state:
            d["client_state"] = self.client_state
        if include_personal_data:
            d["wikimedia_username"] = self.wikimedia_username
            d["show_publicly"] = bool(self.show_publicly)
            # Local import: services.user imports this module.
            from eventyay.base.services.user import (
                account_desktop_notification_settings_for_video_user,
                account_fullname_for_video_user,
                account_profile_revision_for_video_user,
                platform_user_for_video_user,
            )

            platform_user = platform_user_for_video_user(self) if self.event_id else None
            if self.event_id and getattr(self, "_account_fullname", None) is None:
                self._account_fullname = (platform_user.fullname or "").strip() if platform_user else ""
            if (
                platform_user is not None
                and getattr(self, "_account_profile_revision", None) is None
            ):
                profile = platform_user.profile if isinstance(platform_user.profile, dict) else {}
                self._account_profile_revision = int(profile.get("video_profile_revision") or 0)

            d["account_name"] = account_fullname_for_video_user(self)
            revision = account_profile_revision_for_video_user(self)
            if revision is not None:
                d["profile_revision"] = revision
            desktop_settings = (
                platform_user.desktop_notification_settings()
                if platform_user is not None
                else account_desktop_notification_settings_for_video_user(self)
            )
            if desktop_settings is not None:
                d["desktop_notification_settings"] = desktop_settings
            account = platform_user if self.event_id else self
            if account is not None:
                d["desktop_notification_scope"] = account.desktop_notification_scope()
        return d

    @property
    def is_banned(self):
        return self.moderation_state == self.ModerationState.BANNED or self.deleted

    @property
    def is_silenced(self):
        return self.moderation_state == self.ModerationState.SILENCED

    # Role and grant methods (video/event)
    def _update_grant_cache(self):
        self._grant_cache = {
            "event": set(self.event_grants.values_list("role", flat=True))
        }
        for v in self.room_grants.values("role", "room"):
            self._grant_cache.setdefault(v["room"], set())
            self._grant_cache[v["room"]].add(v["role"])

    def get_role_grants(self, room=None):
        if self._grant_cache is None:
            self._update_grant_cache()

        roles = self._grant_cache["event"]
        if room:
            # Build a new set, updating the cached one would grant these roles in every room
            return roles | self._grant_cache.get(room.id, set())
        return roles

    async def get_role_grants_async(self, room=None):
        if self._grant_cache is None:
            await database_sync_to_async(self._update_grant_cache)()

        roles = self._grant_cache["event"]
        if room:
            # Build a new set, updating the cached one would grant these roles in every room
            return roles | self._grant_cache.get(room.id, set())
        return roles

    def _update_membership_cache(self):
        self._membership_cache = {
            str(i) for i in self.chat_channels.values_list("channel_id", flat=True)
        }

    async def is_member_of_channel_async(self, channel_id):
        if self._membership_cache is None:
            await database_sync_to_async(self._update_membership_cache)()
        return str(channel_id) in self._membership_cache

    async def is_blocked_in_channel_async(self, channel):
        if channel.room:
            return False
        if channel.id not in self._block_cache:

            @database_sync_to_async
            def _add():
                self._block_cache[channel.id] = channel.members.filter(
                    user__in=self.blocked_by.all()
                ).exists()

            await _add()
        return self._block_cache[channel.id]

    def clear_caches(self):
        self._membership_cache = None
        self._grant_cache = None
        self._block_cache = {}


# Related models for video/event functionality
class RoomGrant(models.Model):
    event = models.ForeignKey(
        "Event", related_name="room_grants", on_delete=models.CASCADE
    )
    room = models.ForeignKey(
        "Room", related_name="role_grants", on_delete=models.CASCADE
    )
    user = models.ForeignKey(
        "User", related_name="room_grants", on_delete=models.CASCADE
    )
    role = models.CharField(max_length=200)

    def save(self, *args, **kwargs):
        r = super().save(*args, **kwargs)
        self.user.touch()
        return r

    def delete(self, *args, **kwargs):
        r = super().delete(*args, **kwargs)
        self.user.touch()
        return r


class EventGrant(models.Model):
    event = models.ForeignKey(
        "Event", related_name="event_grants", on_delete=models.CASCADE
    )
    user = models.ForeignKey(
        "User", related_name="event_grants", on_delete=models.CASCADE
    )
    role = models.CharField(max_length=200)

    def save(self, *args, **kwargs):
        r = super().save(*args, **kwargs)
        self.user.touch()
        return r

    def delete(self, *args, **kwargs):
        r = super().delete(*args, **kwargs)
        self.user.touch()
        return r


class ShortToken(models.Model):
    event = models.ForeignKey(
        "Event", related_name="short_tokens", on_delete=models.CASCADE
    )
    expires = models.DateTimeField()
    short_token = models.CharField(
        db_index=True,
        unique=True,
        default=generate_short_token,
        max_length=150,
    )
    long_token = models.TextField()
    kiosk_token_id = models.CharField(max_length=200, null=True, blank=True)

    class Meta:
        indexes = [
            models.Index(
                fields=["event", "kiosk_token_id"],
                name="shorttoken_event_kiosk_uid",
            ),
        ]


# Staff session models (from ticketing)
class StaffSession(models.Model):
    user = models.ForeignKey('User', on_delete=models.PROTECT)
    date_start = models.DateTimeField(auto_now_add=True)
    date_end = models.DateTimeField(null=True, blank=True)
    session_key = models.CharField(max_length=255)
    comment = models.TextField()

    class Meta:
        ordering = ('date_start',)


class StaffSessionAuditLog(models.Model):
    session = models.ForeignKey('StaffSession', related_name='logs', on_delete=models.PROTECT)
    datetime = models.DateTimeField(auto_now_add=True)
    url = models.CharField(max_length=255)
    method = models.CharField(max_length=255)
    impersonating = models.ForeignKey('User', null=True, blank=True, on_delete=models.PROTECT)
    post_data = models.TextField(null=True, blank=True)

    class Meta:
        ordering = ('datetime',)


class U2FDevice(Device):
    json_data = models.TextField()

    @property
    def webauthndevice(self):
        d = json.loads(self.json_data)
        return PublicKeyCredentialDescriptor(websafe_decode(d['keyHandle']))

    @property
    def webauthnpubkey(self):
        d = json.loads(self.json_data)
        # We manually need to convert the pubkey from DER format (used in our
        # former U2F implementation) to the format required by webauthn. This
        # is based on the following example:
        # https://www.w3.org/TR/webauthn/#sctn-encoded-credPubKey-examples
        pub_key = pub_key_from_der(websafe_decode(d['publicKey'].replace('+', '-').replace('/', '_')))
        pub_key = binascii.unhexlify(
            f'A5010203262001215820{pub_key.public_numbers().x:064x}225820{pub_key.public_numbers().y:064x}'
        )
        return pub_key


class WebAuthnDevice(Device):
    credential_id = models.CharField(max_length=255, null=True, blank=True)
    rp_id = models.CharField(max_length=255, null=True, blank=True)
    icon_url = models.CharField(max_length=255, null=True, blank=True)
    ukey = models.TextField(null=True)
    pub_key = models.TextField(null=True)
    sign_count = models.IntegerField(default=0)

    @property
    def webauthndevice(self):
        return PublicKeyCredentialDescriptor(websafe_decode(self.credential_id))

    @property
    def webauthnpubkey(self):
        return websafe_decode(self.pub_key)
