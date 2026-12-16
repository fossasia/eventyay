import stripe
from django.conf import settings

from eventyay.config.settings import BaseSettings


def test_stripe_api_version_default_is_pinned():
    assert BaseSettings.model_fields['stripe_api_version'].default == '2024-11-20.acacia'


def test_stripe_api_version_is_applied_at_startup():
    assert stripe.api_version == settings.STRIPE_API_VERSION


def test_stripe_api_version_can_be_configured(monkeypatch):
    monkeypatch.setenv('EVY_STRIPE_API_VERSION', '2026-09-30.endive')
    assert BaseSettings().stripe_api_version == '2026-09-30.endive'
