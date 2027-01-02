from __future__ import annotations

from decimal import Decimal

from django.conf import settings
from django.contrib import messages
from django.db import transaction
from django.db.models import Exists, OuterRef, Q
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils.crypto import get_random_string
from django.utils.functional import cached_property
from django.utils.timezone import now
from django.utils.translation import gettext_lazy as _
from django.views.generic import FormView, ListView, TemplateView, View
from django_scopes import scope

from eventyay.base.models import CartPosition, LogEntry, OrderPosition, OrderRefund, Voucher
from eventyay.base.services.cart import CartError, CartManager
from eventyay.control.permissions import EventPermissionRequiredMixin
from eventyay.control.views.event import EventSettingsFormView, EventSettingsViewMixin
from eventyay.multidomain.urlreverse import eventreverse
from eventyay.presale.views import EventViewMixin
from eventyay.presale.views.cart import get_or_create_cart_id
from eventyay.presale.views.order import OrderDetailMixin, OrderProtectedActionMixin

from .forms import ResaleSellForm, ResaleSettingsForm
from .models import ResaleListing
from .services import (
    ResaleError,
    available_listings_qs,
    calculate_seller_payout,
    create_listing,
    eligible_available_listings_qs,
    is_position_eligible,
    marketplace_is_open,
    max_allowed_price,
    release_expired_reservations,
    reservation_tag,
    reserve_listing,
    withdraw_listing,
)
from .settings import marketplace_is_open as settings_marketplace_is_open


class ResaleSettingsView(EventSettingsViewMixin, EventSettingsFormView):
    form_class = ResaleSettingsForm
    template_name = 'pretixplugins/resale/settings.html'
    permission = 'can_change_event_settings'

    def get_success_url(self):
        return reverse(
            'plugins:resale:settings',
            kwargs={'organizer': self.request.event.organizer.slug, 'event': self.request.event.slug},
        )


class ResaleOverviewView(EventPermissionRequiredMixin, ListView):
    template_name = 'pretixplugins/resale/overview.html'
    permission = 'can_view_orders'
    context_object_name = 'listings'
    paginate_by = 50

    def _event_listings(self):
        event = self.request.event
        return ResaleListing.objects.filter(event=event).annotate(
            eligible_available=Exists(eligible_available_listings_qs(event).filter(pk=OuterRef('pk')))
        )

    def get_queryset(self):
        release_expired_reservations(self.request.event)
        qs = self._event_listings().select_related(
            'position',
            'position__product',
            'position__variation',
            'seller_order',
            'buyer_order',
            'refund',
        )
        status = self.request.GET.get('status')
        if status == ResaleListing.STATUS_AVAILABLE:
            qs = qs.filter(eligible_available=True)
        elif status == 'unavailable':
            qs = qs.filter(status=ResaleListing.STATUS_AVAILABLE, eligible_available=False)
        elif status:
            qs = qs.filter(status=status)
        return qs

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        event = self.request.event
        qs = self._event_listings()
        ctx['counts'] = {
            'available': qs.filter(eligible_available=True).count(),
            'unavailable': qs.filter(status=ResaleListing.STATUS_AVAILABLE, eligible_available=False).count(),
            'expired_reservations': LogEntry.objects.filter(
                event=event, action_type='eventyay.plugins.resale.reservation.expired'
            ).count(),
            'reserved': qs.filter(status=ResaleListing.STATUS_RESERVED).count(),
            'sold': qs.filter(status=ResaleListing.STATUS_SOLD).count(),
            'withdrawn': qs.filter(status=ResaleListing.STATUS_WITHDRAWN).count(),
            'refund_pending': qs.filter(
                Q(refund__isnull=True, refund_status=ResaleListing.REFUND_PENDING)
                | Q(
                    refund__state__in=(
                        OrderRefund.REFUND_STATE_CREATED,
                        OrderRefund.REFUND_STATE_TRANSIT,
                        OrderRefund.REFUND_STATE_EXTERNAL,
                    )
                )
            ).count(),
            'refund_failed': qs.filter(
                Q(refund__isnull=True, refund_status=ResaleListing.REFUND_FAILED)
                | Q(refund__state__in=(OrderRefund.REFUND_STATE_FAILED, OrderRefund.REFUND_STATE_CANCELED))
            ).count(),
            'fees': sum(
                (listing.fee_amount for listing in qs.filter(status=ResaleListing.STATUS_SOLD)),
                Decimal('0.00'),
            ),
        }
        ctx['can_withdraw_listings'] = self.request.user.has_event_permission(
            event.organizer, event, 'can_change_orders', self.request
        )
        ctx['can_change_resale_settings'] = self.request.user.has_event_permission(
            event.organizer, event, 'can_change_event_settings', self.request
        )
        ctx['status_filter'] = self.request.GET.get('status', '')
        ctx['resale_enabled'] = bool(event.settings.get('resale_enabled', as_type=bool))
        ctx['resale_suspended'] = bool(event.settings.get('resale_suspended', as_type=bool))
        return ctx


