import importlib

import pytest
from django.apps import apps as django_apps
from django.contrib.auth.models import AnonymousUser
from django.core.files.base import ContentFile
from django_scopes import scope, scopes_disabled
from rest_framework.request import Request
from rest_framework.test import APIRequestFactory

from eventyay.api.serializers.speaker import SpeakerSerializer
from eventyay.base.models.cfp import default_fields
from eventyay.orga.forms.cfp import CfPSettingsForm

PHOTO_CREDIT_FIELDS = ('avatar_source', 'avatar_license')


@pytest.fixture
def speaker_profile(event, user):
    user.avatar.save('speaker.png', ContentFile(b'not-really-a-png'), save=True)
    with scopes_disabled():
        profile = user.event_profile(event)
        profile.photo.save('speaker.png', ContentFile(b'not-really-a-png'), save=False)
        profile.photo_source = 'Taken by a friend'
        profile.photo_license = 'CC BY 4.0'
        profile.save()
    return profile


def _form_data(form):
    """Submit a form with every field's current initial value."""
    data = {}
    for name, field in form.fields.items():
        value = form.get_initial_for_field(field, name)
        if value is None or value is False:
            continue
        if isinstance(value, (list, tuple)):
            data[name] = list(value)
        elif value is True:
            data[name] = 'on'
        elif hasattr(value, 'data'):
            continue
        else:
            data[name] = value
    return data


def _public_request(event):
    request = Request(APIRequestFactory().get('/'))
    request.user = AnonymousUser()
    request.event = event
    return request


@pytest.mark.parametrize('field', PHOTO_CREDIT_FIELDS)
def test_photo_credit_fields_are_public_by_default(field):
    assert default_fields()[field]['public'] is True


@pytest.mark.django_db
@pytest.mark.parametrize('field', PHOTO_CREDIT_FIELDS)
def test_new_event_shows_photo_credit_publicly(event, field):
    assert event.cfp.is_field_public(field) is True
    assert getattr(event.cfp, f'public_{field}') is True


@pytest.mark.django_db
def test_cfp_forms_page_offers_public_toggles(event):
    with scope(event=event):
        form = CfPSettingsForm(obj=event, read_only=False, locales=event.locales)
    for field in PHOTO_CREDIT_FIELDS:
        assert f'cfp_public_{field}' in form.fields
        assert form.fields[f'cfp_public_{field}'].initial is True


@pytest.mark.django_db
@pytest.mark.parametrize('hidden, shown', [('avatar_source', 'avatar_license'), ('avatar_license', 'avatar_source')])
def test_toggles_are_saved_independently(event, hidden, shown):
    with scope(event=event):
        form = CfPSettingsForm(obj=event, read_only=False, locales=event.locales)
        data = _form_data(form)
        data.pop(f'cfp_public_{hidden}', None)
        data[f'cfp_public_{shown}'] = 'on'
        form = CfPSettingsForm(data=data, obj=event, read_only=False, locales=event.locales)
        assert form.is_valid(), form.errors
        form.save()

    event.cfp.refresh_from_db()
    assert event.cfp.is_field_public(hidden) is False
    assert event.cfp.is_field_public(shown) is True


@pytest.mark.django_db
def test_public_api_hides_photo_credit_when_not_public(event, speaker_profile):
    with scope(event=event):
        data = SpeakerSerializer(speaker_profile, context={'request': _public_request(event), 'event': event}).data
        assert data['avatar_source'] == 'Taken by a friend'
        assert data['avatar_license'] == 'CC BY 4.0'

        event.cfp.fields['avatar_source']['public'] = False
        event.cfp.fields['avatar_license']['public'] = False
        event.cfp.save()
        data = SpeakerSerializer(speaker_profile, context={'request': _public_request(event), 'event': event}).data
    assert 'avatar_source' not in data
    assert 'avatar_license' not in data

    # The stored values stay untouched, so switching back on shows them again.
    speaker_profile.refresh_from_db()
    assert speaker_profile.photo_source == 'Taken by a friend'
    assert speaker_profile.photo_license == 'CC BY 4.0'


@pytest.mark.django_db
def test_organizer_api_still_sees_hidden_photo_credit(event, speaker_profile, user, team):
    team.can_change_submissions = True
    team.save()
    team.limit_events.add(event)
    request = Request(APIRequestFactory().get('/'))
    request.user = user
    request.event = event
    with scope(event=event):
        event.cfp.fields['avatar_source']['public'] = False
        event.cfp.fields['avatar_license']['public'] = False
        event.cfp.save()
        if not user.has_perm('base.orga_list_speakerprofile', event):
            pytest.skip('Test team does not grant organizer speaker access in this setup')
        data = SpeakerSerializer(speaker_profile, context={'request': request, 'event': event}).data
    assert data['avatar_source'] == 'Taken by a friend'
    assert data['avatar_license'] == 'CC BY 4.0'


@pytest.mark.django_db
def test_migration_makes_existing_photo_credit_public(event):
    event.cfp.fields['avatar_source']['public'] = False
    event.cfp.fields['avatar_license']['public'] = False
    event.cfp.fields['job_title']['public'] = False
    event.cfp.save()

    migration = importlib.import_module('eventyay.base.migrations.0107_cfp_avatar_source_license_public')
    with scopes_disabled():
        migration.make_photo_credit_public(django_apps, None)

    event.cfp.refresh_from_db()
    assert event.cfp.fields['avatar_source']['public'] is True
    assert event.cfp.fields['avatar_license']['public'] is True
    assert event.cfp.fields['job_title']['public'] is False
