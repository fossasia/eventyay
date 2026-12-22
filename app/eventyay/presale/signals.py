from django.dispatch import Signal, receiver
from django.template.loader import get_template
from django.utils.timezone import now

from eventyay.base.models import Event, Order
from eventyay.base.services.video_join import position_belongs_to_user
from eventyay.base.signals import EventPluginSignal, event_copy_data, product_copy_data
from eventyay.eventyay_common.utils import normalize_email_for_token


global_html_head = Signal()
"""
Arguments: ``request``

This signal allows you to put code inside the HTML ``<head>`` tag
of every page in the frontend. You will get the request as the keyword argument
``request`` and are expected to return plain HTML.

This signal is called regardless of whether your plugin is active for all pages of the system.
"""

global_html_page_header = Signal()
"""
Arguments: ``request``

This signal allows you to put code right in the beginning of the HTML ``<body>`` tag
of every page in the frontend. You will get the request as the keyword argument
``request`` and are expected to return plain HTML.

This signal is called regardless of whether your plugin is active for all pages of the system.
"""

global_html_footer = Signal()
"""
Arguments: ``request``

This signal allows you to put code before the end of the HTML ``<body>`` tag
of every page in the frontend. You will get the request as the keyword argument
``request`` and are expected to return plain HTML.

This signal is called regardless of whether your plugin is active for all pages of the system.
"""

html_head = EventPluginSignal()
"""
Arguments: ``request``

This signal allows you to put code inside the HTML ``<head>`` tag
of every page in the frontend. You will get the request as the keyword argument
``request`` and are expected to return plain HTML.

As with all plugin signals, the ``sender`` keyword argument will contain the event.
"""

html_page_header = EventPluginSignal()
"""
Arguments: ``request``

This signal allows you to put code right in the beginning of the HTML ``<body>`` tag
of every page in the frontend. You will get the request as the keyword argument
``request`` and are expected to return plain HTML.

As with all plugin signals, the ``sender`` keyword argument will contain the event.
"""

html_footer = EventPluginSignal()
"""
Arguments: ``request``

This signal allows you to put code before the end of the HTML ``<body>`` tag
of every page in the frontend. You will get the request as the keyword argument
``request`` and are expected to return plain HTML.

As with all plugin signals, the ``sender`` keyword argument will contain the event.
"""

sass_preamble = EventPluginSignal()
"""
Arguments: ``filename``

This signal allows you to put SASS code at the beginning of the event-specific
stylesheet. Keep in mind that this will only be called/rebuilt when the user changes
display settings or pretix gets updated. You will get the filename that is being
generated (usually "main.scss" or "widget.scss"). This SASS code will be loaded *after*
setting of user-defined variables like colors and fonts but *before* pretix' SASS
code.

As with all plugin signals, the ``sender`` keyword argument will contain the event.
"""

sass_postamble = EventPluginSignal()
"""
Arguments: ``filename``

This signal allows you to put SASS code at the end of the event-specific
stylesheet. Keep in mind that this will only be called/rebuilt when the user changes
display settings or pretix gets updated. You will get the filename that is being
generated (usually "main.scss" or "widget.scss"). This SASS code will be loaded *after*
all of pretix' SASS code.

As with all plugin signals, the ``sender`` keyword argument will contain the event.
"""

footer_link = EventPluginSignal()
"""
Arguments: ``request``

The signal ``pretix.presale.signals.footer_link`` allows you to add links to the footer of an event page. You
are expected to return a dictionary containing the keys ``label`` and ``url``.

As with all plugin signals, the ``sender`` keyword argument will contain the event.
"""

header_nav_tabs = EventPluginSignal()
"""
Arguments: ``request``

This signal allows plugins to add extra tabs to the public presale navigation.
Receivers are expected to return plain HTML anchor elements.

As with all plugin signals, the ``sender`` keyword argument will contain the event.
"""

global_footer_link = Signal()
"""
Arguments: ``request``

The signal ``pretix.presale.signals.global_footer_link`` allows you to add links to the footer of any page. You
are expected to return a dictionary containing the keys ``label`` and ``url``.
"""

