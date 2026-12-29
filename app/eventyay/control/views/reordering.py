import json
from collections import Counter
from hashlib import sha256
from typing import TypedDict

from django.db import transaction
from django.db.models import QuerySet
from django.http import HttpRequest, HttpResponse, HttpResponseBadRequest, JsonResponse
from django.shortcuts import get_object_or_404
from django.utils.translation import gettext_lazy as _
from django.views.decorators.http import require_POST
from django_scopes import scope
from pydantic import BaseModel, ValidationError

from eventyay.control.permissions import event_permission_required


UNVERIFIED_ORDER_VERSION = 'unverified'


class OrderChange(BaseModel):
    previous: list[str]
    ids: list[str]


def read_order(request: HttpRequest) -> OrderChange | None:
    try:
        change = OrderChange.model_validate_json(request.body)
    except ValidationError:
        return None
    if not change.ids or len(set(change.ids)) != len(change.ids) or Counter(change.ids) != Counter(change.previous):
        return None
    return change


def reorder_positions(
    request: HttpRequest,
    queryset: QuerySet,
    *,
    paginated: bool = False,
    order_by: tuple[str, ...] = ('position', 'pk'),
) -> HttpResponse:
    change = read_order(request)
    if not change:
        return HttpResponseBadRequest('Invalid order.')

    # Lock by ID, then read positions after any earlier save holding those locks commits.
    locked_ids = set(queryset.order_by('pk').select_for_update().values_list('pk', flat=True))
    rows = list(queryset.only('pk', 'position').order_by(*order_by))
    if {row.pk for row in rows} != locked_ids:
        return HttpResponse(status=409)
    current = [str(row.pk) for row in rows]
    if change.previous[0] not in current:
        return HttpResponseBadRequest('Unknown item.')
    start = current.index(change.previous[0])
    end = start + len(change.previous)
    if (not paginated and len(current) != len(change.previous)) or current[start:end] != change.previous:
        return HttpResponse(status=409)

    by_id = {str(row.pk): row for row in rows}
    positions = [row.position for row in rows]
    # Old data can contain tied positions. Only resolve ties when an actual move is made.
    if len(set(positions)) != len(positions) and change.ids != change.previous:
        positions = range(len(rows))
    rows[start:end] = [by_id[pk] for pk in change.ids]
    changed = []
    for position, row in zip(positions, rows, strict=True):
        if row.position != position:
            row.position = position
            changed.append(row)
    if changed:
        queryset.bulk_update(changed, ['position'])
        # bulk_update skips the model save hooks that invalidate the public shop.
        transaction.on_commit(request.event.cache.clear)
    return HttpResponse(status=204)


@require_POST
@event_permission_required('can_change_items')
def products(request, organizer, event, category):
    with scope(event=request.event, organizer=request.organizer), transaction.atomic():
        queryset = request.event.products.filter(category_id=category or None)
        # Match the public shop's tie-breaker before assigning distinct positions.
        return reorder_positions(request, queryset, paginated=True, order_by=('position', 'name', 'pk'))


@require_POST
@event_permission_required('can_change_items')
def categories(request, organizer, event):
    with scope(event=request.event, organizer=request.organizer), transaction.atomic():
        return reorder_positions(request, request.event.categories.all(), paginated=True)


@require_POST
@event_permission_required('can_change_items')
def product_rows(request, organizer, event, product, kind):
    with scope(event=request.event, organizer=request.organizer), transaction.atomic():
        parent = get_object_or_404(request.event.products.select_for_update(), pk=product)
        rows = parent.variations if kind == 'variations' else parent.addons
        return reorder_positions(request, rows.all())


@require_POST
@event_permission_required('can_change_items')
def options(request, organizer, event, question):
    with scope(event=request.event, organizer=request.organizer), transaction.atomic():
        parent = get_object_or_404(request.event.questions.select_for_update(), pk=question)
        return reorder_positions(request, parent.options.all())


class TaxRuleLine(TypedDict, total=False):
    action: str
    address_type: str
    country: str
    invoice_text: str | dict[str, str] | None
    rate: str | None


def tax_lines(custom_rules: str | None) -> dict[str, TaxRuleLine]:
    # Conditions are JSON, with no primary keys. Identify saved values independently
    # of their position so stale editors cannot reorder someone else's new rules.
    lines = {}
    occurrences = Counter()
    for line in json.loads(custom_rules or '[]'):
        key = sha256(json.dumps(line, sort_keys=True).encode()).hexdigest()
        occurrences[key] += 1
        lines[f'{key}-{occurrences[key]}'] = line
    return lines


@require_POST
@event_permission_required('can_change_event_settings')
def tax_rules(request, organizer, event, rule):
    change = read_order(request)
    if not change:
        return HttpResponseBadRequest('Invalid order.')
    with scope(event=request.event, organizer=request.organizer), transaction.atomic():
        tax = get_object_or_404(request.event.tax_rules.select_for_update(), pk=rule)
        lines = tax_lines(tax.custom_rules)
        if change.previous != list(lines):
            return HttpResponse(status=409)
        tax.custom_rules = json.dumps([lines[key] for key in change.ids])
        tax.save(update_fields=['custom_rules'])
        tax.log_action('eventyay.event.taxrule.changed', user=request.user, data={'custom_rules': tax.custom_rules})
        transaction.on_commit(request.event.cache.clear)
    return JsonResponse({'ids': list(tax_lines(tax.custom_rules))})


def formset_order_snapshot(request, formset, saved_ids=None):
    if formset.is_bound:
        # A legacy submission has no snapshot to certify the order of its bound rows.
        return request.POST.get(f'{formset.prefix}-reorder-version', UNVERIFIED_ORDER_VERSION)
    return formset_order_version(formset, saved_ids)


def formset_order_version(formset, saved_ids=None):
    if saved_ids is None:
        saved_ids = formset.get_queryset().values_list('pk', flat=True)
    return ','.join(map(str, saved_ids))


def validate_formset_order(request, form, formset, saved_ids=None):
    previous = request.POST.get(f'{formset.prefix}-reorder-version')
    # Accept an initial submission from a page rendered before order versions existed.
    if previous == UNVERIFIED_ORDER_VERSION:
        form.add_error(None, _('The saved order could not be verified. Reload the page before saving.'))
    elif previous is None or previous == formset_order_version(formset, saved_ids):
        return True
    else:
        form.add_error(None, _('The order was changed in another tab. Reload the page before saving.'))
    return False