class ResaleAdminWithdrawView(EventPermissionRequiredMixin, View):
    permission = 'can_change_orders'

    def post(self, request, *args, **kwargs):
        listing = get_object_or_404(ResaleListing, event=request.event, pk=kwargs['listing'])
        try:
            withdraw_listing(listing=listing)
            messages.success(request, _('The listing has been withdrawn.'))
        except ResaleError as exc:
            messages.error(request, str(exc))
        return redirect(
            reverse(
                'plugins:resale:overview',
                kwargs={'organizer': request.event.organizer.slug, 'event': request.event.slug},
            )
        )


class ResaleSellView(OrderProtectedActionMixin, EventViewMixin, OrderDetailMixin, FormView):
    template_name = 'pretixplugins/resale/sell.html'
    form_class = ResaleSellForm

    @cached_property
    def position(self):
        with scope(organizer=self.request.event.organizer, event=self.request.event):
            return get_object_or_404(
                OrderPosition.objects.select_related('order', 'product', 'variation'),
                pk=self.kwargs['position'],
                order=self.order,
                canceled=False,
            )

    def dispatch(self, request, *args, **kwargs):
        if not self.order:
            raise Http404()
        if not settings_marketplace_is_open(request.event):
            raise Http404()
        return super().dispatch(request, *args, **kwargs)

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs['max_price'] = max_allowed_price(self.position)
        kwargs['currency'] = self.request.event.currency
        return kwargs

    def get_initial(self):
        return {'price': max_allowed_price(self.position)}

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        max_price = max_allowed_price(self.position)
        form = ctx['form']
        price = max_price
        if form.is_bound:
            form.is_valid()
            price = form.cleaned_data.get('price')
        fee, payout = (None, None)
        if price is not None and price > 0:
            fee, payout = calculate_seller_payout(self.request.event, price)
        ctx.update(
            {
                'order': self.order,
                'position': self.position,
                'original_price': self.position.price,
                'max_price': max_price,
                'currency_places': settings.CURRENCY_PLACES.get(self.request.event.currency, 2),
                'fee': fee,
                'payout': payout,
            }
        )
        return ctx

    def form_valid(self, form):
        ok, reason = is_position_eligible(self.request.event, self.position)
        if not ok:
            messages.error(self.request, reason)
            return self.form_invalid(form)
        try:
            create_listing(event=self.request.event, position=self.position, price=form.cleaned_data['price'])
        except ResaleError as exc:
            messages.error(self.request, str(exc))
            return self.form_invalid(form)
        messages.success(self.request, _('Your ticket has been listed on the marketplace.'))
        return redirect(self.get_order_url())


class ResaleWithdrawView(OrderProtectedActionMixin, EventViewMixin, OrderDetailMixin, View):
    def dispatch(self, request, *args, **kwargs):
        if not self.order:
            raise Http404()
        return super().dispatch(request, *args, **kwargs)

    def post(self, request, *args, **kwargs):
        listing = get_object_or_404(
            ResaleListing,
            pk=kwargs['listing'],
            seller_order=self.order,
            event=request.event,
        )
        try:
            withdraw_listing(listing=listing)
            messages.success(request, _('Your listing has been withdrawn.'))
        except ResaleError as exc:
            messages.error(request, str(exc))
        return redirect(self.get_order_url())


