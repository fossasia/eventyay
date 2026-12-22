from __future__ import annotations

import datetime as dt
import logging
from urllib.parse import urlparse, urlunparse

import jwt
from django.contrib.auth.models import AnonymousUser
from django.core.exceptions import PermissionDenied
from django.db import DatabaseError, transaction
from django.db.models import Q
from django.urls import reverse
from django.utils.timezone import now
from django.utils.translation import gettext
from django_scopes import scope

from eventyay.base.meetup import is_meetup_event
from eventyay.base.models import Checkin, CheckinList, Event, Order, OrderPosition
from eventyay.base.models.auth import User as VideoUser
from eventyay.base.services.checkin import CheckInError, RequiredQuestionsError, perform_checkin
from eventyay.eventyay_common.utils import email_token_candidates, normalize_email_for_token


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

    with scope(organizer=event.organizer, event=event):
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

    if not event.settings.venueless_all_products and not event.settings.venueless_products:
        return None, None

    unassigned_fallback: tuple[OrderPosition, Order] | None = None
    for order in order_list:
        joining_email = normalized_user or normalize_email_for_token(order.email)
        positions = sorted(order.positions.all(), key=lambda p: p.positionid)
        for pos in positions:
            if not is_position_video_eligible(event, pos):
                continue
            if not position_belongs_to_user(pos, joining_email):
                continue
            if normalize_email_for_token(pos.attendee_email) == joining_email:
                return pos, order
            if (
                unassigned_fallback is None
                and not normalize_email_for_token(pos.attendee_email)
                and normalize_email_for_token(pos.order.email) == joining_email
            ):
                unassigned_fallback = (pos, order)

    if unassigned_fallback is not None:
        return unassigned_fallback
    return None, None


def resolve_email_video_uid(event: Event, raw_email: str | None, *, legacy_email: str | None = None) -> str:
    """Resolve the UID in normalized, raw, and same-address legacy order."""
    candidates = email_token_candidates(raw_email)
    if not candidates:
        return ''
    if legacy_email and normalize_email_for_token(legacy_email) == normalize_email_for_token(raw_email):
        candidates = tuple(dict.fromkeys((*candidates, *email_token_candidates(legacy_email))))
    if len(candidates) > 1:
        with scope(organizer=event.organizer, event=event):
            existing = set(
                VideoUser.objects.filter(event=event, token_id__in=candidates, deleted=False).values_list(
                    'token_id', flat=True
                )
            )
        return next((candidate for candidate in candidates if candidate in existing), candidates[0])
    return candidates[0]


def resolve_position_video_uid(position: OrderPosition, *, event: Event | None = None) -> str:
    """Return the Video JWT ``uid`` for ``position``, isolating distinct attendees."""
    raw_email = (position.attendee_email or '').strip() or (position.order.email or '').strip()
    if raw_email:
        target_event = event or position.order.event
        return resolve_email_video_uid(target_event, raw_email, legacy_email=position.order.email)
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

    with scope(organizer=event.organizer, event=event):
        for a in position.answers.filter(question_id__in=event.settings.venueless_questions).select_related('question'):
            profile['fields'][a.question.identifier] = a.answer

        uid_token = resolve_position_video_uid(position, event=event)
        iat = dt.datetime.now(dt.UTC)
        exp = iat + dt.timedelta(days=30)

        addons = list(position.addons.select_related('product').all())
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


def authorize_ticket_video_join(
    event: Event,
    position: OrderPosition,
    *,
    user: VideoUser | AnonymousUser,
    session_order_code: str | None = None,
    include_user_claims: bool = True,
) -> str:
    """Revalidate ticket access against locked rows before signing the token."""
    with scope(organizer=event.organizer, event=event), transaction.atomic():
        # Match Event -> Order -> OrderPosition lock order used by anonymization and cancellation.
        Event.objects.select_for_update(no_key=True).only('pk').get(pk=event.pk)
        order = Order.objects.select_for_update(of=('self',)).filter(pk=position.order_id, event=event).first()
        if order is None:
            raise PermissionDenied()
        position = (
            OrderPosition.objects.select_for_update(of=('self',))
            .filter(pk=position.pk, order_id=order.pk, order__event=event)
            .select_related('product', 'subevent')
            .first()
        )
        if position is None:
            raise PermissionDenied()
        position.order = order
        if user.is_authenticated:
            joining_email = user.email
        elif is_meetup_event(event) and session_order_code and session_order_code == order.code:
            joining_email = order.email
        else:
            raise PermissionDenied()
        if not position_belongs_to_user(position, joining_email) or not is_position_video_eligible(event, position):
            raise PermissionDenied()
        token = build_ticket_video_jwt(event, position, user=user if include_user_claims else None)
        record_video_join_checkin(event, position, event.settings.venueless_allow_pending)
        return token


def record_video_join_checkin(event: Event, position: OrderPosition, include_pending: bool) -> None:
    """Record one Video entry per position, rolling back failed check-ins."""
    list_name = gettext('Eventyay Video')
    try:
        with scope(organizer=event.organizer, event=event), transaction.atomic():
            # Match Event -> Order -> OrderPosition lock order used by token issuance and cancellation.
            Event.objects.select_for_update(no_key=True).only('pk').get(pk=event.pk)
            Order.objects.select_for_update(of=('self',)).only('pk').get(pk=position.order_id, event=event)
            OrderPosition.all.select_for_update(of=('self',)).only('pk').get(
                pk=position.pk, order_id=position.order_id, order__event=event
            )
            if Checkin.objects.filter(
                position_id=position.pk,
                list__event=event,
                list__name=list_name,
                type=Checkin.TYPE_ENTRY,
            ).exists():
                return

            cl = (
                CheckinList.objects.filter(
                    event=event,
                    subevent=position.subevent,
                    name=list_name,
                )
                .order_by('pk')
                .first()
            )
            if cl is None:
                cl = CheckinList.objects.create(
                    event=event,
                    subevent=position.subevent,
                    name=list_name,
                    all_products=True,
                    include_pending=include_pending,
                )
            elif cl.include_pending != include_pending:
                cl.include_pending = include_pending
                cl.save(update_fields=['include_pending'])

            perform_checkin(position, cl, {}, ignore_unpaid=include_pending)
    except (CheckInError, RequiredQuestionsError, DatabaseError):
        logger.exception('Error during Eventyay Video check-in')
