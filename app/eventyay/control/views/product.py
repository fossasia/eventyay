import json
import logging
from collections import OrderedDict, namedtuple
from json.decoder import JSONDecodeError

from django.contrib import messages
from django.core.cache.backends.base import InvalidCacheBackendError
from django.core.exceptions import PermissionDenied
from django.core.files import File
from django.db import transaction
from django.db.models import Count, Exists, F, Max, OuterRef, Prefetch, Q
from django.forms.models import inlineformset_factory
from django.http import (
    Http404,
    HttpResponse,
    HttpResponseBadRequest,
    HttpResponseRedirect,
    JsonResponse,
)
from django.shortcuts import get_object_or_404, redirect
from django.urls import resolve, reverse
from django.utils.decorators import method_decorator
from django.utils.functional import cached_property
from django.utils.timezone import now
from django.utils.translation import gettext
from django.utils.translation import gettext_lazy as _
from django.views import View
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_POST
from django.views.generic import FormView, ListView
from django.views.generic.detail import DetailView, SingleObjectMixin
from django.views.generic.edit import CreateView, DeleteView, UpdateView
from django_countries.fields import Country
from django_scopes import scope
from redis.exceptions import RedisError

from eventyay.api.serializers.product import (
    ProductAddOnSerializer,
    ProductBundleSerializer,
    ProductVariationSerializer,
)
from eventyay.base.forms import I18nFormSet
from eventyay.base.models import (
    CartPosition,
    Order,
    Product,
    ProductCategory,
    ProductVariation,
    Question,
    QuestionAnswer,
    QuestionOption,
    Quota,
    Voucher,
)
from eventyay.base.models.event import SubEvent
from eventyay.base.models.product import ProductAddOn, ProductBundle, ProductMetaValue
from eventyay.base.services.quotas import QuotaAvailability
from eventyay.base.services.system_questions import (
    STATE_DO_NOT_ASK,
    SYSTEM_QUESTION_FIELDS,
    get_enabled_system_question_fields,
    get_system_question_base_states,
    get_system_question_product_overrides,
)
from eventyay.base.services.tickets import invalidate_cache
from eventyay.base.services.waitinglist import assign_automatically
from eventyay.base.signals import quota_availability
from eventyay.control.forms.event import OrderFormDefaultFieldSettingsForm, OrderFormSettingsForm
from eventyay.control.forms.product import (
    CategoryForm,
    DescriptionForm,
    ProductAddOnForm,
    ProductAddOnsFormSet,
    ProductBundleForm,
    ProductBundleFormSet,
    ProductCreateForm,
    ProductMetaValueForm,
    ProductUpdateForm,
    ProductVariationForm,
    ProductVariationsFormSet,
    QuestionForm,
    QuestionOptionForm,
    QuotaForm,
)
from eventyay.control.permissions import (
    EventPermissionRequiredMixin,
    event_permission_required,
)
from eventyay.control.views.event import EventSettingsFormView
from eventyay.control.signals import product_forms, product_formsets
from eventyay.helpers.models import modelcopy

from ...base.channels import get_all_sales_channels
from . import ChartContainingView, CreateView, PaginationMixin, UpdateView


logger = logging.getLogger(__name__)
MAX_DB_INT = 2**63 - 1


def clear_event_cache_safe(event) -> None:
    try:
        event.cache.clear()
    except (RedisError, OSError, TimeoutError, InvalidCacheBackendError):
        logger.exception('Failed to clear event cache after reordering for event %s', event.pk)


class OrderConflictError(Exception):
    """Raised when a reorder request is based on a stale item order."""


def parse_int_id(raw_id) -> int:
    if isinstance(raw_id, bool):
        raise ValueError('boolean is not a valid id')
    if isinstance(raw_id, int):
        item_id = raw_id
    elif isinstance(raw_id, str) and raw_id.isascii() and raw_id.isdigit():
        item_id = int(raw_id)
    else:
        raise ValueError('id must be an integer')
    if item_id < 0 or item_id > MAX_DB_INT:
        raise ValueError('id out of range')
    return item_id


def parse_reorder_ids(raw_ids) -> list[int]:
    if not isinstance(raw_ids, list) or not raw_ids:
        raise ValueError('ids must be a non-empty list')
    parsed: list[int] = []
    seen: set[int] = set()
    for raw_id in raw_ids:
        item_id = parse_int_id(raw_id)
        if item_id in seen:
            raise ValueError('duplicate id')
        seen.add(item_id)
        parsed.append(item_id)
    return parsed


def parse_optional_expected_ids(payload: dict) -> list[int] | None:
    if 'expected_ids' not in payload or payload['expected_ids'] is None:
        return None
    return parse_reorder_ids(payload['expected_ids'])


def validate_expected_order(ordered_objects, expected_ids: list[int] | None) -> bool:
    if expected_ids is None:
        return True
    expected_set = set(expected_ids)
    current_slice = [obj.pk for obj in ordered_objects if obj.pk in expected_set]
    if len(current_slice) != len(expected_ids) or current_slice != expected_ids:
        raise OrderConflictError('order changed since page load')
    return True


def compute_reordered_objects(ordered_objects, submitted_ids: list[int], expected_ids: list[int] | None = None):
    """Reorder only the submitted IDs within their existing slots, preserving other pages."""
    current = {obj.pk: obj for obj in ordered_objects}
    submitted_set = set(submitted_ids)
    if not submitted_set.issubset(current):
        return None
    if expected_ids is not None:
        if set(expected_ids) != submitted_set:
            raise OrderConflictError('expected_ids do not match submitted ids')
        validate_expected_order(ordered_objects, expected_ids)
    replacements = iter(submitted_ids)
    changed = []
    for index, pk in enumerate(current):
        obj = current[next(replacements)] if pk in submitted_set else current[pk]
        if obj.position != index:
            obj.position = index
            changed.append(obj)
    return changed


def parse_optional_int_id(payload: dict, key: str) -> int | None:
    if key not in payload or payload[key] in (None, ''):
        return None
    return parse_int_id(payload[key])


def compute_step_moved_objects(
    ordered_objects,
    move_id: int,
    direction: str,
    expected_ids: list[int] | None = None,
    expected_neighbor_id: int | None = None,
):
    """Move a single item one step across the full ordered list (including across page boundaries)."""
    ordered = list(ordered_objects)
    pks = [obj.pk for obj in ordered]
    if move_id not in pks:
        return None
    validate_expected_order(ordered, expected_ids)
    idx = pks.index(move_id)
    target_idx = idx - 1 if direction == 'prev' else idx + 1
    if expected_neighbor_id is not None:
        if not (0 <= target_idx < len(ordered)) or ordered[target_idx].pk != expected_neighbor_id:
            raise OrderConflictError('boundary neighbor changed since page load')
    if 0 <= target_idx < len(ordered):
        ordered[idx], ordered[target_idx] = ordered[target_idx], ordered[idx]
    changed = []
    for index, obj in enumerate(ordered):
        if obj.position != index:
            obj.position = index
            changed.append(obj)
    return changed


class ProductList(EventPermissionRequiredMixin, PaginationMixin, ListView):
    model = Product
    context_object_name = 'products'
    template_name = 'pretixcontrol/items/index.html'
    permission = 'can_change_items'
    allow_show_all = True

    def get_queryset(self):
        return (
            Product.objects.filter(event=self.request.event)
            .annotate(var_count=Count('variations'))
            .prefetch_related('category')
            .order_by('category__position', 'category', 'position', 'id')
        )

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx['sales_channels'] = get_all_sales_channels()
        products = list(ctx['products'])
        ctx['products'] = products
        if not products:
            return ctx

        visible_cat_ids = {p.category_id for p in products}
        non_null_cat_ids = [cid for cid in visible_cat_ids if cid is not None]
        cat_filter = Q()
        if non_null_cat_ids:
            cat_filter |= Q(category_id__in=non_null_cat_ids)
        if None in visible_cat_ids:
            cat_filter |= Q(category_id__isnull=True)

        page_obj = ctx.get('page_obj')
        prev_boundary = None
        next_boundary = None
        with scope(organizer=self.request.organizer, event=self.request.event):
            counts = dict(
                Product.objects.filter(event=self.request.event)
                .filter(cat_filter)
                .values('category_id')
                .annotate(c=Count('id'))
                .values_list('category_id', 'c')
            )
            if page_obj and (page_obj.has_previous() or page_obj.has_next()):
                qs = self.get_queryset().values_list('id', 'category_id')
                if page_obj.has_previous():
                    prev_idx = page_obj.start_index() - 2
                    if prev_idx >= 0:
                        prev_boundary = qs[prev_idx : prev_idx + 1].first()
                if page_obj.has_next():
                    next_idx = page_obj.end_index()
                    next_boundary = qs[next_idx : next_idx + 1].first()

        for product in products:
            product.category_total_count = counts.get(product.category_id, 0)
            product.category_prev_pk = None
            product.category_next_pk = None

        if prev_boundary and prev_boundary[1] == products[0].category_id:
            products[0].category_prev_pk = prev_boundary[0]
        if next_boundary and next_boundary[1] == products[-1].category_id:
            products[-1].category_next_pk = next_boundary[0]
        return ctx


