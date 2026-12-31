import copy
import datetime as dt
import hashlib
import logging
import os
import string
import uuid
from collections import Counter, OrderedDict, defaultdict
from contextlib import suppress
from datetime import datetime, time, timedelta
from operator import attrgetter
from typing import TypedDict
from urllib.parse import urljoin, urlparse
from zoneinfo import ZoneInfo

from asgiref.sync import sync_to_async
from celery.exceptions import CeleryError
from channels.db import database_sync_to_async
import icalendar
import jwt
from kombu.exceptions import KombuError
from dateutil.relativedelta import relativedelta
from django.conf import settings
from django.core.exceptions import MultipleObjectsReturned, SuspiciousFileOperation, ValidationError
from django.core.files import File
from django.core.files.storage import default_storage
from django.core.mail import get_connection
from django.core.validators import (
    MaxValueValidator,
    MinValueValidator,
    RegexValidator,
)
from django.db import models, transaction
from django.db.models import DateTimeField, Exists, OuterRef, Prefetch, ProtectedError, Q, Subquery, Value
from django.template.defaultfilters import date as _date
from django.urls import reverse
from django.utils.crypto import get_random_string
from django.utils.formats import date_format
from django.utils.functional import cached_property
from django.utils.html import format_html
from django.utils.timezone import make_aware, now
from django.utils.translation import gettext, override
from django.utils.translation import gettext_lazy as _
from django_scopes import ScopedManager, scope, scopes_disabled
from i18nfield.fields import I18nCharField, I18nTextField
from redis.exceptions import RedisError
from rules.contrib.models import RulesModelBase, RulesModelMixin

from eventyay.base.models.base import LoggedModel
from eventyay.base.models.fields import MultiStringField
from eventyay.base.models.mixins import FileCleanupMixin, TimestampedModel
from eventyay.base.plugins import get_all_plugins
from eventyay.base.reldate import RelativeDateWrapper
from eventyay.base.services.stale_cache import bump_schedule_cache_version_on_commit
from eventyay.base.settings import GlobalSettingsObject
from eventyay.base.validators import EventSlugBanlistValidator
from eventyay.common.exceptions import SendMailException
from eventyay.common.language import LANGUAGE_NAMES
from eventyay.common.text.path import path_with_hash, resolve_media_path as _resolve_media_path
from eventyay.common.text.phrases import phrases
from eventyay.common.urls import EventUrls, is_http_url
from eventyay.consts import GEO_ZOOM_MAX, GEO_ZOOM_MIN, TIMEZONE_CHOICES
from eventyay.helpers.plugin_enable import is_video_enabled
from eventyay.core.permissions import (
    MAX_PERMISSIONS_IF_SILENCED,
    ORGANIZER_ROLES,
    SYSTEM_ROLES,
    Permission,
    default_grants,
    default_roles,
    normalize_permission_value,
    traits_match_required,
)
from eventyay.core.utils.json import CustomJSONEncoder
from eventyay.eventyay_common.video.permissions import (
    VIDEO_TRAIT_ROLE_MAP,
    resolve_attendee_trait_grant,
)
from eventyay.helpers.database import GroupConcat
from eventyay.helpers.daterange import daterange
from eventyay.helpers.http import smtp_reachable
from eventyay.helpers.json import safe_string
from eventyay.helpers.thumb import ThumbnailError, get_thumbnail
from eventyay.talk_rules.event import (
    can_change_event_settings,
    can_create_events,
    has_any_permission,
    has_talk_permission,
    is_event_speaker,
    is_event_visible,
)

from ..settings import settings_hierarkey
from .auth import User
from .mixins import OrderedModel, PretalxModel
from .organizer import Organizer, Team
from .roomquestion import RoomQuestion
from .systemlog import SystemLog


logger = logging.getLogger(__name__)


class OverviewStatusBadge(TypedDict):
    key: str
    label: str
    class_name: str
    od_class: str


_OD_BADGE_CLASS_MAP = {'danger': 'draft', 'warning': 'muted'}


def make_overview_status(key: str, label: str, class_name: str) -> OverviewStatusBadge:
    return {
        'key': key,
        'label': str(label),
        'class_name': class_name,
        'od_class': _OD_BADGE_CLASS_MAP.get(class_name, class_name),
    }


def _subevent_sales_window_state(event_obj: 'Event', sub_obj: 'SubEvent | None', now_dt) -> str:
    """Return 'on_sale', 'presale_not_started', or 'presale_over' for a single event or subevent."""
    if sub_obj is None:
        if event_obj.effective_presale_end:
            ended = now_dt > event_obj.effective_presale_end
        elif event_obj.date_to:
            ended = now_dt > event_obj.date_to
        else:
            ended = now_dt.astimezone(event_obj.timezone).date() > event_obj.date_from.astimezone(event_obj.timezone).date()
        if ended:
            return 'presale_over'
        if event_obj.effective_presale_start and now_dt < event_obj.effective_presale_start:
            return 'presale_not_started'
        return 'on_sale'

    presale_ends = [d for d in (sub_obj.presale_end, event_obj.presale_end) if d is not None]
    eff_end = min(presale_ends) if presale_ends else (sub_obj.date_to or sub_obj.date_from)
    if eff_end is not None and now_dt > eff_end:
        return 'presale_over'

    presale_starts = [d for d in (sub_obj.presale_start, event_obj.presale_start) if d is not None]
    eff_start = max(presale_starts) if presale_starts else None
    if eff_start is not None and now_dt < eff_start:
        return 'presale_not_started'
    return 'on_sale'


