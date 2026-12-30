import logging
import uuid
from dataclasses import dataclass

from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.db.models import Q
from django.utils.translation import gettext_lazy as _

from eventyay.base.models.auth import list_avatar_urls, public_profile, public_url_for_path


logger = logging.getLogger(__name__)


VISIBILITY_PUBLIC = 'public'
VISIBILITY_ANONYMOUS = 'anonymous'
VISIBILITY_PRIVATE = 'private'
VISIBILITY_VALUES = frozenset({VISIBILITY_PUBLIC, VISIBILITY_ANONYMOUS, VISIBILITY_PRIVATE})

VISIBILITY_CHOICES = (
    (VISIBILITY_PUBLIC, _('Public profile')),
    (VISIBILITY_ANONYMOUS, _('Anonymous')),
    (VISIBILITY_PRIVATE, _('Private')),
)

VISIBILITY_HELP_TEXTS = {
    VISIBILITY_PUBLIC: _('Display your public profile information to other participants.'),
    VISIBILITY_ANONYMOUS: _(
        'Participate without displaying your name, photo or other identifying profile information publicly.'
    ),
    VISIBILITY_PRIVATE: _(
        'Do not appear in attendee lists. Your name and photo are still shown next to your own '
        'contributions, such as chat messages.'
    ),
}

PUBLIC_AVATAR_PREFIX = 'public_profiles'

ANONYMOUS_DISPLAY_NAME = _('Anonymous attendee')
# Meeting backends have always used this untranslated fallback.
DEFAULT_JOIN_NAME = 'Attendee'


def resolve_visibility(profile) -> str:
    if not isinstance(profile, dict):
        return VISIBILITY_PRIVATE
    stored = profile.get('video_public_visibility')
    if stored in VISIBILITY_VALUES:
        return stored
    if bool(profile.get('video_show_publicly')):
        return VISIBILITY_PUBLIC
    return VISIBILITY_PRIVATE


def stored_visibility(profile) -> str | None:
    """The explicit visibility choice, or None when only the legacy flag exists."""
    if not isinstance(profile, dict):
        return None
    stored = profile.get('video_public_visibility')
    return stored if stored in VISIBILITY_VALUES else None


def is_anonymous(profile) -> bool:
    return stored_visibility(profile) == VISIBILITY_ANONYMOUS


def show_publicly_for_visibility(visibility: str) -> bool:
    return visibility in (VISIBILITY_PUBLIC, VISIBILITY_ANONYMOUS)


def visibility_for_show_flag(show: bool, current: str | None) -> str:
    """Map the legacy boolean onto the visibility enum without dropping anonymous."""
    if show:
        if current == VISIBILITY_ANONYMOUS:
            return VISIBILITY_ANONYMOUS
        return VISIBILITY_PUBLIC
    return VISIBILITY_PRIVATE


def anonymous_attendee_profile(user_id) -> dict:
    return {
        'display_name': str(ANONYMOUS_DISPLAY_NAME),
        'avatar': {'identicon': str(user_id)},
    }


def profile_for_public_display(profile, user_id, *, include_admin_info=False, include_personal_data=False):
    if include_admin_info or include_personal_data:
        return public_profile(profile)
    if is_anonymous(profile):
        return anonymous_attendee_profile(user_id)
    return public_profile(profile)


def visible_display_name(profile, user_id, *, reveal=False) -> str:
    """The display name other attendees see, or the stored one when ``reveal`` is set."""
    if not reveal and is_anonymous(profile):
        return str(ANONYMOUS_DISPLAY_NAME)
    if not isinstance(profile, dict):
        return ''
    return str(profile.get('display_name') or '')


def public_identity_fields(profile, user_id, pretalx_id, *, include_admin_info=False, include_personal_data=False):
    """The ``profile`` and ``pretalx_id`` entries of a public video user payload.

    ``serialize_public`` and the bulk ``values()`` paths in services.user share
    this so anonymous masking cannot drift between them. A speaker code would
    identify an anonymous attendee, so it is withheld as well.
    """
    reveal = include_admin_info or include_personal_data
    return {
        'profile': profile_for_public_display(
            profile,
            user_id,
            include_admin_info=include_admin_info,
            include_personal_data=include_personal_data,
        ),
        'pretalx_id': pretalx_id if reveal or not is_anonymous(profile) else None,
    }


@dataclass(frozen=True)
class JoinIdentity:
    name: str
    avatar_url: str
    email: str
    anonymous: bool
    # Whether the name came from the stored profile rather than a fallback.
    has_profile_name: bool


def profile_avatar_url(profile) -> str:
    if not isinstance(profile, dict):
        return ''
    avatar = profile.get('avatar')
    if isinstance(avatar, dict):
        url = avatar.get('url')
        if isinstance(url, str) and url.strip():
            return url.strip()
    url = profile.get('avatar_url')
    return url.strip() if isinstance(url, str) else ''


def resolve_join_identity(user) -> JoinIdentity:
    """Name, avatar and email that meeting backends may show to other participants.

    Anonymous attendees get the generic name with no avatar or email, so no
    fallback can expose the account behind them.
    """
    if user is None:
        return JoinIdentity(DEFAULT_JOIN_NAME, '', '', False, False)
    profile = user.profile if isinstance(getattr(user, 'profile', None), dict) else {}
    if is_anonymous(profile):
        return JoinIdentity(str(ANONYMOUS_DISPLAY_NAME), '', '', True, True)
    profile_name = str(profile.get('display_name') or '').strip()
    email = str(getattr(user, 'email', '') or profile.get('email') or '').strip()
    name = (
        profile_name
        or str(getattr(user, 'fullname', '') or '').strip()
        or (email.split('@')[0] if email else '')
        or DEFAULT_JOIN_NAME
    )
    return JoinIdentity(name, profile_avatar_url(profile), email, False, bool(profile_name))