checkout_confirm_messages = EventPluginSignal()
"""
This signal is sent out to retrieve short messages that need to be acknowledged by the user before the
order can be completed. This is typically used for something like "accept the terms and conditions".
Receivers are expected to return a dictionary where the keys are globally unique identifiers for the
message and the values can be arbitrary HTML.

As with all plugin signals, the ``sender`` keyword argument will contain the event.
"""

checkout_flow_steps = EventPluginSignal()
"""
This signal is sent out to retrieve pages for the checkout flow. Receivers are expected to return
a subclass of ``pretix.presale.checkoutflow.BaseCheckoutFlowStep``.

As with all plugin signals, the ``sender`` keyword argument will contain the event.
"""

voucher_redeem_info = EventPluginSignal()
"""
Arguments: ``voucher``

This signal is sent out to display additional information on the "redeem a voucher" page

As with all plugin signals, the ``sender`` keyword argument will contain the event.
"""

order_meta_from_request = EventPluginSignal()
"""
Arguments: ``request``

This signal is sent before an order is created through the pretixpresale frontend. It allows you
to return a dictionary that will be merged in the meta_info attribute of the order.
You will receive the request triggering the order creation as the ``request`` keyword argument.

As with all event-plugin signals, the ``sender`` keyword argument will contain the event.
"""
checkout_confirm_page_content = EventPluginSignal()
"""
Arguments: 'request'

This signals allows you to add HTML content to the confirmation page that is presented at the
end of the checkout process, just before the order is being created.

As with all plugin signals, the ``sender`` keyword argument will contain the event. A ``request``
argument will contain the request object.
"""

fee_calculation_for_cart = EventPluginSignal()
"""
Arguments: 'request', 'invoice_address', 'total', 'positions'

This signals allows you to add fees to a cart. You are expected to return a list of ``OrderFee``
objects that are not yet saved to the database (because there is no order yet).

As with all plugin signals, the ``sender`` keyword argument will contain the event. A ``request``
argument will contain the request object and ``invoice_address`` the invoice address (useful for
tax calculation). The ``total`` keyword argument will contain the total cart sum without any fees.
You should not rely on this ``total`` value for fee calculations as other fees might interfere.
The ``positions`` argument will contain a list or queryset of ``CartPosition`` objects.
"""

contact_form_fields = EventPluginSignal()
"""
This signals allows you to add form fields to the contact form that is presented during checkout
and by default only asks for the email address. You are supposed to return a dictionary of
form fields with globally unique keys. The validated form results will be saved into the
``contact_form_data`` entry of the order's meta_info dictionary.

As with all plugin signals, the ``sender`` keyword argument will contain the event. A ``request``
argument will contain the request object.
"""

contact_form_fields_overrides = EventPluginSignal()
"""
Arguments: ``request``, ``order``

This signal allows you to override fields of the contact form that is presented during checkout
and by default only asks for the email address. It is also being used for the invoice address
form. You are supposed to return a dictionary of dictionaries with globally unique keys. The
value-dictionary should contain one or more of the following keys: ``initial``, ``disabled``,
``validators``. The key of the dictionary should be the name of the form field.

As with all plugin signals, the ``sender`` keyword argument will contain the event. A ``request``
argument will contain the request object. The ``order`` argument is ``None`` during the checkout
process and contains an order if the customer is trying to change an existing order.
"""

question_form_fields = EventPluginSignal()
"""
Arguments: ``position``

This signals allows you to add form fields to the questions form that is presented during checkout
and by default asks for the questions configured in the backend. You are supposed to return a dictionary
of form fields with globally unique keys. The validated form results will be saved into the
``question_form_data`` entry of the position's meta_info dictionary.

The ``position`` keyword argument will contain either a ``CartPosition`` object or an ``OrderPosition``
object, depending on whether the form is called as part of the order checkout or for changing an order
later.

As with all plugin signals, the ``sender`` keyword argument will contain the event.
"""

question_form_fields_overrides = EventPluginSignal()
"""
Arguments: ``position``, ``request``

This signal allows you to override fields of the questions form that is presented during checkout
and by default only asks for the questions configured in the backend. You are supposed to return a
dictionary of dictionaries with globally unique keys. The value-dictionary should contain one or
more of the following keys: ``initial``, ``disabled``, ``validators``. The key of the dictionary
should be the form field name for system fields (e.g. ``company``), or the question's ``identifier``
for user-defined questions.

The ``position`` keyword argument will contain a ``CartPosition`` or ``OrderPosition`` object.

As with all plugin signals, the ``sender`` keyword argument will contain the event. A ``request``
argument will contain the request object.
"""

