import logging
from functools import wraps

import stripe
from django.core.exceptions import ValidationError
from django.db import transaction

from eventyay.base.models import BillingInvoice, Organizer
from eventyay.base.models.organizer import OrganizerBillingModel
from eventyay.base.operational_logging import OUTCOME_FAILURE, log_event
from eventyay.base.settings import GlobalSettingsObject


logger = logging.getLogger(__name__)


def stripe_object_to_dict(obj) -> dict:
    """Return a Stripe API object as a dict that supports dict methods such as ``.get()``.

    Before stripe-python 15, ``StripeObject`` subclassed ``dict`` and is returned as is.
    From 15 on it no longer does, and ``to_dict()`` converts it recursively.
    """
    if obj is None:
        return {}
    if isinstance(obj, dict):
        return obj
    return obj.to_dict()


def get_stripe_webhook_secret_key() -> str:
    """
    Retrieve the Stripe webhook secret key.
    @return: A string representing the Stripe webhook secret key.
    """
    gs = GlobalSettingsObject()
    stripe_webhook_secret_key = getattr(gs.settings, 'stripe_webhook_secret_key', None)
    if not stripe_webhook_secret_key:
        logger.error('Stripe webhook secret key not found')
        raise ValidationError('Stripe webhook secret key not found.')
    return stripe_webhook_secret_key


def get_stripe_key(key_type: str) -> str:
    """
    Retrieve the Stripe key.
    @param key_type: A string representing the key type.
    @return: A string representing the Stripe key.
    """
    gs = GlobalSettingsObject()

    try:
        prod_key = getattr(gs.settings, 'payment_stripe_{}_key'.format(key_type), None)
        test_key = getattr(gs.settings, 'payment_stripe_test_{}_key'.format(key_type), None)
    except AttributeError as e:
        logger.error('Missing attribute for Stripe %s key: %s', key_type, str(e))
        raise ValidationError(
            'Missing attribute for Stripe {} key: {}. Please contact the administrator to set the Stripe key.'.format(
                key_type, str(e)
            ),
        )

    if not prod_key and not test_key:
        logger.error('No Stripe %s key found', key_type)
        raise ValidationError('Please contact the administrator to set the Stripe {} key.'.format(key_type))

    logger.info('Get successful %s key', key_type)

    return prod_key or test_key


def get_stripe_secret_key() -> str:
    return get_stripe_key('secret')


def get_stripe_publishable_key() -> str:
    return get_stripe_key('publishable')


def handle_stripe_errors(operation_name: str):
    """
    Handle the Stripe errors.
    @param operation_name: A string representing the operation name.
    @return: A decorator function.
    """

    def decorator(func):
        @wraps(func)
        def wrapper(*args, **kwargs):
            try:
                return func(*args, **kwargs)
            except stripe.error.APIError as e:
                log_event('plugins', 'connection.stripe', OUTCOME_FAILURE, error_code='api_error', backend='stripe')
                logger.error('Stripe API error during %s: %s', operation_name, e)
                raise ValidationError('Stripe service error.')
            except stripe.error.APIConnectionError as e:
                log_event('plugins', 'connection.stripe', OUTCOME_FAILURE, error_code='connection_error', backend='stripe')
                logger.error('API connection error during %s: %s', operation_name, e)
                raise ValidationError('Network communication error.')
            except stripe.error.AuthenticationError as e:
                log_event('plugins', 'connection.stripe', OUTCOME_FAILURE, error_code='auth_error', backend='stripe')
                logger.error('Authentication error during %s: %s', operation_name, e)
                raise ValidationError(
                    'Authentication failed. Please contact the administrator to check the configuration of the Stripe API key.'
                )
            except stripe.error.CardError as e:
                log_event('plugins', 'connection.stripe', OUTCOME_FAILURE, error_code='card_error', backend='stripe')
                logger.error('Card error during %s: %s', operation_name, e)
                raise ValidationError('Card error.')
            except stripe.error.RateLimitError as e:
                log_event('plugins', 'connection.stripe', OUTCOME_FAILURE, error_code='rate_limit', backend='stripe')
                logger.error('Rate limit error during %s: %s', operation_name, e)
                raise ValidationError('Too many requests. Please try again later.')
            except stripe.error.InvalidRequestError as e:
                log_event('plugins', 'connection.stripe', OUTCOME_FAILURE, error_code='invalid_request', backend='stripe')
                logger.error('Invalid request error during %s: %s', operation_name, e)
                if getattr(e, 'code', None) == 'resource_missing':
                    raise ValidationError(
                        'Your saved billing profile or payment method could not be found in Stripe. '
                        'Please contact support to reset your billing profile.'
                    )
                raise ValidationError(
                    'The payment provider could not process this request. '
                    'Please check your billing details in the General tab or contact support.'
                )
            except stripe.error.SignatureVerificationError as e:
                log_event('plugins', 'connection.stripe', OUTCOME_FAILURE, error_code='signature_error', backend='stripe')
                logger.error('Signature verification failed during %s: %s', operation_name, e)
                raise ValidationError('Webhook signature verification failed.')
            except stripe.error.PermissionError as e:
                log_event('plugins', 'connection.stripe', OUTCOME_FAILURE, error_code='permission_error', backend='stripe')
                logger.error('Permission error during %s: %s', operation_name, e)
                raise ValidationError('Permission denied.')
            except stripe.error.IdempotencyError as e:
                log_event('plugins', 'connection.stripe', OUTCOME_FAILURE, error_code='idempotency_error', backend='stripe')
                logger.error('Idempotency error during %s: %s', operation_name, e)
                raise ValidationError('Idempotency error.')
            except stripe.error.StripeError as e:
                log_event('plugins', 'connection.stripe', OUTCOME_FAILURE, error_code='stripe_error', backend='stripe')
                logger.error('Stripe error during %s: %s', operation_name, e)
                raise ValidationError('Payment processing error.')

        return wrapper

    return decorator


