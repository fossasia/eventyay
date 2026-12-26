from unittest.mock import Mock, patch

import pytest
from django.apps import apps
from django.contrib.messages import get_messages
from django.core.exceptions import FieldDoesNotExist
from django.db.models import ProtectedError, RestrictedError
from django.test import override_settings
from django.urls import reverse
from django_scopes import scopes_disabled
from rest_framework.test import APIClient

from eventyay.base.models import TaxRule


def exhibition_product(event, tax_rule):
    try:
        ExhibitionProduct = apps.get_model('exhibition', 'ExhibitionProduct')
        ExhibitionProduct._meta.get_field('tax_rule')
    except (LookupError, FieldDoesNotExist):
        pytest.skip('Requires the Exhibition plugin with product tax rules')
    return ExhibitionProduct.objects.create(event=event, name='Booth', price=100, tax_rule=tax_rule)


def delete_url(event, rule):
    return reverse(
        'control:event.settings.tax.delete',
        kwargs={'organizer': event.organizer.slug, 'event': event.slug, 'rule': rule.pk},
    )


def api_url(event, rule):
    return f'/api/v1/organizers/{event.organizer.slug}/events/{event.slug}/taxrules/{rule.pk}/'


@pytest.fixture
def tax_rule(event):
    with scopes_disabled():
        return TaxRule.objects.create(event=event, name='VAT', rate=20)


@pytest.fixture
def api_client(team, allow_all_entitlements):
    client = APIClient()
    token = team.tokens.create(name='Tax rule test')
    client.defaults['HTTP_AUTHORIZATION'] = 'Token ' + token.token
    return client


@pytest.mark.django_db
def test_allow_delete_unused_tax_rule(event, tax_rule):
    with scopes_disabled():
        assert tax_rule.allow_delete()


@pytest.mark.django_db
def test_allow_delete_rule_used_by_exhibition_product(event, tax_rule):
    with scopes_disabled():
        product = exhibition_product(event, tax_rule)
        assert not tax_rule.allow_delete()

        product.tax_rule = None
        product.save()
        assert tax_rule.allow_delete()


@pytest.mark.django_db
def test_allow_delete_rule_used_by_ticket_product(event, tax_rule):
    with scopes_disabled():
        event.products.create(name='Ticket', default_price=10, tax_rule=tax_rule)
        assert not tax_rule.allow_delete()


@pytest.mark.django_db
def test_allow_delete_without_exhibition_plugin(event, tax_rule):
    with scopes_disabled(), patch('django.apps.apps.get_model', side_effect=LookupError):
        assert tax_rule.allow_delete()


@pytest.mark.django_db
def test_allow_delete_with_exhibition_plugin_without_tax_rule_field(event, tax_rule):
    exhibition_model = Mock()
    exhibition_model._meta.get_field.side_effect = FieldDoesNotExist
    with scopes_disabled(), patch('django.apps.apps.get_model', return_value=exhibition_model):
        assert tax_rule.allow_delete()

    exhibition_model._meta.get_field.assert_called_once_with('tax_rule')
    exhibition_model.objects.filter.assert_not_called()


@pytest.mark.django_db
@pytest.mark.parametrize('in_use', [True, False])
def test_allow_delete_with_exhibition_tax_rule_field(tax_rule, in_use):
    exhibition_model = Mock()
    exhibition_model.objects.filter.return_value.exists.return_value = in_use
    with scopes_disabled(), patch('django.apps.apps.get_model', return_value=exhibition_model):
        assert tax_rule.allow_delete() is not in_use

    exhibition_model._meta.get_field.assert_called_once_with('tax_rule')
    exhibition_model.objects.filter.assert_called_once_with(tax_rule=tax_rule)
    exhibition_model.objects.filter.return_value.exists.assert_called_once_with()


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_tax_delete_view_keeps_rule_used_by_exhibition_product(event, tax_rule, organizer_client):
    with scopes_disabled():
        product = exhibition_product(event, tax_rule)

    confirm = organizer_client.get(delete_url(event, tax_rule))
    assert confirm.status_code == 200
    assert b'You cannot delete a tax rule that is in use' in confirm.content

    response = organizer_client.post(delete_url(event, tax_rule), follow=True)
    assert response.status_code == 200
    assert any('can not be deleted' in str(m) for m in get_messages(response.wsgi_request))
    with scopes_disabled():
        assert TaxRule.objects.filter(pk=tax_rule.pk).exists()
        product.refresh_from_db()
        assert product.tax_rule_id == tax_rule.pk


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_tax_delete_view_deletes_unused_rule(event, tax_rule, organizer_client):
    response = organizer_client.post(delete_url(event, tax_rule))
    assert response.status_code == 302
    with scopes_disabled():
        assert not TaxRule.objects.filter(pk=tax_rule.pk).exists()


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
@pytest.mark.parametrize('error_type', [ProtectedError, RestrictedError])
def test_tax_delete_view_handles_restricted_relation(event, tax_rule, organizer_client, error_type):
    with patch.object(TaxRule, 'delete', side_effect=error_type('in use', set())):
        response = organizer_client.post(delete_url(event, tax_rule), follow=True)

    assert response.status_code == 200
    msgs = [str(m) for m in get_messages(response.wsgi_request)]
    assert any('can not be deleted' in m for m in msgs)
    assert not any('has been deleted' in m for m in msgs)
    with scopes_disabled():
        assert TaxRule.objects.filter(pk=tax_rule.pk).exists()
        assert not tax_rule.all_logentries().filter(action_type='eventyay.event.taxrule.deleted').exists()


@pytest.mark.django_db
def test_api_delete_keeps_rule_used_by_exhibition_product(event, tax_rule, api_client):
    with scopes_disabled():
        product = exhibition_product(event, tax_rule)

    response = api_client.delete(api_url(event, tax_rule))
    assert response.status_code == 403
    assert b'can not be deleted' in response.content
    with scopes_disabled():
        assert TaxRule.objects.filter(pk=tax_rule.pk).exists()
        product.refresh_from_db()
        assert product.tax_rule_id == tax_rule.pk


@pytest.mark.django_db
@pytest.mark.parametrize('error_type', [ProtectedError, RestrictedError])
def test_api_delete_handles_restricted_relation(event, tax_rule, api_client, error_type):
    with patch.object(TaxRule, 'delete', side_effect=error_type('in use', set())):
        response = api_client.delete(api_url(event, tax_rule))

    assert response.status_code == 403
    assert b'can not be deleted' in response.content
    with scopes_disabled():
        assert TaxRule.objects.filter(pk=tax_rule.pk).exists()
        assert not tax_rule.all_logentries().filter(action_type='eventyay.event.taxrule.deleted').exists()


@pytest.mark.django_db
def test_api_delete_unused_rule(event, tax_rule, api_client):
    response = api_client.delete(api_url(event, tax_rule))
    assert response.status_code == 204
    with scopes_disabled():
        assert not TaxRule.objects.filter(pk=tax_rule.pk).exists()