def ensure_profile_display_name(user, identity: JoinIdentity) -> None:
    """Keep the in-memory profile name filled for code that reads it after a join."""
    if identity.anonymous or user is None:
        return
    profile = getattr(user, 'profile', None)
    if isinstance(profile, dict):
        if not profile.get('display_name'):
            profile['display_name'] = identity.name
    elif not profile:
        user.profile = {'display_name': identity.name}


def account_public_name(user) -> str:
    """The account's chosen public name, falling back to its full name but never its email."""
    profile = user.profile if isinstance(user.profile, dict) else {}
    return str(profile.get('display_name') or '').strip() or str(user.fullname or '').strip()


def public_display_name(user, *, reveal=False) -> str:
    """Name shown for an account on public talk pages."""
    if not reveal and is_anonymous(user.profile):
        return str(ANONYMOUS_DISPLAY_NAME)
    name = account_public_name(user)
    if name:
        return name
    return user.get_display_name() if reveal else str(ANONYMOUS_DISPLAY_NAME)


def has_generated_avatar(profile) -> bool:
    """Whether the user explicitly picked a generated avatar rather than leaving it unset."""
    if not isinstance(profile, dict):
        return False
    avatar = profile.get('avatar')
    return isinstance(avatar, dict) and bool(avatar.get('identicon')) and not profile_avatar_url(profile)


def public_listing_q(prefix: str = '', *, include_anonymous: bool = True) -> Q:
    """Match accounts allowed in public listings, honoring explicit visibility over legacy flag.

    An Anonymous account can turn sharing off while staying Anonymous, so it is
    listed only while ``show_publicly`` is set.
    """
    visibility_field = f'{prefix}profile__video_public_visibility'
    shared_filter = Q(**{f'{prefix}show_publicly': True})
    fallback_filter = shared_filter & Q(**{f'{visibility_field}__isnull': True})
    public_filter = Q(**{visibility_field: VISIBILITY_PUBLIC}) | fallback_filter
    if include_anonymous:
        return public_filter | (shared_filter & Q(**{visibility_field: VISIBILITY_ANONYMOUS}))
    return public_filter


def public_avatar_urls(user, event=None, *, reveal=False) -> dict:
    """Avatar URLs for public talk lists, preferring the public profile photo."""
    if not reveal and is_anonymous(user.profile):
        return list_avatar_urls(user, event, include=False)
    external = user.external_avatar_url
    if external:
        url = external if external.startswith(('http://', 'https://')) else public_url_for_path(external, event)
        return {'avatar': url, 'avatar_thumbnail_default': url, 'avatar_thumbnail_tiny': url}
    if has_generated_avatar(user.profile):
        return list_avatar_urls(user, event, include=False)
    return list_avatar_urls(user, event)


def public_avatar_url(user, event=None, *, reveal=False) -> str:
    """Avatar shown for an account on public talk pages, preferring the public profile photo."""
    return public_avatar_urls(user, event, reveal=reveal)['avatar'] or ''


def _public_avatar_directory(user) -> str:
    return f'{PUBLIC_AVATAR_PREFIX}/{user.code or f"u{user.pk}"}'


def public_avatar_path_for_url(user, url: str) -> str | None:
    """Return the storage path if ``url`` is a direct file inside this user's public avatar folder."""
    if not isinstance(url, str) or not url:
        return None
    directory = f'{_public_avatar_directory(user)}/'
    marker = '__public_avatar_marker__'
    marker_url = default_storage.url(f'{directory}{marker}').split('?', 1)[0].split('#', 1)[0]
    if not marker_url.endswith(marker):
        return None
    prefix = marker_url.removesuffix(marker)
    if not prefix.endswith('/'):
        return None
    clean_url = url.split('?', 1)[0].split('#', 1)[0]
    if not clean_url.startswith(prefix):
        return None
    filename = clean_url[len(prefix):]
    if not filename or '/' in filename or '\\' in filename or filename in ('.', '..'):
        return None
    path = f'{directory}{filename}'
    if default_storage.url(path).split('?', 1)[0].split('#', 1)[0] != clean_url:
        return None
    return path


def store_public_avatar(user, content: bytes, ext: str) -> dict:
    """Save an uploaded public profile photo, separate from the speaker photo."""
    path = default_storage.save(f'{_public_avatar_directory(user)}/{uuid.uuid4().hex}.{ext}', ContentFile(content))
    return {'url': default_storage.url(path)}


def delete_public_avatars(user, keep_url='', urls=None) -> None:
    """Remove only the superseded public profile photos listed in ``urls``."""
    if urls is None:
        return
    keep_path = public_avatar_path_for_url(user, keep_url) if keep_url else None
    seen = set()
    for url in urls:
        path = public_avatar_path_for_url(user, url)
        if not path or path == keep_path or path in seen:
            continue
        seen.add(path)
        try:
            default_storage.delete(path)
        except OSError:
            logger.warning('Could not delete old public profile photo %s', path)