def evaluate_ticket_availability_for_events(events, now_dt=None) -> dict[int, str]:
    """Evaluate ticket/quota availability and sales-window state per event in bulk."""
    # Local imports avoid circular dependencies with Channels/Product/Quota/QuotaAvailability.
    from ..channels import get_all_sales_channels
    from ..services.quotas import QuotaAvailability
    from .product import Product, Quota, SubEventProduct, SubEventProductVariation

    now_dt = now_dt or now()
    results: dict[int, str] = {}
    events_by_id: dict[int, Event] = {}
    for event in events:
        if event.pk and event.live and event.tickets_published and 'web' in event.sales_channels:
            events_by_id[event.pk] = event
        elif event.pk:
            results[event.pk] = ''

    if not events_by_id:
        return results

    products = list(
        Product.objects.filter_available(channel='web', now_dt=now_dt)
        .filter(event_id__in=events_by_id.keys())
        .select_related('event', 'hidden_if_available__event', 'hidden_if_available__subevent')
        .prefetch_related(
            'quotas__event',
            'quotas__subevent',
            'variations__quotas__event',
            'variations__quotas__subevent',
            'bundles__bundled_product__event',
            'bundles__bundled_product__quotas__event',
            'bundles__bundled_product__quotas__subevent',
            'bundles__bundled_product__variations__quotas__event',
            'bundles__bundled_product__variations__quotas__subevent',
            'bundles__bundled_variation__product__event',
            'bundles__bundled_variation__product__variations',
            'bundles__bundled_variation__quotas__event',
            'bundles__bundled_variation__quotas__subevent',
        )
    )

    series_ids = [eid for eid, ev in events_by_id.items() if ev.has_subevents]
    active_subevents_by_event: dict[int, list[SubEvent]] = defaultdict(list)
    disabled_products: set[tuple[int, int]] = set()
    disabled_variations: set[tuple[int, int]] = set()
    if series_ids:
        for se in SubEvent.objects.filter(event_id__in=series_ids, active=True):
            active_subevents_by_event[se.event_id].append(se)
        disabled_products = set(
            SubEventProduct.objects.filter(
                subevent__event_id__in=series_ids, disabled=True
            ).values_list('subevent_id', 'product_id')
        )
        disabled_variations = set(
            SubEventProductVariation.objects.filter(
                subevent__event_id__in=series_ids, disabled=True
            ).values_list('subevent_id', 'variation_id')
        )

    active_subevent_ids_by_event: dict[int, set[int]] = {
        eid: {se.pk for se in ses} for eid, ses in active_subevents_by_event.items()
    }

    def _is_valid_quota_for_event(q: 'Quota', event_obj: 'Event') -> bool:
        if event_obj.has_subevents:
            return q.subevent_id is not None and q.subevent_id in active_subevent_ids_by_event.get(event_obj.pk, ())
        return q.subevent_id is None

    products_by_event = defaultdict(list)
    all_quotas = []
    variation_quotas_by_subevent: dict[tuple[int, int | None], list[Quota]] = defaultdict(list)
    for product in products:
        products_by_event[product.event_id].append(product)
        if product.hidden_if_available_id:
            all_quotas.append(product.hidden_if_available)
        variations = list(product.variations.all())
        if not variations:
            for q in product.quotas.all():
                if _is_valid_quota_for_event(q, product.event):
                    all_quotas.append(q)
        else:
            for variation in variations:
                if not variation.active:
                    continue
                for q in variation.quotas.all():
                    if _is_valid_quota_for_event(q, product.event):
                        all_quotas.append(q)
                        variation_quotas_by_subevent[(variation.pk, q.subevent_id)].append(q)
        for bundle in product.bundles.all():
            if bundle.bundled_variation_id:
                bvar = bundle.bundled_variation
                bproduct = bundle.bundled_product
                if bundle.count > 0:
                    for q in bvar.quotas.all():
                        if _is_valid_quota_for_event(q, product.event):
                            all_quotas.append(q)
                if (
                    bproduct
                    and bvar.product_id == bproduct.pk
                    and bvar.available_from
                    and bvar.available_from > now_dt
                    and bproduct.start_next_variation_on_sellout
                ):
                    for sib in bproduct.variations.all():
                        if sib.active:
                            for q in sib.quotas.all():
                                if _is_valid_quota_for_event(q, product.event):
                                    all_quotas.append(q)
                                    variation_quotas_by_subevent[(sib.pk, q.subevent_id)].append(q)
            elif bundle.bundled_product_id and bundle.count > 0:
                for q in bundle.bundled_product.quotas.all():
                    if _is_valid_quota_for_event(q, product.event):
                        all_quotas.append(q)

    quota_cache = {}
    if all_quotas:
        unique_quotas = list({q.pk: q for q in all_quotas}.values())
        qa = QuotaAvailability(early_out=True, read_only=True)
        qa.queue(*unique_quotas)
        qa.compute(now_dt=now_dt, allow_cache=True)
        quota_cache.update(qa.results)
    quota_availability_cache = {q.pk: res for q, res in quota_cache.items()}

    def _quotas_ok(quotacounter: Counter) -> bool:
        if not quotacounter:
            return False
        for q, required_count in quotacounter.items():
            if required_count <= 0:
                continue
            if q.closed:
                return False
            if q.size is None:
                continue
            if q.size <= 0:
                return False
            avail = quota_cache.get(q, (Quota.AVAILABILITY_GONE, 0))
            if avail[0] != Quota.AVAILABILITY_OK:
                return False
            if avail[1] is not None and avail[1] < required_count:
                return False
        return True

    def _group_quotas_by_subevent(quotas_iter, event_obj):
        by_subevent = defaultdict(list)
        for q in quotas_iter:
            if not _is_valid_quota_for_event(q, event_obj):
                continue
            by_subevent[q.subevent_id].append(q)
        return by_subevent

    def _is_variation_available(variation, product_obj, sub_obj) -> bool:
        needs_sellout_check = bool(
            variation.available_from
            and variation.available_from > now_dt
            and product_obj.start_next_variation_on_sellout
        )
        previous = variation._previous_active_variation() if needs_sellout_check else None
        if previous is not None:
            sub_id = sub_obj.pk if sub_obj is not None else None
            previous._subevent_quotas = variation_quotas_by_subevent.get((previous.pk, sub_id), ())
            try:
                return variation.is_available(
                    now_dt=now_dt, subevent=sub_obj, _quota_cache=quota_availability_cache
                )
            finally:
                del previous._subevent_quotas
        return variation.is_available(
            now_dt=now_dt, subevent=sub_obj, _quota_cache=quota_availability_cache
        )

    def _candidate_subevents(quotas_iter, event_obj, product_obj, variation_id=None):
        by_subevent = _group_quotas_by_subevent(quotas_iter, event_obj)
        bundled_items = []
        for bundle in product_obj.bundles.all():
            if not bundle.bundled_product_id:
                return
            bproduct = bundle.bundled_product
            bvar = bundle.bundled_variation if bundle.bundled_variation_id else None
            if (
                bproduct.event_id != event_obj.pk
                or not bproduct.is_available(now_dt=now_dt)
                or 'web' not in bproduct.sales_channels
            ):
                return
            if bvar is not None:
                if bvar.product_id != bproduct.pk or not bvar.active:
                    return
            elif bproduct.variations.all():
                return
            bundled_items.append(
                (
                    bundle.count,
                    bproduct,
                    bvar,
                    _group_quotas_by_subevent((bvar or bproduct).quotas.all(), event_obj),
                )
            )

        def _date_is_eligible(sub_obj):
            subevent_id = sub_obj.pk if sub_obj is not None else None
            own_quotas = by_subevent.get(subevent_id, ())
            if not own_quotas:
                return None
            quotacounter = Counter()
            for q in own_quotas:
                quotacounter[q] += 1
            for count, bproduct, bvar, bundled_by_subevent in bundled_items:
                if subevent_id is not None:
                    if (subevent_id, bproduct.pk) in disabled_products:
                        return None
                    if bvar is not None and (subevent_id, bvar.pk) in disabled_variations:
                        return None
                if bvar is not None and not _is_variation_available(bvar, bproduct, sub_obj):
                    return None
                bundled_quotas = bundled_by_subevent.get(subevent_id, ())
                if not bundled_quotas:
                    return None
                for q in bundled_quotas:
                    quotacounter[q] += count
            return quotacounter if _quotas_ok(quotacounter) else None

        if not event_obj.has_subevents:
            quotacounter = _date_is_eligible(None)
            if quotacounter is not None:
                yield None, quotacounter
            return

        for se in active_subevents_by_event.get(event_obj.pk, ()):
            if (se.pk, product_obj.pk) in disabled_products:
                continue
            if variation_id is not None and (se.pk, variation_id) in disabled_variations:
                continue
            quotacounter = _date_is_eligible(se)
            if quotacounter is not None:
                yield se, quotacounter

    def _can_satisfy_min_order(options: list[Counter], min_required: int) -> bool:
        if not options:
            return False
        initial_remaining: dict[Quota, int | None] = {}
        quota_option_refs: Counter = Counter()
        for qc in options:
            for q, qty in qc.items():
                if qty <= 0:
                    continue
                quota_option_refs[q] += 1
                if q not in initial_remaining:
                    if q.size is None:
                        initial_remaining[q] = None
                    else:
                        avail = quota_cache.get(q, (Quota.AVAILABILITY_GONE, 0))
                        initial_remaining[q] = avail[1]

        remaining = dict(initial_remaining)
        needed = min_required
        for qc in sorted(options, key=len):
            limits = [remaining[q] // qty for q, qty in qc.items() if qty > 0 and remaining[q] is not None]
            if not limits:
                return True
            take = min(*limits, needed)
            if take <= 0:
                continue
            for q, qty in qc.items():
                if qty > 0 and remaining[q] is not None:
                    remaining[q] -= take * qty
            needed -= take
            if needed <= 0:
                return True

        shared_quotas = tuple(
            q for q, count in quota_option_refs.items() if count > 1 and initial_remaining[q] is not None
        )
        if not shared_quotas:
            return False

        shared_index = {q: idx for idx, q in enumerate(shared_quotas)}
        compact_options: list[tuple[int, tuple[tuple[int, int], ...]]] = []
        option_maxes: list[int] = []
        for qc in options:
            non_shared_caps = [
                initial_remaining[q] // qty
                for q, qty in qc.items()
                if qty > 0 and q not in shared_index and initial_remaining[q] is not None
            ]
            ind_cap = min(non_shared_caps) if non_shared_caps else min_required
            if ind_cap <= 0:
                continue
            shared_reqs = tuple(
                (shared_index[q], qty) for q, qty in qc.items() if qty > 0 and q in shared_index
            )
            opt_max = (
                min(
                    ind_cap,
                    *(max(0, initial_remaining[shared_quotas[s_idx]]) // qty for s_idx, qty in shared_reqs),
                )
                if shared_reqs
                else ind_cap
            )
            if opt_max <= 0:
                continue
            compact_options.append((ind_cap, shared_reqs))
            option_maxes.append(opt_max)

        suffix_max = [0] * (len(compact_options) + 1)
        for i in range(len(compact_options) - 1, -1, -1):
            suffix_max[i] = suffix_max[i + 1] + option_maxes[i]
        if suffix_max[0] < min_required:
            return False

        memo: dict[tuple[int, tuple[int, ...], int], bool] = {}

        def _dfs(idx: int, shared_rem: tuple[int, ...], rem_needed: int) -> bool:
            if rem_needed <= 0:
                return True
            if idx >= len(compact_options) or rem_needed > suffix_max[idx]:
                return False
            state_key = (idx, shared_rem, rem_needed)
            cached = memo.get(state_key)
            if cached is not None:
                return cached

            ind_cap, shared_reqs = compact_options[idx]
            max_take = min(
                ind_cap,
                rem_needed,
                *(shared_rem[s_idx] // qty for s_idx, qty in shared_reqs),
            )
            for take in range(max_take, -1, -1):
                if take == 0:
                    next_shared = shared_rem
                else:
                    next_list = list(shared_rem)
                    for s_idx, qty in shared_reqs:
                        next_list[s_idx] -= take * qty
                    next_shared = tuple(next_list)
                if _dfs(idx + 1, next_shared, rem_needed - take):
                    memo[state_key] = True
                    return True

            memo[state_key] = False
            return False

        initial_shared = tuple(max(0, initial_remaining[q]) for q in shared_quotas)
        return _dfs(0, initial_shared, min_required)

    state_priority = {'on_sale': 3, 'presale_not_started': 2, 'presale_over': 1, '': 0}
    max_products: int | None = None
    for event_id, event_obj in events_by_id.items():
        best_state = ''
        for product in products_by_event.get(event_id, ()):
            if product.hidden_if_available_id:
                hiding_avail = quota_cache.get(product.hidden_if_available, (Quota.AVAILABILITY_GONE, 0))
                if hiding_avail[0] == Quota.AVAILABILITY_OK:
                    continue
            min_required = product.min_per_order or 1
            if min_required > 1:
                if product.max_per_order and min_required > product.max_per_order:
                    continue
                if max_products is None:
                    web_channel = get_all_sales_channels().get('web')
                    max_products = (
                        0
                        if web_channel and web_channel.unlimited_products_per_order
                        else int(GlobalSettingsObject().settings.get('max_products_per_order', default=0) or 0)
                    )
                if max_products > 0 and min_required > max_products:
                    continue
            variations = list(product.variations.all())
            product_options: list[tuple[str, Counter]] = []

            def _record_candidate(candidate_state: str, quotacounter: Counter) -> bool:
                nonlocal best_state
                if min_required <= 1:
                    if state_priority[candidate_state] > state_priority[best_state]:
                        best_state = candidate_state
                        return best_state == 'on_sale'
                else:
                    product_options.append((candidate_state, quotacounter))
                return False

            if not variations:
                for sub_obj, quotacounter in _candidate_subevents(product.quotas.all(), event_obj, product):
                    candidate = _subevent_sales_window_state(event_obj, sub_obj, now_dt)
                    if _record_candidate(candidate, quotacounter):
                        break
            else:
                for variation in variations:
                    if not variation.active:
                        continue
                    for sub_obj, quotacounter in _candidate_subevents(
                        variation.quotas.all(), event_obj, product, variation.pk
                    ):
                        if not _is_variation_available(variation, product, sub_obj):
                            continue
                        candidate = _subevent_sales_window_state(event_obj, sub_obj, now_dt)
                        if _record_candidate(candidate, quotacounter):
                            break
                    if min_required <= 1 and best_state == 'on_sale':
                        break
            if min_required > 1 and product_options:
                for state, allowed_states in (
                    ('on_sale', {'on_sale'}),
                    ('presale_not_started', {'on_sale', 'presale_not_started'}),
                    ('presale_over', {'on_sale', 'presale_not_started', 'presale_over'}),
                ):
                    if state_priority[state] <= state_priority[best_state]:
                        break
                    matching = [qc for opt_state, qc in product_options if opt_state in allowed_states]
                    if _can_satisfy_min_order(matching, min_required):
                        best_state = state
                        break
            if best_state == 'on_sale':
                break
        results[event_id] = best_state
    return results


def event_css_path(instance, filename):
    return path_with_hash(filename, base_path=f'{instance.slug}/css/')


def event_logo_path(instance, filename):
    return path_with_hash(filename, base_path=f'{instance.slug}/img/')


FEATURE_FLAGS = [
    'schedule-control',
    'muxdata',
    'page.landing',
    'zoom',
    'janus',
    'jitsi',
    'polls',
    'conftool',
    'cross-origin-isolation',
]


def default_feature_flags():
    return {
        'show_schedule': True,
        'show_accepted_publicly': False,
        'show_featured': 'never',
        'show_featured_speakers': 'never',
        'show_speakers_before_release': False,
        'show_widget_if_not_public': False,
        'session_popularity_enabled': False,
        'session_popularity_show_on_schedule': True,
        'export_html_on_release': False,
        'use_tracks': True,
        'use_feedback': False,
        'use_submission_comments': True,
        'present_multiple_times': False,
        'submission_public_review': True,
        'chat-moderation': True,
        'polls': True,
        'schedule-control': True,
        'etherpad_enabled': False,
        'etherpad_auto_generate': False,
    }


def default_display_settings():
    return {
        'schedule': 'grid',
        'imprint_url': None,
        'header_pattern': '',
        'html_export_url': '',
        'texts': {'agenda_session_above': '', 'agenda_session_below': ''},
        'etherpad_public': False,
    }


def default_review_settings():
    return {
        'score_mandatory': False,
        'text_mandatory': False,
        'aggregate_method': 'median',
        'score_format': 'words_numbers',
    }


def default_mail_settings():
    return {
        'mail_from': '',
        'reply_to': '',
        'signature': '',
        'subject_prefix': '',
        'smtp_use_custom': '',
        'smtp_host': '',
        'smtp_port': 587,
        'smtp_username': '',
        'smtp_password': '',
        'smtp_use_tls': '',
        'smtp_use_ssl': '',
        'mail_on_new_submission': False,
    }


class EventMixin:
    def clean(self):
        if self.presale_start and self.presale_end and self.presale_start > self.presale_end:
            raise ValidationError({'presale_end': _('The end of the presale period has to be later than its start.')})
        if self.date_from and self.date_to and self.date_from > self.date_to:
            raise ValidationError({'date_to': _('The end of the event has to be later than its start.')})
        super().clean()

    def get_short_date_from_display(self, tz=None, show_times=True) -> str:
        """
        Returns a shorter formatted string containing the start date of the event with respect
        to the current locale and to the ``show_times`` setting.
        """
        tz = tz or ZoneInfo(key=self.settings.timezone)
        return _date(
            self.date_from.astimezone(tz),
            ('SHORT_DATETIME_FORMAT' if self.settings.show_times and show_times else 'DATE_FORMAT'),
        )

    def get_short_date_to_display(self, tz=None) -> str:
        """
        Returns a shorter formatted string containing the start date of the event with respect
        to the current locale and to the ``show_times`` setting. Returns an empty string
        if ``show_date_to`` is ``False``.
        """
        tz = tz or ZoneInfo(key=self.settings.timezone)
        if not self.settings.show_date_to or not self.date_to:
            return ''
        return _date(
            self.date_to.astimezone(tz),
            'SHORT_DATETIME_FORMAT' if self.settings.show_times else 'DATE_FORMAT',
        )

    def get_date_from_display(self, tz=None, show_times=True, short=False) -> str:
        """
        Returns a formatted string containing the start date of the event with respect
        to the current locale and to the ``show_times`` setting.
        """
        tz = tz or self.timezone
        if isinstance(tz, str):
            tz = ZoneInfo(key=tz)
        return _date(
            self.date_from.astimezone(tz),
            ('SHORT_' if short else '')
            + ('DATETIME_FORMAT' if self.settings.show_times and show_times else 'DATE_FORMAT'),
        )

    def get_time_from_display(self, tz=None) -> str:
        """
        Returns a formatted string containing the start time of the event, ignoring
        the ``show_times`` setting.
        """
        tz = tz or self.timezone
        if isinstance(tz, str):
            tz = ZoneInfo(key=tz)
        return _date(self.date_from.astimezone(tz), 'TIME_FORMAT')

    def get_date_to_display(self, tz=None, show_times=True, short=False) -> str:
        """
        Returns a formatted string containing the start date of the event with respect
        to the current locale and to the ``show_times`` setting. Returns an empty string
        if ``show_date_to`` is ``False``.
        """
        tz = tz or self.timezone
        if isinstance(tz, str):
            tz = ZoneInfo(key=tz)
        if not self.settings.show_date_to or not self.date_to:
            return ''
        return _date(
            self.date_to.astimezone(tz),
            ('SHORT_' if short else '')
            + ('DATETIME_FORMAT' if self.settings.show_times and show_times else 'DATE_FORMAT'),
        )

    def get_date_range_display(self, tz=None, force_show_end=False) -> str:
        """
        Returns a formatted string containing the start date and the end date
        of the event with respect to the current locale and to the ``show_date_to``
        setting. Times are not shown.
        """
        tz = tz or ZoneInfo(key=self.settings.timezone)
        if isinstance(tz, str):
            tz = ZoneInfo(key=tz)
        if (not self.settings.show_date_to and not force_show_end) or not self.date_to:
            return _date(self.date_from.astimezone(tz), 'DATE_FORMAT')
        return daterange(self.date_from.astimezone(tz), self.date_to.astimezone(tz))

    @property
    def timezone(self):
        return ZoneInfo(key=self.settings.timezone)

    @property
    def effective_presale_end(self):
        """
        Returns the effective presale end date, taking for subevents into consideration if the presale end
        date might have been further limited by the event-level presale end date
        """
        if isinstance(self, SubEvent):
            presale_ends = [self.presale_end, self.event.presale_end]
            return min(filter(lambda x: x is not None, presale_ends)) if any(presale_ends) else None
        else:
            return self.presale_end

    @property
    def presale_has_ended(self):
        """
        Is true, when ``presale_end`` is set and in the past.
        """
        if self.effective_presale_end:
            return now() > self.effective_presale_end
        elif self.date_to:
            return now() > self.date_to
        else:
            return now().astimezone(self.timezone).date() > self.date_from.astimezone(self.timezone).date()

    @property
    def effective_presale_start(self):
        """
        Returns the effective presale start date, taking for subevents into consideration if the presale start
        date might have been further limited by the event-level presale start date
        """
        if isinstance(self, SubEvent):
            presale_starts = [self.presale_start, self.event.presale_start]
            return max(filter(lambda x: x is not None, presale_starts)) if any(presale_starts) else None
        else:
            return self.presale_start

    @property
    def presale_is_running(self):
        """
        Is true, when ``presale_end`` is not set or in the future and ``presale_start`` is not
        set or in the past.
        """
        if self.effective_presale_start and now() < self.effective_presale_start:
            return False
        return not self.presale_has_ended

    @property
    def is_ongoing(self):
        """
        Is true, when the event has started and has not yet ended.
        """
        return self.date_from <= now() <= self.date_to

    @property
    def event_microdata(self):
        import json

        eventdict = {
            '@context': 'http://schema.org',
            '@type': 'Event',
            'location': {
                '@type': 'Place',
                'address': str(self.location),
            },
            'name': str(self.name),
        }
        img = getattr(self, 'event', self).social_image
        if img:
            eventdict['image'] = img

        if self.settings.show_times:
            eventdict['startDate'] = self.date_from.isoformat()
            if self.settings.show_date_to and self.date_to is not None:
                eventdict['endDate'] = self.date_to.isoformat()
        else:
            eventdict['startDate'] = self.date_from.date().isoformat()
            if self.settings.show_date_to and self.date_to is not None:
                eventdict['endDate'] = self.date_to.date().isoformat()

        return safe_string(json.dumps(eventdict))

    @classmethod
    def annotated(cls, qs, channel='web'):
        from eventyay.base.models import Product, ProductVariation, Quota

        sq_active_product = (
            Product.objects.using(settings.DATABASE_REPLICA)
            .filter_available(channel=channel)
            .filter(Q(variations__isnull=True) & Q(quotas__pk=OuterRef('pk')))
            .order_by()
            .values_list('quotas__pk')
            .annotate(products=GroupConcat('pk', delimiter=','))
            .values('products')
        )
        # Include sellout candidates (allow_sellout_override=True); best_availability_state
        # applies ProductVariation.is_available() so future variations whose predecessor
        # has not sold out do not inflate availability.
        sq_active_variation = (
            ProductVariation.objects.filter(
                ProductVariation.filter_available_q(allow_sellout_override=True)
                & Q(product__active=True)
                & Q(Q(product__available_from__isnull=True) | Q(product__available_from__lte=now()))
                & Q(Q(product__available_until__isnull=True) | Q(product__available_until__gte=now()))
                & Q(Q(product__category__isnull=True) | Q(product__category__is_addon=False))
                & Q(product__sales_channels__contains=channel)
                & Q(product__hide_without_voucher=False)
                & Q(product__require_bundling=False)
                & Q(quotas__pk=OuterRef('pk'))
            )
            .order_by()
            .values_list('quotas__pk')
            .annotate(products=GroupConcat('pk', delimiter=','))
            .values('products')
        )
        return qs.annotate(
            has_paid_product=Exists(Product.objects.filter(event_id=OuterRef(cls._event_id), default_price__gt=0))
        ).prefetch_related(
            Prefetch(
                'quotas',
                to_attr='active_quotas',
                queryset=Quota.objects.using(settings.DATABASE_REPLICA)
                .annotate(
                    active_products=Subquery(sq_active_product, output_field=models.TextField()),
                    active_variations=Subquery(sq_active_variation, output_field=models.TextField()),
                )
                .exclude(Q(active_products='') & Q(active_variations=''))
                .select_related('event', 'subevent'),
            )
        )

    def _filter_variation_ids_by_sales_period(self, variation_ids, quota_cache):
        """Drop variation IDs that fail runtime sales-period / sellout checks."""
        ids = {int(vid) for vid in variation_ids if vid}
        if not ids:
            return set()
        from .product import ProductVariation

        event = getattr(self, 'event', self)
        subevent = self if getattr(self, 'event_id', None) else None
        available = set()
        # ProductVariation.objects is scoped on organizer=product__event__organizer.
        with scope(organizer=event.organizer):
            variations = (
                ProductVariation.objects.filter(pk__in=ids)
                .select_related('product', 'product__event')
                .prefetch_related('product__variations', 'quotas')
            )
            for variation in variations:
                if variation.is_available(subevent=subevent, _quota_cache=quota_cache):
                    available.add(str(variation.pk))
        return available

    @cached_property
    def best_availability_state(self):
        from .product import Quota

        if not hasattr(self, 'active_quotas'):
            raise TypeError('Call this only if you fetched the subevents via Event/SubEvent.annotated()')
        products_available = set()
        vars_available = set()
        products_reserved = set()
        vars_reserved = set()
        products_gone = set()
        vars_gone = set()

        r = getattr(self, '_quota_cache', {})
        for q in self.active_quotas:
            res = r[q] if q in r else q.availability(allow_cache=True)

            if res[0] == Quota.AVAILABILITY_OK:
                if q.active_products:
                    products_available.update(q.active_products.split(','))
                if q.active_variations:
                    vars_available.update(q.active_variations.split(','))
            elif res[0] == Quota.AVAILABILITY_RESERVED:
                if q.active_products:
                    products_reserved.update(q.active_products.split(','))
                if q.active_variations:
                    vars_available.update(q.active_variations.split(','))
            elif res[0] < Quota.AVAILABILITY_RESERVED:
                if q.active_products:
                    products_gone.update(q.active_products.split(','))
                if q.active_variations:
                    vars_gone.update(q.active_variations.split(','))

        # One eligibility pass so a variation cannot stay in vars_available while
        # dropping from vars_gone if available_until flips between checks.
        eligible = self._filter_variation_ids_by_sales_period(
            vars_available | vars_reserved | vars_gone, r
        )
        vars_available &= eligible
        vars_reserved &= eligible
        vars_gone &= eligible

        if not self.active_quotas:
            return None
        if products_available - products_reserved - products_gone or vars_available - vars_reserved - vars_gone:
            return Quota.AVAILABILITY_OK
        if products_reserved - products_gone or vars_reserved - vars_gone:
            return Quota.AVAILABILITY_RESERVED
        return Quota.AVAILABILITY_GONE

    def free_seats(self, ignore_voucher=None, sales_channel='web', include_blocked=False):
        qs_annotated = self._seats(ignore_voucher=ignore_voucher)

        qs = qs_annotated.filter(has_order=False, has_cart=False, has_voucher=False)
        if self.settings.seating_minimal_distance > 0:
            qs = qs.filter(has_closeby_taken=False)

        if not (sales_channel in self.settings.seating_allow_blocked_seats_for_channel or include_blocked):
            qs = qs.filter(blocked=False)
        return qs

    def total_seats(self, ignore_voucher=None):
        return self._seats(ignore_voucher=ignore_voucher)

    def taken_seats(self, ignore_voucher=None):
        return self._seats(ignore_voucher=ignore_voucher).filter(has_order=True)

    def blocked_seats(self, ignore_voucher=None):
        qs = self._seats(ignore_voucher=ignore_voucher)
        q = Q(has_cart=True) | Q(has_voucher=True) | Q(blocked=True)
        if self.settings.seating_minimal_distance > 0:
            q |= Q(has_closeby_taken=True, has_order=False)
        return qs.filter(q)


# We don't subclass PretalxModel because:
# - We want to avoid the `objects = ScopedManager()` (we may use it later, after the making "enext" stable enough).
# - We don't want to inherit the LogMixin (already have LoggedModel).
@settings_hierarkey.add(parent_field='organizer', cache_namespace='event')

class Event(
    EventMixin, LoggedModel, TimestampedModel, FileCleanupMixin, RulesModelMixin, models.Model, metaclass=RulesModelBase
):
    """
    This model represents an event. An event is anything you can buy
    tickets for.

    :param organizer: The organizer this event belongs to
    :type organizer: eventyay.base.models.organizer.Organizer
    :param testmode: This event is in test mode
    :type testmode: bool
    :param private_testmode: This event hides tickets from non-organizers
    :type private_testmode: bool
    :param name: This event's full title
    :type name: str
    :param slug: A short, alphanumeric, all-lowercase name for use in URLs. The slug has to
                 be unique among the events of the same organizer.
    :type slug: str
    :param live: Whether or not the shop is publicly accessible
    :type live: bool
    :param currency: The currency of all prices and payments of this event
    :type currency: str
    :param date_from: The datetime this event starts
    :type date_from: datetime.datetime
    :param date_to: The datetime this event ends
    :type date_to: datetime.datetime
    :param presale_start: No tickets will be sold before this date.
    :type presale_start: datetime.datetime
    :param presale_end: No tickets will be sold after this date.
    :type presale_end: datetime.datetime
    :param location: venue
    :type location: str
    :param plugins: A comma-separated list of plugin names that are active for this
                    event.
    :type plugins: str
    :param has_subevents: Enable event series functionality
    :type has_subevents: bool
    :param sales_channels: A list of sales channel identifiers, that this event is available for sale on
    :type sales_channels: list
    """

    settings_namespace = 'event'
    _event_id = 'pk'
    CURRENCY_CHOICES = [(c.alpha_3, c.alpha_3 + ' - ' + c.name) for c in settings.CURRENCIES]
    organizer = models.ForeignKey(Organizer, related_name='events', on_delete=models.PROTECT)
    testmode = models.BooleanField(default=False)
    private_testmode = models.BooleanField(default=False)
    name = I18nCharField(
        max_length=200,
        verbose_name=_('Event name'),
    )
    slug = models.CharField(
        max_length=50,
        db_index=True,
        help_text=_(
            'Should be short, only contain lowercase letters, numbers, dots, and dashes, and must be unique among your '
            'events. We recommend some kind of abbreviation or a date with less than 10 characters that can be easily '
            'remembered, but you can also choose to use a random value. '
            'This will be used in URLs, order codes, invoice numbers, and bank transfer references.'
        ),
        validators=[
            RegexValidator(
                regex=r'^[a-zA-Z0-9](?:[a-zA-Z0-9.-]*[a-zA-Z0-9])?\Z',
                message=_('The slug may only contain letters, numbers, dots and dashes.'),
            ),
            EventSlugBanlistValidator(),
        ],
        verbose_name=_('Short form'),
    )
    live = models.BooleanField(default=False, verbose_name=_('Shop is live'))
    startpage_visible = models.BooleanField(default=True, verbose_name=_('Visible on start page'))
    startpage_featured = models.BooleanField(default=False, verbose_name=_('Featured on start page'))
    tickets_published = models.BooleanField(default=False, verbose_name=_('Tickets are published'))
    talks_published = models.BooleanField(default=False, verbose_name=_('Talk pages are published'))
    currency = models.CharField(
        max_length=10,
        verbose_name=_('Event currency'),
        choices=CURRENCY_CHOICES,
        default=settings.DEFAULT_CURRENCY,
    )
    date_from = models.DateTimeField(verbose_name=_('Event start time'))
    date_to = models.DateTimeField(verbose_name=_('Event end time'))
    date_admission = models.DateTimeField(null=True, blank=True, verbose_name=_('Admission time'))
    is_public = models.BooleanField(
        default=True,
        verbose_name=_('Show in lists'),
        help_text='If selected, this event will show up publicly on the list of events for your organizer account.',
    )
    presale_end = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name=_('End of presale'),
        help_text=_(
            'Optional. No products will be sold after this date. If you do not set this value, the presale '
            'will end after the end date of your event.'
        ),
    )
    presale_start = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name=_('Start of presale'),
        help_text=_('Optional. No products will be sold before this date.'),
    )
    location = I18nTextField(
        null=True,
        blank=True,
        max_length=200,
        verbose_name=_('Location'),
    )
    geo_lat = models.FloatField(
        verbose_name=_('Latitude'),
        null=True,
        blank=True,
        validators=[
            MinValueValidator(-90),
            MaxValueValidator(90),
        ],
    )
    geo_lon = models.FloatField(
        verbose_name=_('Longitude'),
        null=True,
        blank=True,
        validators=[
            MinValueValidator(-180),
            MaxValueValidator(180),
        ],
    )
    geo_zoom = models.PositiveSmallIntegerField(
        verbose_name=_('Map zoom level'),
        null=True,
        blank=True,
        validators=[
            MinValueValidator(GEO_ZOOM_MIN),
            MaxValueValidator(GEO_ZOOM_MAX),
        ],
        help_text=_('Initial zoom level of the map shown on the public event page.'),
    )
    plugins = models.TextField(
        null=False,
        blank=True,
        verbose_name=_('Plugins'),
    )
    comment = models.TextField(verbose_name=_('Internal comment'), null=True, blank=True)
    has_subevents = models.BooleanField(verbose_name=_('Event series'), default=False)
    seating_plan = models.ForeignKey(
        'SeatingPlan',
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='events',
    )
    sales_channels = MultiStringField(
        verbose_name=_('Restrict to specific sales channels'),
        help_text=_('Only sell tickets for this event on the following sales channels.'),
        default=['web'],
    )
    is_video_creation = models.BooleanField(
        verbose_name=_('Add video call'),
        help_text=_('Create Video platform for Event.'),
        default=False,
    )
    banned_users = models.ManyToManyField(
        'User',
        related_name='banned_events',
        blank=True,
        verbose_name=_('Banned users'),
        help_text=_('Users who are banned from submitting feedback or interacting with this event.'),
    )

    # Fields for talk
    timezone = models.CharField(
        choices=[(tz, tz) for tz in TIMEZONE_CHOICES],
        max_length=32,
        default='UTC',
        help_text=_('All event dates will be localised and interpreted to be in this timezone.'),
    )
    email = models.EmailField(
        verbose_name=_('Organizer email address'),
        help_text=_("Enter an organizer email address for event-related emails. "
                    "If set, this address will be used as the Reply-To when the platform sender address is used. "
                    "If left empty, no Reply-To will be added automatically and replies will go to the sender address (platform default if not customized)."),
        blank=True,
        null=True,
    )
    custom_domain = models.URLField(
        verbose_name=_('Custom domain'),
        help_text=_('Enter a custom domain, such as https://my.event.example.org'),
        null=True,
        blank=True,
    )
    display_settings = models.JSONField(default=default_display_settings)
    review_settings = models.JSONField(default=default_review_settings)
    mail_settings = models.JSONField(default=default_mail_settings)
    primary_color = models.CharField(
        max_length=7,
        null=True,
        blank=True,
        validators=[
            RegexValidator('#([0-9A-Fa-f]{3}){1,2}'),
        ],
        verbose_name=_('Main event colour'),
        help_text=_('Provide a hex value like #00ff00 if you want to style eventyay in your event’s colour scheme.'),
    )
    custom_css = models.FileField(
        upload_to=event_css_path,
        null=True,
        blank=True,
        verbose_name=_('Custom Event CSS'),
        help_text=_('Upload a custom CSS file if changing the primary colour is not sufficient for you.'),
    )
    logo = models.ImageField(
        upload_to=event_logo_path,
        null=True,
        blank=True,
        verbose_name=_('Logo'),
        help_text=_(
            'When you upload a logo, the event name and date will not appear in the header. '
            'The logo scales to 140 px in height while maintaining aspect ratio.'
        ),
    )
    header_image = models.ImageField(
        upload_to=event_logo_path,
        null=True,
        blank=True,
        verbose_name=_('Header image'),
        help_text=_(
            'This image appears at the top of all event pages, replacing the default color or pattern. '
            'It is center-aligned and not stretched, ensuring the middle part remains visible on smaller screens. '
            'We recommend an image at least 1170 px wide and 120 px in height for best results.'
        ),
    )
    locale_array = models.TextField(default=settings.LANGUAGE_CODE)
    content_locale_array = models.TextField(default=settings.LANGUAGE_CODE)
    locale = models.CharField(
        max_length=32,
        default=settings.LANGUAGE_CODE,
        choices=settings.LANGUAGES,
        verbose_name=_('Default language'),
    )

    # Virtual platform fields
    config = models.JSONField(null=True, blank=True)
    roles = models.JSONField(null=True, blank=True, default=default_roles, encoder=CustomJSONEncoder)
    trait_grants = models.JSONField(null=True, blank=True, default=default_grants)
    domain = models.CharField(
        max_length=250,
        unique=True,
        null=True,
        blank=True,
        validators=[RegexValidator(regex=r'^[a-z0-9-.:]+(/[a-zA-Z0-9-_./]*)?$')],
    )
    feature_flags = models.JSONField(default=default_feature_flags)
    external_auth_url = models.URLField(null=True, blank=True)

    HEADER_PATTERN_CHOICES = (
        ('', _('Plain')),
        ('pcb', _('Circuits')),
        ('bubbles', _('Circles')),
        ('signal', _('Signal')),
        ('topo', _('Topography')),
        ('graph', _('Graph Paper')),
    )

    class urls(EventUrls):
        """URL patterns for public/frontend views of this event."""

        base_path = settings.BASE_PATH
        base = '{base_path}/{self.organizer.slug}/{self.slug}/'
        login = '{base}login/'
        logout = '{base}logout'
        auth = '{base}auth/'
        logo = '{self.logo.url}'
        social_image = '{base}og-image'
        reset = '{base}reset'
        submit = '{base}submit/'
        user = '{base}me/'
        user_submissions = '{user}submissions/'
        user_mails = '{user}mails/'
        schedule = '{base}schedule/'
        schedule_nojs = '{schedule}nojs'
        featured = '{base}featured/'
        talks = '{base}sessions/'
        speakers = '{base}speakers/'
        changelog = '{schedule}changelog/'
        feed = '{schedule}feed.xml'
        export = '{schedule}export/'
        frab_xml = '{export}schedule.xml'
        frab_json = '{export}schedule.json'
        frab_xcal = '{export}schedule.xcal'
        ical = '{export}schedule.ics'
        schedule_widget_data = '{schedule}widgets/schedule.json'
        schedule_widget_script = '{base}widgets/schedule.js'
        settings_css = '{base}static/event.css'
        video_base = '{base}video/'

    class orga_urls(EventUrls):
        """URL patterns for organizer/admin panel views of this event."""

        base_path = settings.BASE_PATH
        base = '{base_path}/orga/event/{self.organizer.slug}/{self.slug}/'
        login = '{base}login/'
        live = '{base}live'
        delete = '{base}delete'
        cfp = '{base}cfp/'
        history = '{base}history/'
        speaker_autocomplete = '{base}speaker-autocomplete/'
        users = '{speaker_autocomplete}'
        mail = '{base}mails/'
        compose_mails = '{mail}compose'
        compose_mails_sessions = '{compose_mails}/sessions/'
        compose_mails_sessions_recipients = '{compose_mails}/sessions/recipients'
        compose_mails_teams = '{compose_mails}/teams/'
        send_drafts_reminder = '{compose_mails}/reminders'
        mail_templates = '{mail}templates/'
        new_template = '{mail_templates}new/'
        outbox = '{mail}outbox/'
        drafts = '{mail}drafts/'
        sent_mails = '{mail}sent'
        send_outbox = '{outbox}send'
        purge_outbox = '{outbox}purge'
        submissions = '{base}submissions/'
        tags = '{submissions}tags/'
        new_tag = '{tags}new/'
        submission_feed = '{base}submissions/feed/'
        new_submission = '{submissions}new'
        feedback = '{submissions}feedback/'
        apply_pending = '{submissions}apply-pending/'
        submission_bulk = '{submissions}bulk/'
        submission_bulk_confirm = '{submissions}bulk/confirm/'
        speakers = '{base}speakers/'
        new_speaker = '{speakers}new/'
        speaker_vouchers = '{speakers}vouchers/'
        speaker_vouchers_send = '{speaker_vouchers}send/'
        settings = edit_settings = '{base}settings/'
        review_settings = '{settings}review/'
        feedback_settings = '{settings}feedback/'
        mail_settings = edit_mail_settings = '{settings}mail'
        widget_settings = '{settings}widget'
        import_export_settings = '{settings}import-export/'
        import_export_schedule_export_trigger = '{import_export_settings}schedule/export/trigger'
        import_export_schedule_export_download = '{import_export_settings}schedule/export/download'
        team_settings = '{settings}team/'
        new_team = '{settings}team/new'
        room_settings = '{schedule}rooms/'
        new_room = '{room_settings}new/'
        schedule = '{base}schedule/'
        schedule_export = '{import_export_settings}?export_target=session#tab-export'
        schedule_export_trigger = '{import_export_schedule_export_trigger}'
        schedule_export_download = '{import_export_schedule_export_download}'
        release_schedule = '{schedule}release'
        reset_schedule = '{schedule}reset'
        toggle_schedule = '{schedule}toggle'
        toggle_show_accepted_publicly = '{schedule}toggle-accepted'
        reviews = '{base}reviews/'
        review_assignments = '{reviews}assign/'
        schedule_api = '{base}schedule/api/'
        talks_api = '{schedule_api}talks/'
        plugins = '{settings}plugins'
        information = '{base}info/'
        new_information = '{base}info/new/'

    class api_urls(EventUrls):
        """URL patterns for API endpoints related to this event."""

        base_path = settings.TALK_BASE_PATH
        base = '{base_path}/api/v1/events/{self.slug}/'
        submissions = '{base}submissions/'
        slots = '{base}slots/'
        talks = '{base}talks/'
        schedules = '{base}schedules/'
        speakers = '{base}speakers/'
        reviews = '{base}reviews/'
        rooms = '{base}rooms/'
        questions = '{base}talkquestions/'
        question_options = '{base}question-options/'
        answers = '{base}answers/'
        tags = '{base}tags/'
        tracks = '{base}tracks/'
        submission_types = '{base}submission-types/'
        mail_templates = '{base}mail-templates/'
        access_codes = '{base}access-codes/'
        speaker_information = '{base}speaker-information/'

    class tickets_urls(EventUrls):
        """URL patterns for ticket/control panel views of this event."""

        _full_base_path = settings.BASE_PATH
        base_path = urlparse(_full_base_path).path.rstrip('/')
        base = '{base_path}/control/'
        common = '{base_path}/common/'
        tickets_home_common = '{common}events/{self.organiser.slug}/{self.slug}/'
        tickets_dashboard_url = '{base}event/{self.organiser.slug}/{self.slug}/'
        tickets_home_common = '{common}event/{self.organizer.slug}/{self.slug}/'
        tickets_dashboard_url = '{base}event/{self.organizer.slug}/{self.slug}/'

    class Meta:
        verbose_name = _('Event')
        verbose_name_plural = _('Events')
        ordering = ('date_from', 'name')
        unique_together = (('organizer', 'slug'),)
        constraints = [
            models.CheckConstraint(
                condition=models.Q(geo_zoom__isnull=True) | models.Q(geo_zoom__lte=GEO_ZOOM_MAX),
                name='event_geo_zoom_lte_max',
            ),
        ]

        # Note: The views which use these permissions need to revisit the permission names.
        # The permission names change when we move the code to a different app.
        rules_permissions = {
            'orga_access': has_any_permission,
            'talk_orga_access': has_talk_permission,
            'view': is_event_visible | has_any_permission | is_event_speaker,
            'update': can_change_event_settings,
            'create': can_create_events,
        }

    def __str__(self):
        return str(self.name)

    def set_defaults(self):
        """
        This will be called after event creation, but only if the event was not created by copying an existing one.
        This way, we can use this to introduce new default settings to eventyay that do not affect existing events.
        """
        self.settings.invoice_renderer = 'modern1'
        self.settings.invoice_include_expire_date = True
        self.settings.ticketoutput_pdf__enabled = True
        self.settings.ticketoutput_passbook__enabled = True
        self.settings.event_list_type = 'calendar'
        self.settings.invoice_email_attachment = True
        self.settings.name_scheme = 'given_family'
        self.settings.ticket_download = True
        self.settings.private_testmode_tickets = False
        self.settings.private_testmode_talks = False
        self.settings.talks_testmode = False

    def reset_publishing_and_testmode_state(self):
        """
        Consolidate draft status initialization: ensure the event is in an
        unpublished draft state with all public ticketing, talks, and testmode
        flags disabled.
        """
        self.live = False
        self.testmode = False
        self.private_testmode = False
        self.tickets_published = False
        self.talks_published = False
        if self.pk:
            self.settings.flush()
            self.settings.set('private_testmode_tickets', False)
            self.settings.set('private_testmode_talks', False)
            self.settings.set('talks_testmode', False)

    @property
    def social_image(self):
        from eventyay.multidomain.urlreverse import build_absolute_uri

        img = None
        og_file = self.settings.get('og_image', as_type=str, default=None)
        if og_file:
            if is_http_url(og_file):
                return og_file
            
            og_path = _resolve_media_path(og_file)
            if og_path:
                try:
                    img = get_thumbnail(og_path, '1200').thumb.url
                except (OSError, SuspiciousFileOperation, ThumbnailError) as exc:
                    logger.warning('Failed to load og_image thumbnail for %s: %s', og_path, exc)

        if not img:
            if self.visible_logo_url:
                img = self.visible_logo_url
            elif self.visible_header_image_url:
                img = self.visible_header_image_url

        if img:
            if is_http_url(img):
                return img
            if urlparse(img).scheme:
                return None
            return urljoin(build_absolute_uri(self, 'presale:event.index'), img)

    @property
    def social_image_signature(self):
        og_image = self.settings.get('og_image', as_type=str, default='') or ''
        image_source = og_image or self.visible_logo_url or self.visible_header_image_url or ''
        if not image_source:
            return ''
        return hashlib.sha1(image_source.encode('utf-8')).hexdigest()[:12]

    def _seats(self, ignore_voucher=None):
        from .seating import Seat

        qs_annotated = Seat.annotated(
            self.seats,
            self.pk,
            None,
            ignore_voucher_id=ignore_voucher.pk if ignore_voucher else None,
            minimal_distance=self.settings.seating_minimal_distance,
            distance_only_within_row=self.settings.seating_distance_within_row,
        )

        return qs_annotated

    @property
    def presale_has_ended(self):
        if self.has_subevents:
            return self.presale_end and now() > self.presale_end
        else:
            return super().presale_has_ended

    def delete_all_orders(self, really=False):
        from .orders import OrderFee, OrderPayment, OrderPosition, OrderRefund

        if not really:
            raise TypeError('Pass really=True as a parameter.')

        OrderPosition.all.filter(order__event=self, addon_to__isnull=False).delete()
        OrderPosition.all.filter(order__event=self).delete()
        OrderFee.objects.filter(order__event=self).delete()
        OrderRefund.objects.filter(order__event=self).delete()
        OrderPayment.objects.filter(order__event=self).delete()
        self.orders.all().delete()

    def save(self, *args, **kwargs):
        was_created = not bool(self.pk)
        locales_changed = False
        early_speakers_changed = False

        # Check if locales have changed by comparing locale_array directly
        if not was_created:
            try:
                old_instance = self.__class__.objects.get(pk=self.pk)
                # Compute locales directly from locale_array to avoid cached_property issues
                old_locales = set(code for code in old_instance.locale_array.split(',') if code)
                new_locales = set(code for code in self.locale_array.split(',') if code)
                if old_locales != new_locales:
                    locales_changed = True
                early_speakers_changed = old_instance.get_feature_flag(
                    'show_speakers_before_release'
                ) != self.get_feature_flag('show_speakers_before_release')
            except self.__class__.DoesNotExist:
                pass
        
        if self.date_from and not self.date_to:
            self.date_to = self.date_from + timedelta(hours=24)

        obj = super().save(*args, **kwargs)
        self.cache.clear()
        
        # Clear cached_property for locales and related properties to ensure fresh calculation
        if 'locales' in self.__dict__:
            del self.__dict__['locales']
        if 'content_locales' in self.__dict__:
            del self.__dict__['content_locales']

        if was_created:
            self.build_initial_data()
        elif locales_changed:
            # Backfill all existing mail templates with new locales
            self._backfill_all_mail_template_locales()

        if early_speakers_changed:
            bump_schedule_cache_version_on_commit(self.pk)

        return obj

    def _backfill_all_mail_template_locales(self):
        """Backfill all existing mail templates with newly added locales."""
        with scope(event=self):
            for template in self.mail_templates.all():
                if template.role:
                    self._ensure_mail_template_locales(template, template.role)

    def get_plugins(self):
        """
        Returns the names of the plugins activated for this event as a list.
        """
        if self.plugins is None:
            return []
        return self.plugins.split(',')

    def get_cache(self):
        """
        Returns an :py:class:`ObjectRelatedCache` object. This behaves equivalent to
        Django's built-in cache backends, but puts you into an isolated environment for
        this event, so you don't have to prefix your cache keys. In addition, the cache
        is being cleared every time the event or one of its related objects change.

        .. deprecated:: 1.9
           Use the property ``cache`` instead.
        """
        return self.cache

    @cached_property
    def cache(self):
        """
        Returns an :py:class:`ObjectRelatedCache` object. This behaves equivalent to
        Django's built-in cache backends, but puts you into an isolated environment for
        this event, so you don't have to prefix your cache keys. In addition, the cache
        is being cleared every time the event or one of its related objects change.
        """
        from eventyay.base.cache import ObjectRelatedCache

        return ObjectRelatedCache(self)

    def lock(self, blocking=False, blocking_timeout=None):
        """
        Returns a contextmanager that can be used to lock an event for bookings.
        """
        from eventyay.base.services import locking

        return locking.LockManager(self, blocking=blocking, blocking_timeout=blocking_timeout)

    def __getstate__(self):
        """
        Custom pickle method to exclude unpicklable cached properties like 'cache'
        which contains thread locks that cannot be serialized.
        """
        state = self.__dict__.copy()
        # Remove the cache property if it has been accessed (it contains unpicklable thread locks)
        state.pop('cache', None)
        return state

    def __setstate__(self, state):
        """
        Custom unpickle method to restore the Event instance.
        The cache property will be recreated on first access thanks to @cached_property.
        """
        self.__dict__.update(state)

    def get_mail_backend(self, timeout=None, force_custom=False):
        """
        Returns an email server connection, either by using the system-wide connection
        or by returning a custom one based on the event's settings.
        """
        from eventyay.base.email import CustomSMTPBackend, SendGridEmail
        from eventyay.base.gmail.resolver import get_gmail_mail_backend

        gs = GlobalSettingsObject()

        if self.settings.smtp_use_custom or force_custom:
            if self.settings.email_vendor == 'gmail_api':
                backend = get_gmail_mail_backend(event=self, timeout=timeout, force_custom=force_custom)
                if backend:
                    return backend
            if self.settings.email_vendor == 'sendgrid':
                return SendGridEmail(api_key=self.settings.send_grid_api_key)
            if not force_custom and not smtp_reachable(self.settings.smtp_host, self.settings.smtp_port, timeout=timeout):
                logger.warning(
                    'Event SMTP %s:%s is not reachable, falling back to system email backend',
                    self.settings.smtp_host,
                    self.settings.smtp_port,
                )
                return get_connection(fail_silently=False, timeout=timeout)
            return CustomSMTPBackend(
                host=self.settings.smtp_host,
                port=self.settings.smtp_port,
                username=self.settings.smtp_username,
                password=self.settings.smtp_password,
                use_tls=self.settings.smtp_use_tls,
                use_ssl=self.settings.smtp_use_ssl,
                fail_silently=False,
                timeout=timeout,
            )
        elif gs.settings.email_vendor is not None:
            if gs.settings.email_vendor == 'gmail_api':
                backend = get_gmail_mail_backend(timeout=timeout)
                if backend:
                    return backend
            if gs.settings.email_vendor == 'sendgrid':
                return SendGridEmail(api_key=gs.settings.send_grid_api_key)
            if not smtp_reachable(gs.settings.smtp_host, gs.settings.smtp_port, timeout=timeout):
                logger.warning(
                    'Global SMTP %s:%s is not reachable, falling back to system email backend',
                    gs.settings.smtp_host,
                    gs.settings.smtp_port,
                )
                return get_connection(fail_silently=False, timeout=timeout)
            return CustomSMTPBackend(
                host=gs.settings.smtp_host,
                port=gs.settings.smtp_port,
                username=gs.settings.smtp_username,
                password=gs.settings.smtp_password,
                use_tls=gs.settings.smtp_use_tls,
                use_ssl=gs.settings.smtp_use_ssl,
                fail_silently=False,
                timeout=timeout,
            )
        return get_connection(fail_silently=False, timeout=timeout)

    @property
    def payment_term_last(self):
        """
        The last datetime of payments for this event.
        """
        tz = ZoneInfo(key=self.settings.timezone)
        return make_aware(
            datetime.combine(
                self.settings.get('payment_term_last', as_type=RelativeDateWrapper).datetime(self).date(),
                time(hour=23, minute=59, second=59),
            ),
            tz,
        )

    def copy_data_from(self, other, clone_options=None):
        from ..signals import event_copy_data
        from . import (
            Product,
            ProductAddOn,
            ProductBundle,
            ProductCategory,
            ProductMetaValue,
            Question,
            Quota,
        )

        clone_options = clone_options or {}
        dest_organizer = self.organizer
        source_organizer = other.organizer
        clone_common = clone_options.get('clone_common_data', True)
        clone_settings = clone_options.get('clone_settings', True)
        clone_design_texts = clone_options.get('clone_design_texts', True)
        clone_email_settings = clone_options.get('clone_email_settings', True)
        
        clone_ticketing = clone_options.get('clone_ticketing_data', True)
        clone_products = clone_options.get('clone_products', True)
        clone_questions = clone_options.get('clone_questions', True)
        clone_checkin_lists = clone_options.get('clone_checkin_lists', True)
        clone_payment_settings = clone_options.get('clone_payment_settings', True)
        
        clone_talks = clone_options.get('clone_talk_data', True)
        clone_cfp = clone_options.get('clone_cfp', True)
        clone_session_types_tracks = clone_options.get('clone_session_types_tracks', True)
        clone_review_settings = clone_options.get('clone_review_settings', True)

        if clone_common and clone_settings:
            self.plugins = other.plugins
            self.is_public = other.is_public
            self.location = other.location
            self.geo_lat = other.geo_lat
            self.geo_lon = other.geo_lon
            self.geo_zoom = other.geo_zoom
            self.currency = other.currency

            with scope(event=other):
                source_extra_links = list(other.extra_links.all())
            for extra_link in source_extra_links:
                with scope(event=self):
                    extra_link.pk = None
                    extra_link.event = self
                    extra_link.save()
                    extra_link.log_action('eventyay.object.cloned')

        if other.date_admission:
            self.date_admission = self.date_from + (other.date_admission - other.date_from)
        self.reset_publishing_and_testmode_state()
        self.save()
        self.log_action('eventyay.object.cloned', data={'source': other.slug, 'source_id': other.pk})

        tax_map = {}
        if clone_ticketing and clone_products:
            for t in other.tax_rules.all():
                tax_map[t.pk] = t
                t.pk = None
                t.event = self
                t.save()
                t.log_action('eventyay.object.cloned')

        category_map = {}
        product_meta_properties_map = {}
        product_map = {}
        variation_map = {}
        question_map = {}
        checkin_list_map = {}
        
        if clone_ticketing:
            if clone_products:
                for c in ProductCategory.objects.filter(event=other):
                    category_map[c.pk] = c
                    c.pk = None
                    c.event = self
                    c.save()
                    c.log_action('eventyay.object.cloned')

                for imp in other.product_meta_properties.all():
                    product_meta_properties_map[imp.pk] = imp
                    imp.pk = None
                    imp.event = self
                    imp.save()
                    imp.log_action('eventyay.object.cloned')

                with scope(organizer=source_organizer):
                    source_products = list(Product.objects.filter(event=other))
                    product_variation_rows = [
                        (product, list(product.variations.all())) for product in source_products
                    ]
                with scope(organizer=dest_organizer):
                    for i, vars in product_variation_rows:
                        product_map[i.pk] = i
                        i.pk = None
                        i.event = self
                        if i.picture:
                            i.picture.save(i.picture.name, i.picture)
                        if i.category_id:
                            i.category = category_map.get(i.category_id)
                        if i.tax_rule_id:
                            i.tax_rule = tax_map.get(i.tax_rule_id)
                        if i.free_price:
                            if i.free_price_min is not None and i.free_price_min < 0:
                                i.free_price_min = None
                            if i.free_price_max is not None and i.free_price_max < 0:
                                i.free_price_max = None
                        else:
                            i.free_price_min = None
                            i.free_price_max = None
                        i.save()
                        i.log_action('eventyay.object.cloned')
                        for v in vars:
                            variation_map[v.pk] = v
                            v.pk = None
                            v.product = i
                            v.save()

                with scope(organizer=dest_organizer):
                    for imv in ProductMetaValue.objects.filter(product__event=other).prefetch_related(
                        'product', 'property'
                    ):
                        imv.pk = None
                        imv.property = product_meta_properties_map.get(imv.property.pk)
                        imv.product = product_map.get(imv.product.pk)
                        imv.save()

                    for ia in ProductAddOn.objects.filter(base_product__event=other).prefetch_related(
                        'base_product', 'addon_category'
                    ):
                        ia.pk = None
                        ia.base_product = product_map.get(ia.base_product.pk)
                        ia.addon_category = category_map.get(ia.addon_category.pk)
                        ia.save()

                    for ia in ProductBundle.objects.filter(base_product__event=other).prefetch_related(
                        'base_product', 'bundled_product', 'bundled_variation'
                    ):
                        ia.pk = None
                        ia.base_product = product_map.get(ia.base_product.pk)
                        ia.bundled_product = product_map.get(ia.bundled_product.pk)
                        if ia.bundled_variation:
                            ia.bundled_variation = variation_map.get(ia.bundled_variation.pk)
                        ia.save()

                with scope(organizer=source_organizer):
                    source_quotas = list(
                        Quota.objects.filter(event=other, subevent__isnull=True)
                    )
                    quota_rows = [
                        (quota, list(quota.products.all()), list(quota.variations.all()))
                        for quota in source_quotas
                    ]
                with scope(organizer=dest_organizer):
                    for q, products, vars in quota_rows:
                        oldid = q.pk
                        q.pk = None
                        q.event = self
                        q.closed = False
                        q.save()
                        q.log_action('eventyay.object.cloned')
                        for i in products:
                            if i.pk in product_map:
                                q.products.add(product_map[i.pk])
                        for v in vars:
                            if v.pk in variation_map:
                                q.variations.add(variation_map[v.pk])
                        self.products.filter(hidden_if_available_id=oldid).update(hidden_if_available=q)

            if clone_questions:
                with scope(organizer=source_organizer):
                    source_questions = list(
                        Question.objects.filter(event=other).prefetch_related('products', 'options')
                    )
                    question_rows = [
                        (question, list(question.products.all()), list(question.options.all()))
                        for question in source_questions
                    ]
                with scope(organizer=dest_organizer):
                    for q, products, opts in question_rows:
                        question_map[q.pk] = q
                        q.pk = None
                        q.event = self
                        q.save()
                        q.log_action('eventyay.object.cloned')

                        for i in products:
                            if i.pk in product_map:
                                q.products.add(product_map[i.pk])
                        for o in opts:
                            o.pk = None
                            o.question = q
                            o.save()

                    for q in self.questions.filter(dependency_question__isnull=False):
                        q.dependency_question = question_map[q.dependency_question_id]
                        q.save(update_fields=['dependency_question'])

            def _walk_rules(rules):
                if isinstance(rules, dict):
                    for k, v in rules.items():
                        if k == 'lookup':
                            if v[0] == 'product':
                                v[1] = str(product_map.get(int(v[1]), 0).pk) if int(v[1]) in product_map else '0'
                            elif v[0] == 'variation':
                                v[1] = str(variation_map.get(int(v[1]), 0).pk) if int(v[1]) in variation_map else '0'
                        else:
                            _walk_rules(v)
                elif isinstance(rules, list):
                    for i in rules:
                        _walk_rules(i)

            if clone_checkin_lists:
                with scope(organizer=source_organizer):
                    source_checkin_lists = list(
                        other.checkin_lists.filter(subevent__isnull=True).prefetch_related('limit_products')
                    )
                    checkin_rows = [
                        (checkin_list, list(checkin_list.limit_products.all()))
                        for checkin_list in source_checkin_lists
                    ]
                with scope(organizer=dest_organizer):
                    for cl, products in checkin_rows:
                        checkin_list_map[cl.pk] = cl
                        cl.pk = None
                        cl.event = self
                        rules = cl.rules
                        _walk_rules(rules)
                        cl.rules = rules
                        cl.save()
                        cl.log_action('eventyay.object.cloned')
                        for i in products:
                            if i.pk in product_map:
                                cl.limit_products.add(product_map[i.pk])

                if other.seating_plan:
                    if other.seating_plan.organizer_id == self.organizer_id:
                        self.seating_plan = other.seating_plan
                    else:
                        self.organizer.seating_plans.create(name=other.seating_plan.name, layout=other.seating_plan.layout)
                    self.save()

            for m in other.seat_category_mappings.filter(subevent__isnull=True):
                m.pk = None
                m.event = self
                if m.product_id in product_map:
                    m.product = product_map[m.product_id]
                    m.save()

            for s in other.seats.filter(subevent__isnull=True):
                s.pk = None
                s.event = self
                if s.product_id:
                    s.product = product_map.get(s.product_id)
                s.save()

        skip_settings = (
            'ticket_secrets_eventyay_sig1_pubkey',
            'ticket_secrets_eventyay_sig1_privkey',
            'frontpage_text',
            'private_testmode_tickets',
            'private_testmode_talks',
            'talks_testmode',
        )
        def is_email_key(k):
            return k.startswith('mail_') or k.startswith('smtp_')
            
        def is_design_key(k):
            return k in (
                'primary_color', 'theme_color_success', 'theme_color_danger', 'theme_color_background', 'theme_round_borders',
                'hover_button_color', 'video_navigation_background_color', 'video_sidebar_text_color', 'video_sidebar_hover_color',
                'primary_font', 'header_background_color', 'header_text_color', 'navigation_text_color', 'menu_text_scroll_over_color',
                'logo_image', 'logo_image_large', 'event_logo_image', 'event_preview_image', 'og_image',
                'banner_text', 'banner_text_bottom', 'header_pattern', 'logo_show_title',
                'menu_label_tickets', 'menu_label_join_video'
            )

        def is_payment_key(k):
            return k.startswith('payment_') or k.startswith('invoice_') or k.startswith('refund_')

        if clone_common or clone_payment_settings:
            for s in other.settings._objects.all():
                if s.key in skip_settings:
                    continue
                if is_email_key(s.key) and not (clone_common and clone_email_settings):
                    continue
                if is_design_key(s.key) and not (clone_common and clone_design_texts):
                    continue
                if is_payment_key(s.key) and not clone_payment_settings:
                    continue
                if not is_email_key(s.key) and not is_design_key(s.key) and not is_payment_key(s.key) and not (clone_common and clone_settings):
                    continue

                s.object = self
                s.pk = None
                if s.value.startswith('file://'):
                    fi = default_storage.open(s.value[7:], 'rb')
                    nonce = get_random_string(length=8)
                    # TODO: make sure pub is always correct
                    fname = 'pub/%s/%s/%s.%s.%s' % (
                        self.organizer.slug,
                        self.slug,
                        s.key,
                        nonce,
                        s.value.split('.')[-1],
                    )
                    newname = default_storage.save(fname, fi)
                    s.value = 'file://' + newname
                    s.save()
                elif s.key == 'tax_rate_default':
                    try:
                        if int(s.value) in tax_map:
                            s.value = tax_map.get(int(s.value)).pk
                            s.save()
                    except ValueError:
                        pass
                else:
                    s.save()

            self.settings.flush()

        if clone_talks:
            from eventyay.base.models.type import SubmissionType
            from eventyay.base.models.track import Track
            from eventyay.base.models.question import TalkQuestion
            from eventyay.base.models.access_code import SubmitterAccessCode
            
            if hasattr(self, 'cfp') and getattr(self.cfp, 'default_type_id', None):
                with scope(event=self):
                    self.cfp.default_type = None
                    self.cfp.save(update_fields=['default_type'])

            if clone_session_types_tracks:
                with scope(event=self):
                    SubmissionType.objects.filter(event=self).delete()
                submission_type_map = {}
                with scope(event=other):
                    source_submission_types = list(other.submission_types.all())
                for st in source_submission_types:
                    with scope(event=self):
                        submission_type_map[st.pk] = st
                        st.pk = None
                        st.event = self
                        st.save()
                        st.log_action('eventyay.object.cloned')

                track_map = {}
                with scope(event=other):
                    source_tracks = list(other.tracks.all())
                for tr in source_tracks:
                    with scope(event=self):
                        track_map[tr.pk] = tr
                        tr.pk = None
                        tr.event = self
                        tr.save()
                        tr.log_action('eventyay.object.cloned')
                
                talk_question_map = {}
                talk_question_deps = {}
                # Destination may already have seeded default speaker questions
                # (import_key unique per event/target). Reuse those rows instead
                # of inserting duplicates when cloning.
                # Look up under destination scope: callers (e.g. API clone) may
                # only have the source event scope active.
                with scope(event=self):
                    existing_by_import_key = {
                        (q.target, q.import_key): q
                        for q in TalkQuestion.all_objects.filter(event=self)
                        if q.import_key
                    }
                with scope(event=other):
                    source_tqs = list(TalkQuestion.all_objects.filter(event=other).prefetch_related('options', 'tracks', 'submission_types'))
                for tq in source_tqs:
                    with scope(event=other):
                        tq_tracks = list(tq.tracks.all())
                        tq_submission_types = list(tq.submission_types.all())
                        tq_options = list(tq.options.all())
                    old_dep_id = tq.dependency_question_id
                    source_pk = tq.pk

                    reuse = (
                        existing_by_import_key.get((tq.target, tq.import_key))
                        if tq.import_key
                        else None
                    )
                    if reuse:
                        with scope(event=self):
                            for field in TalkQuestion._meta.concrete_fields:
                                if field.primary_key or field.name in ('event', 'dependency_question'):
                                    continue
                                setattr(reuse, field.name, getattr(tq, field.name))
                            reuse.dependency_question = None
                            reuse.save()
                            reuse.options.all().delete()
                            reuse.tracks.clear()
                            reuse.submission_types.clear()
                        dest = reuse
                    else:
                        with scope(event=self):
                            tq.pk = None
                            tq.event = self
                            tq.dependency_question = None
                            tq.save()
                        dest = tq

                    talk_question_map[source_pk] = dest
                    dest.log_action('eventyay.object.cloned')

                    if old_dep_id:
                        talk_question_deps[dest] = old_dep_id

                    with scope(event=self):
                        for o in tq_options:
                            o.pk = None
                            o.question = dest
                            o.save()
                        for tr in tq_tracks:
                            dest.tracks.add(track_map[tr.pk])
                        for st in tq_submission_types:
                            dest.submission_types.add(submission_type_map[st.pk])

                with scope(event=self):
                    for tq, old_dep_id in talk_question_deps.items():
                        tq.dependency_question = talk_question_map.get(old_dep_id)
                        if tq.dependency_question:
                            tq.save(update_fields=['dependency_question'])
                
                if hasattr(self, 'cfp') and hasattr(other, 'cfp') and getattr(other.cfp, 'default_type_id', None):
                    with scope(event=self):
                        self.cfp.default_type = submission_type_map.get(other.cfp.default_type_id)
                        self.cfp.save(update_fields=['default_type'])

                with scope(event=other):
                    source_access_codes = list(
                        other.submitter_access_codes.prefetch_related('tracks', 'submission_types')
                    )
                for ac in source_access_codes:
                    track_ids = [t.pk for t in ac.tracks.all()]
                    type_ids = [st.pk for st in ac.submission_types.all()]
                    with scope(event=self):
                        ac.pk = None
                        ac.event = self
                        ac.save()
                        mapped_tracks = [track_map[tid] for tid in track_ids if tid in track_map]
                        mapped_types = [
                            submission_type_map[tid] for tid in type_ids if tid in submission_type_map
                        ]
                        if mapped_tracks:
                            ac.tracks.set(mapped_tracks)
                        if mapped_types:
                            ac.submission_types.set(mapped_types)
                        ac.log_action('eventyay.object.cloned')

            if clone_review_settings:
                from eventyay.base.models import ReviewPhase, ReviewScoreCategory, ReviewScore

                with scope(event=self):
                    self.review_phases.all().delete()
                with scope(event=other):
                    source_review_phases = list(other.review_phases.all())
                for rp in source_review_phases:
                    with scope(event=self):
                        rp.pk = None
                        rp.event = self
                        rp.save()
                        rp.log_action('eventyay.object.cloned')

                with scope(event=self):
                    self.score_categories.all().delete()
                with scope(event=other):
                    source_score_categories = list(other.score_categories.prefetch_related('scores'))
                for sc in source_score_categories:
                    with scope(event=other):
                        scores = list(sc.scores.all())
                    with scope(event=self):
                        sc.pk = None
                        sc.event = self
                        sc.save()
                        sc.log_action('eventyay.object.cloned')
                        for score in scores:
                            score.pk = None
                            score.category = sc
                            score.save()
        
        event_copy_data.send(
            sender=self,
            other=other,
            tax_map=tax_map,
            category_map=category_map,
            product_map=product_map,
            variation_map=variation_map,
            question_map=question_map,
            checkin_list_map=checkin_list_map,
            clone_options=clone_options,
        )

    def decode_token(self, token, allow_raise=False):
        exc = None
        tried_any = False
        for jwt_config in (self.config or {}).get('JWT_secrets', []):
            tried_any = True
            secret = jwt_config['secret']
            audience = jwt_config['audience']
            issuer = jwt_config['issuer']
            try:
                return jwt.decode(
                    token,
                    secret,
                    algorithms=['HS256'],
                    audience=audience,
                    issuer=issuer,
                )
            except jwt.exceptions.ExpiredSignatureError:
                if allow_raise:
                    raise
            except jwt.exceptions.InvalidTokenError as e:
                exc = e
        # Fallback to event settings used by the ticket-video plugin if no JWT_secrets configured
        if not tried_any:
            issuer = getattr(self.settings, 'venueless_issuer', None)
            audience = getattr(self.settings, 'venueless_audience', None)
            secret = getattr(self.settings, 'venueless_secret', None)
            if issuer and audience and secret:
                try:
                    return jwt.decode(
                        token,
                        secret,
                        algorithms=['HS256'],
                        audience=audience,
                        issuer=issuer,
                    )
                except jwt.exceptions.ExpiredSignatureError:
                    if allow_raise:
                        raise
                except jwt.exceptions.InvalidTokenError as e:
                    exc = e
        if allow_raise:
            if exc:
                raise exc
            raise jwt.exceptions.InvalidTokenError('No JWT secrets configured')

    def _get_trait_grants_with_defaults(self):
        base_trait_grants = self.trait_grants if self.trait_grants is not None else default_grants()
        slug = getattr(self, 'slug', None) or getattr(self, 'id', None)
        if not slug:
            return base_trait_grants
        augmented = dict(base_trait_grants)
        augmented['attendee'] = resolve_attendee_trait_grant(
            self, augmented.get('attendee', ['attendee'])
        )
        for role, trait_name in VIDEO_TRAIT_ROLE_MAP.items():
            augmented.setdefault(role, [f'eventyay-video-event-{slug}-{trait_name.replace("_", "-")}'])
        return augmented

    def _get_default_roles(self):
        """Return ``default_roles()``, cached on this Event for its instance lifetime."""
        cached = getattr(self, '_cached_default_roles', None)
        if cached is None:
            cached = default_roles()
            self._cached_default_roles = cached
        return cached

    def _permissions_for_role(self, role_name, event_roles=None):
        """
        Resolve a role's permission list.

        Prefer the event's stored ``roles`` JSON, then ``default_roles()`` (includes
        ``admin`` / attendee stacks), then ``SYSTEM_ROLES`` for built-in video roles.
        Using only ``SYSTEM_ROLES`` as fallback wrongly drops ``admin`` because that
        role is not defined there.
        """
        if event_roles is None:
            event_roles = self.roles if self.roles is not None else {}
        defaults = self._get_default_roles()
        if role_name in event_roles and event_roles[role_name] is not None:
            perms = list(event_roles[role_name])
            if role_name in defaults:
                current_perms_set = {normalize_permission_value(p) for p in perms}
                for default_perm in defaults[role_name]:
                    if normalize_permission_value(default_perm) not in current_perms_set:
                        perms.append(default_perm)
            return perms
        if role_name in defaults:
            return defaults[role_name]
        return SYSTEM_ROLES.get(role_name, [])

    def has_permission_implicit(
        self,
        *,
        traits,
        permissions: list[Permission],
        room=None,
        allow_empty_traits=True,
    ):
        event_trait_grants = self._get_trait_grants_with_defaults()
        event_roles = self.roles if self.roles is not None else self._get_default_roles()

        if traits is None:
            traits = []

        admin_mode_active = 'admin' in traits
        if admin_mode_active:
            for role_name in ORGANIZER_ROLES:
                role_permissions = self._permissions_for_role(role_name, event_roles)
                role_permissions_str = [normalize_permission_value(rp) for rp in role_permissions]
                if any(normalize_permission_value(p) in role_permissions_str for p in permissions):
                    return True

        attendee_traits = event_trait_grants.get('attendee', ['attendee'])
        if traits_match_required(traits, attendee_traits) and (attendee_traits or allow_empty_traits):
            role_permissions = self._permissions_for_role('attendee', event_roles)
            role_permissions_str = [normalize_permission_value(rp) for rp in role_permissions]
            role_permissions_str.append(normalize_permission_value(Permission.EVENT_CHAT_DIRECT))
            if any(normalize_permission_value(p) in role_permissions_str for p in permissions):
                return True

        for role, required_traits in event_trait_grants.items():
            if role == 'attendee':
                continue
            if role in ORGANIZER_ROLES:
                if not required_traits or not traits_match_required(traits, required_traits):
                    continue
            else:
                if not (traits_match_required(traits, required_traits) and (required_traits or allow_empty_traits)):
                    continue
            role_permissions = self._permissions_for_role(role, event_roles)
            role_permissions_str = [normalize_permission_value(rp) for rp in role_permissions]
            if any(normalize_permission_value(p) in role_permissions_str for p in permissions):
                return True

        if room:
            room_trait_grants = room.trait_grants if room.trait_grants is not None else {}
            for role, required_traits in room_trait_grants.items():
                if role in ORGANIZER_ROLES:
                    if not required_traits or not traits_match_required(traits, required_traits):
                        continue
                else:
                    if not (traits_match_required(traits, required_traits) and (required_traits or allow_empty_traits)):
                        continue
                role_permissions = self._permissions_for_role(role, event_roles)
                role_permissions_str = [normalize_permission_value(rp) for rp in role_permissions]
                if any(normalize_permission_value(p) in role_permissions_str for p in permissions):
                    return True

        # Return False if no permission was granted
        return False

    def has_organizer_role_implicit(self, *, traits, room=None):
        event_trait_grants = self._get_trait_grants_with_defaults()

        if traits is None:
            traits = []

        if 'admin' in traits:
            return True

        for role, required_traits in event_trait_grants.items():
            if (
                role in ORGANIZER_ROLES
                and traits_match_required(traits, required_traits)
                and required_traits
            ):
                return True

        if room:
            room_trait_grants = room.trait_grants if room.trait_grants is not None else {}
            for role, required_traits in room_trait_grants.items():
                if (
                    role in ORGANIZER_ROLES
                    and traits_match_required(traits, required_traits)
                    and required_traits
                ):
                    return True

        return False

    def has_organizer_role(self, *, user, room=None):
        if user.is_banned:  # pragma: no cover
            return False

        if self.has_organizer_role_implicit(
            traits=user.traits or [],
            room=room,
        ):
            return True

        return bool(ORGANIZER_ROLES.intersection(user.get_role_grants(room)))

    async def has_organizer_role_async(self, *, user, room=None):
        if user.is_banned:  # pragma: no cover
            return False

        if self.has_organizer_role_implicit(
            traits=user.traits or [],
            room=room,
        ):
            return True

        roles = await user.get_role_grants_async(room)
        return bool(ORGANIZER_ROLES.intersection(roles))

    def has_permission(self, *, user, permission: Permission, room=None):
        """
        Returns whether a user holds a given permission either on the world or on a specific room.
        ``permission`` can be one ``Permission`` or a list of these, in which case it will perform an OR lookup.
        """
        if user.is_banned:  # pragma: no cover
            # safeguard only
            return False

        if not isinstance(permission, list):
            permission = [permission]

        if user.is_silenced and not any(p in MAX_PERMISSIONS_IF_SILENCED for p in permission):
            return False

        # Staff, superusers, administrators, or users holding Eventyay team permissions
        if (
            getattr(user, "is_administrator", False)
            or getattr(user, "is_superuser", False)
            or getattr(user, "is_staff", False)
        ):
            return True

        if hasattr(user, "has_event_permission"):
            try:
                # can_change_event_settings grants administrative control over video & rooms
                if user.has_event_permission(self.organizer, self, "can_change_event_settings"):
                    return True

                # Non-settings team permissions (submissions/items) cannot pass sensitive operations
                sensitive_perms = {
                    Permission.EVENT_SECRETS,
                    Permission.EVENT_UPDATE,
                    Permission.ROOM_DELETE,
                    Permission.EVENT_API,
                    Permission.EVENT_USERS_MANAGE,
                }
                sensitive_str = {p.value if hasattr(p, "value") else str(p) for p in sensitive_perms}
                req_perms_str = {p.value if hasattr(p, "value") else str(p) for p in permission}

                if not req_perms_str.intersection(sensitive_str):
                    if user.has_event_permission(
                        self.organizer,
                        self,
                        ["can_change_submissions", "can_change_items"],
                    ):
                        return True
            except Exception:
                pass

        if self.has_permission_implicit(
            traits=user.traits or [],
            permissions=permission,
            room=room,
            allow_empty_traits=user.type == User.UserType.PERSON,
        ):
            return True

        roles = user.get_role_grants(room)
        event_roles = self.roles if self.roles is not None else self._get_default_roles()
        for r in roles:
            role_perms = self._permissions_for_role(r, event_roles)
            role_perms_str = [normalize_permission_value(rp) for rp in role_perms]
            if any(normalize_permission_value(p) in role_perms_str for p in permission):
                return True
        return False

    async def has_permission_async(self, *, user, permission: Permission, room=None):
        """
        Returns whether a user holds a given permission either on the world or on a specific room.
        ``permission`` can be one ``Permission`` or a list of these, in which case it will perform an OR lookup.
        """
        return await database_sync_to_async(self.has_permission)(
            user=user, permission=permission, room=room
        )

    def get_all_permissions(self, user):
        result = defaultdict(set)
        if user.is_banned:  # pragma: no cover
            return result

        allow_empty_traits = user.type == User.UserType.PERSON

        # Ensure trait_grants and roles are not None
        event_trait_grants = self._get_trait_grants_with_defaults()
        event_roles = self.roles if self.roles is not None else self._get_default_roles()

        user_traits = user.traits or []

        for role, required_traits in event_trait_grants.items():
            if role in ORGANIZER_ROLES:
                if not required_traits or not traits_match_required(user_traits, required_traits):
                    continue
            else:
                if not (traits_match_required(user_traits, required_traits) and (required_traits or allow_empty_traits)):
                    continue
            result[self].update(self._permissions_for_role(role, event_roles))

        # Admin mode in the ticket/talk system is represented by the ``admin`` trait on the video side.
        # When admin mode is ON, the user has the ``admin`` trait and should retain full access.
        admin_mode_active = 'admin' in user_traits

        if admin_mode_active:
            # Grant all video manager permissions when admin mode is active
            for role_name in ORGANIZER_ROLES:
                result[self].update(self._permissions_for_role(role_name, event_roles))

        attendee_traits = event_trait_grants.get('attendee', ['attendee'])
        if traits_match_required(user_traits, attendee_traits) and (attendee_traits or allow_empty_traits):
            result[self].add(Permission.EVENT_CHAT_DIRECT)

        for room in self.rooms.all():
            room_trait_grants = room.trait_grants if room.trait_grants is not None else {}
            for role, required_traits in room_trait_grants.items():
                if role in ORGANIZER_ROLES:
                    if not required_traits or not traits_match_required(user_traits, required_traits):
                        continue
                else:
                    if not (traits_match_required(user_traits, required_traits) and (required_traits or allow_empty_traits)):
                        continue
                result[room].update(self._permissions_for_role(role, event_roles))

        for grant in user.room_grants.select_related('room'):
            result[grant.room].update(self._permissions_for_role(grant.role, event_roles))
        if user.is_silenced:
            for key in result.keys():
                result[key] &= MAX_PERMISSIONS_IF_SILENCED

        return result

    def clear_data(self):
        """
        Clears all personal information. It generally leaves structure such as rooms intact, but to make
        sure all personal data is scrubbed, it also clears all uploaded files.
        """
        from eventyay.base.models import (
            ChatEvent,
            Membership,
            Poll,
            Reaction,
            RoomView,
        )
        from eventyay.base.models.storage_model import StoredFile

        self.audit_logs.all().delete()
        self.event_grants.all().delete()
        self.room_grants.all().delete()
        self.bbb_calls.all().delete()
        ChatEvent.objects.filter(channel__event=self).delete()
        Membership.objects.filter(channel__event=self).delete()
        Reaction.objects.filter(room__event=self).delete()
        RoomView.objects.filter(room__event=self).delete()
        EventView.objects.filter(event=self).delete()
        RoomQuestion.objects.filter(room__event=self).delete()
        Poll.objects.filter(room__event=self).delete()
        SystemLog.objects.filter(event=self).delete()
        for f in StoredFile.objects.filter(event=self):
            f.full_delete()

        self.user_set.all().delete()
        self.domain = None
        self.save()

    def clone_from(self, old, new_secrets):
        from eventyay.base.models import Channel
        from eventyay.base.models.storage_model import StoredFile

        if self.pk == old.pk:
            raise ValueError('Illegal attempt to clone into same event')
        def clone_stored_files(*, inst=None, attrs=None, struct=None, url=None):
            if inst and attrs:
                for a in attrs:
                    if getattr(inst, a):
                        setattr(inst, a, clone_stored_files(url=getattr(inst, a)))
            elif url:
                media_base = urljoin(
                    f'http{"" if settings.DEBUG else "s"}://{old.domain}',
                    settings.MEDIA_URL,
                )
                if url.startswith(media_base):
                    mlen = len(media_base)
                    fname = url[mlen:]
                    try:
                        src = StoredFile.objects.get(event=old, file=fname)
                    except StoredFile.DoesNotExist:
                        return url
                    sf = StoredFile.objects.create(
                        event=self,
                        date=src.date,
                        filename=src.filename,
                        type=src.type,
                        file=File(src.file, src.filename),
                        public=src.public,
                        user=None,
                    )
                    return sf.file.url
                else:
                    # probably external or something we don't understand
                    return url
            elif isinstance(struct, str):
                return clone_stored_files(url=struct)
            elif isinstance(struct, dict):
                return {k: clone_stored_files(struct=v) for k, v in struct.items()}
            elif isinstance(struct, (list, tuple)):
                return [clone_stored_files(struct=e) for e in struct]
            else:
                return struct

        self.config = old.config or {}
        if new_secrets:
            secret = get_random_string(length=64)
            self.config['JWT_secrets'] = [
                {
                    'issuer': 'any',
                    'audience': 'eventyay',
                    'secret': secret,
                }
            ]
        self.roles = old.roles
        self.trait_grants = old.trait_grants
        self.locale = old.locale
        self.timezone = old.timezone
        self.feature_flags = old.feature_flags
        self.external_auth_url = old.external_auth_url
        self.save()

        for r in old.rooms.all():
            try:
                has_channel = r.channel
            except Exception:
                has_channel = False

            r.pk = None
            r.event = self
            r.module_config = clone_stored_files(struct=r.module_config)
            r.save()
            if has_channel:
                Channel.objects.create(room=r, event=self)

    def allows_refund(self, provider: str, *, original: bool = False) -> bool:
        if original and self.settings.refund_original_method:
            return True
        if not self.settings.refund_specific_methods:
            return False
        if provider == 'stripe' or provider.startswith('stripe_'):
            return original and 'stripe' in self.settings.refund_methods
        if provider in ('banktransfer', 'offsetting', 'manual'):
            return 'manual' in self.settings.refund_methods
        return provider == 'giftcard' and 'giftcard' in self.settings.refund_methods

    @property
    def cancellation_gift_card_mode(self) -> str:
        if self.allows_refund('giftcard'):
            return self.settings.cancel_allow_user_paid_refund_as_giftcard
        return 'off'

    def get_payment_providers(self, cached=False) -> dict:
        """
        Returns a dictionary of initialized payment providers mapped by their identifiers.
        """
        from ..signals import register_payment_providers
        from ..meetup import is_meetup_event

        if not cached or not hasattr(self, '_cached_payment_providers'):
            responses = register_payment_providers.send(self)
            providers = {}
            is_meetup = is_meetup_event(self)
            for receiver, response in responses:
                if not isinstance(response, list):
                    response = [response]
                for p in response:
                    pp = p(self)
                    if is_meetup and pp.identifier == 'stripe_settings':
                        continue
                    if not is_meetup and pp.identifier == 'stripe' and p.__module__ == 'eventyay.base.payment':
                        continue
                    providers[pp.identifier] = pp

            self._cached_payment_providers = OrderedDict(
                sorted(
                    providers.items(),
                    key=lambda v: (-v[1].priority, str(v[1].verbose_name)),
                )
            )
        return self._cached_payment_providers

    def get_html_mail_renderer(self):
        """
        Returns the currently selected HTML email renderer
        """
        return self.get_html_mail_renderers()[self.settings.mail_html_renderer]

    def get_html_mail_renderers(self) -> dict:
        """
        Returns a dictionary of initialized HTML email renderers mapped by their identifiers.
        """
        from ..signals import register_html_mail_renderers

        responses = register_html_mail_renderers.send(self)
        renderers = {}
        for receiver, response in responses:
            if not isinstance(response, list):
                response = [response]
            for p in response:
                pp = p(self)
                if pp.is_available:
                    renderers[pp.identifier] = pp
        return renderers

    def get_invoice_renderers(self) -> dict:
        """
        Returns a dictionary of initialized invoice renderers mapped by their identifiers.
        """
        from ..signals import register_invoice_renderers

        responses = register_invoice_renderers.send(self)
        renderers = {}
        for receiver, response in responses:
            if not isinstance(response, list):
                response = [response]
            for p in response:
                pp = p(self)
                renderers[pp.identifier] = pp
        return renderers

    @cached_property
    def ticket_secret_generators(self) -> dict:
        """
        Returns a dictionary of cached initialized ticket secret generators mapped by their identifiers.
        """
        from ..signals import register_ticket_secret_generators

        responses = register_ticket_secret_generators.send(self)
        renderers = {}
        for receiver, response in responses:
            if not isinstance(response, list):
                response = [response]
            for p in response:
                pp = p(self)
                renderers[pp.identifier] = pp
        return renderers

    @property
    def ticket_secret_generator(self):
        """
        Returns the currently configured ticket secret generator.
        """
        tsgs = self.ticket_secret_generators
        return tsgs.get(self.settings.ticket_secret_generator, tsgs.get('random'))

    def get_ticketing_anonymizers(self) -> dict:
        """
        Returns a dictionary of initialized ticketing anonymizers mapped by their identifiers, in the order
        they were registered.
        """
        from ..signals import register_ticketing_anonymizers

        anonymizers = {}
        for receiver, response in register_ticketing_anonymizers.send(self):
            if not isinstance(response, list):
                response = [response]
            for cls in response:
                anonymizer = cls(self)
                anonymizers[anonymizer.identifier] = anonymizer
        return anonymizers

    def get_data_shredders(self) -> dict:
        """
        Returns a dictionary of initialized data shredders mapped by their identifiers.
        """
        from ..signals import register_data_shredders

        responses = register_data_shredders.send(self)
        renderers = {}
        for receiver, response in responses:
            if not isinstance(response, list):
                response = [response]
            for p in response:
                pp = p(self)
                renderers[pp.identifier] = pp
        return renderers

    @property
    def invoice_renderer(self):
        """
        Returns the currently configured invoice renderer.
        """
        irs = self.get_invoice_renderers()
        return irs[self.settings.invoice_renderer]

    def subevents_annotated(self, channel):
        return SubEvent.annotated(self.subevents, channel)

    def subevents_sorted(self, queryset):
        ordering = self.settings.get('frontpage_subevent_ordering', default='date_ascending', as_type=str)
        orderfields = {
            'date_ascending': ('date_from', 'name'),
            'date_descending': ('-date_from', 'name'),
            'name_ascending': ('name', 'date_from'),
            'name_descending': ('-name', 'date_from'),
        }[ordering]
        subevs = queryset.annotate(
            has_paid_product=Value(
                self.cache.get_or_set(
                    'has_paid_product',
                    lambda: self.products.filter(default_price__gt=0).exists(),
                    3600,
                ),
                output_field=models.BooleanField(),
            )
        ).filter(
            Q(active=True)
            & Q(is_public=True)
            & (
                Q(Q(date_to__isnull=True) & Q(date_from__gte=now() - timedelta(hours=24)))
                | Q(date_to__gte=now() - timedelta(hours=24))
            )
        )  # order_by doesn't make sense with I18nField
        for f in reversed(orderfields):
            if f.startswith('-'):
                subevs = sorted(subevs, key=attrgetter(f[1:]), reverse=True)
            else:
                subevs = sorted(subevs, key=attrgetter(f))
        return subevs

    @property
    def meta_data(self):
        data = {p.name: p.default for p in self.organizer.meta_properties.all()}
        if hasattr(self, 'meta_values_cached'):
            data.update({v.property.name: v.value for v in self.meta_values_cached})
        else:
            data.update({v.property.name: v.value for v in self.meta_values.select_related('property').all()})

        return OrderedDict((k, v) for k, v in sorted(data.items(), key=lambda k: k[0]))

    @property
    def has_payment_provider(self):
        result = False
        for provider in self.get_payment_providers().values():
            if provider.is_enabled and provider.identifier not in (
                'free',
                'boxoffice',
                'offsetting',
                'giftcard',
            ):
                result = True
                break
        return result

    @property
    def talks_testmode(self):
        return self.settings.get('talks_testmode', False, as_type=bool)

    @property
    def private_testmode_tickets_enabled(self):
        return self.private_testmode and self.settings.get('private_testmode_tickets', True, as_type=bool)

    @property
    def private_testmode_talks_enabled(self):
        return self.private_testmode and self.settings.get('private_testmode_talks', False, as_type=bool)

    def get_orga_notification_emails(self) -> list[str]:
        """Recipients for organizer system notices (new proposal, withdraw, etc.).

        Same resolution as the new-proposal organizer mail:
        team members who can change event settings, then Reply-To / organizer
        contact / From. Does not rely on the often-unset ``event.email`` field.
        """
        with scope(event=self):
            emails = list(
                filter(
                    None,
                    (
                        self.teams.filter(can_change_event_settings=True)
                        .values_list('members__email', flat=True)
                        .distinct()
                    ),
                )
            )
        emails = [email.strip() for email in emails if email and email.strip()]
        # Preserve first-seen order while dropping duplicates (case-insensitive).
        unique_emails: list[str] = []
        seen: set[str] = set()
        for email in emails:
            key = email.casefold()
            if key in seen:
                continue
            seen.add(key)
            unique_emails.append(email)
        if unique_emails:
            return unique_emails

        fallback_source = (
            self.settings.get('mail_reply_to')
            or self.organizer.settings.get('contact_mail')
            or self.settings.mail_from
        )
        if not fallback_source:
            return []
        raw_fallback = next(
            (address.strip() for address in str(fallback_source).split(',') if address.strip()),
            None,
        )
        return [raw_fallback] if raw_fallback else []

    def _orga_notice_url_context(self):
        return {
            'event_dashboard': self.orga_urls.base.full() if hasattr(self, 'orga_urls') else '',
            'event_review': self.orga_urls.reviews.full() if hasattr(self, 'orga_urls') else '',
            'event_schedule': self.orga_urls.schedule.full() if hasattr(self, 'orga_urls') else '',
            'event_submissions': self.orga_urls.submissions.full() if hasattr(self, 'orga_urls') else '',
            'event_team': self.orga_urls.team_settings.full() if hasattr(self, 'orga_urls') else '',
        }

    def _orga_notice_stats_context(self):
        with scope(event=self):
            context = {
                'submission_count': self.submissions.all().count() if hasattr(self, 'submissions') else 0,
            }
            context.update(
                {
                    'talk_count': (
                        self.current_schedule.talks.filter(is_visible=True).count()
                        if self.current_schedule
                        else 0
                    ),
                    'review_count': self.reviews.count() if hasattr(self, 'reviews') else 0,
                    'schedule_count': (
                        max(0, self.schedules.count() - 1) if hasattr(self, 'schedules') else 0
                    ),
                    'mail_count': (
                        self.queued_mails.filter(sent__isnull=False, is_system_notice=False).count()
                        if hasattr(self, 'queued_mails')
                        else 0
                    ),
                }
            )
        return context

    def create_orga_notice_mails(
        self,
        role,
        *,
        context_kwargs=None,
        submission=None,
        stats=False,
        extra_context=None,
    ):
        """Persist organizer notices from an editable mail template; does not deliver."""
        context_kwargs = dict(context_kwargs or {})
        context_kwargs.setdefault('event', self)

        merge = self._orga_notice_url_context()
        if stats:
            merge.update(self._orga_notice_stats_context())
        if extra_context:
            merge.update(extra_context)

        template = self.get_mail_template(role)
        recipients = self.get_orga_notification_emails()
        if not recipients:
            return []

        scheduled_at = now()
        mails = []
        submission_list = [submission] if submission else None
        with scope(event=self):
            for recipient in recipients:
                mail_obj = template.to_mail(
                    user=recipient,
                    event=self,
                    context_kwargs=context_kwargs,
                    context=merge,
                    skip_queue=False,
                    commit=True,
                    locale=self.locale,
                    submissions=submission_list,
                    is_system_notice=True,
                )
                if mail_obj.scheduled_at is None:
                    mail_obj.scheduled_at = scheduled_at
                    mail_obj.save(update_fields=['scheduled_at'])
                mails.append(mail_obj)
        return mails

    def deliver_orga_mails(self, mails):
        """Deliver already-persisted organizer notices.

        Delivery failures are logged and skipped so a broker outage cannot erase
        the durable QueuedMail row or block callers that already committed state.
        """
        with scope(event=self):
            for mail in mails:
                try:
                    mail.send()
                except (SendMailException, KombuError, CeleryError, OSError):
                    logger.exception(
                        'Failed to deliver organizer notice pk=%s to %s',
                        mail.pk,
                        mail.to,
                    )

    def send_orga_notice_from_template(self, role, *, context_kwargs=None, submission=None, stats=False, extra_context=None):
        mails = self.create_orga_notice_mails(
            role,
            context_kwargs=context_kwargs,
            submission=submission,
            stats=stats,
            extra_context=extra_context,
        )
        if mails:
            self.deliver_orga_mails(mails)
        return mails

    def _component_presale_status(self, *, published: bool, private_testmode_enabled: bool, testmode: bool):
        if private_testmode_enabled:
            text = _('live (private test mode)') if self.live else _('in private test mode')
        elif self.live and testmode:
            text = _('live and in test mode')
        elif self.live and published:
            text = _('live')
        elif testmode:
            text = _('in test mode')
        else:
            text = _('not yet public')

        is_live = bool(self.live and (published or private_testmode_enabled or testmode))
        is_plain_live = bool(self.live and published and not private_testmode_enabled and not testmode)
        return {
            'class': 'live' if is_live else 'off',
            'icon': 'fa-check-circle' if is_plain_live else ('fa-warning' if is_live else 'fa-times-circle'),
            'is_live': is_live,
            'text': text,
            'text_class': 'text-success' if is_live else 'text-danger',
        }

    @property
    def ticket_component_presale_status(self):
        return self._component_presale_status(
            published=self.tickets_published,
            private_testmode_enabled=self.private_testmode_tickets_enabled,
            testmode=self.testmode,
        )

    @property
    def talk_component_presale_status(self):
        return self._component_presale_status(
            published=self.talks_published,
            private_testmode_enabled=self.private_testmode_talks_enabled,
            testmode=self.talks_testmode,
        )

    @property
    def organiser(self):
        """British spelling alias used throughout Talk code and tests."""
        return self.organizer

    @organiser.setter
    def organiser(self, value):
        self.organizer = value

    @property
    def has_component_testmode(self):
        return bool(self.testmode or self.talks_testmode)

    @classmethod
    def with_overview_status_annotations(cls, qs, now_dt=None):
        """Annotate component-activity flags for overview status rendering."""
        # Local imports avoid circular dependencies with models that import Event.
        from .cfp import CfP
        from .schedule import Schedule
        from .type import SubmissionType

        supplied_now = now_dt
        now_dt = now_dt or now()
        with scopes_disabled():
            open_cfp = CfP.objects.filter(event=OuterRef('pk')).filter(
                Q(deadline__isnull=True)
                | Q(deadline__gte=now_dt)
                | Exists(SubmissionType.objects.filter(event=OuterRef('event_id'), deadline__gte=now_dt))
            )
            published_schedule = Schedule.objects.filter(
                event=OuterRef('pk'),
                published__isnull=False,
            )
            return qs.annotate(
                _has_open_cfp=Exists(open_cfp),
                _has_published_schedule=Exists(published_schedule),
                _overview_cfp_now_dt=Value(supplied_now, output_field=DateTimeField()),
            )

    @classmethod
    def attach_overview_ticket_availability(cls, events, now_dt=None):
        """Batch-compute ticket and quota availability across a page of events."""
        events = list(events)
        with scopes_disabled():
            results = evaluate_ticket_availability_for_events(events, now_dt=now_dt)
        for event in events:
            event._overview_ticket_state = results.get(event.pk, '')
            event._overview_ticket_state_now_dt = now_dt
        return events

    def _ticket_overview_status(self, now_dt, *, explicit_now=False) -> OverviewStatusBadge | None:
        if not self.live or not self.tickets_published or 'web' not in self.sales_channels:
            return None
        if hasattr(self, '_overview_ticket_state') and (
            not explicit_now or getattr(self, '_overview_ticket_state_now_dt', None) == now_dt
        ):
            state = self._overview_ticket_state
        else:
            with scope(organizer=self.organizer, event=self):
                state = evaluate_ticket_availability_for_events([self], now_dt=now_dt).get(self.pk, '')
        if not state:
            return None
        labels = {
            'on_sale': (_('Tickets on sale'), 'success'),
            'presale_not_started': (_('Presale not started'), 'warning'),
            'presale_over': (_('Presale over'), 'warning'),
        }
        label, class_name = labels[state]
        return make_overview_status(state, label, class_name)

    def _talks_component_enabled(self) -> bool:
        from eventyay.base.meetup import is_meetup_event
        from eventyay.eventyay_common.utils import EventCreatedFor

        if is_meetup_event(self):
            return False
        return (
            self.settings.get('create_for') in (EventCreatedFor.BOTH.value, EventCreatedFor.TALK.value)
            or self.settings.get('talk_schedule_public') is not None
        )

    def _cfp_overview_status(self, now_dt, *, explicit_now=False) -> 'OverviewStatusBadge | None':
        if (
            not self.live
            or not self._talks_component_enabled()
            or not (self.talks_published or self.private_testmode_talks_enabled)
        ):
            return None
        if hasattr(self, '_has_open_cfp') and (
            not explicit_now or getattr(self, '_overview_cfp_now_dt', None) == now_dt
        ):
            is_open = bool(self._has_open_cfp)
        else:
            from .cfp import CfP

            with scope(organizer=self.organizer, event=self):
                try:
                    cfp = self.cfp
                    is_open = (
                        cfp.deadline is None
                        or cfp.deadline >= now_dt
                        or self.submission_types.filter(deadline__gte=now_dt).exists()
                    )
                except CfP.DoesNotExist:
                    is_open = False
        if not is_open:
            return None
        return make_overview_status('cfp_open', _('Call for proposals open'), 'info')

    def _schedule_overview_status(self) -> 'OverviewStatusBadge | None':
        if (
            not self.live
            or not self._talks_component_enabled()
            or not self.talks_published
            or not self.get_feature_flag('show_schedule')
        ):
            return None
        if hasattr(self, '_has_published_schedule'):
            has_schedule = bool(self._has_published_schedule)
        else:
            with scope(organizer=self.organizer, event=self):
                has_schedule = self.schedules.filter(published__isnull=False).exists()
        if not has_schedule:
            return None
        return make_overview_status('schedule_published', _('Schedule published'), 'success')

    def _video_overview_status(self) -> 'OverviewStatusBadge | None':
        if not self.live:
            return None
        if is_video_enabled(self) and self.settings.get('venueless_show_public_link', False):
            return make_overview_status('video_available', _('Online event available'), 'success')
        return None

    def get_overview_statuses(self, now_dt=None) -> list[OverviewStatusBadge]:
        """Return all applicable publication, test-mode, and active component statuses."""
        explicit_now = now_dt is not None
        now_dt = now_dt or now()
        if not self.live:
            statuses = [make_overview_status('draft', _('Draft'), 'danger')]
            if self.has_component_testmode or self.private_testmode:
                statuses.append(make_overview_status('testmode', _('Test mode'), 'warning'))
            return statuses

        statuses = [make_overview_status('published', _('Published'), 'success')]
        if self.has_component_testmode or self.private_testmode:
            statuses.append(make_overview_status('testmode', _('Test mode'), 'warning'))

        for component_status in (
            self._ticket_overview_status(now_dt, explicit_now=explicit_now),
            self._cfp_overview_status(now_dt, explicit_now=explicit_now),
            self._schedule_overview_status(),
            self._video_overview_status(),
        ):
            if component_status is not None:
                statuses.append(component_status)
        return statuses

    @property
    def overview_statuses(self) -> list['OverviewStatusBadge']:
        return self.get_overview_statuses()

    @staticmethod
    def exclude_talks_testmode(qs):
        """Exclude events whose talks component is in test mode.

        Django's ``.exclude(related__a=x, related__b=y)`` splits into two
        independent EXISTS checks, so events with a ``talks_testmode`` row
        (even False) plus any other setting value ``True`` are wrongly dropped.
        Use a same-row NOT EXISTS instead.
        """
        return qs.exclude(
            Exists(
                Event_SettingsStore.objects.filter(
                    object_id=OuterRef('pk'),
                    key='talks_testmode',
                    value='True',
                )
            )
        )

    def user_can_view_tickets(self, user=None, request=None):
        private_tickets = self.private_testmode_tickets_enabled
        if not self.tickets_published and not private_tickets:
            return False
        if not private_tickets:
            return True
        if not user or not getattr(user, 'is_authenticated', False):
            return False
        if getattr(user, 'is_administrator', False):
            return True
        return user.has_event_permission(self.organizer, self, request=request)

    def contact_form_recipient_email(self):
        return self.settings.contact_mail or self.email or ''

    def show_contact_form(self):
        if not self.contact_form_recipient_email():
            return False
        if not self.settings._objects.filter(key='contact_form_enabled').exists():
            return True
        raw = self.settings.get('contact_form_enabled', as_type=str)
        if raw in ('False', 'false', '0'):
            return False
        if raw in ('True', 'true', '1'):
            return True
        return True

    def user_can_view_talks(self, user=None, request=None):
        private_talks = self.private_testmode_talks_enabled
        if not self.talks_published and not private_talks:
            return False
        if not private_talks:
            return True
        if not user or not getattr(user, 'is_authenticated', False):
            return False
        if getattr(user, 'is_administrator', False):
            return True
        return user.has_event_permission(self.organizer, self, request=request)

    @property
    def has_paid_things(self):
        from .product import Product, ProductVariation

        return (
            Product.objects.filter(event=self, default_price__gt=0).exists()
            or ProductVariation.objects.filter(product__event=self, default_price__gt=0).exists()
        )

    @property
    def talk_schedule_url(self):
        return self.urls.schedule

    @property
    def talk_session_url(self):
        return self.urls.talks

    @property
    def talk_speaker_url(self):
        return self.urls.speakers

    @property
    def talk_dashboard_url(self):
        return reverse('orga:event.dashboard', kwargs={'organizer': self.organizer.slug, 'event': self.slug})

    @property
    def talk_settings_url(self):
        return reverse('orga:settings.event.view', kwargs={'organizer': self.organizer.slug, 'event': self.slug})

    @cached_property
    def live_issues(self):
        from eventyay.base.signals import event_live_issues

        issues = []

        if self.has_paid_things and not self.has_payment_provider:
            issues.append(_('You have configured at least one paid product but have not enabled any payment methods.'))

        if self.products.exists() and not self.quotas.exists():
            issues.append(_('You need to configure at least one quota to sell anything.'))

        if self.organizer.has_unpaid_invoice():
            issues.append(_('You have unpaid invoices, please pay them before going live.'))

        for mp in self.organizer.meta_properties.all():
            if mp.required and not self.meta_data.get(mp.name):
                issues.append(
                    ('<a {a_attr}>' + gettext('You need to fill the meta parameter "{property}".') + '</a>').format(
                        property=mp.name,
                        a_attr='href="%s#id_prop-%d-value"'
                        % (
                            reverse(
                                'control:event.settings',
                                kwargs={
                                    'organizer': self.organizer.slug,
                                    'event': self.slug,
                                },
                            ),
                            mp.pk,
                        ),
                    )
                )

        issues.extend(self.billing_issues())

        responses = event_live_issues.send(self)
        for receiver, response in sorted(responses, key=lambda r: str(r[0])):
            if response:
                issues.append(response)

        return issues

    def billing_issues(self):
        from django.utils.translation import gettext

        from eventyay.base.models.organizer import OrganizerBillingModel
        from eventyay.base.settings import GlobalSettingsObject

        issues = []
        gs = GlobalSettingsObject()
        billing_validation_enabled = gs.settings.get('billing_validation', as_type=bool, default=True)
        if not billing_validation_enabled:
            return issues

        billing_obj = OrganizerBillingModel.objects.filter(organizer=self.organizer).first()
        if not billing_obj or not billing_obj.stripe_payment_method_id:
            url = reverse(
                'eventyay_common:organizer.billing',
                kwargs={'organizer': self.organizer.slug},
            )
            issue = format_html(
                '<a href="{}#tab-0-1-open">{}</a>',
                url,
                gettext('You need to fill the billing information.'),
            )
            issues.append(issue)
        return issues

    def get_users_with_any_permission(self):
        """
        Returns a queryset of users who have any permission to this event.

        :return: Iterable of User
        """
        return self.get_users_with_permission(None)

    def get_users_with_permission(self, permission):
        """
        Returns a queryset of users who have a specific permission to this event.

        :return: Iterable of User
        """
        from .auth import User

        if permission:
            kwargs = {permission: True}
        else:
            kwargs = {}

        team_with_perm = Team.objects.filter(members__pk=OuterRef('pk'), organizer=self.organizer, **kwargs).filter(
            Q(all_events=True) | Q(limit_events__pk=self.pk)
        )

        return User.objects.annotate(twp=Exists(team_with_perm)).filter(twp=True)

    def clean_live(self):
        for issue in self.live_issues:
            if issue:
                raise ValidationError(issue)

    @classmethod
    def awaiting_file_deletion(cls):
        return cls.objects.filter(
            Q(anonymizationfiledeletion__isnull=False)
            | (
                Q(ticketing_anonymization_run__isnull=False)
                & ~Q(ticketing_anonymization_run__pending_file_deletions=[])
            )
        )

    def has_pending_file_deletions(self):
        return Event.awaiting_file_deletion().filter(pk=self.pk).exists()

    def allow_delete(self):
        return not self.orders.exists() and not self.invoices.exists() and not self.has_pending_file_deletions()

    @scopes_disabled()
    def delete_sub_objects(self):
        from django.core.exceptions import ObjectDoesNotExist

        from eventyay.base.models.auth import EventGrant, RoomGrant, ShortToken, User
        from eventyay.base.models.feedback import Feedback
        from eventyay.base.models.log import ActivityLog, LogEntry
        from eventyay.base.models.mail import QueuedMail
        from eventyay.base.models.question import Answer, AnswerOption, TalkQuestion
        from eventyay.base.models.resource import Resource
        from eventyay.base.models.slot import TalkSlot
        from eventyay.base.models.storage_model import StoredFile
        from eventyay.base.models.submission import Submission
        from eventyay.base.models.systemlog import SystemLog

        if self.has_pending_file_deletions():
            raise ProtectedError(_('Retry pending file deletions before deleting this event.'), [self])

        self.cartposition_set.filter(addon_to__isnull=False).delete()
        self.cartposition_set.all().delete()
        self.queued_mails.all().delete()

        answers = Answer.objects.filter(question__event=self)
        for answer in answers.only('pk', 'answer_file').iterator():
            if answer.answer_file:
                transaction.on_commit(answer._delete_files, robust=True)
        answers.delete()
        AnswerOption.objects.filter(question__event=self).delete()

        TalkSlot.objects.filter(schedule__event=self).delete()
        Feedback.objects.filter(talk__event=self).delete()

        resources = Resource.objects.filter(submission__event=self)
        for resource in resources.only('pk', 'resource').iterator():
            if resource.resource:
                transaction.on_commit(resource._delete_files, robust=True)
        resources.delete()

        for domain in self.domains.all().iterator():
            domain.delete()

        for stored_file in StoredFile.objects.filter(event=self).iterator():
            if stored_file.file:
                transaction.on_commit(lambda file=stored_file.file: file.delete(save=False), robust=True)
            stored_file.delete()

        self.bbbserver_set.update(event_exclusive=None)
        self.janusserver_set.update(event_exclusive=None)
        self.jitsiserver_set.update(event_exclusive=None)
        self.turnserver_set.update(event_exclusive=None)
        self.loungemeshserver_set.update(event_exclusive=None)

        self.vouchers.all().delete()
        self.products.all().delete()
        self.subevents.all().delete()
        from django_scopes import scope

        with scope(event=self):
            TalkQuestion.all_objects.filter(event=self).delete()
            Submission.all_objects.filter(event=self).delete()
        self.rooms.all().delete()
        self.tracks.all().delete()
        self.tags.all().delete()
        self.schedules.all().delete()
        mail_templates = self.mail_templates.all()
        QueuedMail.objects.filter(template__in=mail_templates).update(template=None)
        mail_templates.delete()
        ActivityLog.objects.filter(event=self).delete()
        LogEntry.all.filter(event=self).update(event=None)
        SystemLog.objects.filter(event=self).update(event=None)
        EventGrant.objects.filter(event=self).delete()
        RoomGrant.objects.filter(event=self).delete()
        ShortToken.objects.filter(event=self).delete()
        User.objects.filter(event=self).delete()
        EventView.objects.filter(event=self).delete()
        self.audits.all().delete()
        self.meta_values.all().delete()
        self.extra_links.all().delete()
        self.planned_usages.all().delete()
        self.requiredaction_set.all().delete()
        self.settings.flush()
        try:
            cfp = self.cfp
        except ObjectDoesNotExist:
            cfp = None
        if cfp is not None and cfp.pk is not None:
            cfp.delete()
        self.submitter_access_codes.all().delete()
        self.submission_types.all().delete()

    @scopes_disabled()
    @transaction.atomic
    def delete_talk_data(self):
        from django.core.exceptions import ObjectDoesNotExist

        from eventyay.base.models.mail import QueuedMail
        from eventyay.base.models.profile import SpeakerProfile
        from eventyay.base.models.feedback import Feedback
        from eventyay.base.models.question import Answer, AnswerOption, TalkQuestion
        from eventyay.base.models.resource import Resource
        from eventyay.base.models.slot import TalkSlot
        from eventyay.base.models.submission import Submission

        answers = Answer.objects.filter(question__event=self)
        for answer in answers.only('pk', 'answer_file').iterator():
            try:
                answer._delete_files()
            except Exception:
                logger.error("Failed to delete files for Answer %s", answer.pk, exc_info=True)
        answers.delete()
        AnswerOption.objects.filter(question__event=self).delete()

        TalkSlot.objects.filter(schedule__event=self).delete()
        Feedback.objects.filter(talk__event=self).delete()

        resources = Resource.objects.filter(submission__event=self)
        for resource in resources.only('pk', 'resource').iterator():
            try:
                resource._delete_files()
            except Exception:
                logger.error("Failed to delete files for Resource %s", resource.pk, exc_info=True)
        resources.delete()

        SpeakerProfile.objects.filter(event=self).delete()

        # Clear unsent (outbox) emails linked to this event
        QueuedMail.objects.filter(event=self, sent__isnull=True).delete()

        from django_scopes import scope

        with scope(event=self):
            TalkQuestion.all_objects.filter(event=self).delete()
            Submission.all_objects.filter(event=self).delete()
        self.rooms.all().delete()
        self.tracks.all().delete()
        self.tags.all().delete()
        self.schedules.all().delete()
        try:
            cfp = self.cfp
        except ObjectDoesNotExist:
            cfp = None
        if cfp is not None and cfp.pk is not None:
            cfp.delete()
            try:
                del self.__dict__['cfp']
            except KeyError:
                pass
        self.submitter_access_codes.all().delete()
        self.submission_types.all().delete()
        self.score_categories.all().delete()
        self.review_phases.all().delete()
        self.build_initial_data()

    def set_active_plugins(self, modules, allow_restricted=False):
        from eventyay.base.plugins import get_all_plugins

        plugins_active = self.get_plugins()
        plugins_available = {
            p.module: p for p in get_all_plugins(self) if not p.name.startswith('.') and getattr(p, 'visible', True)
        }

        enable = [m for m in modules if m not in plugins_active and m in plugins_available]

        for module in enable:
            if getattr(plugins_available[module].app, 'restricted', False) and not allow_restricted:
                modules.remove(module)
            elif hasattr(plugins_available[module].app, 'installed'):
                getattr(plugins_available[module].app, 'installed')(self)

        self.plugins = ','.join(modules)

    def enable_plugin(self, module, allow_restricted=False):
        plugins_active = self.get_plugins()
        from eventyay.presale.style import regenerate_css

        if module not in plugins_active:
            plugins_active.append(module)
            self.set_active_plugins(plugins_active, allow_restricted=allow_restricted)

        regenerate_css.apply_async(args=(self.pk,))

    def disable_plugin(self, module):
        plugins_active = self.get_plugins()
        from eventyay.presale.style import regenerate_css

        if module in plugins_active:
            plugins_active.remove(module)
            self.set_active_plugins(plugins_active)

        regenerate_css.apply_async(args=(self.pk,))

    @staticmethod
    def clean_has_subevents(event, has_subevents):
        if event is not None and event.has_subevents is not None:
            if event.has_subevents != has_subevents:
                raise ValidationError(_('Once created an event cannot change between an series and a single event.'))

    @staticmethod
    def clean_slug(organizer, event, slug):
        if event is not None and event.slug is not None:
            if event.slug != slug:
                raise ValidationError(_('The event slug cannot be changed.'))
        else:
            if Event.objects.filter(slug=slug, organizer=organizer).exists():
                raise ValidationError(_('This slug has already been used for a different event.'))

    @staticmethod
    def clean_dates(date_from, date_to):
        if date_from is not None and date_to is not None:
            if date_from > date_to:
                raise ValidationError(_('The event cannot end before it starts.'))

    @staticmethod
    def clean_presale(presale_start, presale_end):
        if presale_start is not None and presale_end is not None:
            if presale_start > presale_end:
                raise ValidationError(_("The event's presale cannot end before it starts."))

    # From eventyay-talk

    @cached_property
    def locales(self) -> list[str]:
        """Is a list of active event locales."""
        try:
            if hasattr(self, 'settings') and 'locales' in self.settings._cache():
                if locales := self.settings.get('locales', as_type=list):
                    return locales
        except RedisError:
            logger.warning('Event settings cache unavailable while reading locales for %s', self.slug)
        return [code for code in self.locale_array.split(',') if code]

    @cached_property
    def content_locales(self) -> list[str]:
        """Is a list of active content locales."""
        try:
            if hasattr(self, 'settings') and 'content_locales' in self.settings._cache():
                if locales := self.settings.get('content_locales', as_type=list):
                    return locales
        except RedisError:
            logger.warning('Event settings cache unavailable while reading content locales for %s', self.slug)
        fallback = [code for code in self.content_locale_array.split(',') if code]
        return fallback or self.locales

    def _clear_language_caches(self):
        for attr in [
            'locales',
            'content_locales',
            'is_multilingual',
            'named_locales',
            'available_content_locales',
            'named_content_locales',
            'named_plugin_locales',
            'plugin_locales',
        ]:
            self.__dict__.pop(attr, None)

    def update_language_configuration(
        self,
        *,
        locales: list[str] | None = None,
        content_locales: list[str] | None = None,
        default_locale: str | None = None,
    ) -> None:

        locales_list = list(locales or [])

        if locales_list:
            self.locale_array = ','.join(locales_list)
            self.settings.set('locales', locales_list)
        if default_locale:
            self.locale = default_locale
            self.settings.set('locale', default_locale)

        if content_locales is not None:
            content_locales_list = list(content_locales)
            self.content_locale_array = ','.join(content_locales_list)
            self.settings.set('content_locales', content_locales_list)
        if locales_list or content_locales is not None or default_locale:
            self.save()
            self._clear_language_caches()

    @cached_property
    def is_multilingual(self) -> bool:
        """Is ``True`` if the event supports more than one locale."""
        return len(self.locales) > 1

    @cached_property
    def named_locales(self) -> list:
        """Is a list of tuples of locale codes and natural names for this
        event."""
        return [
            (code, language['natural_name'])
            for code, language in settings.LANGUAGES_INFORMATION.items()
            if code in self.locales
        ]

    @cached_property
    def available_content_locales(self) -> list:
        # Content locales can be anything eventyay knows as a language, merged with
        # this event's plugin locales.

        locale_names = dict(settings.LANGUAGES)
        locale_names.update(self.named_plugin_locales)
        return sorted([(key, value) for key, value in locale_names.items()])

    @cached_property
    def named_content_locales(self) -> list:
        locale_names = dict(self.available_content_locales)
        # locale_names['en-us'] = locale_names['en']
        locale_names |= LANGUAGE_NAMES
        return [(code, locale_names.get(code, code)) for code in self.content_locales]

    @cached_property
    def named_plugin_locales(self) -> list:
        from eventyay.common.signals import register_locales

        locale_names = copy.copy(LANGUAGE_NAMES)
        locale_names.update(self.named_locales)
        result = {}
        for _receiver, locales in register_locales.send(sender=self):
            for locale in locales:
                if isinstance(locale, tuple):
                    result[locale[0]] = locale[1]
                else:
                    result[locale] = locale_names.get(locale, locale)
        return result

    @cached_property
    def plugin_locales(self) -> list:
        return sorted(self.named_plugin_locales.keys())

    @property
    def plugin_list(self) -> list:
        if not self.plugins:
            return []
        return self.plugins.split(',')

    @cached_property
    def available_plugins(self):
        return {
            plugin.module: plugin
            for plugin in get_all_plugins(self)
            if not plugin.name.startswith('.') and getattr(plugin, 'visible', True)
        }

    def set_plugins(self, modules: list) -> None:
        """
        This method is not @plugin_list.setter to make the side effects more visible.
        It will call installed() on all plugins that were not active before, and
        uninstalled() on all plugins that are not active anymore.
        """
        plugins_active = set(self.plugin_list)

        enable = set(modules) & (set(self.available_plugins) - plugins_active)
        disable = plugins_active - set(modules)

        for module in enable:
            if hasattr(self.available_plugins[module].app, 'installed'):
                self.available_plugins[module].app.installed(self)
        for module in disable:
            if hasattr(self.available_plugins[module].app, 'uninstalled'):
                self.available_plugins[module].app.uninstalled(self)

        self.plugins = ','.join(modules)

    @property
    def visible_primary_color(self):
        """
        Prefer the common (event settings) primary color, then fall back to the legacy
        event field, finally defaulting to the installation default.
        """
        return self.settings.get('primary_color') or self.primary_color or settings.DEFAULT_EVENT_PRIMARY_COLOR

    @cached_property
    def _visible_logo_path(self):
        """
        Resolve a usable logo path/URL from event_logo_image setting.
        Returns a storage-relative path (e.g. ``pub/...``) or an absolute URL.

        NOTE: This method ONLY checks for event_logo_image, NOT logo_image.
        The logo_image setting is actually used for HEADER images (see default_setting.py),
        so we must NOT use it here to prevent header images from appearing as logos.
        """
        # Only check event_logo_image - NOT logo_image (which is for header images)
        raw = self.settings.get('event_logo_image', as_type=str, default=None)
        return _resolve_media_path(raw)

    @cached_property
    def _visible_header_image_path(self):
        """
        Resolve a usable header image path/URL from common settings, falling back to the legacy field.

        The header image is stored under ``logo_image`` for historical reasons; ``header_image`` is
        the legacy model field.
        """
        # Prefer settings key first (historical name), then legacy model field
        for key in ('logo_image', 'header_image'):
            raw = self.settings.get(key, as_type=str, default=None)
            path = _resolve_media_path(raw)
            if path:
                return path

        if self.header_image:
            return self.header_image.name

        return None

    @cached_property
    def _visible_preview_image_path(self):
        """
        Resolve a usable preview image path/URL from the ``event_preview_image`` setting.
        Returns a storage-relative path (e.g. ``pub/…``) or an absolute HTTP URL.
        """
        raw = self.settings.get('event_preview_image', as_type=str, default=None)
        return _resolve_media_path(raw)

    @cached_property
    def visible_preview_image_url(self):
        from django.core.files.storage import default_storage

        if not self._visible_preview_image_path:
            return None
        with suppress(Exception):
            if is_http_url(str(self._visible_preview_image_path)):
                return self._visible_preview_image_path
            return default_storage.url(self._visible_preview_image_path)
        return None

    @cached_property
    def preview_image_url_with_fallback(self):
        """
        Return the resolved URL of the preview image, falling back to header image, then logo.
        If none of these are set, it returns None (which the start page card template handles by
        rendering a default calendar placeholder icon).

        For local (non-HTTP) paths, a thumbnail is generated at 800×450 with a fill-crop (``^``).
        ``get_thumbnail`` caches results on disk using a deterministic key derived from the path
        and geometry, so repeated calls for the same image are cheap (file-existence check only).
        This method itself is a ``@cached_property``, so it is only invoked once per ``Event``
        instance per request — no thundering-herd risk within a single request.
        """
        path = self._visible_preview_image_path or self._visible_header_image_path or self._visible_logo_path
        if not path:
            return None

        if is_http_url(str(path)):
            return path

        try:
            return get_thumbnail(path, '800x450^').thumb.url
        except Exception:
            logger.exception('Failed to create preview thumbnail for path: %s', path)
            try:
                return default_storage.url(path)
            except Exception:
                return None

    @cached_property
    def preview_image_url_small(self):
        """
        Return a smaller 400×225 resolved URL of the preview image for responsive srcset delivery.
        """
        path = self._visible_preview_image_path or self._visible_header_image_path or self._visible_logo_path
        if not path:
            return None

        if is_http_url(str(path)):
            return path

        try:
            return get_thumbnail(path, '400x225^').thumb.url
        except Exception:
            return self.preview_image_url_with_fallback

    @cached_property
    def visible_logo_url(self):
        from django.core.files.storage import default_storage

        if not self._visible_logo_path:
            return None
        with suppress(Exception):
            # If already a full URL, return as-is
            if is_http_url(str(self._visible_logo_path)):
                return self._visible_logo_path
            return default_storage.url(self._visible_logo_path)
        return None

    @cached_property
    def visible_logo_file(self):
        from django.core.files.storage import default_storage

        if not self._visible_logo_path:
            return None
        with suppress(Exception):
            if is_http_url(str(self._visible_logo_path)):
                return None
            return default_storage.open(self._visible_logo_path)

    @cached_property
    def visible_header_image_url(self):
        from django.core.files.storage import default_storage

        if not self._visible_header_image_path:
            return None
        with suppress(Exception):
            if is_http_url(str(self._visible_header_image_path)):
                return self._visible_header_image_path
            return default_storage.url(self._visible_header_image_path)

    @cached_property
    def visible_header_image_file(self):
        from django.core.files.storage import default_storage

        if not self._visible_header_image_path:
            return None
        with suppress(Exception):
            if is_http_url(str(self._visible_header_image_path)):
                return None
            return default_storage.open(self._visible_header_image_path)
        return None

    def _get_default_submission_type(self):
        from eventyay.base.models import SubmissionType

        with scope(event=self):
            sub_type = SubmissionType.objects.filter(event=self).first()
            if not sub_type:
                sub_type = SubmissionType.objects.create(event=self, name='Talk')
        return sub_type

    @cached_property
    def event(self):
        return self

    def feature_flags_as_mapping(self):
        flags = self.feature_flags or {}
        if isinstance(flags, dict):
            return flags
        if isinstance(flags, (list, tuple, set)):
            return {flag: True for flag in flags if isinstance(flag, str)}
        return {}

    def get_feature_flag(self, feature):
        flags = self.feature_flags_as_mapping()
        if feature in flags:
            return flags[feature]
        return default_feature_flags().get(feature, False)

    def session_popularity_show_on_schedule(self):
        flags = self.feature_flags_as_mapping()
        if 'session_popularity_show_on_schedule' in flags:
            return bool(flags['session_popularity_show_on_schedule'])
        return bool(
            flags.get('session_popularity_show_on_calendar', True)
            or flags.get('session_popularity_show_on_list', True)
        )

    def schedule_client_feature_flags(self):
        """Feature flags exposed to schedule webapp clients via inline JSON."""
        from eventyay.talk_rules.submission import are_featured_speakers_visible

        popularity_enabled = bool(self.get_feature_flag('session_popularity_enabled'))
        return {
            'session_popularity_enabled': popularity_enabled,
            'session_popularity_show_on_schedule': self.session_popularity_show_on_schedule(),
            'featured_speakers_enabled': are_featured_speakers_visible(None, self),
        }

    @cached_property
    def duration(self):
        return (self.date_to - self.date_from).days + 1

    @cached_property
    def reviews(self):
        from eventyay.base.models import Review

        return Review.objects.filter(submission__event=self)

    @cached_property
    def datetime_from(self) -> dt.datetime:
        """The localised datetime of the event start date.

        :rtype: datetime.datetime
        """
        return make_aware(
            dt.datetime.combine(self.date_from, dt.time(hour=0, minute=0, second=0)),
            self.tz,
        )

    @cached_property
    def datetime_to(self) -> dt.datetime:
        """The localised datetime of the event end date.

        :rtype: datetime.datetime
        """
        return make_aware(
            dt.datetime.combine(self.date_to, dt.time(hour=23, minute=59, second=59)),
            self.tz,
        )

    @cached_property
    def tz(self):
        return ZoneInfo(self.timezone)

    @cached_property
    def talks(self):
        """Returns a queryset of all.

        :class:`~eventyay.base.models.submission.Submission` object in the
        current released schedule.
        """
        from eventyay.base.models import Submission

        if self.current_schedule:
            return (
                self.submissions.filter(slots__in=self.current_schedule.scheduled_talks)
                .select_related('submission_type')
                .prefetch_related('speakers')
            )
        return Submission.objects.none()

    @cached_property
    def speakers(self):
        """Returns a queryset of all speakers (of type.

        :class:`~eventyay.base.models.user.User`) visible in the current
        released schedule.
        """
        from eventyay.base.models import User

        return User.objects.filter(submissions__in=self.talks).order_by('id').distinct()

    @cached_property
    def has_schedule_content(self):
        """Returns True if the current schedule has visible sessions or scheduled breaks.

        This checks whether the current schedule has any visible, scheduled talks
        or breaks (not just an empty published schedule).
        """
        if not self.current_schedule:
            return False
        if self.get_feature_flag('show_accepted_publicly') and not self.private_testmode_talks_enabled:
            from eventyay.base.models import SubmissionStates

            with scope(event=self):
                if self.submissions.filter(state__in=SubmissionStates.accepted_states).exists():
                    return True
        schedule = self.current_schedule
        if schedule.scheduled_talks.exists():
            return True
        return schedule.breaks.filter(start__isnull=False, is_visible=True).exists()

    @cached_property
    def submitters(self):
        """Returns a queryset of all :class:`~eventyay.base.models.user.User`
        objects who have submitted to this event.

        Ignores users who have deleted all of their submissions.
        """
        from eventyay.base.models import User

        return (
            User.objects.filter(submissions__in=self.submissions.all())
            .prefetch_related('submissions')
            .order_by('id')
            .distinct()
        )

    @cached_property
    def teams(self):
        """Returns all :class:`~eventyay.base.models.organizer.Team` objects
        that concern this event."""

        return self.organizer.teams.filter(
            models.Q(all_events=True) | models.Q(models.Q(all_events=False) & models.Q(limit_events=self))
        ).distinct()

    @cached_property
    def reviewers(self):
        from eventyay.base.models import User

        return User.objects.filter(
            teams__in=self.teams.filter(Q(is_reviewer=True) | Q(can_change_submissions=True))
        ).distinct()

    @cached_property
    def active_review_phase(self):
        if phase := self.review_phases.filter(is_active=True).first():
            return phase
        if not self.review_phases.all().exists():
            from eventyay.base.models import ReviewPhase

            cfp_deadline = self.cfp.deadline
            return ReviewPhase.objects.create(
                event=self,
                name=_('Review'),
                start=cfp_deadline,
                end=self.datetime_from - relativedelta(months=-3),
                is_active=bool(cfp_deadline),
                can_see_other_reviews='after_review',
                can_see_speaker_names=True,
            )

    @cached_property
    def cfp_flow(self):
        from eventyay.cfp.flow import CfPFlow

        return CfPFlow(self)

    def reorder_review_phases(self):
        """Reorder the review phases by start date."""
        # first, sort phases so that the ones with no start date come first
        phases = list(self.review_phases.all())
        placeholder = dt.datetime(1970, 1, 2, tzinfo=dt.UTC)
        phases.sort(key=lambda x: (x.start or placeholder, x.end or placeholder))
        for i, phase in enumerate(phases):
            if phase.position != i:
                phase.position = i
                phase.save(update_fields=['position'])

    def update_review_phase(self):
        """This method activates the next review phase if the current one is
        over.

        If no review phase is active and if there is a new one to
        activate.
        """
        _now = now()
        future_phases = self.review_phases.all()
        old_phase = self.active_review_phase
        if old_phase and old_phase.end and old_phase.end > _now:
            return old_phase
        self.reorder_review_phases()
        old_position = old_phase.position if old_phase else -1
        future_phases = future_phases.filter(position__gt=old_position)
        next_phase = future_phases.order_by('position').first()
        if not next_phase or not next_phase.start or next_phase.start > _now:
            return old_phase
        next_phase.activate()
        return next_phase

    update_review_phase.alters_data = True

    @transaction.atomic
    def release_schedule(self, name: str, user=None, notify_speakers: bool = False, comment: str = None):
        """Releases a new :class:`~eventyay.base.models.schedule.Schedule`
        by finalising the current WIP schedule.

        :param name: The new version name
        :param user: The :class:`~eventyay.base.models.user.User` executing the release
        :param notify_speakers: Generate emails for all speakers with changed slots.
        :param comment: Public comment for the release
        :type user: :class:`~eventyay.base.models.user.User`
        """
        with scope(event=self):
            type(self).objects.select_for_update(no_key=True).get(pk=self.pk)
            with suppress(AttributeError):
                del self.wip_schedule
            return self.wip_schedule.freeze(name=name, user=user, notify_speakers=notify_speakers, comment=comment)

    release_schedule.alters_data = True

    @cached_property
    def wip_schedule(self):
        """Returns the latest unreleased.

        :class:`~eventyay.base.models.schedule.Schedule`.

        :retval: :class:`~eventyay.base.models.schedule.Schedule`
        """
        try:
            schedule, _ = self.schedules.get_or_create(version__isnull=True)
        except MultipleObjectsReturned:
            # No idea how this happens – a race condition due to transaction weirdness?
            from eventyay.base.models import TalkSlot

            schedules = list(self.schedules.filter(version__isnull=True))
            schedule = schedules[0]
            # It's only ever been two so far, but while we're being resilient …
            for dupe in schedules[1:]:
                TalkSlot.objects.filter(schedule=dupe).delete()
                dupe.delete()
        return schedule

    @cached_property
    def current_schedule(self):
        if pk := getattr(self, '_current_schedule_pk', None):
            # The event middleware prefetches the current schedule
            return self.schedules.get(pk=pk)
        return self.schedules.order_by('-published').filter(published__isnull=False).first()

    def get_mail_template(self, role):
        from eventyay.base.models import MailTemplate
        from eventyay.mail.default_templates import get_default_template
        from i18nfield.strings import LazyI18nString

        try:
            with scope(event=self):
                template = self.mail_templates.get(role=role)
        except MailTemplate.DoesNotExist:
            default_subject, default_text = get_default_template(role)
            # Initialize with all event locales from the start
            subject_data = {}
            text_data = {}
            for locale in self.locales:
                if locale:
                    subject_data[locale] = str(default_subject.localize(locale))
                    text_data[locale] = str(default_text.localize(locale))
            
            subject = LazyI18nString(subject_data) if subject_data else default_subject
            text = LazyI18nString(text_data) if text_data else default_text
            
            with scope(event=self):
                template, __ = MailTemplate.objects.get_or_create(
                    event=self, role=role, defaults={'subject': subject, 'text': text}
                )
        return self._ensure_mail_template_locales(template, role)

    def _ensure_mail_template_locales(self, template, role):
        from eventyay.mail.default_templates import get_default_template

        if role is None:
            return template

        default_subject, default_text = get_default_template(role)
        
        # Pre-check: do we have all locales without needing a write?
        locales_to_check = set(locale for locale in self.locales if locale)
        all_locales_present = True
        
        for field_name, default_value in (('subject', default_subject), ('text', default_text)):
            current_value = getattr(template, field_name)
            if not (
                hasattr(current_value, 'data')
                and isinstance(current_value.data, dict)
                and hasattr(default_value, 'localize')
            ):
                continue
            
            if locales_to_check - set(current_value.data.keys()):
                all_locales_present = False
                break
        
        # Early return if all locales are already present
        if all_locales_present:
            return template
        
        # Only enter transaction if we need to backfill missing locales
        with scope(event=self), transaction.atomic():
            if template.pk:
                template = template.__class__.objects.select_for_update().get(pk=template.pk)

            changed_fields = []
            for field_name, default_value in (('subject', default_subject), ('text', default_text)):
                current_value = getattr(template, field_name)
                if not (
                    hasattr(current_value, 'data')
                    and isinstance(current_value.data, dict)
                    and hasattr(default_value, 'localize')
                ):
                    continue

                field_changed = False
                for locale in self.locales:
                    if locale and locale not in current_value.data:
                        current_value.data[locale] = str(default_value.localize(locale))
                        field_changed = True

                if field_changed:
                    changed_fields.append(field_name)

            if changed_fields:
                template.save(update_fields=changed_fields)
        return template

    def build_initial_data(self):
        from eventyay.base.models import CfP, MailTemplateRoles, Schedule
        from django_scopes import scope

        with scope(event=self):
            if not CfP.objects.filter(event=self).exists():
                CfP.objects.create(event=self, default_type=self._get_default_submission_type())

            if not self.schedules.filter(version__isnull=True).exists():
                Schedule.objects.create(event=self)

        for role, __ in MailTemplateRoles.choices:
            self.get_mail_template(role)

        with scope(event=self):
            if not self.review_phases.all().exists():
                from eventyay.base.models import ReviewPhase

                cfp_deadline = self.cfp.deadline
                rp = ReviewPhase.objects.create(
                    event=self,
                    name=_('Review'),
                    start=cfp_deadline,
                    end=self.datetime_from - relativedelta(months=-3),
                    is_active=bool(not cfp_deadline or cfp_deadline < now()),
                    position=0,
                )
                ReviewPhase.objects.create(
                    event=self,
                    name=_('Selection'),
                    start=rp.end,
                    is_active=False,
                    position=1,
                    can_review=False,
                    can_see_other_reviews='always',
                    can_change_submission_state=True,
                )

        with scope(event=self):
            if not self.score_categories.all().exists():
                from eventyay.base.models import ReviewScore, ReviewScoreCategory

                category = ReviewScoreCategory.objects.create(
                    event=self,
                    name=str(_('Score')),
                )
                ReviewScore.objects.create(
                    category=category,
                    value=0,
                    label=str(_('No')),
                )
                ReviewScore.objects.create(
                    category=category,
                    value=1,
                    label=str(_('Maybe')),
                )
                ReviewScore.objects.create(
                    category=category,
                    value=2,
                    label=str(_('Yes')),
                )

        self.save()

    build_initial_data.alters_data = True

    @cached_property
    def pending_mails(self) -> int:
        """The amount of currently unsent.

        :class:`~eventyay.base.models.mail.QueuedMail` objects.
        """
        return self.queued_mails.filter(
            sent__isnull=True, is_draft=False, is_system_notice=False
        ).count()


class EventExtraLink(OrderedModel, PretalxModel):
    event = models.ForeignKey(to='Event', on_delete=models.CASCADE, related_name='extra_links')
    label = I18nCharField(max_length=200, verbose_name=_('Link text'))
    url = models.URLField(verbose_name=_('Link URL'))
    role = models.CharField(
        max_length=6,
        choices=(('footer', 'Footer'), ('header', 'Header')),
        default='footer',
    )

    objects = ScopedManager(event='event')


class SubEvent(EventMixin, LoggedModel):
    """
    This model represents a date within an event series.

    :param event: The event this belongs to
    :type event: Event
    :param active: Whether to show the subevent
    :type active: bool
    :param is_public: Whether to show the subevent in lists
    :type is_public: bool
    :param name: This event's full title
    :type name: str
    :param date_from: The datetime this event starts
    :type date_from: datetime.datetime
    :param date_to: The datetime this event ends
    :type date_to: datetime.datetime
    :param presale_start: No tickets will be sold before this date.
    :type presale_start: datetime.datetime
    :param presale_end: No tickets will be sold after this date.
    :type presale_end: datetime.datetime
    :param location: venue
    :type location: str
    """

    _event_id = 'event_id'
    event = models.ForeignKey(Event, related_name='subevents', on_delete=models.PROTECT)
    active = models.BooleanField(
        default=False,
        verbose_name=_('Active'),
        help_text=_('Only with this checkbox enabled, this date is visible in the frontend to users.'),
    )
    is_public = models.BooleanField(
        default=True,
        verbose_name=_('Show in lists'),
        help_text=_('If selected, this event will show up publicly on the list of dates for your event.'),
    )
    name = I18nCharField(
        max_length=200,
        verbose_name=_('Name'),
    )
    date_from = models.DateTimeField(verbose_name=_('Event start time'))
    date_to = models.DateTimeField(verbose_name=_('Event end time'))
    date_admission = models.DateTimeField(null=True, blank=True, verbose_name=_('Admission time'))
    presale_end = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name=_('End of presale'),
        help_text=_(
            'Optional. No products will be sold after this date. If you do not set this value, the presale '
            'will end after the end date of your event.'
        ),
    )
    presale_start = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name=_('Start of presale'),
        help_text=_('Optional. No products will be sold before this date.'),
    )
    location = I18nTextField(
        null=True,
        blank=True,
        max_length=200,
        verbose_name=_('Location'),
    )
    geo_lat = models.FloatField(
        verbose_name=_('Latitude'),
        null=True,
        blank=True,
        validators=[
            MinValueValidator(-90),
            MaxValueValidator(90),
        ],
    )
    geo_lon = models.FloatField(
        verbose_name=_('Longitude'),
        null=True,
        blank=True,
        validators=[
            MinValueValidator(-180),
            MaxValueValidator(180),
        ],
    )
    frontpage_text = I18nTextField(null=True, blank=True, verbose_name=_('Frontpage text'))
    seating_plan = models.ForeignKey(
        'SeatingPlan',
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='subevents',
    )
    last_modified = models.DateTimeField(auto_now=True, db_index=True)

    products = models.ManyToManyField('Product', through='SubEventProduct')
    variations = models.ManyToManyField('ProductVariation', through='SubEventProductVariation')

    objects = ScopedManager(organizer='event__organizer')

    class Meta:
        verbose_name = _('Date in event series')
        verbose_name_plural = _('Dates in event series')
        ordering = ('date_from', 'name')

    def __str__(self):
        return '{} - {} {}'.format(
            self.name,
            self.get_date_range_display(),
            (date_format(self.date_from.astimezone(self.timezone), 'TIME_FORMAT') if self.settings.show_times else ''),
        ).strip()

    def _seats(self, ignore_voucher=None):
        from .seating import Seat

        qs_annotated = Seat.annotated(
            self.seats,
            self.event_id,
            self,
            ignore_voucher_id=ignore_voucher.pk if ignore_voucher else None,
            minimal_distance=self.settings.seating_minimal_distance,
            distance_only_within_row=self.settings.seating_distance_within_row,
        )
        return qs_annotated

    @cached_property
    def settings(self):
        return self.event.settings

    @cached_property
    def product_overrides(self):
        from .product import SubEventProduct

        return {si.product_id: si for si in SubEventProduct.objects.filter(subevent=self)}

    @cached_property
    def var_overrides(self):
        from .product import SubEventProductVariation

        return {si.variation_id: si for si in SubEventProductVariation.objects.filter(subevent=self)}

    @property
    def product_price_overrides(self):
        return {si.product_id: si.price for si in self.product_overrides.values() if si.price is not None}

    @property
    def var_price_overrides(self):
        return {si.variation_id: si.price for si in self.var_overrides.values() if si.price is not None}

    @property
    def meta_data(self):
        data = self.event.meta_data
        data.update({v.property.name: v.value for v in self.meta_values.select_related('property').all()})
        return data

    @property
    def currency(self):
        return self.event.currency

    def allow_delete(self):
        return not self.orderposition_set.exists()

    def delete(self, *args, **kwargs):
        clear_cache = kwargs.pop('clear_cache', False)
        super().delete(*args, **kwargs)
        if self.event and clear_cache:
            self.event.cache.clear()

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.__original_dates = (self.date_from, self.date_to)

    def save(self, *args, **kwargs):
        from .orders import Order

        clear_cache = kwargs.pop('clear_cache', False)
        if self.date_from and not self.date_to:
            self.date_to = self.date_from + timedelta(hours=24)

        super().save(*args, **kwargs)
        if self.event and clear_cache:
            self.event.cache.clear()

        if (self.date_from, self.date_to) != self.__original_dates:
            """
            This is required to guarantee a synchronization invariant of our scanning apps.
            Our syncing apps throw away order records of subevents more than X days ago, since
            they are not interesting for ticket scanning and pose a performance hazard. However,
            the app needs to know when a subevent is moved to a date in the future, since that
            might require it to re-download and re-store the orders.
            """
            Order.objects.filter(all_positions__subevent=self).update(last_modified=now())

    @staticmethod
    def clean_products(event, products):
        for product in products:
            if event != product.event:
                raise ValidationError(_('One or more products do not belong to this event.'))

    @staticmethod
    def clean_variations(event, variations):
        for variation in variations:
            if event != variation.product.event:
                raise ValidationError(_('One or more variations do not belong to this event.'))


