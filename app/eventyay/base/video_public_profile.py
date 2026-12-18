from django.utils.translation import gettext_lazy as _

from eventyay.base.models.auth import public_profile


VISIBILITY_PUBLIC = 'public'
VISIBILITY_ANONYMOUS = 'anonymous'
VISIBILITY_PRIVATE = 'private'

VISIBILITY_CHOICES = (
    (VISIBILITY_PUBLIC, _('Public profile')),
    (VISIBILITY_ANONYMOUS, _('Anonymous')),
    (VISIBILITY_PRIVATE, _('Private')),
)


def resolve_video_public_visibility(profile) -> str:
    if not isinstance(profile, dict):
        return VISIBILITY_PRIVATE
    stored = profile.get('video_public_visibility')
    if stored in (VISIBILITY_PUBLIC, VISIBILITY_ANONYMOUS, VISIBILITY_PRIVATE):
        return stored
    if bool(profile.get('video_show_publicly')):
        return VISIBILITY_PUBLIC
    return VISIBILITY_PRIVATE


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
        'display_name': str(_('Anonymous attendee')),
        'avatar': {'identicon': str(user_id)},
    }


def profile_for_public_display(profile, user_id, *, include_admin_info=False, include_personal_data=False):
    if include_admin_info or include_personal_data:
        return public_profile(profile)
    if resolve_video_public_visibility(profile) == VISIBILITY_ANONYMOUS:
        return anonymous_attendee_profile(user_id)
    return public_profile(profile)


def attendee_visible_join_identity(user) -> tuple[str, str, bool]:
    """Public join name, avatar URL, and whether the attendee is anonymous.

    Meeting backends must use this instead of the stored profile so Anonymous
    participants are not identified by name, photo, or fallback account data.
    """
    if user is None:
        return '', '', False
    profile = user.profile if isinstance(getattr(user, 'profile', None), dict) else {}
    user_id = getattr(user, 'pk', None) or getattr(user, 'id', '')
    visible = profile_for_public_display(profile, user_id)
    if not isinstance(visible, dict):
        visible = {}
    anonymous = resolve_video_public_visibility(profile) == VISIBILITY_ANONYMOUS
    display_name = str(visible.get('display_name') or '').strip()
    avatar = visible.get('avatar') if isinstance(visible.get('avatar'), dict) else {}
    avatar_url = str(avatar.get('url') or '').strip() if avatar else ''
    return display_name, avatar_url, anonymous