@require_POST
@transaction.atomic
@event_permission_required('can_change_items')
def reorder_products(request, organizer, event):
    try:
        payload = json.loads(request.body.decode('utf-8'))
        if not isinstance(payload, dict):
            raise ValueError('expected JSON object')
        expected_ids = parse_optional_expected_ids(payload)
        expected_neighbor_id = parse_optional_int_id(payload, 'expected_neighbor_id')
        is_step_move = 'move_id' in payload
        if is_step_move:
            move_id = parse_int_id(payload['move_id'])
            direction = payload.get('direction')
            if direction not in ('prev', 'next'):
                raise ValueError('direction must be prev or next')
            submitted_ids = [move_id]
        else:
            if 'ids' not in payload:
                raise ValueError('expected JSON object with ids')
            move_id = None
            direction = None
            submitted_ids = parse_reorder_ids(payload['ids'])

        has_category_param = 'category' in payload
        requested_category_id = None
        if has_category_param:
            raw_category = payload['category']
            if raw_category in (None, ''):
                requested_category_id = None
            else:
                requested_category_id = parse_int_id(raw_category)
    except (JSONDecodeError, UnicodeDecodeError, TypeError, ValueError):
        return JsonResponse({'error': _('Invalid product order payload.')}, status=400)

    with scope(organizer=request.organizer, event=request.event):
        submitted_rows = list(
            request.event.products.filter(pk__in=submitted_ids).values_list('pk', 'category_id')
        )
        if len(submitted_rows) != len(submitted_ids):
            return JsonResponse({'error': _('Some of the provided product IDs are invalid.')}, status=400)

        category_ids = {category_id for _, category_id in submitted_rows}
        if len(category_ids) != 1:
            return JsonResponse(
                {'error': _('Products can only be reordered within the same category.')},
                status=400,
            )
        category_id = next(iter(category_ids))
        if has_category_param and category_id != requested_category_id:
            return JsonResponse(
                {'error': _('Products can only be reordered within the same category.')},
                status=400,
            )

        category_products = sorted(
            request.event.products.filter(category_id=category_id)
            .select_for_update()
            .order_by('pk'),
            key=lambda obj: (obj.position, obj.pk),
        )
        try:
            if is_step_move:
                changed = compute_step_moved_objects(
                    category_products,
                    move_id,
                    direction,
                    expected_ids=expected_ids,
                    expected_neighbor_id=expected_neighbor_id,
                )
            else:
                changed = compute_reordered_objects(category_products, submitted_ids, expected_ids=expected_ids)
        except OrderConflictError:
            return JsonResponse(
                {'error': _('The order has changed since this page was loaded. Please reload and try again.')},
                status=409,
            )
        if changed is None:
            return JsonResponse({'error': _('Some of the provided product IDs are invalid.')}, status=400)
        if changed:
            Product.objects.bulk_update(changed, ['position'])
            event_obj = request.event
            transaction.on_commit(lambda: clear_event_cache_safe(event_obj))
    return JsonResponse({'ok': True})


class CategoryDelete(EventPermissionRequiredMixin, DeleteView):
    model = ProductCategory
    template_name = 'pretixcontrol/items/category_delete.html'
    permission = 'can_change_items'
    context_object_name = 'category'

    def get_object(self, queryset=None) -> ProductCategory:
        try:
            return self.request.event.categories.get(id=self.kwargs['category'])
        except ProductCategory.DoesNotExist:
            raise Http404(_('The requested product category does not exist.'))

    @transaction.atomic
    def form_valid(self, form):
        self.object = self.get_object()
        for product in self.object.products.all():
            product.category = None
            product.save()
        success_url = self.get_success_url()
        self.object.log_action('eventyay.event.category.deleted', user=self.request.user)
        self.object.delete()
        messages.success(self.request, _('The selected category has been deleted.'))
        return HttpResponseRedirect(success_url)

    def get_success_url(self) -> str:
        return reverse(
            'control:event.products.categories',
            kwargs={
                'organizer': self.request.event.organizer.slug,
                'event': self.request.event.slug,
            },
        )


class CategoryUpdate(EventPermissionRequiredMixin, UpdateView):
    model = ProductCategory
    form_class = CategoryForm
    template_name = 'pretixcontrol/items/category.html'
    permission = 'can_change_items'
    context_object_name = 'category'

    def get_object(self, queryset=None) -> ProductCategory:
        url = resolve(self.request.path_info)
        try:
            return self.request.event.categories.get(id=url.kwargs['category'])
        except ProductCategory.DoesNotExist:
            raise Http404(_('The requested product category does not exist.'))

    @transaction.atomic
    def form_valid(self, form):
        with scope(organizer=self.request.organizer, event=self.request.event):
            locked_position = (
                self.request.event.categories.order_by()
                .select_for_update(of=('self',))
                .filter(pk=form.instance.pk)
                .values_list('position', flat=True)
                .first()
            )
        if locked_position is not None:
            form.instance.position = locked_position
        messages.success(self.request, _('Your changes have been saved.'))
        if form.has_changed():
            self.object.log_action(
                'eventyay.event.category.changed',
                user=self.request.user,
                data={k: form.cleaned_data.get(k) for k in form.changed_data},
            )
        return super().form_valid(form)

    def get_success_url(self) -> str:
        return reverse(
            'control:event.products.categories',
            kwargs={
                'organizer': self.request.event.organizer.slug,
                'event': self.request.event.slug,
            },
        )

    def form_invalid(self, form):
        messages.error(self.request, _('We could not save your changes. See below for details.'))
        return super().form_invalid(form)


class CategoryCreate(EventPermissionRequiredMixin, CreateView):
    model = ProductCategory
    form_class = CategoryForm
    template_name = 'pretixcontrol/items/category.html'
    permission = 'can_change_items'
    context_object_name = 'category'

    def get_success_url(self) -> str:
        return reverse(
            'control:event.products.categories',
            kwargs={
                'organizer': self.request.event.organizer.slug,
                'event': self.request.event.slug,
            },
        )

    @cached_property
    def copy_from(self):
        if self.request.GET.get('copy_from') and not getattr(self, 'object', None):
            try:
                return self.request.event.categories.get(pk=self.request.GET.get('copy_from'))
            except ProductCategory.DoesNotExist:
                pass

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()

        if self.copy_from:
            i = modelcopy(self.copy_from)
            i.pk = None
            kwargs['instance'] = i
        else:
            kwargs['instance'] = ProductCategory(event=self.request.event)
        return kwargs

    @transaction.atomic
    def form_valid(self, form):
        form.instance.event = self.request.event
        messages.success(self.request, _('The new category has been created.'))
        ret = super().form_valid(form)
        form.instance.log_action(
            'eventyay.event.category.added',
            data=dict(form.cleaned_data),
            user=self.request.user,
        )
        return ret

    def form_invalid(self, form):
        messages.error(self.request, _('We could not save your changes. See below for details.'))
        return super().form_invalid(form)


class CategoryList(EventPermissionRequiredMixin, PaginationMixin, ListView):
    model = ProductCategory
    context_object_name = 'categories'
    template_name = 'pretixcontrol/items/categories.html'
    permission = 'can_change_items'
    allow_show_all = True

    def get_queryset(self):
        return self.request.event.categories.all()

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        page_obj = ctx.get('page_obj')
        ctx['total_categories'] = page_obj.paginator.count if page_obj else len(ctx['categories'])
        ctx['has_prev_categories'] = bool(page_obj and page_obj.has_previous())
        ctx['has_next_categories'] = bool(page_obj and page_obj.has_next())
        ctx['prev_category_pk'] = None
        ctx['next_category_pk'] = None
        if page_obj and (ctx['has_prev_categories'] or ctx['has_next_categories']):
            with scope(organizer=self.request.organizer, event=self.request.event):
                qs = self.get_queryset().values_list('id', flat=True)
                if ctx['has_prev_categories']:
                    prev_idx = page_obj.start_index() - 2
                    if prev_idx >= 0:
                        ctx['prev_category_pk'] = qs[prev_idx : prev_idx + 1].first()
                if ctx['has_next_categories']:
                    next_idx = page_obj.end_index()
                    ctx['next_category_pk'] = qs[next_idx : next_idx + 1].first()
        return ctx