@handle_stripe_errors('create_setup_intent')
def create_setup_intent(customer_id: str) -> str:
    """
    Create a setup intent for the customer.
    @param customer_id: A string representing the customer ID.
    @return: A string representing the client secret.
    """
    stripe.api_key = get_stripe_secret_key()
    stripe_setup_intent = stripe.SetupIntent.create(
        customer=customer_id,
        usage='off_session',
        # The billing page and off-session charges expect a card. ``payment_method_types``
        # is rejected from Stripe API 2026-09-30 on; this allowlist works on old and new versions.
        allowed_payment_method_types=['card'],
    )
    logger.info('Created a successful setup intent.')
    billing_settings_updated = OrganizerBillingModel.objects.filter(stripe_customer_id=customer_id).update(
        stripe_setup_intent_id=stripe_setup_intent.id
    )
    if not billing_settings_updated:
        logger.error('No billing settings found for the customer %s', customer_id)
        raise ValidationError('No billing settings found for the customer.')
    return stripe_setup_intent.client_secret


def get_stripe_customer_id(organizer_slug: str) -> str:
    """
    Retrieve the Stripe customer ID.
    @param organizer_slug: A string representing the organizer slug.
    @return: A string representing the Stripe customer ID.
    """
    organizer = Organizer.objects.get(slug=organizer_slug)
    if not organizer:
        logger.error('Organizer %s not found.', organizer_slug)
        raise ValidationError('Organizer {} not found.'.format(organizer_slug))
    billing_settings = OrganizerBillingModel.objects.filter(organizer_id=organizer.id).first()
    if billing_settings and billing_settings.stripe_customer_id:
        return billing_settings.stripe_customer_id
    logger.error(
        'No billing settings or Stripe customer ID found for organizer %s',
        organizer_slug,
    )
    raise ValidationError('No stripe_customer_id found for organizer {}'.format(organizer_slug))


@handle_stripe_errors('create_stripe_customer')
def create_stripe_customer(email: str, name: str):
    """
    Create a Stripe customer.
    @param email: A string representing the email address.
    @param name: A string representing the name.
    @return: A dictionary containing the customer information.
    """
    stripe.api_key = get_stripe_secret_key()
    customer = stripe.Customer.create(
        email=email,
        name=name,
    )
    logger.info('Created a successful customer.')
    return customer


@handle_stripe_errors('update_payment_info')
def update_payment_info(setup_intent_id: str, customer_id: str):
    """
    Update the payment information.
    @param setup_intent_id: A string representing the setup intent ID.
    @param customer_id: A string representing the customer ID.
    @return: A dictionary containing the updated payment information.
    """
    stripe.api_key = get_stripe_secret_key()
    setup_intent = get_setup_intent(setup_intent_id)
    payment_method = setup_intent.payment_method
    if not payment_method:
        logger.error('No payment method found for the setup intent %s', setup_intent_id)
        raise ValidationError('No payment method found for the setup intent.')
    billing_setting_updated = OrganizerBillingModel.objects.filter(stripe_customer_id=customer_id).update(
        stripe_payment_method_id=payment_method
    )
    if not billing_setting_updated:
        logger.error('No billing settings found for the customer %s', customer_id)
        raise ValidationError('No billing settings found for the customer.')
    attach_payment_method_to_customer(payment_method, customer_id)
    customer_info_updated = stripe.Customer.modify(
        customer_id, invoice_settings={'default_payment_method': payment_method}
    )
    logger.info('Updated successful payment information.')
    return customer_info_updated


@handle_stripe_errors('get_payment_method_info')
def get_payment_method_info(stripe_customer_id: str):
    """
    Retrieve the payment method information.
    @param stripe_customer_id: A string representing the customer ID.
    @return: A dictionary containing the payment method information.
    """
    stripe.api_key = get_stripe_secret_key()
    billing_settings = OrganizerBillingModel.objects.filter(stripe_customer_id=stripe_customer_id).first()
    if not billing_settings or not billing_settings.stripe_payment_method_id:
        return None
    payment_method = stripe.PaymentMethod.retrieve(billing_settings.stripe_payment_method_id)
    logger.info('Retrieve successful payment information.')
    return payment_method


