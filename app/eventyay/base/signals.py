import functools
import logging
import warnings
from collections.abc import Callable
from typing import Any

import django.dispatch
from django.apps import apps
from django.conf import settings
from django.dispatch.dispatcher import NO_RECEIVERS

from .models import Event, GlobalPluginConfig


app_cache = {}
logger = logging.getLogger(__name__)


def _populate_app_cache():
    global app_cache
    apps.check_apps_ready()
    for ac in apps.app_configs.values():
        app_cache[ac.name] = ac


@functools.lru_cache(maxsize=1000)
def resolve_app_for_module(module_path: str):
    """
    Thread-safe cached resolution of Django app for a given module path.

    Args:
        module_path: The module path to resolve (e.g., 'eventyay.plugins.badges')

    Returns:
        The Django AppConfig or None if not found
    """
    if not app_cache:
        _populate_app_cache()

    searchpath = module_path
    while True:
        app = app_cache.get(searchpath)
        if '.' not in searchpath or app:
            return app
        searchpath, _ = searchpath.rsplit('.', 1)


def check_plugin_active(sender, app, is_core_module, excluded_plugins, get_plugin_list_callable):
    """
    Shared helper to determine if a plugin/core module should be active.

    This centralizes the enable/disable logic:
    - If app.name is in sender.available_plugins → it's a plugin, must be enabled
    - If app.name is NOT in sender.available_plugins → it's a pure core module, always active
    - All are subject to exclusion list and compatibility checks

    Args:
        sender: Event instance or None
        app: Django AppConfig or None
        is_core_module: Boolean indicating if this is a core module by path
        excluded_plugins: List of excluded plugin names
        get_plugin_list_callable: Callable that accepts sender and returns plugin list
                                  (e.g., lambda s: s.get_plugins() or lambda s: s.plugin_list)

    Returns:
        Boolean indicating if the receiver should be active
    """
    # If no sender (no event context) and it's a core module, allow it
    # This handles core modules that work outside of event context
    if sender is None and is_core_module:
        return True

    # Track plugin metadata when we have a sender and resolved app
    if sender and app:
        # Performance optimization: fast-path for events with no plugins
        plugin_list = get_plugin_list_callable(sender)
        if not plugin_list:
            # No plugins enabled at all - only core modules can be active
            if is_core_module:
                return True
            return False

        # Get the list of all available plugins (enabled + disabled)
        available_plugins = getattr(sender, 'available_plugins', {})

        # Check if this receiver's app is actually a plugin
        is_plugin = app.name in available_plugins

        if is_plugin:
            # This is a plugin - check if it's enabled in the event's plugin list
            enabled_plugins = get_plugin_list_callable(sender)
            if app.name in enabled_plugins:
                # Plugin is enabled - check exclusions and compatibility
                if app.name not in excluded_plugins:
                    if not hasattr(app, 'compatibility_errors') or not app.compatibility_errors:
                        return True
                # Plugin is enabled but excluded or has compatibility errors
                return False
            else:
                # Plugin exists but is NOT enabled - must not be activated
                return False
        else:
            # NOT a plugin at all - it's a pure core module
            # Core modules that are not plugins should always be active
            if app.name not in excluded_plugins:
                if not hasattr(app, 'compatibility_errors') or not app.compatibility_errors:
                    return True
            return False

    # Handle core modules where app resolution failed (app is None)
    # These should still be active as they match CORE_MODULES by path
    if is_core_module and not app:
        return True

    return False