class MarketplaceView(EventViewMixin, TemplateView):
    template_name = 'pretixplugins/resale/marketplace.html'

    def get(self, request, *args, **kwargs):
        if 'eventyay.plugins.resale' not in request.event.get_plugins():
            raise Http404()
        if not request.event.settings.get('resale_enabled', as_type=bool):
            raise Http404()
        return super().get(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        release_expired_reservations(self.request.event)
        ctx['listings'] = available_listings_qs(self.request.event)
        ctx['marketplace_open'] = marketplace_is_open(self.request.event)
        ctx['suspended'] = self.request.event.settings.get('resale_suspended', as_type=bool)
        return ctx


class MarketplaceBuyView(EventViewMixin, View):
    """Reserve a listing and add a sold-out-safe cart position via a one-shot voucher."""

    def post(self, request, *args, **kwargs):
        if not marketplace_is_open(request.event):
            messages.error(request, _('The ticket marketplace is not open.'))
            return redirect(self.get_marketplace_url())

        listing = get_object_or_404(
            ResaleListing.objects.select_related('position', 'position__product', 'position__variation'),
            event=request.event,
            pk=kwargs['listing'],
        )
        try:
            if not request.session.session_key:
                request.session.create()
            session_key = request.session.session_key
            cart_id = get_or_create_cart_id(request)
            # Hold the listing lock until its one-use voucher and cart position are
            # committed. An error rolls back only this request's changes; it cannot
            # clear somebody else's newer reservation or duplicate the cart line.
            with transaction.atomic(), scope(organizer=request.event.organizer, event=request.event):
                listing = reserve_listing(listing=listing, session_key=session_key)
                self._add_listing_to_cart(request, listing, cart_id)
        except (ResaleError, CartError) as exc:
            messages.error(request, str(exc))
            return redirect(self.get_marketplace_url())

        request.session['resale_listing_id'] = listing.pk
        request.session[f'resale_cart_{cart_id}'] = listing.pk
        minutes = request.event.settings.get('resale_reservation_minutes', as_type=int) or 30
        messages.info(
            request,
            _(
                'Ticket reserved. Complete checkout and payment within {minutes} minutes '
                'or the reservation will expire.'
            ).format(minutes=minutes),
        )
        return redirect(eventreverse(request.event, 'presale:event.checkout.start', kwargs={}))

    def _add_listing_to_cart(self, request, listing: ResaleListing, cart_id: str):
        sales_channel = getattr(request, 'sales_channel', None)
        channel = getattr(sales_channel, 'identifier', None) or 'web'
        tag = reservation_tag(listing)
        with transaction.atomic(), scope(organizer=request.event.organizer, event=request.event):
            # Same session clicking Buy again must not create a second cart line.
            existing = (
                CartPosition.objects.select_related('voucher')
                .filter(event=request.event, cart_id=cart_id, voucher__tag=tag)
                .first()
            )
            if existing is not None:
                if existing.voucher and listing.reserved_until:
                    Voucher.objects.filter(pk=existing.voucher_id).update(valid_until=listing.reserved_until)
                return

            if Voucher.objects.filter(event=request.event, tag=tag).exists():
                raise ResaleError(_('This reservation already has a checkout or cart position.'))

            voucher = Voucher.objects.create(
                event=request.event,
                code=f'RESALE-{listing.pk}-{get_random_string(8).upper()}',
                max_usages=1,
                redeemed=0,
                valid_until=listing.reserved_until or now(),
                block_quota=False,
                allow_ignore_quota=True,
                show_hidden_products=True,
                price_mode='set',
                value=listing.price,
                product=listing.position.product,
                variation=listing.position.variation,
                subevent=listing.position.subevent,
                tag=tag,
                comment=_('Auto voucher for ticket resale listing {id}').format(id=listing.pk),
            )
            cm = CartManager(event=request.event, cart_id=cart_id, sales_channel=channel)
            cm.add_new_products(
                [
                    {
                        'product': listing.position.product_id,
                        'variation': listing.position.variation_id,
                        'count': 1,
                        'custom_price': None,
                        'voucher': voucher.code,
                        'seat': None,
                        'subevent': listing.position.subevent_id,
                    }
                ]
            )
            cm.commit()

    def get_marketplace_url(self):
        return eventreverse(self.request.event, 'plugins:resale:marketplace', kwargs={})