@scopes_disabled()
def generate_invite_token():
    return get_random_string(length=32, allowed_chars=string.ascii_lowercase + string.digits)


class EventLock(models.Model):
    event = models.CharField(max_length=36, primary_key=True)
    date = models.DateTimeField(auto_now=True)
    token = models.UUIDField(default=uuid.uuid4)


class RequiredAction(models.Model):
    """
    Represents an action that is to be done by an admin. The admin will be
    displayed a list of actions to do.

    :param datetime: The timestamp of the required action
    :type datetime: datetime.datetime
    :param user: The user that performed the action
    :type user: User
    :param done: If this action has been completed or dismissed
    :type done: bool
    :param action_type: The type of action that has to be performed. This is
       used to look up the renderer used to describe the action in a human-
       readable way. This should be some namespaced value using dotted
       notation to avoid duplicates, e.g.
       ``"eventyay.plugins.banktransfer.incoming_transfer"``.
    :type action_type: str
    :param data: Arbitrary data that can be used by the log action renderer
    :type data: str
    """

    datetime = models.DateTimeField(auto_now_add=True, db_index=True)
    done = models.BooleanField(default=False)
    user = models.ForeignKey('User', null=True, blank=True, on_delete=models.PROTECT)
    event = models.ForeignKey('Event', null=True, blank=True, on_delete=models.CASCADE)
    action_type = models.CharField(max_length=255)
    data = models.TextField(default='{}')

    class Meta:
        ordering = ('datetime',)

    def display(self, request):
        from ..signals import requiredaction_display

        for receiver, response in requiredaction_display.send(self.event, action=self, request=request):
            if response:
                return response
        return self.action_type

    def save(self, *args, **kwargs):
        created = not self.pk
        super().save(*args, **kwargs)
        if created:
            from ..services.notifications import notify
            from .log import LogEntry

            logentry = LogEntry.objects.create(
                content_object=self,
                action_type='eventyay.event.action_required',
                event=self.event,
                visible=False,
            )
            notify.apply_async(args=(logentry.pk,))