class EventPluginSignal(django.dispatch.Signal):
    """
    This is an extension to Django's built-in signals which differs in a way that it sends
    out its events only to receivers which belong to plugins that are enabled for the given
    Event.
    """

    def get_live_receivers(self, sender):
        receivers = self._live_receivers(sender)
        if not receivers:
            return []
        return receivers[0]

    def _is_active(self, sender, receiver, _disabled=None, _platform_managed=None):
        if sender is None:
            return True

        module_path = receiver.__module__
        is_core_module = any(module_path.startswith(cm) for cm in settings.CORE_MODULES)

        app = resolve_app_for_module(module_path)

        if app and hasattr(app, 'EventyayPluginMeta'):
            disabled = _disabled if _disabled is not None else GlobalPluginConfig.get_disabled_modules()
            if app.name in disabled:
                return False
            managed = _platform_managed if _platform_managed is not None else GlobalPluginConfig.get_platform_managed_modules()
            if app.name in managed:
                return True

        return check_plugin_active(sender, app, is_core_module, settings.EVENTYAY_PLUGINS_EXCLUDE, lambda s: s.get_plugins())

    def send(self, sender: Event, **named) -> list[tuple[Callable, Any]]:
        """
        Send signal from sender to all connected receivers that belong to
        plugins enabled for the given Event.

        sender is required to be an instance of ``pretix.base.models.Event``.
        """
        if sender and not isinstance(sender, Event):
            raise ValueError('Sender needs to be an event.')

        responses = []
        if not self.receivers or self.sender_receivers_cache.get(sender) is NO_RECEIVERS:
            return responses

        if not app_cache:
            _populate_app_cache()

        disabled = GlobalPluginConfig.get_disabled_modules()
        managed = GlobalPluginConfig.get_platform_managed_modules()
        for receiver in self.get_live_receivers(sender):
            if self._is_active(sender, receiver, _disabled=disabled, _platform_managed=managed):
                response = receiver(signal=self, sender=sender, **named)
                responses.append((receiver, response))
        return responses

    def send_chained(self, sender: Event, chain_kwarg_name, **named) -> list[tuple[Callable, Any]]:
        """
        Send signal from sender to all connected receivers. The return value of the first receiver
        will be used as the keyword argument specified by ``chain_kwarg_name`` in the input to the
        second receiver and so on. The return value of the last receiver is returned by this method.

        sender is required to be an instance of ``pretix.base.models.Event``.
        """
        if sender and not isinstance(sender, Event):
            raise ValueError('Sender needs to be an event.')

        response = named.get(chain_kwarg_name)
        if not self.receivers or self.sender_receivers_cache.get(sender) is NO_RECEIVERS:
            return response

        if not app_cache:
            _populate_app_cache()

        disabled = GlobalPluginConfig.get_disabled_modules()
        managed = GlobalPluginConfig.get_platform_managed_modules()
        for receiver in self.get_live_receivers(sender):
            if self._is_active(sender, receiver, _disabled=disabled, _platform_managed=managed):
                named[chain_kwarg_name] = response
                response = receiver(signal=self, sender=sender, **named)
        return response

    def send_robust(self, sender: Event, **named) -> list[tuple[Callable, Any]]:
        """
        Send signal from sender to all connected receivers. If a receiver raises an exception
        instead of returning a value, the exception is included as the result instead of
        stopping the response chain at the offending receiver.

        sender is required to be an instance of ``pretix.base.models.Event``.
        """
        if sender and not isinstance(sender, Event):
            raise ValueError('Sender needs to be an event.')

        responses = []
        if not self.receivers or self.sender_receivers_cache.get(sender) is NO_RECEIVERS:
            return []

        if not app_cache:
            _populate_app_cache()

        disabled = GlobalPluginConfig.get_disabled_modules()
        managed = GlobalPluginConfig.get_platform_managed_modules()
        for receiver in self.get_live_receivers(sender):
            if self._is_active(sender, receiver, _disabled=disabled, _platform_managed=managed):
                try:
                    response = receiver(signal=self, sender=sender, **named)
                except Exception as err:
                    responses.append((receiver, err))
                else:
                    responses.append((receiver, response))
        return responses


class GlobalSignal(django.dispatch.Signal):
    def send_chained(self, sender: Event, chain_kwarg_name, **named) -> list[tuple[Callable, Any]]:
        """
        Send signal from sender to all connected receivers. The return value of the first receiver
        will be used as the keyword argument specified by ``chain_kwarg_name`` in the input to the
        second receiver and so on. The return value of the last receiver is returned by this method.

        """
        response = named.get(chain_kwarg_name)
        if not self.receivers or self.sender_receivers_cache.get(sender) is NO_RECEIVERS:
            return response

        for receiver in self._live_receivers(sender):
            named[chain_kwarg_name] = response
            response = receiver(signal=self, sender=sender, **named)
        return response


