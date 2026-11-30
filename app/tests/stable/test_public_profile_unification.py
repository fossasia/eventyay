import importlib
from datetime import timedelta

import pytest
from django.apps import apps
from django.urls import reverse
from django.utils.timezone import now
from django_scopes import scopes_disabled

from eventyay.base.models import AuditLog, Event, User
from eventyay.base.services.user import get_public_users, get_user, list_users
from eventyay.eventyay_common.utils import encode_email

fetch_users = getattr(get_public_users, 'func', get_public_users)
search_users = getattr(list_users, 'func', list_users)


def _make_event(organizer, slug):
    return Event.objects.create(
        organizer=organizer,
        name=slug,
        slug=slug,
        date_from=now(),
        date_to=now() + timedelta(days=1),
    )


@pytest.mark.django_db
def test_public_profile_syncs_across_events(client, organizer):
    with scopes_disabled():
        platform_user = User.objects.create_user(
            email='attendee@example.com',
            password='password123',
            fullname='Platform Name',
        )
        ev1, ev2 = _make_event(organizer, 'ev-one'), _make_event(organizer, 'ev-two')
        uid = encode_email(platform_user.email)
        v1 = User.objects.create(event=ev1, token_id=uid, profile={'display_name': 'Old'}, show_publicly=False)

    client.force_login(platform_user)
    url = reverse('eventyay_common:account.public-profile')

    bad_resp = client.post(url, {'display_name': '   ', 'visibility': 'public'})
    assert 'display_name' in bad_resp.context['form'].errors

    resp = client.post(url, {'display_name': 'Unified Alice', 'visibility': 'public'}, follow=True)
    assert resp.status_code == 200

    with scopes_disabled():
        platform_user.refresh_from_db()
        v1.refresh_from_db()
        v2 = get_user(ev2, with_platform_user=platform_user)
        assert (platform_user.show_publicly, v1.show_publicly, v2.show_publicly) == (True, True, True)
        assert v1.profile['display_name'] == 'Unified Alice'
        assert v2.profile['display_name'] == 'Unified Alice'

        client.post(url, {'display_name': 'Unified Alice', 'visibility': 'anonymous'})
        v1.refresh_from_db()
        assert v1.show_publicly is False


@pytest.mark.django_db
def test_anonymous_mode_masked_publicly_but_visible_to_organizers(event):
    with scopes_disabled():
        anon = User.objects.create(
            event=event,
            token_id='tok-anon',
            show_publicly=False,
            profile={
                'display_name': 'Secret Name',
                'avatar': {'url': 'https://example.invalid/pic.png'},
                'contact_email': 'secret@example.invalid',
            },
        )
        pub = User.objects.create(
            event=event,
            token_id='tok-pub',
            show_publicly=True,
            profile={'display_name': 'Public Bob'},
        )

        assert anon.serialize_public()['profile'] == {'display_name': 'Anonymous attendee'}
        assert fetch_users(event.id, ids=[str(anon.id)])[0]['profile'] == {'display_name': 'Anonymous attendee'}
        assert [u['id'] for u in search_users(event.id, 1, 20, '')['results']] == [str(pub.id)]

        self_view = anon.serialize_public(include_personal_data=True)
        assert self_view['profile']['display_name'] == 'Secret Name'
        assert self_view['show_publicly'] is False

        orga_list = search_users(
            event.id, 1, 20, 'secret@example.invalid', include_admin_info=True, include_private=True
        )
        assert orga_list['results'][0]['profile']['display_name'] == 'Secret Name'
        assert orga_list['results'][0]['email'] == 'secret@example.invalid'


@pytest.mark.django_db
def test_migration_unifies_profiles_and_logs_conflicts(organizer):
    migration_mod = importlib.import_module('eventyay.base.migrations.0102_unify_public_profiles')

    with scopes_disabled():
        platform_user = User.objects.create_user(
            email='migrate@example.com', password='password123', show_publicly=False
        )
        ev1, ev2 = _make_event(organizer, 'mig-one'), _make_event(organizer, 'mig-two')
        uid = encode_email(platform_user.email)
        User.objects.create(
            event=ev1, token_id=uid, show_publicly=False, last_login=now() - timedelta(days=2),
            profile={'display_name': 'Older Name'},
        )
        User.objects.create(
            event=ev2, token_id=uid, show_publicly=True, last_login=now(),
            profile={'display_name': 'Recent Name'},
        )

        migration_mod.forwards(apps, None)
        platform_user.refresh_from_db()
        assert platform_user.profile['display_name'] == 'Recent Name'
        assert platform_user.show_publicly is True
        audit = AuditLog.objects.get(user=platform_user, type='auth.user.profile.migrated')
        assert audit.data['conflicts']['display_name']['kept'] == 'Recent Name'