class EventMetaProperty(LoggedModel):
    """
    An organizer account can have EventMetaProperty objects attached to define meta information fields
    for its events. This information can be re-used for example in ticket layouts.

    :param organizer: The organizer this property is defined for.
    :type organizer: Organizer
    :param name: Name
    :type name: Name of the property, used in various places
    :param default: Default value
    :type default: str
    """

    organizer = models.ForeignKey(Organizer, related_name='meta_properties', on_delete=models.CASCADE)
    name = models.CharField(
        max_length=50,
        db_index=True,
        help_text=_('Can not contain spaces or special characters except underscores'),
        validators=[
            RegexValidator(
                regex='^[a-zA-Z0-9_]+$',
                message=_('The property name may only contain letters, numbers and underscores.'),
            ),
        ],
        verbose_name=_('Name'),
    )
    default = models.TextField(blank=True, verbose_name=_('Default value'))
    protected = models.BooleanField(
        default=False,
        verbose_name=_('Can only be changed by organizer-level administrators'),
    )
    required = models.BooleanField(
        default=False,
        verbose_name=_('Required for events'),
        help_text=_(
            'If checked, an event can only be taken live if the property is set. In event series, its always '
            'optional to set a value for individual dates'
        ),
    )
    allowed_values = models.TextField(
        null=True,
        blank=True,
        verbose_name=_('Valid values'),
        help_text=_('If you keep this empty, any value is allowed. Otherwise, enter one possible value per line.'),
    )

    def full_clean(self, exclude=None, validate_unique=True):
        super().full_clean(exclude, validate_unique)
        if self.default and self.required:
            raise ValidationError(_('A property can either be required or have a default value, not both.'))
        if self.default and self.allowed_values and self.default not in self.allowed_values.splitlines():
            raise ValidationError(_('You cannot set a default value that is not a valid value.'))


