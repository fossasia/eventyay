from __future__ import annotations

import datetime as dt
import logging
from urllib.parse import urlparse, urlunparse

import jwt
from django.db.models import Q
from django.urls import reverse
from django.utils.timezone import now
from django.utils.translation import gettext
from django_scopes import scope

from eventyay.base.meetup import is_meetup_event
from eventyay.base.models import Checkin, CheckinList, Event, Order, OrderPosition
from eventyay.base.operational_logging import OUTCOME_FAILURE, log_event
from eventyay.base.services.checkin import CheckInError, perform_checkin
from eventyay.eventyay_common.utils import encode_normalized_email, normalize_email_for_token


logger = logging.getLogger(__name__)


def video_settings_configured(event: Event) -> bool:
    """Return True when all required Video JWT/URL settings are configured on ``event``."""
    return bool(
        event.settings.venueless_url
        and event.settings.venueless_issuer
        and event.settings.venueless_audience
        and event.settings.venueless_secret
    )


def position_belongs_to_user(position: OrderPosition, user_email: str | None) -> bool:
    """
    Return whether ``position`` may be used by ``user_email`` to join Video.

    - If ``position.attendee_email`` is set, only a user with that exact email
      (case-insensitive) may join with this position.
    - If ``position.attendee_email`` is blank, the buyer (``order.email``) may join,
      or any authenticated caller with the order secret when ``order.email`` is also blank.
    """
    normalized_user = normalize_email_for_token(user_email)
    attendee_email = normalize_email_for_token(position.attendee_email)
    order_email = normalize_email_for_token(position.order.email)

    if attendee_email:
        return bool(normalized_user) and attendee_email == normalized_user
    if order_email:
        return bool(normalized_user) and order_email == normalized_user
    return True


def is_position_video_eligible(
    event: Event,
    position: OrderPosition,
    *,
    ignore_start: bool = False,
) -> bool:
    """Return whether ``position`` grants admission to Video for ``event``."""
    if position.canceled or position.addon_to_id is not None:
        return False
    if not position.product.admission:
        return False

    allowed_statuses = [Order.STATUS_PAID]
    if event.settings.venueless_allow_pending:
        allowed_statuses.append(Order.STATUS_PENDING)
    if position.order.status not in allowed_statuses:
        return False

    if not event.settings.venueless_all_products:
        allowed_products = event.settings.venueless_products or []
        if position.product_id not in allowed_products:
            return False

    if (
        not ignore_start
        and event.settings.venueless_start
        and event.settings.venueless_start.datetime(position.subevent or event) > now()
    ):
        return False

    return True


def select_video_position_for_user(
    event: Event,
    user_email: str | None,
    *,
    session_order_code: str | None = None,
) -> tuple[OrderPosition | None, Order | None]:
    """
    Resolve the best eligible ``(OrderPosition, Order)`` for joining Video.

    Meetup RSVP guests authenticate via ``session_order_code`` when anonymous.
    Authenticated users match positions assigned to their ``attendee_email`` first,
    then unassigned positions on orders matching their ``order.email``. Positions
    assigned to another person's ``attendee_email`` are never returned.
    """
    normalized_user = normalize_email_for_token(user_email)
    if not normalized_user and not (is_meetup_event(event) and session_order_code):
        return None, None

    allowed_statuses = [Order.STATUS_PAID]
    if event.settings.venueless_allow_pending:
        allowed_statuses.append(Order.STATUS_PENDING)

    with scope(organizer=event.organizer):
        filters = Q(event=event) & Q(status__in=allowed_statuses)
        if normalized_user:
            filters &= Q(email__iexact=normalized_user) | Q(all_positions__attendee_email__iexact=normalized_user)
        elif session_order_code and is_meetup_event(event):
            filters &= Q(code=session_order_code)
        else:
            return None, None

        order_list = list(
            Order.objects.filter(filters)
            .select_related('event')
            .prefetch_related(
                'positions',
                'positions__product',
                'positions__product__category',
                'positions__variation',
                'positions__subevent',
                'positions__addons',
                'positions__addons__product',
                'positions__addons__variation',
                'positions__answers',
                'positions__answers__question',
            )
            .order_by('-datetime')
            .distinct()
        )

    if not order_list:
        return None, None

    if is_meetup_event(event):
        return None, order_list[0]

    if not event.settings.venueless_all_products and not event.settings.venueless_products:
        return None, None

    unassigned_fallback: tuple[OrderPosition, Order] | None = None
    for order in order_list:
        positions = sorted(order.positions.all(), key=lambda p: p.positionid)
        for pos in positions:
            if not is_position_video_eligible(event, pos):
                continue
            if not position_belongs_to_user(pos, normalized_user):
                continue
            if normalize_email_for_token(pos.attendee_email) == normalized_user:
                return pos, order
            if unassigned_fallback is None:
                unassigned_fallback = (pos, order)

    if unassigned_fallback is not None:
        return unassigned_fallback
    return None, None


