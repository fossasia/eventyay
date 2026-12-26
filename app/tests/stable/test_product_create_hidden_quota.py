import pytest
from django_scopes import scope

from eventyay.base.models import Product, Quota
from eventyay.control.forms.product import ProductCreateForm


def make_form(event, user, data):
    return ProductCreateForm(instance=Product(event=event), event=event, user=user, data=data)


@pytest.fixture
def existing_quota(event):
    with scope(event=event, organizer=event.organizer):
        return Quota.objects.create(event=event, name='Existing quota', size=10)


@pytest.mark.django_db
def test_variations_ignore_blank_existing_quota(event, user, existing_quota):
    with scope(event=event, organizer=event.organizer):
        form = make_form(
            event,
            user,
            {
                'name_0': 'Workshop pass',
                'default_price': '25.00',
                'has_variations': 'on',
                'quota_option': 'existing',
                'quota_add_existing': '',
            },
        )
        assert form.is_valid(), form.errors
        product = form.save()
        assert product.has_variations
        assert product.variations.exists()
        assert not existing_quota.products.filter(pk=product.pk).exists()


@pytest.mark.django_db
def test_no_variations_still_require_existing_quota(event, user, existing_quota):
    with scope(event=event, organizer=event.organizer):
        form = make_form(
            event,
            user,
            {
                'name_0': 'Workshop pass',
                'default_price': '25.00',
                'quota_option': 'existing',
                'quota_add_existing': '',
            },
        )
        assert not form.is_valid()
        assert 'quota_add_existing' in form.errors


@pytest.mark.django_db
def test_variations_ignore_selected_existing_quota(event, user, existing_quota):
    with scope(event=event, organizer=event.organizer):
        form = make_form(
            event,
            user,
            {
                'name_0': 'Workshop pass',
                'default_price': '25.00',
                'has_variations': 'on',
                'quota_option': 'existing',
                'quota_add_existing': str(existing_quota.pk),
            },
        )
        assert form.is_valid(), form.errors
        product = form.save()
        assert not existing_quota.products.filter(pk=product.pk).exists()


@pytest.mark.django_db
def test_no_variations_new_quota_requires_name(event, user):
    with scope(event=event, organizer=event.organizer):
        form = make_form(
            event,
            user,
            {
                'name_0': 'Workshop pass',
                'default_price': '25.00',
                'quota_option': 'new',
                'quota_add_new_name': '',
                'quota_add_new_size': '',
            },
        )
        assert not form.is_valid()
        assert 'quota_add_new_name' in form.errors


@pytest.mark.django_db
def test_variations_ignore_new_quota_without_name(event, user):
    with scope(event=event, organizer=event.organizer):
        form = make_form(
            event,
            user,
            {
                'name_0': 'Workshop pass',
                'default_price': '25.00',
                'has_variations': 'on',
                'quota_option': 'new',
                'quota_add_new_name': '',
                'quota_add_new_size': '',
            },
        )
        assert form.is_valid(), form.errors
        form.save()
        assert Quota.objects.filter(event=event).count() == 0


@pytest.mark.django_db
def test_variations_ignore_new_quota_with_name(event, user):
    with scope(event=event, organizer=event.organizer):
        form = make_form(
            event,
            user,
            {
                'name_0': 'Workshop pass',
                'default_price': '25.00',
                'has_variations': 'on',
                'quota_option': 'new',
                'quota_add_new_name': 'Should not be created',
                'quota_add_new_size': '5',
            },
        )
        assert form.is_valid(), form.errors
        form.save()
        assert Quota.objects.filter(event=event).count() == 0