@require_POST
@transaction.atomic
@event_permission_required('can_change_items')
def reorder_categories(request, organizer, event):
    try:
        payload = json.loads(request.body.decode('utf-8'))
        if not isinstance(payload, dict):
            raise ValueError('expected JSON object')
        expected_ids = parse_optional_expected_ids(payload)
        expected_neighbor_id = parse_optional_int_id(payload, 'expected_neighbor_id')
        is_step_move = 'move_id' in payload
        if is_step_move:
            move_id = parse_int_id(payload['move_id'])
            direction = payload.get('direction')
            if direction not in ('prev', 'next'):
                raise ValueError('direction must be prev or next')
            submitted_ids = [move_id]
        else:
            if 'ids' not in payload:
                raise ValueError('expected JSON object with ids')
            move_id = None
            direction = None
            submitted_ids = parse_reorder_ids(payload['ids'])
    except (JSONDecodeError, UnicodeDecodeError, TypeError, ValueError):
        return JsonResponse({'error': _('Invalid category order payload.')}, status=400)

    with scope(organizer=request.organizer, event=request.event):
        categories = sorted(
            request.event.categories.select_for_update().order_by('pk'),
            key=lambda obj: (obj.position, obj.pk),
        )
        try:
            if is_step_move:
                changed = compute_step_moved_objects(
                    categories,
                    move_id,
                    direction,
                    expected_ids=expected_ids,
                    expected_neighbor_id=expected_neighbor_id,
                )
            else:
                changed = compute_reordered_objects(categories, submitted_ids, expected_ids=expected_ids)
        except OrderConflictError:
            return JsonResponse(
                {'error': _('The order has changed since this page was loaded. Please reload and try again.')},
                status=409,
            )
        if changed is None:
            return JsonResponse({'error': _('Some of the provided category IDs are invalid.')}, status=400)
        if changed:
            ProductCategory.objects.bulk_update(changed, ['position'])
            event_obj = request.event
            transaction.on_commit(lambda: clear_event_cache_safe(event_obj))
    return JsonResponse({'ok': True})


class QuestionList(EventPermissionRequiredMixin, View):
    """
    Redirects to Order Forms page where custom fields are now integrated.
    This view is kept for backward compatibility with any external links.
    """

    permission = 'can_change_items'

    def get(self, request, *args, **kwargs):
        # Redirect to the Order Forms page where custom fields are now managed
        return HttpResponseRedirect(
            reverse(
                'control:event.products.orderforms',
                kwargs={
                    'organizer': request.event.organizer.slug,
                    'event': request.event.slug,
                },
            )
        )


@transaction.atomic
@event_permission_required('can_change_items')
def reorder_questions(request, organizer, event):
    try:
        ids = json.loads(request.body.decode('utf-8'))['ids']
    except (JSONDecodeError, KeyError, ValueError):
        return HttpResponseBadRequest('expected JSON: {ids:[]}')

    digit_ids = [i for i in ids if i.isdigit()]
    input_questions = request.event.questions.none()
    if digit_ids:
        input_questions = request.event.questions.filter(id__in=digit_ids)

        if input_questions.count() != len(digit_ids):
            raise Http404(_('Some of the provided question ids are invalid.'))

        if input_questions.count() != request.event.questions.count():
            raise Http404(_('Not all questions have been selected.'))

    for q in input_questions:
        pos = ids.index(str(q.pk))
        if pos != q.position:  # Save unneccessary UPDATE queries
            q.position = pos
            q.save(update_fields=['position'])

    system_question_order = {}
    for s in (
        'attendee_name_parts',
        'attendee_email',
        'company',
        'job_title',
        'street',
        'zipcode',
        'city',
        'country',
        'order_email',
        'order_phone',
        'name_address',
    ):
        if s in ids:
            system_question_order[s] = ids.index(s)
        else:
            system_question_order[s] = -1
    request.event.settings.system_question_order = system_question_order

    return HttpResponse()


class QuestionDelete(EventPermissionRequiredMixin, DeleteView):
    model = Question
    template_name = 'pretixcontrol/items/question_delete.html'
    permission = 'can_change_items'
    context_object_name = 'question'

    def get_object(self, queryset=None) -> Question:
        try:
            return self.request.event.questions.get(id=self.kwargs['question'])
        except Question.DoesNotExist:
            raise Http404(_('The requested question does not exist.'))

    def get_context_data(self, *args, **kwargs) -> dict:
        context = super().get_context_data(*args, **kwargs)
        context['dependent'] = list(self.get_object().products.all())
        return context

    @transaction.atomic
    def form_valid(self, form):
        self.object = self.get_object()
        success_url = self.get_success_url()
        self.object.log_action(action='eventyay.event.question.deleted', user=self.request.user)
        self.object.delete()
        messages.success(self.request, _('The selected question has been deleted.'))
        return HttpResponseRedirect(success_url)

    def get_success_url(self) -> str:
        return reverse(
            'control:event.products.orderforms',
            kwargs={
                'organizer': self.request.event.organizer.slug,
                'event': self.request.event.slug,
            },
        )


class DescriptionDelete(QuestionDelete):
    template_name = 'pretixcontrol/items/desciption_delete.html'


@method_decorator(ensure_csrf_cookie, name='dispatch')
class QuestionToggle(EventPermissionRequiredMixin, View):
    """Toggle question field states via AJAX POST."""

    permission = 'can_change_items'

    def get_object(self) -> Question:
        return get_object_or_404(Question, event=self.request.event, pk=self.kwargs.get('question'))

    @transaction.atomic
    def post(self, request, *args, **kwargs):
        question = self.get_object()

        try:
            data = json.loads(request.body.decode())
        except json.JSONDecodeError as e:
            logger.warning('Invalid JSON in QuestionToggle request: %s', e)
            return JsonResponse({'error': 'Invalid JSON'}, status=400)

        field = data.get('field')
        value = data.get('value')

        # Validate that the field name is present
        if field is None:
            return JsonResponse({'error': 'Missing field parameter'}, status=400)

        if field == 'required':
            # Validate presence and type for boolean fields
            if value is None or not isinstance(value, bool):
                logger.warning(
                    'Invalid value for question %s field %s: expected bool, got %s',
                    question.pk,
                    field,
                    type(value).__name__ if value is not None else 'None',
                )
                return JsonResponse(
                    {
                        'error': 'Value must be a boolean for required field',
                        'received': type(value).__name__ if value is not None else 'None',
                    },
                    status=400,
                )
            question.required = value
            question.save(update_fields=['required'])
            question.log_action('eventyay.event.question.changed', user=self.request.user, data={'required': value})
        elif field == 'active':
            # Validate presence and type for boolean fields
            if value is None or not isinstance(value, bool):
                logger.warning(
                    'Invalid value for question %s field %s: expected bool, got %s',
                    question.pk,
                    field,
                    type(value).__name__ if value is not None else 'None',
                )
                return JsonResponse(
                    {
                        'error': 'Value must be a boolean for active field',
                        'received': type(value).__name__ if value is not None else 'None',
                    },
                    status=400,
                )
            question.active = value
            question.save(update_fields=['active'])
            question.log_action('eventyay.event.question.changed', user=self.request.user, data={'active': value})
        else:
            return JsonResponse({'error': f'Invalid field: {field}'}, status=400)

        return JsonResponse({'success': True, 'field': field, 'value': getattr(question, field)})