class DeprecatedSignal(django.dispatch.Signal):
    def connect(self, receiver, sender=None, weak=True, dispatch_uid=None):
        warnings.warn('This signal is deprecated and will soon be removed', stacklevel=3)
        super().connect(receiver, sender=None, weak=True, dispatch_uid=None)


activitylog_display = EventPluginSignal()
"""
To display an instance of the ``ActivityLog`` model to a human user,
``eventyay.base.signals.activitylog_display`` will be sent out with an ``activitylog``
argument.

The first received response that is not ``None`` will be used to display the log entry
to the user. The receivers are expected to return plain (lazy) text.

As with all event plugin signals, the ``sender`` keyword argument will contain the event.
"""
activitylog_object_link = EventPluginSignal()
"""
To display the relationship of an instance of the ``ActivityLog`` model to another model
to a human user, ``pretalx.common.signals.activitylog_object_link`` will be sent out
with an ``activitylog`` argument.

The first received response that is not ``None`` will be used to display the related object
to the user. The receivers are expected to return an HTML link as a string.
Make sure that any user content in the HTML code you return is properly escaped!

As with all event-plugin signals, the ``sender`` keyword argument will contain the event.
"""

event_live_issues = EventPluginSignal()
"""
This signal is sent out to determine whether an event can be taken live. If you want to
prevent the event from going live, return a string that will be displayed to the user
as the error message. If you don't, your receiver should return ``None``.

As with all event-plugin signals, the ``sender`` keyword argument will contain the event.
"""


register_payment_providers = EventPluginSignal()
"""
This signal is sent out to get all known payment providers. Receivers should return a
subclass of pretix.base.payment.BasePaymentProvider or a list of these

As with all event-plugin signals, the ``sender`` keyword argument will contain the event.
"""

register_mail_placeholders = EventPluginSignal()
"""
This signal is sent out to get all known email text placeholders. Receivers should return
an instance of a subclass of pretix.base.email.BaseMailTextPlaceholder or a list of these.

As with all event-plugin signals, the ``sender`` keyword argument will contain the event.
"""

register_html_mail_renderers = EventPluginSignal()
"""
This signal is sent out to get all known HTML email renderers. Receivers should return a
subclass of pretix.base.email.BaseHTMLMailRenderer or a list of these

As with all event-plugin signals, the ``sender`` keyword argument will contain the event.
"""

register_invoice_renderers = EventPluginSignal()
"""
This signal is sent out to get all known invoice renderers. Receivers should return a
subclass of pretix.base.invoice.BaseInvoiceRenderer or a list of these

As with all event-plugin signals, the ``sender`` keyword argument will contain the event.
"""

register_ticket_secret_generators = EventPluginSignal()
"""
This signal is sent out to get all known ticket secret generators. Receivers should return a
subclass of ``pretix.base.secrets.BaseTicketSecretGenerator`` or a list of these

As with all event-plugin signals, the ``sender`` keyword argument will contain the event.
"""

register_data_shredders = EventPluginSignal()
"""
This signal is sent out to get all known data shredders. Receivers should return a
subclass of pretix.base.shredder.BaseDataShredder or a list of these

As with all event-plugin signals, the ``sender`` keyword argument will contain the event.
"""

register_ticketing_anonymizers = django.dispatch.Signal()
"""
This signal is sent out to get all known ticketing anonymizers. Receivers should return a
subclass of ``eventyay.base.anonymizer.BaseTicketingAnonymizer`` or a list of these.

Anonymizers replace the identity of buyers and attendees in data they own. They never delete
records. To participate in encrypted trash they implement snapshot(order) and
restore(order, data). See BaseTicketingAnonymizer for the contract.

Unlike most event plugin signals, this one reaches every receiver whether or not the plugin is
enabled for the event, because the data a plugin stored stays in the database after the plugin
has been disabled. The ``sender`` keyword argument contains the event.
"""

