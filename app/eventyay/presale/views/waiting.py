from django.conf import settings
from django.contrib import messages
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.decorators import method_decorator
from django.utils.functional import cached_property
from django.utils.translation import gettext_lazy as _
from django.utils.translation import pgettext_lazy
from django.views.generic import FormView

from eventyay.base.models import Product, ProductVariation, SubEvent, WaitingListEntry
from eventyay.base.templatetags.urlreplace import url_replace
from eventyay.helpers.ids import is_valid_pk
from eventyay.multidomain.urlreverse import eventreverse
from eventyay.presale.views import EventViewMixin

from ...base.i18n import get_language_without_region
from ..forms.waitinglist import WaitingListForm
from . import allow_frame_if_namespaced


@method_decorator(allow_frame_if_namespaced, 'dispatch')
class WaitingView(EventViewMixin, FormView):
    template_name = 'pretixpresale/event/waitinglist.html'
    form_class = WaitingListForm

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs['event'] = self.request.event
        kwargs['instance'] = WaitingListEntry(
            product=self.product_and_variation[0],
            variation=self.product_and_variation[1],
            event=self.request.event,
            locale=get_language_without_region(),
            subevent=self.subevent,
        )
        return kwargs

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx['event'] = self.request.event
        ctx['subevent'] = self.subevent
        prod, var = self.product_and_variation
        ctx['variation'] = var
        ctx['item'] = prod
        return ctx

    def get(self, request, *args, **kwargs):
        if request.GET.get('iframe', '') == '1' and 'require_cookie' not in request.GET:
            # Widget just opened. Let's to a stupid redirect to check if cookies are disabled
            return redirect(request.get_full_path() + '&require_cookie=true')
        elif 'require_cookie' in request.GET and settings.SESSION_COOKIE_NAME not in request.COOKIES:
            # Cookies are in fact not supported. We can't even display the form, since we can't get CSRF right without
            # cookies.
            r = render(
                request,
                'pretixpresale/event/cookies.html',
                {
                    'url': eventreverse(
                        request.event,
                        'presale:event.waitinglist',
                        kwargs={'cart_namespace': kwargs.get('cart_namespace')},
                    )
                    + '?'
                    + url_replace(request, 'require_cookie', '', 'iframe', '')
                },
            )
            r._csp_ignore = True
            return r

        return super().get(request, *args, **kwargs)

    @cached_property
    def product_and_variation(self):
        try:
            product = self.request.event.products.get(pk=self.request.GET.get('product'))
            if 'var' in self.request.GET:
                var = product.variations.get(pk=self.request.GET['var'])
            elif product.has_variations:
                return None
            else:
                var = None
            return product, var
        except (Product.DoesNotExist, ProductVariation.DoesNotExist, ValueError):
            return None

    def dispatch(self, request, *args, **kwargs):
        self.request = request

        if not self.request.event.settings.waiting_list_enabled:
            messages.error(request, _('Waiting lists are disabled for this event.'))
            return redirect(self.get_index_url())

        if not self.product_and_variation:
            messages.error(request, _('We could not identify the product you selected.'))
            return redirect(self.get_index_url())

        if not self.product_and_variation[0].allow_waitinglist:
            messages.error(request, _('The waiting list is disabled for this product.'))
            return redirect(self.get_index_url())

        self.subevent = None
        if request.event.has_subevents:
            if 'subevent' in request.GET:
                if not is_valid_pk(request.GET['subevent']):
                    raise Http404()
                self.subevent = get_object_or_404(
                    SubEvent,
                    event=request.event,
                    pk=request.GET['subevent'],
                    active=True,
                )
            else:
                messages.error(request, pgettext_lazy('subevent', 'You need to select a date.'))
                return redirect(self.get_index_url())

        return super().dispatch(request, *args, **kwargs)

    def form_valid(self, form):
        availability = (
            self.product_and_variation[1].check_quotas(count_waitinglist=True, subevent=self.subevent)
            if self.product_and_variation[1]
            else self.product_and_variation[0].check_quotas(count_waitinglist=True, subevent=self.subevent)
        )
        if availability[0] == 100:
            messages.error(
                self.request,
                _('You cannot add yourself to the waiting list as this product is currently available.'),
            )
            return redirect(self.get_index_url())

        form.save()
        messages.success(
            self.request,
            _("We've added you to the waiting list. You will receive an email as soon as tickets get available again."),
        )
        return super().form_valid(form)

    def get_success_url(self):
        return self.get_index_url()