class QuestionMixin:
    @cached_property
    def formset(self):
        formsetclass = inlineformset_factory(
            Question,
            QuestionOption,
            form=QuestionOptionForm,
            formset=I18nFormSet,
            can_order=True,
            can_delete=True,
            extra=0,
        )
        return formsetclass(
            self.request.POST if self.request.method == 'POST' else None,
            queryset=(
                QuestionOption.objects.filter(question=self.object) if self.object else QuestionOption.objects.none()
            ),
            event=self.request.event,
        )

    def save_formset(self, obj):
        if self.formset.is_valid():
            for form in self.formset.initial_forms:
                if form in self.formset.deleted_forms:
                    if not form.instance.pk:
                        continue
                    obj.log_action(
                        'eventyay.event.question.option.deleted',
                        user=self.request.user,
                        data={'id': form.instance.pk},
                    )
                    form.instance.delete()
                    form.instance.pk = None

            forms = [
                f
                for f in self.formset.ordered_forms
                if f not in self.formset.deleted_forms and (f.instance.pk or f.has_changed())
            ] + [
                ef
                for ef in self.formset.extra_forms
                if ef.has_changed()
                and ef not in self.formset.ordered_forms
                and ef not in self.formset.deleted_forms
            ]
            for i, form in enumerate(forms):
                form.instance.position = i
                form.instance.question = obj
                created = not form.instance.pk
                form.save()
                if form.has_changed():
                    change_data = {k: form.cleaned_data.get(k) for k in form.changed_data}
                    change_data['id'] = form.instance.pk
                    obj.log_action(
                        'eventyay.event.question.option.added' if created else 'eventyay.event.question.option.changed',
                        user=self.request.user,
                        data=change_data,
                    )

            return True
        return False

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx['formset'] = self.formset
        return ctx


class QuestionView(EventPermissionRequiredMixin, QuestionMixin, ChartContainingView, DetailView):
    model = Question
    template_name = 'pretixcontrol/items/question.html'
    permission = 'can_change_items'
    template_name_field = 'question'

    def get_answer_statistics(self):
        qs = QuestionAnswer.objects.filter(
            question=self.object,
            orderposition__isnull=False,
            orderposition__order__event=self.request.event,
        )
        s = self.request.GET.get('status', 'np')
        if s != '':
            if s == 'o':
                qs = qs.filter(
                    orderposition__order__status=Order.STATUS_PENDING,
                    orderposition__order__expires__lt=now().replace(hour=0, minute=0, second=0),
                )
            elif s == 'np':
                qs = qs.filter(
                    orderposition__order__status__in=[
                        Order.STATUS_PENDING,
                        Order.STATUS_PAID,
                    ]
                )
            elif s == 'ne':
                qs = qs.filter(
                    orderposition__order__status__in=[
                        Order.STATUS_PENDING,
                        Order.STATUS_EXPIRED,
                    ]
                )
            else:
                qs = qs.filter(orderposition__order__status=s)

        if s not in (Order.STATUS_CANCELED, ''):
            qs = qs.filter(orderposition__canceled=False)
        if self.request.GET.get('product', '') != '':
            i = self.request.GET.get('product', '')
            qs = qs.filter(orderposition__product_id__in=(i,))

        if self.object.type == Question.TYPE_FILE:
            qs = [
                {
                    'answer': gettext('File uploaded'),
                    'count': qs.filter(file__isnull=False).count(),
                }
            ]
        elif self.object.type in Question.OPTION_TYPES:
            custom_answers = (
                qs.exclude(other_answer='')
                .order_by()
                .values('other_answer')
                .annotate(count=Count('id'))
            )
            option_answers = (
                qs.exclude(options__isnull=True, other_answer__gt='')
                .order_by('options')
                .values('options', 'options__answer')
                .annotate(count=Count('id'))
                .order_by('-count')
            )
            for a in option_answers:
                a['alink'] = a['options']
                a['answer'] = str(a['options__answer'])
                del a['options__answer']
            qs = sorted(
                [*option_answers, *(dict(a, answer=a['other_answer']) for a in custom_answers)],
                key=lambda answer: -answer['count'],
            )
        elif self.object.type in (
            Question.TYPE_TIME,
            Question.TYPE_DATE,
            Question.TYPE_DATETIME,
        ):
            qs = qs.order_by('answer')
            model_cache = {a.answer: a for a in qs}
            qs = qs.values('answer').annotate(count=Count('id')).order_by('answer')
            for a in qs:
                a['alink'] = a['answer']
                a['answer'] = str(model_cache[a['answer']])
        else:
            qs = qs.order_by('answer').values('answer').annotate(count=Count('id')).order_by('-count')

            if self.object.type == Question.TYPE_BOOLEAN:
                for a in qs:
                    a['alink'] = a['answer']
                    a['answer_bool'] = a['answer'] == 'True'
                    a['answer'] = gettext('Yes') if a['answer'] == 'True' else gettext('No')
            elif self.object.type == Question.TYPE_COUNTRYCODE:
                for a in qs:
                    a['alink'] = a['answer']
                    a['answer'] = Country(a['answer']).name or a['answer']

        r = list(qs)
        total = sum(a['count'] for a in r)
        for a in r:
            a['percentage'] = (a['count'] / total * 100.0) if total else 0
        return r

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data()
        ctx['products'] = self.object.products.all()
        stats = self.get_answer_statistics()
        ctx['stats'] = stats
        ctx['stats_json'] = json.dumps(stats)
        return ctx

    def get_object(self, queryset=None) -> Question:
        try:
            return self.request.event.questions.get(id=self.kwargs['question'])
        except Question.DoesNotExist:
            raise Http404(_('The requested question does not exist.'))

    def get_success_url(self) -> str:
        return reverse(
            'control:event.products.orderforms',
            kwargs={
                'organizer': self.request.event.organizer.slug,
                'event': self.request.event.slug,
            },
        )


class QuestionUpdate(EventPermissionRequiredMixin, QuestionMixin, UpdateView):
    model = Question
    form_class = QuestionForm
    template_name = 'pretixcontrol/items/question_edit.html'
    permission = 'can_change_items'
    context_object_name = 'question'

    def get_object(self, queryset=None) -> Question:
        try:
            return self.request.event.questions.get(id=self.kwargs['question'])
        except Question.DoesNotExist:
            raise Http404(_('The requested question does not exist.'))

    @transaction.atomic
    def form_valid(self, form):
        if form.cleaned_data.get('type') in Question.OPTION_TYPES:
            if not self.save_formset(self.get_object()):
                return self.get(self.request, *self.args, **self.kwargs)

        if form.has_changed():
            self.object.log_action(
                'eventyay.event.question.changed',
                user=self.request.user,
                data={k: form.cleaned_data.get(k) for k in form.changed_data},
            )
        messages.success(self.request, _('Your changes have been saved.'))
        return super().form_valid(form)

    def get_success_url(self) -> str:
        return reverse(
            'control:event.products.orderforms',
            kwargs={
                'organizer': self.request.event.organizer.slug,
                'event': self.request.event.slug,
            },
        )

    def form_invalid(self, form):
        messages.error(self.request, _('We could not save your changes. See below for details.'))
        return super().form_invalid(form)


class DescriptionUpdate(QuestionUpdate):
    form_class = DescriptionForm
    template_name = 'pretixcontrol/items/description_edit.html'


class QuestionCreate(EventPermissionRequiredMixin, QuestionMixin, CreateView):
    model = Question
    form_class = QuestionForm
    template_name = 'pretixcontrol/items/question_edit.html'
    permission = 'can_change_items'
    context_object_name = 'question'

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs['instance'] = Question(event=self.request.event)
        return kwargs

    def get_success_url(self) -> str:
        return reverse(
            'control:event.products.orderforms',
            kwargs={
                'organizer': self.request.event.organizer.slug,
                'event': self.request.event.slug,
            },
        )

    def get_object(self, **kwargs):
        return None

    def form_invalid(self, form):
        messages.error(self.request, _('We could not save your changes. See below for details.'))
        return super().form_invalid(form)

    @transaction.atomic
    def form_valid(self, form):
        if form.cleaned_data.get('type') in Question.OPTION_TYPES:
            if not self.formset.is_valid():
                return self.get(self.request, *self.args, **self.kwargs)

        system_question_order = self.request.event.settings.system_question_order or {}
        max_system = max(system_question_order.values(), default=-1)
        max_question = self.request.event.questions.aggregate(Max('position'))['position__max'] or -1
        form.instance.position = max(max_system, max_question) + 1

        messages.success(self.request, _('The new question has been created.'))
        ret = super().form_valid(form)
        form.instance.log_action(
            'eventyay.event.question.added',
            user=self.request.user,
            data=dict(form.cleaned_data),
        )

        if form.cleaned_data.get('type') in Question.OPTION_TYPES:
            self.save_formset(form.instance)

        return ret


class DescriptionCreate(QuestionCreate):
    form_class = DescriptionForm
    template_name = 'pretixcontrol/items/description_edit.html'