ticketing_data_restored = django.dispatch.Signal()
"""
Sent with the event as sender and the anonymization run as ``run`` inside the
restore transaction. Receivers may update database state in that transaction.
"""

register_ticket_outputs = EventPluginSignal()
"""
This signal is sent out to get all known ticket outputs. Receivers should return a
subclass of pretix.base.ticketoutput.BaseTicketOutput

As with all event-plugin signals, the ``sender`` keyword argument will contain the event.
"""

register_notification_types = EventPluginSignal()
"""
This signal is sent out to get all known notification types. Receivers should return an
instance of a subclass of pretix.base.notifications.NotificationType or a list of such
instances.

As with all event-plugin signals, the ``sender`` keyword argument will contain the event,
however for this signal, the ``sender`` **may also be None** to allow creating the general
notification settings!
"""

register_sales_channels = django.dispatch.Signal()
"""
This signal is sent out to get all known sales channels types. Receivers should return an
instance of a subclass of ``pretix.base.channels.SalesChannel`` or a list of such
instances.
"""

register_data_exporters = EventPluginSignal()
"""
This signal is sent out to get all known data exporters. Receivers should return a
subclass of pretix.base.exporter.BaseExporter

As with all event-plugin signals, the ``sender`` keyword argument will contain the event.
"""

register_multievent_data_exporters = django.dispatch.Signal()
"""
Arguments: ``event``

This signal is sent out to get all known data exporters, which support exporting data for
multiple events. Receivers should return a subclass of pretix.base.exporter.BaseExporter

The ``sender`` keyword argument will contain an organizer.
"""

validate_order = EventPluginSignal()
"""
Arguments: ``payment_provider``, ``positions``, ``email``, ``locale``, ``invoice_address``,
``meta_info``, ``customer``

This signal is sent out when the user tries to confirm the order, before we actually create
the order. It allows you to inspect the cart positions. Your return value will be ignored,
but you can raise an OrderError with an appropriate exception message if you like to block
the order. We strongly discourage making changes to the order here.

As with all event-plugin signals, the ``sender`` keyword argument will contain the event.
"""

validate_cart = EventPluginSignal()
"""
Arguments: ``positions``

This signal is sent out before the user starts checkout. It includes an iterable
with the current CartPosition objects.
The response of receivers will be ignored, but you can raise a CartError with an
appropriate exception message.

As with all event-plugin signals, the ``sender`` keyword argument will contain the event.
"""

validate_cart_addons = EventPluginSignal()
"""
Arguments: ``addons``, ``base_position``, ``iao``

This signal is sent when a user tries to select a combination of addons. In contrast to
``validate_cart``, this is executed before the cart is actually modified. You are passed
an argument ``addons`` containing a dict of ``(product, variation or None) → count`` tuples as well
as the ``ProductAddOn`` object as the argument ``iao`` and the base cart position as
``base_position``.

The response of receivers will be ignored, but you can raise a CartError with an
appropriate exception message.

As with all event-plugin signals, the ``sender`` keyword argument will contain the event.
"""

order_placed = EventPluginSignal()
"""
Arguments: ``order``

This signal is sent out every time an order is placed. The order object is given
as the first argument. This signal is *not* sent out if an order is created through
splitting an existing order, so you can not expect to see all orders by listening
to this signal.

As with all event-plugin signals, the ``sender`` keyword argument will contain the event.
"""

order_paid = EventPluginSignal()
"""
Arguments: ``order``

This signal is sent out every time an order is paid. The order object is given
as the first argument. This signal is *not* sent out if an order is marked as paid
because an already-paid order has been split.

As with all event-plugin signals, the ``sender`` keyword argument will contain the event.
"""

order_canceled = EventPluginSignal()
"""
Arguments: ``order``

This signal is sent out every time an order is canceled. The order object is given
as the first argument.

As with all event-plugin signals, the ``sender`` keyword argument will contain the event.
"""