order_info = EventPluginSignal()
"""
Arguments: ``order``, ``request``, ``is_order_owner``

This signal is sent out to display additional information on the order detail page

As with all plugin signals, the ``sender`` keyword argument will contain the event.
"""

position_info = EventPluginSignal()
"""
Arguments: ``order``, ``position``, ``request``, ``is_order_owner``

This signal is sent out to display additional information on the position detail page

As with all plugin signals, the ``sender`` keyword argument will contain the event.
"""

order_info_top = EventPluginSignal()
"""
Arguments: ``order``, ``request``, ``is_order_owner``

This signal is sent out to display additional information on top of the order detail page

As with all plugin signals, the ``sender`` keyword argument will contain the event.
"""

position_info_top = EventPluginSignal()
"""
Arguments: ``order``, ``position``, ``request``, ``is_order_owner``

This signal is sent out to display additional information on top of the position detail page

As with all plugin signals, the ``sender`` keyword argument will contain the event.
"""


@receiver(order_info_top, dispatch_uid='venueless_order_info')
def w_order_info(sender: Event, request, order: Order, **kwargs):
    if not kwargs.get('is_order_owner', True):
        return
    if (
        (
            order.status != Order.STATUS_PAID
            and not (order.status == Order.STATUS_PENDING and sender.settings.venueless_allow_pending)
        )
        or not order.positions.exists()
        or not sender.settings.venueless_secret
        or not sender.settings.get('venueless_show_public_link', False)
    ):
        return

    positions = [p for p in order.positions.filter(product__admission=True, addon_to__isnull=True)]
    positions = [
        p
        for p in positions
        if (
            (
                not sender.settings.venueless_start
                or sender.settings.venueless_start.datetime(p.subevent or sender) <= now()
            )
            and (sender.settings.venueless_all_products or p.product_id in (p.event.settings.venueless_products or []))
        )
    ]
    if not positions:
        return

    join_position = None
    if request.user.is_authenticated:
        user_email = normalize_email_for_token(request.user.email)
        eligible_for_user = [p for p in positions if position_belongs_to_user(p, user_email)]
        if eligible_for_user:
            eligible_for_user.sort(
                key=lambda p: (
                    0 if normalize_email_for_token(p.attendee_email) == user_email else 1,
                    p.positionid,
                )
            )
            join_position = eligible_for_user[0]
    else:
        join_position = positions[0]

    template = get_template('pretix_venueless/order_info.html')
    ctx = {
        'order': order,
        'event': sender,
        'positions': positions,
        'join_position': join_position,
    }
    return template.render(ctx, request=request)


@receiver(position_info_top, dispatch_uid='venueless_position_info')
def w_pos_info(sender: Event, request, order: Order, position, **kwargs):
    if not kwargs.get('is_order_owner', True):
        return
    if (
        (
            order.status != Order.STATUS_PAID
            and not (order.status == Order.STATUS_PENDING and sender.settings.venueless_allow_pending)
        )
        or not order.positions.exists()
        or position.canceled
        or not position.product.admission
        or (
            not sender.settings.venueless_all_products
            and position.product_id not in (position.event.settings.venueless_products or [])
        )
        or not sender.settings.venueless_secret
        or not sender.settings.get('venueless_show_public_link', False)
    ):
        return

    if (
        sender.settings.venueless_start
        and sender.settings.venueless_start.datetime(position.subevent or sender) > now()
    ):
        positions = []
    else:
        positions = [position]

    user_email = request.user.email if request and request.user.is_authenticated else None
    join_position = (
        position if (positions and (user_email is None or position_belongs_to_user(position, user_email))) else None
    )

    template = get_template('pretix_venueless/order_info.html')
    ctx = {
        'order': order,
        'event': sender,
        'positions': positions,
        'join_position': join_position,
    }
    return template.render(ctx, request=request)