@event_permission_required('can_view_items')
def question_options_ajax(request, organizer, event, question):
    try:
        question_obj = request.event.questions.get(id=question)

        if question_obj.type == Question.TYPE_BOOLEAN:
            options = [{'identifier': 'True', 'answer': str(_('Yes'))}, {'identifier': 'False', 'answer': str(_('No'))}]
        else:
            options = []
            for option in question_obj.options.all():
                options.append({'identifier': option.identifier, 'answer': str(option.answer)})

        return JsonResponse({'type': question_obj.type, 'options': options})
    except Question.DoesNotExist:
        return JsonResponse({'error': 'Question not found'}, status=404)


class QuotaList(EventPermissionRequiredMixin, PaginationMixin, ListView):
    model = Quota
    context_object_name = 'quotas'
    template_name = 'pretixcontrol/items/quotas.html'
    permission = 'can_change_items'

    def get_queryset(self):
        qs = self.request.event.quotas.prefetch_related(
            Prefetch(
                'products',
                queryset=Product.objects.annotate(
                    has_variations=Exists(ProductVariation.objects.filter(product=OuterRef('pk')))
                ),
                to_attr='cached_products',
            ),
            'variations',
            'variations__product',
            Prefetch('subevent', queryset=self.request.event.subevents.all()),
        )
        if self.request.GET.get('subevent', '') != '':
            s = self.request.GET.get('subevent', '')
            qs = qs.filter(subevent_id=s)

        valid_orders = {
            '-date': ('-subevent__date_from', 'name'),
            'date': ('subevent__date_from', '-name'),
            'size': ('size', 'name'),
            '-size': ('-size', '-name'),
            'name': ('name',),
            '-name': ('-name',),
        }

        if self.request.GET.get('ordering', '-date') in valid_orders:
            qs = qs.order_by(*valid_orders[self.request.GET.get('ordering', '-date')])

        return qs

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data()

        qa = QuotaAvailability()
        qa.queue(*ctx['quotas'])
        qa.compute()
        for quota in ctx['quotas']:
            quota.cached_avail = qa.results[quota]

        return ctx


class QuotaCreate(EventPermissionRequiredMixin, CreateView):
    model = Quota
    form_class = QuotaForm
    template_name = 'pretixcontrol/items/quota_edit.html'
    permission = 'can_change_items'
    context_object_name = 'quota'

    def get_success_url(self) -> str:
        return reverse(
            'control:event.products.quotas',
            kwargs={
                'organizer': self.request.event.organizer.slug,
                'event': self.request.event.slug,
            },
        )

    @transaction.atomic
    def form_valid(self, form):
        form.instance.event = self.request.event
        messages.success(self.request, _('The new quota has been created.'))
        ret = super().form_valid(form)
        form.instance.log_action(
            'eventyay.event.quota.added',
            user=self.request.user,
            data=dict(form.cleaned_data),
        )
        return ret

    @cached_property
    def copy_from(self):
        if self.request.GET.get('copy_from') and not getattr(self, 'object', None):
            try:
                return self.request.event.quotas.get(pk=self.request.GET.get('copy_from'))
            except Quota.DoesNotExist:
                pass

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()

        if self.copy_from:
            i = modelcopy(self.copy_from)
            i.pk = None
            kwargs['instance'] = i
            kwargs.setdefault('initial', {})
            kwargs['initial']['productvars'] = [str(i.pk) for i in self.copy_from.products.all()] + [
                f'{v.product_id}-{v.pk}' for v in self.copy_from.variations.all()
            ]
        else:
            kwargs['instance'] = Quota(event=self.request.event)
        return kwargs

    def form_invalid(self, form):
        messages.error(self.request, _('We could not save your changes. See below for details.'))
        return super().form_invalid(form)


class QuotaView(EventPermissionRequiredMixin, ChartContainingView, DetailView):
    model = Quota
    template_name = 'pretixcontrol/items/quota.html'
    context_object_name = 'quota'
    permission = 'can_change_items'

    def get_context_data(self, *args, **kwargs):
        ctx = super().get_context_data()

        qa = QuotaAvailability(full_results=True)
        qa.queue(self.object)
        qa.compute()
        ctx['avail'] = qa.results[self.object]

        data = [
            {
                'label': gettext('Paid orders'),
                'value': qa.count_paid_orders[self.object],
                'sum': True,
            },
            {
                'label': gettext('Pending orders'),
                'value': qa.count_pending_orders[self.object],
                'sum': True,
            },
        ]
        if self.object.release_after_exit:
            data.append(
                {
                    'label': gettext('Exit scans'),
                    'value': -1 * qa.count_exited_orders[self.object],
                    'sum': True,
                }
            )

        data += [
            {
                'label': gettext('Vouchers and waiting list reservations'),
                'value': qa.count_vouchers[self.object],
                'sum': True,
            },
            {
                'label': gettext("Current user's carts"),
                'value': qa.count_cart[self.object],
                'sum': True,
            },
        ]

        sum_values = sum([d['value'] for d in data if d['sum']])
        s = self.object.size - sum_values if self.object.size is not None else gettext('Infinite')

        data.append(
            {
                'label': gettext('Available quota'),
                'value': s,
                'sum': False,
                'strong': True,
            }
        )
        data.append(
            {
                'label': gettext('Waiting list (pending)'),
                'value': qa.count_waitinglist[self.object],
                'sum': False,
            }
        )

        if self.object.size is not None:
            data.append(
                {
                    'label': gettext('Currently for sale'),
                    'value': ctx['avail'][1],
                    'sum': False,
                    'strong': True,
                }
            )

        for d in data:
            if isinstance(d.get('value', 0), int) and d.get('value', 0) < 0:
                d['value_abs'] = abs(d['value'])
        ctx['quota_chart_data'] = json.dumps([r for r in data if r.get('sum') and r['value'] >= 0])
        ctx['quota_table_rows'] = list(data)
        ctx['quota_overbooked'] = sum_values - self.object.size if self.object.size is not None else 0

        ctx['has_plugins'] = False
        res = (
            Quota.AVAILABILITY_GONE
            if self.object.size is not None and self.object.size - sum_values <= 0
            else Quota.AVAILABILITY_OK,
            self.object.size - sum_values if self.object.size is not None else None,
        )
        for recv, resp in quota_availability.send(
            sender=self.request.event,
            quota=self.object,
            result=res,
            count_waitinglist=True,
        ):
            if resp != res:
                ctx['has_plugins'] = True

        ctx['has_ignore_vouchers'] = Voucher.objects.filter(
            Q(allow_ignore_quota=True)
            & Q(Q(valid_until__isnull=True) | Q(valid_until__gte=now()))
            & Q(
                (
                    (  # Orders for products which do not have any variations
                        Q(variation__isnull=True)
                        & Q(
                            product_id__in=Quota.products.through.objects.filter(quota_id=self.object.pk).values_list(
                                'product_id', flat=True
                            )
                        )
                    )
                    | (  # Orders for products which do have any variations
                        Q(
                            variation__in=Quota.variations.through.objects.filter(quota_id=self.object.pk).values_list(
                                'productvariation_id', flat=True
                            )
                        )
                    )
                )
                | Q(quota=self.object)
            )
            & Q(redeemed__lt=F('max_usages'))
        ).exists()
        if self.object.closed:
            qa = QuotaAvailability(ignore_closed=True)
            qa.queue(self.object)
            qa.compute()
            ctx['closed_and_sold_out'] = qa.results[self.object][0] <= Quota.AVAILABILITY_ORDERED

        return ctx

    def get_object(self, queryset=None) -> Quota:
        try:
            return self.request.event.quotas.get(id=self.kwargs['quota'])
        except Quota.DoesNotExist:
            raise Http404(_('The requested quota does not exist.'))

    def post(self, request, *args, **kwargs):
        if not request.user.has_event_permission(request.organizer, request.event, 'can_change_items', request):
            raise PermissionDenied()
        quota = self.get_object()
        if 'reopen' in request.POST:
            quota.closed = False
            quota.save(update_fields=['closed'])
            quota.log_action('eventyay.event.quota.opened', user=request.user)
            messages.success(request, _('The quota has been re-opened.'))

            # Trigger waiting list assignment when quota is reopened
            event = request.event
            if (
                event.settings.get('waiting_list_enabled', as_type=bool)
                and event.settings.get('waiting_list_auto', as_type=bool)
                and (event.presale_is_running or event.has_subevents)
            ):
                if quota.subevent:
                    assign_automatically.apply_async(args=(event.pk, request.user.pk, quota.subevent.pk))
                else:
                    assign_automatically.apply_async(args=(event.pk, request.user.pk))

        if 'disable' in request.POST:
            quota.closed = False
            quota.close_when_sold_out = False
            quota.save(update_fields=['closed', 'close_when_sold_out'])
            quota.log_action('eventyay.event.quota.opened', user=request.user)
            quota.log_action(
                'eventyay.event.quota.changed',
                user=self.request.user,
                data={'close_when_sold_out': False},
            )
            messages.success(request, _('The quota has been re-opened and will not close again.'))

            # Trigger waiting list assignment when quota is reopened
            event = request.event
            if (
                event.settings.get('waiting_list_enabled', as_type=bool)
                and event.settings.get('waiting_list_auto', as_type=bool)
                and (event.presale_is_running or event.has_subevents)
            ):
                if quota.subevent:
                    assign_automatically.apply_async(args=(event.pk, request.user.pk, quota.subevent.pk))
                else:
                    assign_automatically.apply_async(args=(event.pk, request.user.pk))

        return redirect(
            reverse(
                'control:event.products.quotas.show',
                kwargs={
                    'organizer': self.request.event.organizer.slug,
                    'event': self.request.event.slug,
                    'quota': quota.pk,
                },
            )
        )


