import hashlib
import logging
from datetime import datetime, timedelta, timezone
from enum import StrEnum
from typing import Optional

import jwt
from django.conf import settings
from django.http import HttpRequest
from django.utils.html import format_html
from django.utils.translation import gettext_lazy as _

from eventyay.base.models import SubEvent

logger = logging.getLogger(__name__)


class EventCreatedFor(StrEnum):
    BOTH = 'all'
    TICKET = 'tickets'
    TALK = 'talk'


def generate_token(request):
    """
    Generate token for video system
    @param request: user request
    @return: jwt
    """
    uid_token = encode_email(request.user.email)
    iat = datetime.now(timezone.utc)
    exp = iat + timedelta(days=30)

    payload = {
        'exp': exp,
        'iat': iat,
        'uid': uid_token,
        'has_permission': check_create_permission(request),
    }
    token = jwt.encode(payload, settings.SECRET_KEY, algorithm='HS256')
    return token


def encode_email(email):
    """
    Generate a unique UID token by hashing the email address using SHA-256 and return the first 7 characters.
    @param email: The user's email address.
    @return: The UID token, which consists of the first 7 characters of the hashed email.
    """
    hash_object = hashlib.sha256(email.encode())
    hash_hex = hash_object.hexdigest()
    short_hash = hash_hex[:7]
    return short_hash.upper()


def normalize_email_for_token(email: str | None) -> str:
    """Return a stripped, lowercased email suitable for deterministic token hashing."""
    return (email or '').strip().lower()


def encode_normalized_email(email: str) -> str:
    """Generate a 7-character uppercase SHA-256 prefix from a normalized email address."""
    return encode_email(normalize_email_for_token(email))


def email_token_candidates(email: str | None) -> tuple[str, ...]:
    """Return deduplicated ``(normalized_hash, raw_hash)`` UID candidates for ``email``."""
    raw = (email or '').strip()
    if not raw:
        return ()
    normalized = raw.lower()
    candidates = [encode_email(normalized)]
    if raw != normalized:
        raw_hash = encode_email(raw)
        if raw_hash not in candidates:
            candidates.append(raw_hash)
    return tuple(candidates)


def check_create_permission(request):
    """
    Check if the user has permission to create videos ('can_create_events' permission) and
    has admin session mode (admin session mode has full permissions)
    @param request: user request
    @return: true if the user has permission to create videos or has admin session mode else false
    """
    is_create_permission = 'can_create_events' in request.user.get_organizer_permission_set(request.organizer)
    is_active_staff_session = request.user.has_active_staff_session(request.session.session_key)

    if is_create_permission or is_active_staff_session:
        return True
    return False


def get_subevent(request: HttpRequest) -> Optional[SubEvent]:
    """
    Retrieve a specific subevent based on request parameters.
    """
    subevent_id = request.GET.get('subevent', '').strip()
    if subevent_id and request.event.has_subevents:
        try:
            pk = int(subevent_id)
            return request.event.subevents.get(pk=pk)
        except SubEvent.DoesNotExist:
            pass
        except ValueError as e:
            logger.error('Error parsing subevent ID: %s', e)

    return None

def api_token_created_message(token):
    """Success message for a new API token, with a copy button."""
    token_html = format_html(
        '<code>{token}</code> '
        '<button type="button" class="btn btn-default btn-xs btn-clipboard btn-copy-confirm" '
        'data-clipboard-text="{token}" title="{copy}" aria-label="{copy}">'
        '<span class="fa fa-copy" aria-hidden="true"></span></button>',
        token=token.token,
        copy=_('Copy API token secret'),
    )
    return format_html(
        _(
            'A new API token has been created with the following secret: {}\n'
            'Please copy this secret to a safe place. You will not be able to '
            'view it again here.'
        ),
        token_html,
    )