order_reactivated = EventPluginSignal()
"""
Arguments: ``order``

This signal is sent out every time a canceled order is reactivated. The order object is given
as the first argument.

As with all event-plugin signals, the ``sender`` keyword argument will contain the event.
"""

order_expired = EventPluginSignal()
"""
Arguments: ``order``

This signal is sent out every time an order is marked as expired. The order object is given
as the first argument.

As with all event-plugin signals, the ``sender`` keyword argument will contain the event.
"""

order_modified = EventPluginSignal()
"""
Arguments: ``order``

This signal is sent out every time an order's information is modified. The order object is given
as the first argument.

As with all event-plugin signals, the ``sender`` keyword argument will contain the event.
"""

order_changed = EventPluginSignal()
"""
Arguments: ``order``

This signal is sent out every time an order's content is changed. The order object is given
as the first argument.

As with all event-plugin signals, the ``sender`` keyword argument will contain the event.
"""

order_approved = EventPluginSignal()
"""
Arguments: ``order``

This signal is sent out every time an order is being approved. The order object is given
as the first argument.

As with all event-plugin signals, the ``sender`` keyword argument will contain the event.
"""

order_denied = EventPluginSignal()
"""
Arguments: ``order``

This signal is sent out every time an order is being denied. The order object is given
as the first argument.

As with all event-plugin signals, the ``sender`` keyword argument will contain the event.
"""

order_gracefully_delete = EventPluginSignal()
"""
Arguments: ``order``

This signal is sent out every time a test-mode order is being deleted. The order object
is given as the first argument.

Any plugin receiving this signals is supposed to perform any cleanup necessary at this
point, so that the underlying order has no more external constraints that would inhibit
the deletion of the order.

As with all event-plugin signals, the ``sender`` keyword argument will contain the event.
"""

checkin_created = EventPluginSignal()
"""
Arguments: ``checkin``

This signal is sent out every time a check-in is created (i.e. an order position is marked as
checked in). It is not send if the position was already checked in and is force-checked-in a second time.
The check-in object is given as the first argument

As with all event-plugin signals, the ``sender`` keyword argument will contain the event.
"""

logentry_display = EventPluginSignal()
"""
Arguments: ``logentry``

To display an instance of the ``LogEntry`` model to a human user,
``pretix.base.signals.logentry_display`` will be sent out with a ``logentry`` argument.

The first received response that is not ``None`` will be used to display the log entry
to the user. The receivers are expected to return plain text.

As with all event-plugin signals, the ``sender`` keyword argument will contain the event.
"""

logentry_object_link = EventPluginSignal()
"""
Arguments: ``logentry``

To display the relationship of an instance of the ``LogEntry`` model to another model
to a human user, ``pretix.base.signals.logentry_object_link`` will be sent out with a
``logentry`` argument.

The first received response that is not ``None`` will be used to display the related object
to the user. The receivers are expected to return a HTML link. The internal implementation
builds the links like this::

    a_text = _('Tax rule {val}')
    a_map = {
        'href': reverse('control:event.settings.tax.edit', kwargs={
            'event': sender.slug,
            'organizer': sender.organizer.slug,
            'rule': logentry.content_object.id
        }),
        'val': escape(logentry.content_object.name),
    }
    a_map['val'] = '<a href="{href}">{val}</a>'.format_map(a_map)
    return a_text.format_map(a_map)

Make sure that any user content in the HTML code you return is properly escaped!
As with all event-plugin signals, the ``sender`` keyword argument will contain the event.
"""

requiredaction_display = EventPluginSignal()
"""
Arguments: ``action``, ``request``

To display an instance of the ``RequiredAction`` model to a human user,
``pretix.base.signals.requiredaction_display`` will be sent out with a ``action`` argument.
You will also get the current ``request`` in a different argument.

The first received response that is not ``None`` will be used to display the log entry
to the user. The receivers are expected to return HTML code.

As with all event-plugin signals, the ``sender`` keyword argument will contain the event.
"""