class QuotaUpdate(EventPermissionRequiredMixin, UpdateView):
    model = Quota
    form_class = QuotaForm
    template_name = 'pretixcontrol/items/quota_edit.html'
    permission = 'can_change_items'
    context_object_name = 'quota'

    def get_context_data(self, *args, **kwargs):
        ctx = super().get_context_data()
        return ctx

    def get_object(self, queryset=None) -> Quota:
        try:
            return self.request.event.quotas.get(id=self.kwargs['quota'])
        except Quota.DoesNotExist:
            raise Http404(_('The requested quota does not exist.'))

    @transaction.atomic
    def form_valid(self, form):
        messages.success(self.request, _('Your changes have been saved.'))
        if form.has_changed():
            self.object.log_action(
                'eventyay.event.quota.changed',
                user=self.request.user,
                data={k: form.cleaned_data.get(k) for k in form.changed_data},
            )
            if (form.initial.get('subevent') and not form.instance.subevent) or (
                form.instance.subevent and form.initial.get('subevent') != form.instance.subevent.pk
            ):
                if form.initial.get('subevent'):
                    se = SubEvent.objects.get(event=self.request.event, pk=form.initial.get('subevent'))
                    se.log_action(
                        'eventyay.subevent.quota.deleted',
                        user=self.request.user,
                        data={'id': form.instance.pk},
                    )
                if form.instance.subevent:
                    form.instance.subevent.log_action(
                        'eventyay.subevent.quota.added',
                        user=self.request.user,
                        data={'id': form.instance.pk},
                    )
            form.instance.rebuild_cache()

            # Trigger waiting list assignment if quota size increased
            if 'size' in form.changed_data:
                old_size = form.initial.get('size')
                new_size = form.cleaned_data.get('size')
                # Check if size actually increased (handle None as unlimited)
                if (old_size is not None and new_size is not None and new_size > old_size) or (
                    old_size is not None and new_size is None
                ):
                    # Quota increased, trigger waiting list assignment if enabled
                    event = self.request.event
                    if (
                        event.settings.get('waiting_list_enabled', as_type=bool)
                        and event.settings.get('waiting_list_auto', as_type=bool)
                        and (event.presale_is_running or event.has_subevents)
                    ):
                        if form.instance.subevent:
                            assign_automatically.apply_async(
                                args=(event.pk, self.request.user.pk, form.instance.subevent.pk)
                            )
                        else:
                            assign_automatically.apply_async(args=(event.pk, self.request.user.pk))
        return super().form_valid(form)

    def get_success_url(self) -> str:
        return reverse(
            'control:event.products.quotas.show',
            kwargs={
                'organizer': self.request.event.organizer.slug,
                'event': self.request.event.slug,
                'quota': self.object.pk,
            },
        )

    def form_invalid(self, form):
        messages.error(self.request, _('We could not save your changes. See below for details.'))
        return super().form_invalid(form)


class QuotaDelete(EventPermissionRequiredMixin, DeleteView):
    model = Quota
    template_name = 'pretixcontrol/items/quota_delete.html'
    permission = 'can_change_items'
    context_object_name = 'quota'

    def get_object(self, queryset=None) -> Quota:
        try:
            return self.request.event.quotas.get(id=self.kwargs['quota'])
        except Quota.DoesNotExist:
            raise Http404(_('The requested quota does not exist.'))

    def get_context_data(self, *args, **kwargs) -> dict:
        context = super().get_context_data(*args, **kwargs)
        context['dependent'] = list(self.object.products.all())
        context['vouchers'] = self.object.vouchers.count()
        return context

    @transaction.atomic
    def form_valid(self, form):
        self.object = self.get_object()
        success_url = self.get_success_url()
        self.object.log_action(action='eventyay.event.quota.deleted', user=self.request.user)
        self.object.delete()
        messages.success(self.request, _('The selected quota has been deleted.'))
        return HttpResponseRedirect(success_url)

    def get_success_url(self) -> str:
        return reverse(
            'control:event.products.quotas',
            kwargs={
                'organizer': self.request.event.organizer.slug,
                'event': self.request.event.slug,
            },
        )


class ProductDetailMixin(SingleObjectMixin):
    model = Product
    context_object_name = 'product'

    def get_object(self, queryset=None) -> Product:
        try:
            if not hasattr(self, 'object') or not self.object:
                self.product = self.request.event.products.get(id=self.kwargs['product'])
                self.object = self.product
            return self.object
        except Product.DoesNotExist:
            raise Http404(_('The requested product does not exist.'))


class MetaDataEditorMixin:
    meta_form = ProductMetaValueForm
    meta_model = ProductMetaValue

    @cached_property
    def meta_forms(self):
        if hasattr(self, 'object') and self.object:
            val_instances = {v.property_id: v for v in self.object.meta_values.all()}
        else:
            val_instances = {}

        formlist = []

        for p in self.request.event.product_meta_properties.all():
            formlist.append(self._make_meta_form(p, val_instances))
        return formlist

    def _make_meta_form(self, p, val_instances):
        return self.meta_form(
            prefix=f'prop-{p.pk}',
            property=p,
            instance=val_instances.get(p.pk, self.meta_model(property=p, product=self.object)),
            data=(self.request.POST if self.request.method == 'POST' else None),
        )

    def save_meta(self):
        for f in self.meta_forms:
            if f.cleaned_data.get('value'):
                f.save()
            elif f.instance and f.instance.pk:
                f.instance.delete()


class ProductCreate(EventPermissionRequiredMixin, CreateView):
    form_class = ProductCreateForm
    template_name = 'pretixcontrol/item/create.html'
    permission = 'can_change_items'

    def get_success_url(self) -> str:
        return reverse(
            'control:event.product',
            kwargs={
                'organizer': self.request.event.organizer.slug,
                'event': self.request.event.slug,
                'product': self.object.id,
            },
        )

    @cached_property
    def copy_from(self):
        if self.request.GET.get('copy_from') and not getattr(self, 'object', None):
            try:
                return self.request.event.products.get(pk=self.request.GET.get('copy_from'))
            except Product.DoesNotExist:
                pass

    def get_initial(self):
        initial = super().get_initial()
        trs = list(self.request.event.tax_rules.all())
        if len(trs) == 1:
            initial['tax_rule'] = trs[0]

        if self.copy_from:
            fields = (
                'name',
                'internal_name',
                'category',
                'admission',
                'default_price',
                'tax_rule',
            )
            for f in fields:
                initial[f] = getattr(self.copy_from, f)
            initial['copy_from'] = self.copy_from
            initial['has_variations'] = self.copy_from.variations.exists()

        return initial

    @transaction.atomic
    def form_valid(self, form):
        messages.success(self.request, _('Your changes have been saved.'))

        ret = super().form_valid(form)
        form.instance.log_action(
            'eventyay.event.product.added',
            user=self.request.user,
            data={
                k: (
                    form.cleaned_data.get(k).name
                    if isinstance(form.cleaned_data.get(k), File)
                    else form.cleaned_data.get(k)
                )
                for k in form.changed_data
            },
        )
        return ret

    def get_form_kwargs(self):
        """
        Returns the keyword arguments for instantiating the form.
        """
        newinst = Product(event=self.request.event)
        kwargs = super().get_form_kwargs()
        kwargs.update({'instance': newinst, 'user': self.request.user})
        return kwargs

    def form_invalid(self, form):
        messages.error(self.request, _('We could not save your changes. See below for details.'))
        return super().form_invalid(form)