class EventMetaValue(LoggedModel):
    """
    A meta-data value assigned to an event.

    :param event: The event this metadata is valid for
    :type event: Event
    :param property: The property this value belongs to
    :type property: EventMetaProperty
    :param value: The actual value
    :type value: str
    """

    event = models.ForeignKey('Event', on_delete=models.CASCADE, related_name='meta_values')
    property = models.ForeignKey('EventMetaProperty', on_delete=models.CASCADE, related_name='event_values')
    value = models.TextField()

    class Meta:
        unique_together = ('event', 'property')

    def delete(self, *args, **kwargs):
        super().delete(*args, **kwargs)
        if self.event:
            self.event.cache.clear()

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        if self.event:
            self.event.cache.clear()


class SubEventMetaValue(LoggedModel):
    """
    A meta-data value assigned to a sub-event.

    :param event: The event this metadata is valid for
    :type event: Event
    :param property: The property this value belongs to
    :type property: EventMetaProperty
    :param value: The actual value
    :type value: str
    """

    subevent = models.ForeignKey('SubEvent', on_delete=models.CASCADE, related_name='meta_values')
    property = models.ForeignKey('EventMetaProperty', on_delete=models.CASCADE, related_name='subevent_values')
    value = models.TextField()

    class Meta:
        unique_together = ('subevent', 'property')

    def delete(self, *args, **kwargs):
        super().delete(*args, **kwargs)
        if self.subevent:
            self.subevent.event.cache.clear()

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        if self.subevent:
            self.subevent.event.cache.clear()