@handle_stripe_errors('update_customer_info')
def update_customer_info(customer_id: str, email: str, name: str):
    """
    Update the customer information.
    @param customer_id: A string representing the customer ID.
    @param email: A string representing the email address.
    @param name: A string representing the name.
    @return: A dictionary containing the updated customer information.
    """
    stripe.api_key = get_stripe_secret_key()
    updated_customer_info = stripe.Customer.modify(customer_id, email=email, name=name)
    logger.info('Updated successful customer information.')
    return updated_customer_info


@handle_stripe_errors('attach_payment_method_to_customer')
def attach_payment_method_to_customer(payment_method_id: str, customer_id: str):
    """
    Attach the payment method to the customer.
    @param payment_method_id: A string representing the payment method ID.
    @param customer_id: A string representing the customer ID.
    @return: A dictionary containing the attached payment method information.
    """
    stripe.api_key = get_stripe_secret_key()
    attached_payment_method = stripe.PaymentMethod.attach(payment_method_id, customer=customer_id)
    logger.info(
        'Attached successful payment method.',
    )
    return attached_payment_method


@handle_stripe_errors('get_setup_intent')
def get_setup_intent(setup_intent_id: str):
    """
    Retrieve the setup intent
    @param setup_intent_id: A string representing the setup intent ID.
    @return: A dictionary containing the setup intent information.
    """
    stripe.api_key = get_stripe_secret_key()
    setup_intent = stripe.SetupIntent.retrieve(setup_intent_id)
    logger.info('Retrieve successful setup intent.')
    return setup_intent


@handle_stripe_errors('create_payment_intent')
def create_payment_intent(
    amount: int,
    currency: str,
    customer_id: str,
    payment_method_id: str,
    metadata: dict,
    invoice_id: str,
):
    """
    Create a payment intent to process automatic billing charge.
    @param amount: int representing the amount charged in cents.
    @param currency: A string representing the currency in ISO code.
    @param customer_id: A string representing the customer ID.
    @param payment_method_id: A string representing the payment method ID.
    @param metadata: A dictionary of key-value pairs that you can attach to a payment object.
    @param invoice_id: A string representing the invoice ID.
    @return: A dictionary containing the payment intent information.
    """
    stripe.api_key = get_stripe_secret_key()
    payment_intent = stripe.PaymentIntent.create(
        amount=int(amount * 100),
        currency=currency,
        customer=customer_id,
        payment_method=payment_method_id,
        automatic_payment_methods={'enabled': True, 'allow_redirects': 'never'},
        metadata=metadata,
    )
    billing_invoice_updated = BillingInvoice.objects.filter(
        id=invoice_id, status=BillingInvoice.STATUS_PENDING, paid_datetime__isnull=True
    ).update(stripe_payment_intent_id=payment_intent.id)
    if not billing_invoice_updated:
        logger.info('Skipping payment for invoice %s which is no longer pending', invoice_id)
        return None
    logger.info('Created a successful payment intent.')
    return payment_intent


@handle_stripe_errors('confirm_payment_intent')
def confirm_payment_intent(payment_intent_id: str, payment_method_id: str, *, invoice_id: int):
    """
    Confirm the payment intent to process automatic billing charge.
    @param payment_intent_id: A string representing the payment intent ID.
    @param payment_method_id: A string representing the payment method ID.
    @param invoice_id: The billing invoice that owns the payment intent.
    @return: The confirmed intent, or None if the invoice is no longer eligible.
    """
    stripe.api_key = get_stripe_secret_key()
    payment_intent = stripe.PaymentIntent.retrieve(payment_intent_id)
    # Serialize only the final confirmation with admin edits. Intent creation and
    # retrieval stay outside the transaction so a failed charge can still be retried.
    with transaction.atomic():
        pending = BillingInvoice.objects.select_for_update().filter(
            pk=invoice_id,
            stripe_payment_intent_id=payment_intent_id,
            status=BillingInvoice.STATUS_PENDING,
            paid_datetime__isnull=True,
        )
        if not pending.exists():
            return None
        payment_intent.confirm(payment_method=payment_method_id)
    logger.info('Confirmed successful payment intent.')
    return payment_intent


def process_auto_billing_charge_stripe(
    organizer_slug: str, amount: int, currency: str, metadata: dict, invoice_id: str
):
    """
    Process the automatic billing charge using Stripe.
    @param organizer_slug: A string representing the organizer slug.
    @param amount: int representing the amount charged in cents.
    @param currency: A string representing the currency in ISO code.
    @param metadata: A dictionary of key-value pairs that you can attach to a payment object.
    @param invoice_id: A string representing the invoice ID.
    @return: A dictionary containing the payment intent confirmation information.
    """
    stripe.api_key = get_stripe_secret_key()
    customer_id = get_stripe_customer_id(organizer_slug)
    payment_method = get_payment_method_info(customer_id)
    if not payment_method:
        logger.error('No payment method found for the customer %s', customer_id)
        raise ValidationError('No payment method found for the customer.')
    payment_intent = create_payment_intent(amount, currency, customer_id, payment_method.id, metadata, invoice_id)
    if payment_intent is None:
        return None
    return confirm_payment_intent(payment_intent.id, payment_method.id, invoice_id=invoice_id)