event_copy_data = EventPluginSignal()
"""
Arguments: "other", ``tax_map``, ``category_map``, ``product_map``, ``question_map``, ``variation_map``,
``checkin_list_map``

This signal is sent out when a new event is created as a clone of an existing event, i.e.
the settings from the older event are copied to the newer one. You can listen to this
signal to copy data or configuration stored within your plugin's models as well.

You don't need to copy data inside the general settings storage which is cloned automatically,
but you might need to modify that data.

The ``sender`` keyword argument will contain the event of the **new** event. The ``other``
keyword argument will contain the event to **copy from**. The keyword arguments
``tax_map``, ``category_map``, ``product_map``, ``question_map``, ``variation_map`` and
``checkin_list_map`` contain mappings from object IDs in the original event to objects
in the new event of the respective types.
"""

product_copy_data = EventPluginSignal()
"""
Arguments: ``source``, ``target``

This signal is sent out when a new product is created as a clone of an existing product, i.e.
the settings from the older product are copied to the newer one. You can listen to this
signal to copy data or configuration stored within your plugin's models as well.

The ``sender`` keyword argument will contain the event. The ``target`` will contain the product to
copy to, the ``source`` keyword argument will contain the product to **copy from**.
"""

periodic_task = django.dispatch.Signal()
"""
Sent whenever the periodic task runner executes (Celery beat or ``runperiodic``).

This is a regular Django signal, not an ``EventPluginSignal``. The interval is
not sharply defined; it can be anything between a minute and a day. Receivers
must be idempotent, so extra sends do not change the result.

This is the canonical periodic-task signal. Import it from
``eventyay.base.signals``. ``eventyay.common.signals.periodic_task`` is a
deprecated alias of this same object.
"""

register_global_settings = django.dispatch.Signal()
"""
All plugins that are installed may send fields for the global settings form, as
an OrderedDict of (setting name, form field).
"""

register_image_backfill_targets = django.dispatch.Signal()
"""
This is a regular django signal (not an event plugin signal) that the ``backfill_images``
management command sends out to collect image fields from installed plugins, so their
stored uploads are compressed by the same pipeline as core's.

Receivers should return a dict mapping a target name to a tuple of
``(model, field_name, generate_thumbnail)``, optionally followed by ``raster_only``,
in the same format as ``IMAGE_TARGETS`` in that command. Set ``raster_only`` for file
fields that may hold non-image uploads, such as question answers. The target names
become choices of the command's ``--model`` option, so prefix them with your plugin
name. A name that core or another plugin already uses is ignored, and so is a target
whose model field is already registered or isn't a file field on that model.
"""

order_fee_calculation = EventPluginSignal()
"""
Arguments: ``positions``, ``invoice_address``, ``meta_info``, ``total``, ``gift_cards``

This signals allows you to add fees to an order while it is being created. You are expected to
return a list of ``OrderFee`` objects that are not yet saved to the database
(because there is no order yet).

As with all plugin signals, the ``sender`` keyword argument will contain the event. A ``positions``
argument will contain the cart positions and ``invoice_address`` the invoice address (useful for
tax calculation). The argument ``meta_info`` contains the order's meta dictionary. The ``total``
keyword argument will contain the total cart sum without any fees. You should not rely on this
``total`` value for fee calculations as other fees might interfere. The ``gift_cards`` argument lists
the gift cards in use.
"""

order_fee_type_name = EventPluginSignal()
"""
Arguments: ``request``, ``fee``

This signals allows you to return a human-readable description for a fee type based on the ``fee_type``
and ``internal_type`` attributes of the ``OrderFee`` model that you get as keyword arguments. You are
expected to return a string or None, if you don't know about this fee.

As with all plugin signals, the ``sender`` keyword argument will contain the event.
"""

allow_ticket_download = EventPluginSignal()
"""
Arguments: ``order``

This signal is sent out to check if tickets for an order can be downloaded. If any receiver returns false,
a download will not be offered.

As with all event-plugin signals, the ``sender`` keyword argument will contain the event.
"""