class EventPlannedUsage(models.Model):
    event = models.ForeignKey('Event', on_delete=models.CASCADE, related_name='planned_usages')
    start = models.DateField()
    end = models.DateField()
    attendees = models.PositiveIntegerField()
    notes = models.TextField(blank=True)

    class Meta:
        ordering = ('start',)

    def as_ical(self):
        event = icalendar.Event()
        event['uid'] = f'{self.event.id}-{self.id}'
        event['dtstart'] = self.start
        event['dtend'] = self.start
        event['summary'] = str(self.event.name)
        event['description'] = self.notes
        event['url'] = self.event.domain
        return event


class EventView(models.Model):
    event = models.ForeignKey('Event', related_name='views', on_delete=models.CASCADE)
    start = models.DateTimeField(auto_now_add=True)
    end = models.DateTimeField(null=True, db_index=True)
    user = models.ForeignKey('User', related_name='event_views', on_delete=models.CASCADE)

    class Meta:
        indexes = [models.Index(fields=['start'])]


class AnonymizationFileDeletion(models.Model):
    event = models.ForeignKey(Event, on_delete=models.PROTECT)
    path = models.CharField(max_length=255)

    objects = ScopedManager(event='event')


class EventAnonymizationRun(models.Model):
    class Trigger(models.TextChoices):
        MANUAL = 'manual', _('Manual')
        AUTOMATIC = 'automatic', _('Automatic')

    class Status(models.TextChoices):
        RUNNING = 'running', _('Running')
        FAILED = 'failed', _('Failed')
        COMPLETED = 'completed', _('Completed')

    event = models.OneToOneField(Event, on_delete=models.CASCADE, related_name='ticketing_anonymization_run')
    trigger = models.CharField(max_length=12, choices=Trigger.choices)
    requested_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.RUNNING)
    counts = models.JSONField(default=dict)
    last_order_id = models.PositiveBigIntegerField(default=0)
    keep_trash = models.BooleanField(default=False)
    snapshot_path = models.CharField(max_length=100, blank=True)
    snapshot_key = models.CharField(max_length=44, blank=True, editable=False)
    snapshot_expires = models.DateTimeField(null=True, db_index=True)
    restored_at = models.DateTimeField(null=True)
    pending_file_deletions = models.JSONField(default=list)
    # The anonymization logic version applied to the event-level records of a completed run.
    records_version = models.PositiveSmallIntegerField(default=0)
    started = models.DateTimeField(auto_now_add=True)
    finished = models.DateTimeField(null=True)
    error = models.TextField(blank=True)

    objects = ScopedManager(event='event')


class EventAnonymizationSnapshotPart(models.Model):
    run = models.ForeignKey(EventAnonymizationRun, on_delete=models.CASCADE)
    # Zero identifies the event-level part. Other parts are identified by order PK.
    order_id = models.PositiveBigIntegerField()

    objects = ScopedManager(event='run__event')

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=('run', 'order_id'), name='base_unique_anonymization_snapshot_part'),
        ]


class EventDataRetention(models.Model):
    event = models.OneToOneField(Event, on_delete=models.CASCADE, related_name='data_retention')
    enabled = models.BooleanField(default=False)
    days = models.PositiveIntegerField(default=90)
    postponed_until = models.DateTimeField(null=True)
    postponed_days = models.PositiveIntegerField(default=0)
    warning_for = models.DateTimeField(null=True)
    final_warning_for = models.DateTimeField(null=True)
    completion_sent = models.DateTimeField(null=True)
    email_claimed_until = models.DateTimeField(null=True)
    keep_trash = models.BooleanField(default=False)

    objects = ScopedManager(event='event')