@receiver(signal=event_copy_data, dispatch_uid='venueless_event_copy_data')
def venueless_event_copy_data(sender, other, product_map, question_map, **kwargs):
    clone_options = kwargs.get('clone_options') or {}
    if not clone_options.get('clone_ticketing_data', True):
        return

    sender.settings['venueless_products'] = [
        product_map[product].pk
        for product in other.settings.get('venueless_products', default=[])
        if product in product_map
    ]
    sender.settings['venueless_questions'] = [
        question_map[q].pk for q in other.settings.get('venueless_questions', default=[]) if q in question_map
    ]


@receiver(signal=product_copy_data, dispatch_uid='venueless_product_copy_data')
def venueless_product_copy_data(sender, source, target, **kwargs):
    products = sender.settings.get('venueless_products') or []
    if target.pk not in products:
        products.append(target.pk)
        sender.settings['venueless_products'] = products


process_request = EventPluginSignal()
"""
Arguments: ``request``

This signal is sent out whenever a request is made to a event presale page. Most of the
time, this will be called from the middleware layer (except on plugin-provided pages
this will be called by the @event_view decorator). Similarly to Django's process_request
middleware method, if you return a Response, that response will be used and the request
won't be processed any further down the stack.

WARNING: Be very careful about using this signal as listening to it makes it really
easy to cause serious performance problems.

As with all plugin signals, the ``sender`` keyword argument will contain the event.
"""

process_response = EventPluginSignal()
"""
Arguments: ``request``, ``response``

This signal is sent out whenever a response is sent from a event presale page. Most of
the time, this will be called from the middleware layer (except on plugin-provided pages
this will be called by the @event_view decorator). Similarly to Django's process_response
middleware method you must return a response object, that will be passed further up the
stack to other handlers of the signal. If you do not want to alter the response, just
return the ``response`` parameter.

WARNING: Be very careful about using this signal as listening to it makes it really
easy to cause serious performance problems.

As with all plugin signals, the ``sender`` keyword argument will contain the event.
"""

front_page_top = EventPluginSignal()
"""
Arguments: ``request``, ``subevent``

This signal is sent out to display additional information on the frontpage above the list
of products and but below a custom frontpage text.

As with all plugin signals, the ``sender`` keyword argument will contain the event. The
receivers are expected to return HTML.
"""

render_seating_plan = EventPluginSignal()
"""
Arguments: ``request``, ``subevent``, ``voucher``

This signal is sent out to render a seating plan, if one is configured for the specific event.
You will be passed the ``request`` as a keyword argument. If applicable, a ``subevent`` or
``voucher`` argument might be given.

As with all plugin signals, the ``sender`` keyword argument will contain the event. The
receivers are expected to return HTML.
"""

front_page_bottom = EventPluginSignal()
"""
Arguments: ``request``, ``subevent``

This signal is sent out to display additional information on the frontpage below the list
of products.

As with all plugin signals, the ``sender`` keyword argument will contain the event. The
receivers are expected to return HTML.
"""

front_page_bottom_widget = EventPluginSignal()
"""
Arguments: ``request``, ``subevent``

This signal is sent out to display additional information on the frontpage below the list
of products if the front page is shown in the widget.

As with all plugin signals, the ``sender`` keyword argument will contain the event. The
receivers are expected to return HTML.
"""

front_page_after_content = EventPluginSignal()
"""
Arguments: ``request``, ``subevent``

This signal is sent out to display additional information at the very bottom of the
frontpage, below tickets, vouchers, order links, and other standard content.

As with all plugin signals, the ``sender`` keyword argument will contain the event. The
receivers are expected to return HTML.
"""

checkout_all_optional = EventPluginSignal()
"""
Arguments: 'request'

If any receiver of this signal returns ``True``, all input fields during checkout (contact data,
invoice address, confirmations) will be optional, except for questions. Use with care!

As with all plugin signals, the ``sender`` keyword argument will contain the event. A ``request``
argument will contain the request object.
"""

product_description = EventPluginSignal()
"""
Arguments: ``product``, ``variation``

This signal is sent out when the description of an product or variation is rendered and allows you to append
additional text to the description. You are passed the ``product`` and ``variation`` and expected to return
HTML.
"""