email_filter = EventPluginSignal()
"""
Arguments: ``message``, ``order``, ``user``

This signal allows you to implement a middleware-style filter on all outgoing emails. You are expected to
return a (possibly modified) copy of the message object passed to you.

As with all event-plugin signals, the ``sender`` keyword argument will contain the event.
The ``message`` argument will contain an ``EmailMultiAlternatives`` object.
If the email is associated with a specific order, the ``order`` argument will be passed as well, otherwise
it will be ``None``.
If the email is associated with a specific user, e.g. a notification email, the ``user`` argument will be passed as
well, otherwise it will be ``None``.
"""

global_email_filter = GlobalSignal()
"""
Arguments: ``message``, ``order``, ``user``, ``customer``, ``organizer``

This signal allows you to implement a middleware-style filter on all outgoing emails. You are expected to
return a (possibly modified) copy of the message object passed to you.

This signal is called on all events and even if there is no known event. ``sender`` is an event or None.
The ``message`` argument will contain an ``EmailMultiAlternatives`` object.
If the email is associated with a specific order, the ``order`` argument will be passed as well, otherwise
it will be ``None``.
If the email is associated with a specific user, e.g. a notification email, the ``user`` argument will be passed as
well, otherwise it will be ``None``.
"""


layout_text_variables = EventPluginSignal()
"""
This signal is sent out to collect variables that can be used to display text in ticket-related PDF layouts.
Receivers are expected to return a dictionary with globally unique identifiers as keys and more
dictionaries as values that contain keys like in the following example::

    return {
        "product": {
            "label": _("Product name"),
            "editor_sample": _("Sample product"),
            "evaluate": lambda orderposition, order, event: str(orderposition.product)
        }
    }

The ``evaluate`` member will be called with the order position, order and event as arguments. The event might
also be a subevent, if applicable.
"""


layout_image_variables = EventPluginSignal()
"""
This signal is sent out to collect variables that can be used to display dynamic images in ticket-related PDF layouts.
Receivers are expected to return a dictionary with globally unique identifiers as keys and more
dictionaries as values that contain keys like in the following example::

    return {
        "profile": {
            "label": _("Profile picture"),
            "evaluate": lambda orderposition, order, event: ContentFile(b"some-image-data"),
            "etag": lambda orderposition, order, event: hash(b"some-image-data")
        }
    }

The ``evaluate`` member will be called with the order position, order and event as arguments. The event might
also be a subevent, if applicable. The return value of ``evaluate`` should be an instance of Django's ``File``
class and point to a valid JPEG or PNG file. If no image is available, ``evaluate`` should return ``None``.

The ``etag`` member will be called with the same arguments as ``evaluate`` but should return a ``str`` value
uniquely identifying the version of the file. This can be a hash of the file, but can also be something else.
If no image is available, ``etag`` should return ``None``. In some cases, this can speed up the implementation.
"""


timeline_events = EventPluginSignal()
"""
This signal is sent out to collect events for the time line shown on event dashboards. You are passed
a ``subevent`` argument which might be none and you are expected to return a list of instances of
``pretix.base.timeline.TimelineEvent``, which is a ``namedtuple`` with the fields ``event``, ``subevent``,
``datetime``, ``description`` and ``edit_url``.
"""


quota_availability = EventPluginSignal()
"""
Arguments: ``quota``, ``result``, ``count_waitinglist``

This signal allows you to modify the availability of a quota. You are passed the ``quota`` and an
``availability`` result calculated by pretix code or other plugins. ``availability`` is a tuple
with the first entry being one of the ``Quota.AVAILABILITY_*`` constants and the second entry being
the number of available tickets (or ``None`` for unlimited). You are expected to return a value
of the same type. The parameter ``count_waitinglists`` specifies whether waiting lists should be taken
into account.

**Warning: Use this signal with great caution, it allows you to screw up the performance of the
system really bad.** Also, keep in mind that your response is subject to caching and out-of-date
quotas might be used for display (not for actual order processing).
"""