def resolve_position_video_uid(position: OrderPosition) -> str:
    """Return the Video JWT ``uid`` for ``position``, isolating distinct attendees."""
    effective_email = normalize_email_for_token(position.attendee_email) or normalize_email_for_token(
        position.order.email
    )
    if effective_email:
        return encode_normalized_email(effective_email)
    return position.pseudonymization_id


def build_ticket_video_jwt(
    event: Event,
    position: OrderPosition,
    *,
    user=None,
) -> str:
    """Mint an HS256 Video JWT for ``position`` with profile fields and ticket traits."""
    profile: dict[str, object] = {'fields': {}}
    if position.attendee_name:
        profile['display_name'] = position.attendee_name
    if position.company:
        profile['fields']['company'] = position.company

    for a in position.answers.filter(question_id__in=event.settings.venueless_questions).select_related('question'):
        profile['fields'][a.question.identifier] = a.answer

    uid_token = resolve_position_video_uid(position)
    iat = dt.datetime.now(dt.UTC)
    exp = iat + dt.timedelta(days=30)

    addons = list(position.addons.all())
    traits = (
        {
            'attendee',
            f'eventyay-video-event-{event.slug}',
            f'eventyay-video-subevent-{position.subevent_id}',
            f'eventyay-video-product-{position.product_id}',
            f'eventyay-video-variation-{position.variation_id}',
            f'eventyay-video-category-{position.product.category_id}',
        }
        | {f'eventyay-video-product-{p.product_id}' for p in addons}
        | {f'eventyay-video-variation-{p.variation_id}' for p in addons if p.variation_id}
        | {f'eventyay-video-category-{p.product.category_id}' for p in addons if p.product.category_id}
    )

    payload: dict[str, object] = {
        'iss': event.settings.venueless_issuer,
        'aud': event.settings.venueless_audience,
        'exp': exp,
        'iat': iat,
        'uid': uid_token,
        'profile': profile,
        'traits': list(traits),
    }

    if user is not None and user.is_authenticated:
        is_user_staff = bool(user.is_staff or user.is_superuser or user.has_perm('base.change_event_settings', event))
        is_user_superuser = bool(user.is_superuser)
        payload['is_staff'] = is_user_staff
        payload['is_superuser'] = is_user_superuser

    return jwt.encode(payload, event.settings.venueless_secret, algorithm='HS256')


def build_video_redirect_url(
    event: Event,
    token: str,
    *,
    view_schedule: bool = False,
) -> str:
    """Build the Video SPA (or schedule) redirect URL for ``token``."""
    if view_schedule:
        return event.settings.venueless_talk_schedule_url

    baseurl = event.settings.venueless_url
    if '{token}' in baseurl:
        return baseurl.format(token=token)

    video_path = reverse(
        'video.spa',
        kwargs={
            'organizer': event.organizer.slug,
            'event': event.slug,
        },
    )
    parsed = urlparse(str(baseurl))
    resolved_base = urlunparse((parsed.scheme, parsed.netloc, video_path, '', '', ''))
    return f'{resolved_base}/#token={token}'.replace('//#', '/#')


def record_video_join_checkin(event: Event, position: OrderPosition, include_pending: bool) -> None:
    """Record video-join check-in without blocking repeat JWT redirects."""
    list_name = gettext('Eventyay Video')
    with scope(organizer=event.organizer):
        if Checkin.objects.filter(
            position_id=position.pk,
            list__event=event,
            list__name=list_name,
            type=Checkin.TYPE_ENTRY,
        ).exists():
            return

        cl = CheckinList.objects.get_or_create(
            event=event,
            subevent=position.subevent,
            name=list_name,
            defaults={
                'all_products': True,
                'include_pending': include_pending,
            },
        )[0]
        try:
            perform_checkin(position, cl, {})
        except CheckInError:
            logger.exception('Error during Eventyay Video check-in')
        except Exception:
            log_event(
                'tickets',
                'checkin.error',
                OUTCOME_FAILURE,
                error_code='video_checkin',
                event_id=event.pk,
                position_id=position.pk,
            )
            logger.exception('Error during Eventyay Video check-in')