class ProductUpdateGeneral(ProductDetailMixin, EventPermissionRequiredMixin, MetaDataEditorMixin, UpdateView):
    form_class = ProductUpdateForm
    template_name = 'pretixcontrol/item/index.html'
    permission = 'can_change_items'

    @cached_property
    def plugin_forms(self):
        forms = []
        for rec, resp in product_forms.send(sender=self.request.event, product=self.product, request=self.request):
            if isinstance(resp, (list, tuple)):
                forms.extend(resp)
            else:
                forms.append(resp)
        return forms

    def get_success_url(self) -> str:
        return reverse(
            'control:event.product',
            kwargs={
                'organizer': self.request.event.organizer.slug,
                'event': self.request.event.slug,
                'product': self.get_object().id,
            },
        )

    def is_valid(self, form):
        v = (
            form.is_valid()
            and all(f.is_valid() for f in self.plugin_forms)
            and all(f.is_valid() for f in self.formsets.values())
        )
        if v and form.cleaned_data['category'] and form.cleaned_data['category'].is_addon:
            addons = self.formsets['addons'].ordered_forms + [
                ef
                for ef in self.formsets['addons'].extra_forms
                if ef not in self.formsets['addons'].ordered_forms and ef not in self.formsets['addons'].deleted_forms
            ]
            if addons:
                messages.error(
                    self.request,
                    _('You cannot add add-ons to a product that is only available as an add-on itself.'),
                )
                v = False

            bundles = [ef for ef in self.formsets['bundles'].forms if ef not in self.formsets['bundles'].deleted_forms]
            if bundles:
                messages.error(
                    self.request,
                    _('You cannot add bundles to a product that is only available as an add-on itself.'),
                )
                v = False
        return v

    def post(self, request, *args, **kwargs):
        self.get_object()
        form = self.get_form()
        if self.is_valid(form) and all([f.is_valid() for f in self.meta_forms]):
            return self.form_valid(form)
        else:
            return self.form_invalid(form)

    def save_formset(self, key, log_base, attr='product', order=True, serializer=None, rm_verb='removed'):
        for form in self.formsets[key].deleted_forms:
            if not form.instance.pk:
                continue
            d = {'id': form.instance.pk}
            if serializer:
                d.update(serializer(form.instance).data)
            self.get_object().log_action(
                f'eventyay.event.product.{log_base}.{rm_verb}',
                user=self.request.user,
                data=d,
            )
            form.instance.delete()
            form.instance.pk = None

        if order:
            forms = [
                f
                for f in self.formsets[key].ordered_forms
                if f not in self.formsets[key].deleted_forms and (f.instance.pk or f.has_changed())
            ] + [
                ef
                for ef in self.formsets[key].extra_forms
                if ef not in self.formsets[key].ordered_forms
                and ef not in self.formsets[key].deleted_forms
                and ef.has_changed()
            ]
        else:
            forms = [
                ef
                for ef in self.formsets[key].forms
                if ef not in self.formsets[key].deleted_forms and (ef.instance.pk or ef.has_changed())
            ]
        for i, form in enumerate(forms):
            if order:
                form.instance.position = i
            setattr(form.instance, attr, self.get_object())
            created = not form.instance.pk
            form.save()
            if form.has_changed() and any(a for a in form.changed_data if a != 'ORDER'):
                change_data = {k: form.cleaned_data.get(k) for k in form.changed_data}
                if key == 'variations':
                    change_data['value'] = form.instance.value
                change_data['id'] = form.instance.pk
                self.get_object().log_action(
                    f'eventyay.event.product.{log_base}.changed'
                    if not created
                    else f'eventyay.event.product.{log_base}.added',
                    user=self.request.user,
                    data=change_data,
                )

    @transaction.atomic
    def form_valid(self, form):
        self.save_meta()
        messages.success(self.request, _('Your changes have been saved.'))
        if form.has_changed() or any(f.has_changed() for f in self.plugin_forms):
            data = {k: form.cleaned_data.get(k) for k in form.changed_data}
            for f in self.plugin_forms:
                data.update(
                    {
                        k: (
                            f.cleaned_data.get(k).name
                            if isinstance(f.cleaned_data.get(k), File)
                            else f.cleaned_data.get(k)
                        )
                        for k in f.changed_data
                    }
                )
            self.object.log_action('eventyay.event.product.changed', user=self.request.user, data=data)
            invalidate_cache.apply_async(kwargs={'event': self.request.event.pk, 'product': self.object.pk})
        for f in self.plugin_forms:
            f.save()

        for k, v in self.formsets.items():
            if k == 'variations':
                self.save_formset(
                    'variations',
                    'variation',
                    serializer=ProductVariationSerializer,
                    rm_verb='deleted',
                )
            elif k == 'addons':
                self.save_formset('addons', 'addons', 'base_product', serializer=ProductAddOnSerializer)
            elif k == 'bundles':
                self.save_formset(
                    'bundles',
                    'bundles',
                    'base_product',
                    order=False,
                    serializer=ProductBundleSerializer,
                )
            else:
                v.save()

        with scope(organizer=self.request.organizer, event=self.request.event):
            locked_position = (
                self.request.event.products.order_by()
                .select_for_update(of=('self',))
                .filter(pk=form.instance.pk)
                .values_list('position', flat=True)
                .first()
            )
        if locked_position is not None:
            form.instance.position = locked_position

        return super().form_valid(form)

    def form_invalid(self, form):
        messages.error(self.request, _('We could not save your changes. See below for details.'))
        return super().form_invalid(form)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data()
        ctx['plugin_forms'] = self.plugin_forms
        ctx['meta_forms'] = self.meta_forms
        ctx['formsets'] = self.formsets

        if not ctx['product'].active and ctx['product'].bundled_with.count() > 0:
            messages.info(
                self.request,
                _(
                    'You disabled this product, but it is still part of a product bundle. '
                    "Your participants won't be able to buy the bundle unless you remove this "
                    'product from it.'
                ),
            )

        return ctx

    @cached_property
    def formsets(self):
        f = OrderedDict(
            [
                (
                    'variations',
                    inlineformset_factory(
                        Product,
                        ProductVariation,
                        form=ProductVariationForm,
                        formset=ProductVariationsFormSet,
                        can_order=True,
                        can_delete=True,
                        extra=0,
                    )(
                        self.request.POST if self.request.method == 'POST' else None,
                        queryset=ProductVariation.objects.filter(product=self.get_object()),
                        event=self.request.event,
                        prefix='variations',
                    ),
                ),
                (
                    'addons',
                    inlineformset_factory(
                        Product,
                        ProductAddOn,
                        form=ProductAddOnForm,
                        formset=ProductAddOnsFormSet,
                        can_order=True,
                        can_delete=True,
                        extra=0,
                    )(
                        self.request.POST if self.request.method == 'POST' else None,
                        queryset=ProductAddOn.objects.filter(base_product=self.get_object()),
                        event=self.request.event,
                        prefix='addons',
                    ),
                ),
                (
                    'bundles',
                    inlineformset_factory(
                        Product,
                        ProductBundle,
                        form=ProductBundleForm,
                        formset=ProductBundleFormSet,
                        fk_name='base_product',
                        can_order=False,
                        can_delete=True,
                        extra=0,
                    )(
                        self.request.POST if self.request.method == 'POST' else None,
                        queryset=ProductBundle.objects.filter(base_product=self.get_object()),
                        event=self.request.event,
                        product=self.product,
                        prefix='bundles',
                    ),
                ),
            ]
        )
        if not self.object.has_variations:
            del f['variations']

        i = 0
        for rec, resp in product_formsets.send(sender=self.request.event, product=self.product, request=self.request):
            if isinstance(resp, (list, tuple)):
                for k in resp:
                    f[f'p-{i}'] = k
                    i += 1
            else:
                f[f'p-{i}'] = resp
                i += 1
        return f