order_split = EventPluginSignal()
"""
Arguments: ``original``, ``split_order``

This signal is sent out when an order is split into two orders and allows you to copy related models
to the new order. You will be passed the old order as ``original`` and the new order as ``split_order``.
"""

invoice_line_text = EventPluginSignal()
"""
Arguments: ``position``

This signal is sent out when an invoice is built for an order. You can return additional text that
should be shown on the invoice for the given ``position``.
"""

order_import_columns = EventPluginSignal()
"""
This signal is sent out if the user performs an import of orders from an external source. You can use this
to define additional columns that can be read during import. You are expected to return a list of instances of
``ImportColumn`` subclasses.

As with all event-plugin signals, the ``sender`` keyword argument will contain the event.
"""

validate_event_settings = EventPluginSignal()
"""
Arguments: ``settings_dict``

This signal is sent out if the user performs an update of event settings through the API or web interface.
You are passed a ``settings_dict`` dictionary with the new state of the event settings object and are expected
to raise a ``django.core.exceptions.ValidationError`` if the new state is not valid.
You can not modify the dictionary. This is only recommended to use if you have multiple settings
that can only be validated together. To validate individual settings, pass a validator to the
serializer field instead.

As with all event-plugin signals, the ``sender`` keyword argument will contain the event.
"""

api_event_settings_fields = EventPluginSignal()
"""
This signal is sent out to collect serializable settings fields for the API. You are expected to
return a dictionary mapping names of attributes in the settings store to DRF serializer field instances.

As with all event-plugin signals, the ``sender`` keyword argument will contain the event.
"""


entitlement_check = django.dispatch.Signal()
"""
Sent to check if a capability is allowed for an organizer.
Sender is an ``Organizer`` instance.
Kwargs: ``capability`` (str), ``event`` (Event or None), ``quantity`` (int).
Receivers must accept **kwargs and return an ``EntitlementDecision`` object or a boolean.
"""

entitlement_usage_recorded = django.dispatch.Signal()
"""
Sent to record usage of a specific capability.
Sender is an ``Organizer`` instance.
Kwargs: ``capability`` (str), ``quantity`` (number), ``unit`` (str),
``source_type`` (str), ``source_id`` (str), ``idempotency_key`` (str),
``event`` (Event or None), ``metadata`` (dict or None).
Receivers must accept **kwargs.
"""

register_entitlements = django.dispatch.Signal()
"""
Sent to collect all available capabilities.
Receivers should return a dictionary of capabilities they define or enforce.
Sender is None.
"""

platform_fee_policy = django.dispatch.Signal()
"""
Sent to resolve an optional platform fee policy for a payment.
Sender is the ``Event`` instance. Kwargs are ``order`` and ``payment``.
Receivers should return a ``PlatformFeePolicy`` or ``None`` when they do not
provide a fee. Only one receiver may provide a policy.
"""

legacy_billing_collection_disabled = django.dispatch.Signal()
"""
Sent to determine whether Core's legacy organizer billing collector is disabled.
Receivers return ``True`` when another installed component owns organizer billing.
Sender and the ``organizer`` keyword argument are the Organizer instance.
"""

organizer_billing_payment_method_saved = django.dispatch.Signal()
"""
Sent after an organizer saves a payment method for future off-session billing.
Sender and the ``organizer`` keyword argument are the Organizer instance. Additional
kwargs are ``user``, ``stripe_customer_id`` and ``setup_intent_id``.
"""


def is_legacy_billing_collection_disabled(organizer) -> bool:
    """Return whether an installed component has taken over organizer billing."""
    for receiver, response in legacy_billing_collection_disabled.send_robust(
        sender=organizer,
        organizer=organizer,
    ):
        if isinstance(response, Exception):
            logger.error(
                "Legacy billing ownership provider %s failed",
                getattr(receiver, "__qualname__", repr(receiver)),
                exc_info=response,
            )
            return True
        if response is True:
            return True
    return False