class ProductDelete(EventPermissionRequiredMixin, DeleteView):
    model = Product
    template_name = 'pretixcontrol/item/delete.html'
    permission = 'can_change_items'
    context_object_name = 'product'

    def get_context_data(self, *args, **kwargs) -> dict:
        context = super().get_context_data(*args, **kwargs)
        context['possible'] = self.is_allowed()
        context['vouchers'] = self.object.vouchers.count()
        return context

    def is_allowed(self) -> bool:
        return not self.get_object().orderposition_set.exists()

    def get_object(self, queryset=None) -> Product:
        if not hasattr(self, 'object') or not self.object:
            try:
                self.object = self.request.event.products.get(id=self.kwargs['product'])
            except Product.DoesNotExist:
                raise Http404(_('The requested product does not exist.'))
        return self.object

    @transaction.atomic
    def form_valid(self, form):
        success_url = self.get_success_url()
        o = self.get_object()
        if o.allow_delete():
            CartPosition.objects.filter(addon_to__product=self.get_object()).delete()
            self.get_object().cartposition_set.all().delete()
            self.get_object().log_action('eventyay.event.product.deleted', user=self.request.user)
            self.get_object().delete()
            messages.success(self.request, _('The selected product has been deleted.'))
            return HttpResponseRedirect(success_url)
        else:
            o = self.get_object()
            o.active = False
            o.save()
            o.log_action(
                'eventyay.event.product.changed',
                user=self.request.user,
                data={'active': False},
            )
            messages.success(self.request, _('The selected product has been deactivated.'))
            return HttpResponseRedirect(success_url)

    def get_success_url(self) -> str:
        return reverse(
            'control:event.products',
            kwargs={
                'organizer': self.request.event.organizer.slug,
                'event': self.request.event.slug,
            },
        )


@event_permission_required('can_change_items')
def question_options_ajax(request, organizer, event, question):
    try:
        question_obj = request.event.questions.get(id=question)
        if question_obj.type == Question.TYPE_BOOLEAN:
            options = [{'identifier': 'True', 'answer': str(_('Yes'))}, {'identifier': 'False', 'answer': str(_('No'))}]
        else:
            options = []
            for option in question_obj.options.all():
                options.append({'identifier': option.identifier, 'answer': str(option.answer)})

        return JsonResponse({'type': question_obj.type, 'options': options})
    except Question.DoesNotExist:
        return JsonResponse({'error': 'Question not found'}, status=404)


# Order Form Views (Placeholder implementation)
class OrderFormList(EventPermissionRequiredMixin, FormView):
    """
    List view for Order Forms.
    This handles the order form settings that were moved from event settings.
    Includes custom fields (questions) integration.
    """

    template_name = 'pretixcontrol/items/orderforms.html'
    permission = 'can_change_items'

    def sform(self):
        return OrderFormSettingsForm(
            obj=self.request.event,
            prefix='settings',
            data=self.request.POST if self.request.method == 'POST' else None,
            files=self.request.FILES if self.request.method == 'POST' else None,
        )

    def get_form(self, form_class=None):
        return self.sform()

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx['sform'] = self.sform()

        # Include custom fields (questions) for attendee data section
        questions = list(self.request.event.questions.prefetch_related('products').order_by('position'))

        # Build sorted field order list for template rendering
        system_question_order = self.request.event.settings.system_question_order or {}
        system_fields = list(SYSTEM_QUESTION_FIELDS)
        admission_products = list(self.request.event.products.filter(admission=True).order_by('position', 'id'))

        # Create questions lookup map for O(1) access
        questions_by_id = {str(q.id): q for q in questions}

        # Create list of (field_id, position) tuples
        field_order = []

        # Add system fields with their saved positions (or default if not saved)
        for idx, field_name in enumerate(system_fields):
            # Check if field has a valid saved position (>= 0)
            # Position -1 indicates field wasn't in drag-and-drop list
            if system_question_order and field_name in system_question_order and system_question_order[field_name] >= 0:
                position = system_question_order[field_name]
            else:
                # Use negative default positions to avoid conflicts with custom fields,
                # whose positions start at 0. This ensures system fields always appear
                # before custom questions when no explicit order is configured.
                position = idx - len(system_fields)
            field_order.append((field_name, position))

        # Add custom fields with their positions
        for q in questions:
            field_order.append((str(q.id), q.position))

        # Sort by position
        field_order.sort(key=lambda x: x[1])

        # Build ordered_fields structure for single-pass template rendering
        # Each item is a simple object with 'id', 'type', and optionally 'question'
        OrderedField = namedtuple('OrderedField', ['id', 'type', 'question'])
        ordered_fields = []

        for field_id, _ in field_order:
            if field_id in system_fields:
                ordered_fields.append(OrderedField(id=field_id, type='system', question=None))
            else:
                q = questions_by_id.get(field_id)
                if q is not None:
                    ordered_fields.append(OrderedField(id=field_id, type='question', question=q))

        ctx['ordered_fields'] = ordered_fields
        base_states = get_system_question_base_states(self.request.event)
        product_overrides = get_system_question_product_overrides(self.request.event)
        enabled_system_fields_by_product_id = {
            product.pk: get_enabled_system_question_fields(
                self.request.event,
                product,
                base_states=base_states,
                product_overrides=product_overrides,
            )
            for product in admission_products
        }
        ctx['system_field_products'] = {
            field_id: [
                product
                for product in admission_products
                if field_id in enabled_system_fields_by_product_id[product.pk]
            ]
            for field_id in SYSTEM_QUESTION_FIELDS
        }
        ctx['system_field_effective_active'] = {
            field_id: (
                base_states.get(field_id) != STATE_DO_NOT_ASK
                or bool(ctx['system_field_products'][field_id])
            )
            for field_id in SYSTEM_QUESTION_FIELDS
        }

        customer_field_ids = ['order_email', 'order_phone', 'name_address']
        customer_field_order = []
        for idx, field_id in enumerate(customer_field_ids):
            if system_question_order and field_id in system_question_order and system_question_order[field_id] >= 0:
                position = system_question_order[field_id]
            else:
                position = idx
            customer_field_order.append((field_id, position))
        customer_field_order.sort(key=lambda x: x[1])
        ctx['ordered_customer_fields'] = [field_id for field_id, _ in customer_field_order]

        return ctx

    def form_valid(self, form):
        form.save()
        if form.has_changed():
            self.request.event.log_action(
                'eventyay.event.settings',
                user=self.request.user,
                data={k: form.cleaned_data.get(k) for k in form.changed_data},
            )
        messages.success(self.request, _('Your changes have been saved.'))
        return super().form_valid(form)

    def form_invalid(self, form):
        messages.error(self.request, _('Please correct the errors below.'))
        return super().form_invalid(form)

    def get_success_url(self):
        return reverse(
            'control:event.products.orderforms',
            kwargs={
                'organizer': self.request.event.organizer.slug,
                'event': self.request.event.slug,
            },
        )


class OrderFormDefaultFieldSettings(EventPermissionRequiredMixin, FormView):
    template_name = 'pretixcontrol/items/orderform_default_field_settings.html'
    permission = 'can_change_items'

    def dispatch(self, request, *args, **kwargs):
        if kwargs.get('field') not in SYSTEM_QUESTION_FIELDS:
            raise Http404(_('The requested default field does not exist.'))
        return super().dispatch(request, *args, **kwargs)

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs['event'] = self.request.event
        kwargs['field_id'] = self.kwargs['field']
        return kwargs

    def get_form_class(self):
        return OrderFormDefaultFieldSettingsForm

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        field_id = self.kwargs['field']
        form = context.get('form')
        context['field_id'] = field_id
        context['field_label'] = OrderFormDefaultFieldSettingsForm.FIELD_LABELS[field_id]
        context['product_fields'] = [form[name] for name in form.product_field_names] if form else []
        return context

    def form_valid(self, form):
        changed_settings = form.save()
        self.request.event.log_action(
            'eventyay.event.settings',
            user=self.request.user,
            data=changed_settings,
        )
        messages.success(self.request, _('Your changes have been saved.'))
        return super().form_valid(form)

    def get_success_url(self):
        return reverse(
            'control:event.products.orderforms.defaultfield',
            kwargs={
                'organizer': self.request.event.organizer.slug,
                'event': self.request.event.slug,
                'field': self.kwargs['field'],
            },
        )


class OrderFormCustomerFieldSettings(EventSettingsFormView):
    template_name = 'pretixcontrol/items/orderform_customer_field_settings.html'
    permission = 'can_change_items'

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs['field_id'] = self.kwargs.get('field')
        return kwargs

    def get_form_class(self):
        from eventyay.control.forms.event import OrderFormCustomerFieldSettingsForm
        return OrderFormCustomerFieldSettingsForm

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        field_id = self.kwargs.get('field')
        from eventyay.control.forms.event import OrderFormCustomerFieldSettingsForm
        context['field_id'] = field_id
        context['field_label'] = OrderFormCustomerFieldSettingsForm.FIELD_LABELS.get(field_id, field_id)
        return context

    def get_success_url(self):
        return reverse(
            'control:event.products.orderforms',
            kwargs={
                'organizer': self.request.event.organizer.slug,
                'event': self.request.event.slug,
            },
        )
