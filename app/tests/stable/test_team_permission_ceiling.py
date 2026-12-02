from datetime import timedelta
from types import SimpleNamespace

import pytest
from django import forms
from django.core.exceptions import PermissionDenied
from django.http import QueryDict
from django.test import RequestFactory, override_settings
from django.urls import reverse
from django.utils.timezone import now
from django_scopes import scopes_disabled
from rest_framework import exceptions as drf_exceptions
from rest_framework.test import APIClient, APIRequestFactory, force_authenticate

from eventyay.api.serializers.team import TeamSerializer as TalkTeamSerializer
from eventyay.api.views.team import TeamViewSet as TalkTeamViewSet
from eventyay.base.models import Event, Organizer, Team, TeamAPIToken, TeamInvite, Track, User, UserApiToken
from eventyay.base.models.auth import StaffSession
from eventyay.base.models.auth_token import ENDPOINTS, WRITE_PERMISSIONS
from eventyay.base.services.organizer_creation import create_core_team
from eventyay.base.services.team_permissions import (
    TEAM_GRANT_DENIED,
    TEAM_MANAGE_DENIED,
    TEAM_MEMBERSHIP_DENIED,
    actor_can_grant_teamshifts,
    resolve_actor_from_request,
)
from eventyay.base.services.teams import TeamInviteError, accept_team_invite
from eventyay.control.forms.organizer_forms.team_form import TEAM_PERMISSION_FIELDS, TeamForm
from eventyay.eventyay_common.views.team import TeamDeleteView, TeamUpdateView


@pytest.fixture
def org_events(db):
    organizer = Organizer.objects.create(name='Ceiling Org', slug='ceiling-org')
    event_a = Event.objects.create(
        organizer=organizer,
        name='Event A',
        slug='event-a',
        date_from=now() + timedelta(days=10),
        currency='USD',
        locale='en',
        live=True,
    )
    event_b = Event.objects.create(
        organizer=organizer,
        name='Event B',
        slug='event-b',
        date_from=now() + timedelta(days=20),
        currency='USD',
        locale='en',
        live=True,
    )
    return organizer, event_a, event_b


@pytest.fixture
def scoped_actor(org_events):
    """User with org-wide team management and order-view rights strictly on Event A."""
    organizer, event_a, _ = org_events
    admin_team = Team.objects.create(
        organizer=organizer,
        name='Scoped Team Manager',
        all_events=False,
        can_change_teams=True,
        can_change_organizer_settings=True,
    )
    orders_team = Team.objects.create(
        organizer=organizer,
        name='Event A Orders',
        all_events=False,
        can_view_orders=True,
    )
    orders_team.limit_events.add(event_a)

    actor = User.objects.create_user('scoped@example.com', 'pass1234')
    admin_team.members.add(actor)
    orders_team.members.add(actor)
    return actor, admin_team, orders_team


@pytest.fixture
def higher_team(org_events):
    organizer, _, event_b = org_events
    team = Team.objects.create(
        organizer=organizer,
        name='Higher Privilege Team',
        all_events=False,
        can_change_teams=True,
        can_view_orders=True,
        can_change_orders=True,
    )
    team.limit_events.add(event_b)
    owner = User.objects.create_user('higher-owner@example.com', 'pass1234')
    team.members.add(owner)
    return team, owner


# ---------------------------------------------------------------------------
# 1. Event-scoped permission ceiling (all_events / limit_events)
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_event_scoped_ceiling_blocks_wider_event_or_all_events_grant(org_events, scoped_actor):
    organizer, event_a, event_b = org_events
    actor, _, _ = scoped_actor

    # Unbound form must leave can_view_orders enabled since actor holds it on Event A,
    # while disabling permissions the actor holds nowhere (e.g. can_change_orders).
    unbound = TeamForm(organizer=organizer, user=actor)
    assert not unbound.fields['can_view_orders'].disabled
    assert unbound.fields['can_change_orders'].disabled

    # Allowed: can_view_orders strictly on Event A
    form_event_a = TeamForm(
        data={
            'name': 'Orders A',
            'limit_events': [event_a.pk],
            'can_view_orders': True,
        },
        organizer=organizer,
        user=actor,
    )
    assert form_event_a.is_valid(), form_event_a.errors

    # Blocked: can_view_orders on Event B
    form_event_b = TeamForm(
        data={
            'name': 'Orders B',
            'limit_events': [event_b.pk],
            'can_view_orders': True,
        },
        organizer=organizer,
        user=actor,
    )
    assert not form_event_b.is_valid()
    assert 'can_view_orders' in form_event_b.errors

    # Blocked: can_view_orders on [Event A, Event B]
    form_both = TeamForm(
        data={
            'name': 'Orders Both',
            'limit_events': [event_a.pk, event_b.pk],
            'can_view_orders': True,
        },
        organizer=organizer,
        user=actor,
    )
    assert not form_both.is_valid()
    assert 'can_view_orders' in form_both.errors

    # Blocked: can_view_orders with all_events=True
    form_all = TeamForm(
        data={
            'name': 'Orders All',
            'all_events': True,
            'can_view_orders': True,
        },
        organizer=organizer,
        user=actor,
    )
    assert not form_all.is_valid()
    assert 'can_view_orders' in form_all.errors


@pytest.mark.django_db
def test_cannot_expand_existing_teams_events_beyond_event_ceiling(org_events, scoped_actor):
    organizer, event_a, event_b = org_events
    actor, _, orders_team = scoped_actor

    # Actor can manage orders_team (Event A), so expanding it to [Event A, Event B] or all_events must fail
    form_expand = TeamForm(
        instance=orders_team,
        data={
            'name': 'Expanded Orders',
            'limit_events': [event_a.pk, event_b.pk],
            'can_view_orders': True,
        },
        organizer=organizer,
        user=actor,
    )
    assert not form_expand.is_valid()
    assert 'can_view_orders' in form_expand.errors

    form_expand_all = TeamForm(
        instance=orders_team,
        data={
            'name': 'Expanded All',
            'all_events': True,
            'can_view_orders': True,
        },
        organizer=organizer,
        user=actor,
    )
    assert not form_expand_all.is_valid()
    assert 'can_view_orders' in form_expand_all.errors


@pytest.mark.django_db
def test_actor_holding_permission_across_two_teams_can_combine_those_events_but_not_all_events(
    org_events, scoped_actor
):
    organizer, event_a, event_b = org_events
    actor, _, _ = scoped_actor
    orders_b = Team.objects.create(organizer=organizer, name='Event B Orders', all_events=False, can_view_orders=True)
    orders_b.limit_events.add(event_b)
    orders_b.members.add(actor)

    form_combined = TeamForm(
        data={
            'name': 'Combined A+B',
            'limit_events': [event_a.pk, event_b.pk],
            'can_view_orders': True,
        },
        organizer=organizer,
        user=actor,
    )
    assert form_combined.is_valid(), form_combined.errors

    # Still blocked for all_events=True because neither source team grants all_events=True
    form_all = TeamForm(
        data={
            'name': 'All Events Escalation',
            'all_events': True,
            'can_view_orders': True,
        },
        organizer=organizer,
        user=actor,
    )
    assert not form_all.is_valid()
    assert 'can_view_orders' in form_all.errors


# ---------------------------------------------------------------------------
# 2. Deleting and editing higher-privileged teams in web UI views
# ---------------------------------------------------------------------------


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_organizer_teams_view_blocks_editing_and_deleting_higher_team(client, org_events, scoped_actor, higher_team):
    organizer, event_a, event_b = org_events
    actor, admin_team, _ = scoped_actor
    team_high, _ = higher_team

    # Also test a team that only exceeds the actor's EVENT scope (can_view_orders on Event B)
    event_b_orders = Team.objects.create(
        organizer=organizer,
        name='Orders B Only',
        all_events=False,
        can_view_orders=True,
    )
    event_b_orders.limit_events.add(event_b)

    client.force_login(actor)
    teams_url = reverse('eventyay_common:organizer.teams', kwargs={'organizer': organizer.slug})

    # GET panels must mark higher-privileged teams non-deletable and non-manageable
    get_resp = client.get(teams_url)
    assert get_resp.status_code == 200
    panels = {p['team'].pk: p for p in get_resp.context['team_panels']}
    assert panels[team_high.pk]['can_delete'] is False
    assert panels[team_high.pk]['can_manage_team'] is False
    assert panels[event_b_orders.pk]['can_delete'] is False
    assert panels[event_b_orders.pk]['can_manage_team'] is False
    assert panels[admin_team.pk]['can_manage_team'] is True

    # POST update attempting to rename, change event scope, or strip permissions on higher team -> 403
    for target in (team_high, event_b_orders):
        resp = client.post(
            teams_url,
            {
                'team_action': 'update',
                'team_id': target.pk,
                f'team-{target.pk}-name': 'Tampered Name',
                f'team-{target.pk}-limit_events': [str(event_a.pk)],
                f'team-{target.pk}-can_change_teams': 'on',
            },
        )
        assert resp.status_code == 403
        target.refresh_from_db()
        assert target.name != 'Tampered Name'
        assert target.can_view_orders is True

    # TeamForm direct validation also blocks editing higher-privileged teams
    direct_form = TeamForm(
        instance=team_high,
        data={'name': 'Tampered', 'limit_events': [event_a.pk], 'can_change_teams': True},
        organizer=organizer,
        user=actor,
    )
    assert not direct_form.is_valid()

    # TeamDeleteView GET, POST, and unsupported DELETE method must not delete higher-privileged teams
    for target in (team_high, event_b_orders):
        delete_url = reverse(
            'eventyay_common:organizer.team.delete',
            kwargs={'organizer': organizer.slug, 'team': target.pk},
        )
        assert client.get(delete_url).status_code == 403
        assert client.post(delete_url).status_code == 403
        assert client.delete(delete_url).status_code == 405
        assert Team.objects.filter(pk=target.pk).exists()

    # Unsupported DELETE method must also be rejected for manageable teams (goes through confirmation POST)
    manageable_delete_url = reverse(
        'eventyay_common:organizer.team.delete',
        kwargs={'organizer': organizer.slug, 'team': admin_team.pk},
    )
    assert client.delete(manageable_delete_url).status_code == 405
    assert Team.objects.filter(pk=admin_team.pk).exists()


@pytest.mark.django_db
def test_team_update_view_blocks_higher_team_directly(org_events, scoped_actor, higher_team):
    organizer, event_a, _ = org_events
    actor, _, _ = scoped_actor
    team_high, _ = higher_team

    request = RequestFactory().post(
        f'/common/organizer/{organizer.slug}/team/{team_high.pk}/edit',
        {'name': 'Tampered', 'limit_events': [str(event_a.pk)], 'can_change_teams': 'on'},
    )
    request.organizer = organizer
    request.user = actor
    view = TeamUpdateView()
    view.setup(request, organizer=organizer.slug, team=str(team_high.pk))
    with pytest.raises(PermissionDenied):
        view.post(request, organizer=organizer.slug, team=str(team_high.pk))


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_event_api_view_blocks_minting_tokens_for_wider_event_or_higher_team(
    client, org_events, scoped_actor, higher_team
):
    organizer, event_a, _ = org_events
    actor, admin_team, orders_team = scoped_actor
    admin_team.limit_events.add(event_a)

    # Team covering all_events=True (which covers Event B too) with can_view_orders
    all_orders_team = Team.objects.create(
        organizer=organizer,
        name='All Events Orders',
        all_events=True,
        can_view_orders=True,
    )

    client.force_login(actor)
    url = reverse('eventyay_common:event.api', kwargs={'organizer': organizer.slug, 'event': event_a.slug})

    # GET renders token creation form for Event A-only orders_team, but not for all_orders_team
    get_resp = client.get(url)
    assert get_resp.status_code == 200
    teams_by_pk = {t.pk: t for t in get_resp.context['event_teams']}
    assert teams_by_pk[orders_team.pk].can_manage_tokens is True
    assert teams_by_pk[all_orders_team.pk].can_manage_tokens is False

    # POST succeeds for Event A-only orders_team
    ok_resp = client.post(
        url,
        {
            'token_action': 'create',
            'team_id': orders_team.pk,
            f'token-{orders_team.pk}-name': 'Allowed Event A Token',
        },
        follow=True,
    )
    assert ok_resp.status_code == 200
    assert TeamAPIToken.objects.filter(team=orders_team, name='Allowed Event A Token').exists()

    # POST is denied by ceiling for all_orders_team (reaches _may_change_tokens)
    resp = client.post(
        url,
        {
            'token_action': 'create',
            'team_id': all_orders_team.pk,
            f'token-{all_orders_team.pk}-name': 'Escalated Event Token',
        },
        follow=True,
    )
    assert resp.status_code == 200
    assert str(TEAM_MEMBERSHIP_DENIED) in resp.content.decode()
    assert not TeamAPIToken.objects.filter(team=all_orders_team, name='Escalated Event Token').exists()


# ---------------------------------------------------------------------------
# 3. REST API team endpoints (organizer.py & team.py)
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_organizer_api_team_create_and_update_enforces_event_scoped_ceiling(
    org_events, scoped_actor, allow_all_entitlements
):
    organizer, event_a, event_b = org_events
    actor, _, orders_team = scoped_actor

    api = APIClient()
    api.force_authenticate(user=actor)
    list_url = f'/api/v1/organizers/{organizer.slug}/teams/'

    # Cannot create team with unheld permission
    resp = api.post(
        list_url,
        {'name': 'Bad Order Change', 'all_events': False, 'limit_events': [event_a.slug], 'can_change_orders': True},
        format='json',
    )
    assert resp.status_code == 400

    # Cannot create team with event-scoped permission on Event B or all_events=True
    resp_b = api.post(
        list_url,
        {'name': 'Bad Event B', 'all_events': False, 'limit_events': [event_b.slug], 'can_view_orders': True},
        format='json',
    )
    assert resp_b.status_code == 400

    resp_all = api.post(
        list_url,
        {'name': 'Bad All Events', 'all_events': True, 'limit_events': [], 'can_view_orders': True},
        format='json',
    )
    assert resp_all.status_code == 400

    # Allowed on Event A
    resp_ok = api.post(
        list_url,
        {'name': 'Allowed Orders A', 'all_events': False, 'limit_events': [event_a.slug], 'can_view_orders': True},
        format='json',
    )
    assert resp_ok.status_code == 201, resp_ok.data
    created_id = resp_ok.data['id']

    # Cannot expand Event A team to Event B via PATCH
    resp_expand = api.patch(
        f'{list_url}{created_id}/',
        {'limit_events': [event_a.slug, event_b.slug]},
        format='json',
    )
    assert resp_expand.status_code == 400

    # Cannot grant unheld permission via PATCH on own team
    resp_perm = api.patch(
        f'{list_url}{orders_team.pk}/',
        {'can_change_orders': True},
        format='json',
    )
    assert resp_perm.status_code == 400


@pytest.mark.django_db
def test_organizer_api_blocks_editing_deleting_and_member_token_ops_on_higher_team(
    org_events, scoped_actor, higher_team, allow_all_entitlements
):
    organizer, event_a, event_b = org_events
    actor, admin_team, _ = scoped_actor
    team_high, owner = higher_team
    pending_invite = team_high.invites.create(email='pending-high@example.com')
    existing_token = team_high.tokens.create(name='Existing High Token')

    # Also test via TeamAPIToken of scoped admin_team
    scoped_token = TeamAPIToken.objects.create(team=admin_team, name='Scoped Manager Token')

    for cred_type in ('user', 'team_token'):
        api = APIClient()
        if cred_type == 'user':
            api.force_authenticate(user=actor)
        else:
            api.credentials(HTTP_AUTHORIZATION='Token ' + scoped_token.token)

        team_url = f'/api/v1/organizers/{organizer.slug}/teams/{team_high.pk}/'
        assert api.patch(team_url, {'name': 'Hacked'}, format='json').status_code == 403
        assert (
            api.put(
                team_url,
                {'name': 'Hacked', 'all_events': False, 'limit_events': [event_a.slug], 'can_change_teams': True},
                format='json',
            ).status_code
            == 403
        )
        assert api.delete(team_url).status_code == 403

        assert api.post(f'{team_url}invites/', {'email': actor.email}, format='json').status_code == 403
        assert api.delete(f'{team_url}invites/{pending_invite.pk}/').status_code == 403
        assert api.delete(f'{team_url}members/{owner.pk}/').status_code == 403
        assert api.post(f'{team_url}tokens/', {'name': 'Escalated'}, format='json').status_code == 403
        assert api.delete(f'{team_url}tokens/{existing_token.pk}/').status_code == 403

    # TeamAPIToken of scoped admin_team also cannot create escalated teams
    token_api = APIClient()
    token_api.credentials(HTTP_AUTHORIZATION='Token ' + scoped_token.token)
    assert (
        token_api.post(
            f'/api/v1/organizers/{organizer.slug}/teams/',
            {'name': 'Token Escalated', 'all_events': True, 'limit_events': [], 'can_view_orders': True},
            format='json',
        ).status_code
        == 400
    )

    team_high.refresh_from_db()
    assert team_high.name == 'Higher Privilege Team'
    assert existing_token.active is True
    assert TeamInvite.objects.filter(pk=pending_invite.pk).exists()
    assert list(team_high.members.all()) == [owner]

    # Same actor CAN manage an equal/lower team via API
    lower_team = Team.objects.create(organizer=organizer, name='Lower Team', all_events=False, can_change_teams=True)
    api = APIClient()
    api.force_authenticate(user=actor)
    assert (
        api.post(
            f'/api/v1/organizers/{organizer.slug}/teams/{lower_team.pk}/tokens/',
            {'name': 'Valid Token'},
            format='json',
        ).status_code
        == 201
    )
    assert api.delete(f'/api/v1/organizers/{organizer.slug}/teams/{lower_team.pk}/').status_code == 204


@pytest.mark.django_db
def test_organizer_api_blocks_clearing_speaker_privacy_for_team_member(org_events, allow_all_entitlements):
    organizer, event_a, _ = org_events
    team = Team.objects.create(
        organizer=organizer,
        name='Review Team',
        all_events=True,
        can_change_teams=True,
        is_reviewer=True,
        force_hide_speaker_names=True,
        force_hide_speaker_emails=True,
    )
    member = User.objects.create_user('rev-api@example.com', 'pass1234')
    team.members.add(member)

    api = APIClient()
    api.force_authenticate(user=member)
    resp = api.patch(
        f'/api/v1/organizers/{organizer.slug}/teams/{team.pk}/',
        {'force_hide_speaker_names': False},
        format='json',
    )
    assert resp.status_code == 400
    team.refresh_from_db()
    assert team.force_hide_speaker_names is True


@pytest.mark.django_db
def test_staff_user_api_token_does_not_inherit_browser_staff_session(
    org_events, scoped_actor, higher_team, allow_all_entitlements
):
    organizer, _, _ = org_events
    actor, _, _ = scoped_actor
    team_high, _ = higher_team

    actor.is_staff = True
    actor.save(update_fields=['is_staff'])

    session_client = APIClient()
    session_client.force_login(actor)
    session_key = session_client.session.session_key
    StaffSession.objects.create(user=actor, date_start=now(), session_key=session_key)

    # Token-authenticated request must NOT inherit browser staff bypass even when a StaffSession
    # exists (or when resolve_actor_from_request inspects a request carrying both auth and session).
    api_token = UserApiToken.objects.create(
        user=actor,
        name='Scoped Staff Token',
        endpoints={key: list(WRITE_PERMISSIONS) for key in ENDPOINTS},
    )

    _user, resolved_session_key, _token = resolve_actor_from_request(
        SimpleNamespace(user=actor, auth=api_token, session=SimpleNamespace(session_key=session_key))
    )
    assert resolved_session_key is None

    token_client = APIClient()
    token_client.credentials(HTTP_AUTHORIZATION='Token ' + api_token.token)
    resp = token_client.delete(f'/api/v1/organizers/{organizer.slug}/teams/{team_high.pk}/')
    assert resp.status_code == 403
    assert str(TEAM_MANAGE_DENIED) in str(resp.data['detail'])
    assert Team.objects.filter(pk=team_high.pk).exists()

    # Session-only request (without token auth) DOES receive the active staff session bypass
    rename_resp = session_client.patch(
        f'/api/v1/organizers/{organizer.slug}/teams/{team_high.pk}/',
        {'name': 'Staff Session Renamed'},
        format='json',
    )
    assert rename_resp.status_code == 200
    team_high.refresh_from_db()
    assert team_high.name == 'Staff Session Renamed'


@pytest.mark.django_db
def test_superuser_bypasses_api_team_ceiling(org_events, higher_team, allow_all_entitlements):
    organizer, _, _ = org_events
    team_high, _ = higher_team
    superuser = User.objects.create_superuser('super-api@example.com', 'pass1234')
    # Grant superuser minimal team membership to pass EventPermission organizer gate,
    # then verify is_superuser bypasses the permission ceiling for unheld permissions.
    minimal = Team.objects.create(organizer=organizer, name='Super Minimal', can_change_teams=True)
    minimal.members.add(superuser)

    api = APIClient()
    api.force_authenticate(user=superuser)
    resp = api.post(
        f'/api/v1/organizers/{organizer.slug}/teams/',
        {'name': 'Super Created', 'all_events': True, 'limit_events': [], 'can_manage_bank_transfers': True},
        format='json',
    )
    assert resp.status_code == 201
    assert (
        api.patch(
            f'/api/v1/organizers/{organizer.slug}/teams/{team_high.pk}/',
            {'name': 'Renamed by Superuser'},
            format='json',
        ).status_code
        == 200
    )


@pytest.mark.django_db
def test_talk_api_team_viewset_enforces_ceiling_and_aliases(
    org_events, scoped_actor, higher_team, allow_all_entitlements
):
    organizer, event_a, event_b = org_events
    actor, admin_team, _ = scoped_actor
    team_high, owner = higher_team
    pending_invite = team_high.invites.create(email='talk-pending@example.com')

    # Grant actor can_change_submissions on Event A only (and actor does NOT hold can_change_organizer_settings?
    # scoped_actor has can_change_organizer_settings=True; create a strict actor without it).
    strict_team = Team.objects.create(
        organizer=organizer,
        name='Strict Talk Manager',
        all_events=False,
        can_change_teams=True,
        can_change_submissions=True,
    )
    strict_team.limit_events.add(event_a)
    strict_actor = User.objects.create_user('strict-talk@example.com', 'pass1234')
    strict_team.members.add(strict_actor)
    strict_token = UserApiToken.objects.create(
        user=strict_actor,
        name='Strict Talk Token',
        endpoints={key: list(WRITE_PERMISSIONS) for key in ENDPOINTS},
    )

    factory = APIRequestFactory()

    def call_talk_viewset(method, path, actions, data=None, pk=None, invite_id=None):
        req_fn = getattr(factory, method)
        req = req_fn(path, data=data or {}, format='json')
        req.organizer = organizer
        req.resolver_match = SimpleNamespace(kwargs={'organizer': organizer.slug}, namespace=None)
        req.session = SimpleNamespace(session_key=None)
        force_authenticate(req, user=strict_actor, token=strict_token)
        view = TalkTeamViewSet.as_view(actions)
        kwargs = {'organizer': organizer.slug}
        if pk is not None:
            kwargs['pk'] = str(pk)
        if invite_id is not None:
            kwargs['invite_id'] = str(invite_id)
        return view(req, **kwargs)

    # Blocked via TalkTeamViewSet on writable field: can_change_event_settings not held by strict_actor
    resp = call_talk_viewset(
        'post',
        '/',
        {'post': 'create'},
        data={
            'name': 'Event Settings Escalation',
            'all_events': True,
            'limit_events': [],
            'can_change_event_settings': True,
        },
    )
    assert resp.status_code == 400
    assert str(TEAM_GRANT_DENIED) in str(resp.data['can_change_event_settings'])

    # Blocked via TalkTeamViewSet: can_change_submissions with all_events=True (actor only holds Event A)
    resp_all = call_talk_viewset(
        'post',
        '/',
        {'post': 'create'},
        data={
            'name': 'All Events Talk Escalation',
            'all_events': True,
            'limit_events': [],
            'can_change_submissions': True,
        },
    )
    assert resp_all.status_code == 400
    assert str(TEAM_GRANT_DENIED) in str(resp_all.data['can_change_submissions'])

    # TalkTeamSerializer.validate enforces event-scoped ceiling & British alias directly
    ser_req = SimpleNamespace(
        user=strict_actor,
        auth=strict_token,
        organizer=organizer,
        session=None,
        query_params=QueryDict(''),
    )
    talk_ser = TalkTeamSerializer(context={'request': ser_req})
    with pytest.raises(drf_exceptions.ValidationError) as exc_alias:
        talk_ser.validate(
            {
                'name': 'British Alias Escalation',
                'all_events': False,
                'limit_events': [event_a],
                'can_change_organiser_settings': True,
            }
        )
    assert 'can_change_organiser_settings' in exc_alias.value.detail

    # Actor holding canonical can_change_organizer_settings passes British alias validation
    org_settings_team = Team.objects.create(
        organizer=organizer,
        name='Canonical Orga Settings',
        all_events=False,
        can_change_teams=True,
        can_change_organizer_settings=True,
    )
    org_settings_team.limit_events.add(event_a)
    org_settings_user = User.objects.create_user('org-settings-talk@example.com', 'pass1234')
    org_settings_team.members.add(org_settings_user)
    org_req = SimpleNamespace(
        user=org_settings_user,
        auth=None,
        organizer=organizer,
        session=None,
        query_params=QueryDict(''),
    )
    assert (
        TalkTeamSerializer(context={'request': org_req}).validate(
            {
                'name': 'Allowed Alias',
                'all_events': False,
                'limit_events': [event_a],
                'can_change_organiser_settings': True,
            }
        )['can_change_organiser_settings']
        is True
    )

    with pytest.raises(drf_exceptions.ValidationError):
        talk_ser.validate(
            {
                'name': 'Event B Talk Escalation',
                'all_events': False,
                'limit_events': [event_b],
                'can_change_submissions': True,
            }
        )
    validated = talk_ser.validate(
        {
            'name': 'Talk Event A',
            'all_events': False,
            'limit_events': [event_a],
            'can_change_submissions': True,
        }
    )
    assert validated['can_change_submissions'] is True

    # Blocked on higher_team: update, destroy, invite, delete_invite, remove_member -> 403
    assert (
        call_talk_viewset(
            'patch', '/', {'patch': 'partial_update'}, data={'name': 'Hacked'}, pk=team_high.pk
        ).status_code
        == 403
    )
    assert call_talk_viewset('delete', '/', {'delete': 'destroy'}, pk=team_high.pk).status_code == 403
    assert (
        call_talk_viewset(
            'post', '/', {'post': 'invite'}, data={'email': strict_actor.email}, pk=team_high.pk
        ).status_code
        == 403
    )
    assert (
        call_talk_viewset(
            'delete', '/', {'delete': 'delete_invite'}, pk=team_high.pk, invite_id=pending_invite.pk
        ).status_code
        == 403
    )
    assert (
        call_talk_viewset(
            'post', '/', {'post': 'remove_member'}, data={'user_code': owner.code}, pk=team_high.pk
        ).status_code
        == 403
    )

    # Verify higher_team was untouched
    with scopes_disabled():
        team_high.refresh_from_db()
        assert team_high.name == 'Higher Privilege Team'
        assert list(team_high.members.all()) == [owner]
        assert team_high.invites.filter(pk=pending_invite.pk).exists()


@pytest.mark.django_db
def test_team_permission_fields_match_model():
    assert set(TEAM_PERMISSION_FIELDS) == set(Team._permission_field_names())


@pytest.mark.django_db
def test_track_scoped_ceiling_blocks_all_tracks_and_unheld_tracks(org_events, allow_all_entitlements):
    organizer, event_a, _ = org_events
    track_allowed = Track.objects.create(event=event_a, name='Allowed Track')
    track_other = Track.objects.create(event=event_a, name='Other Track')

    actor_team = Team.objects.create(
        organizer=organizer,
        name='Track Scoped Reviewer',
        all_events=False,
        can_change_teams=True,
        is_reviewer=True,
    )
    actor_team.limit_events.add(event_a)
    actor_team.limit_tracks.add(track_allowed)
    actor = User.objects.create_user('track-scoped@example.com', 'pass1234')
    actor_team.members.add(actor)

    # Form: allowed when keeping limit_tracks=[track_allowed]
    form_ok = TeamForm(
        data={
            'name': 'Track A Team',
            'limit_events': [event_a.pk],
            'is_reviewer': True,
            'all_tracks': False,
            'limit_tracks': [track_allowed.pk],
        },
        organizer=organizer,
        user=actor,
    )
    assert form_ok.is_valid(), form_ok.errors

    # Form: blocked when checking all_tracks=True (clears limit_tracks)
    form_all_tracks = TeamForm(
        data={
            'name': 'All Tracks Escalation',
            'limit_events': [event_a.pk],
            'is_reviewer': True,
            'all_tracks': True,
        },
        organizer=organizer,
        user=actor,
    )
    assert not form_all_tracks.is_valid()
    assert 'is_reviewer' in form_all_tracks.errors

    # Form: blocked when picking an unheld track
    form_other_track = TeamForm(
        data={
            'name': 'Other Track Escalation',
            'limit_events': [event_a.pk],
            'is_reviewer': True,
            'all_tracks': False,
            'limit_tracks': [track_allowed.pk, track_other.pk],
        },
        organizer=organizer,
        user=actor,
    )
    assert not form_other_track.is_valid()
    assert 'is_reviewer' in form_other_track.errors

    # REST API: blocked for empty limit_tracks (all tracks) and unheld track, allowed for held track
    api = APIClient()
    api.force_authenticate(user=actor)
    list_url = f'/api/v1/organizers/{organizer.slug}/teams/'
    assert (
        api.post(
            list_url,
            {
                'name': 'API All Tracks',
                'all_events': False,
                'limit_events': [event_a.slug],
                'limit_tracks': [],
                'is_reviewer': True,
            },
            format='json',
        ).status_code
        == 400
    )
    assert (
        api.post(
            list_url,
            {
                'name': 'API Other Track',
                'all_events': False,
                'limit_events': [event_a.slug],
                'limit_tracks': [track_other.pk],
                'is_reviewer': True,
            },
            format='json',
        ).status_code
        == 400
    )
    assert (
        api.post(
            list_url,
            {
                'name': 'API Allowed Track',
                'all_events': False,
                'limit_events': [event_a.slug],
                'limit_tracks': [track_allowed.pk],
                'is_reviewer': True,
            },
            format='json',
        ).status_code
        == 201
    )

    # Cannot edit/delete an existing reviewer team with wider track scope
    wider_track_team = Team.objects.create(
        organizer=organizer,
        name='All Tracks Reviewer Team',
        all_events=False,
        is_reviewer=True,
    )
    wider_track_team.limit_events.add(event_a)
    assert api.delete(f'{list_url}{wider_track_team.pk}/').status_code == 403


@pytest.mark.django_db
def test_teamshifts_role_ceiling_enforced(org_events, monkeypatch):
    organizer, event_a, event_b = org_events
    manager_team = Team.objects.create(
        organizer=organizer,
        name='Lead Manager',
        all_events=False,
        can_change_teams=True,
        teamshifts_role='lead',
        all_teamshifts_roles=False,
        limit_teamshifts_roles=[101],
    )
    manager_team.limit_events.add(event_a)
    actor = User.objects.create_user('shifts-lead@example.com', 'pass1234')
    manager_team.members.add(actor)

    # Actor cannot grant coordinator or all_teamshifts_roles or Event B shifts
    assert not actor_can_grant_teamshifts(
        organizer,
        teamshifts_role='coordinator',
        all_events=False,
        limit_event_ids=[event_a.pk],
        user=actor,
    )
    assert not actor_can_grant_teamshifts(
        organizer,
        teamshifts_role='lead',
        all_teamshifts_roles=True,
        all_events=False,
        limit_event_ids=[event_a.pk],
        user=actor,
    )
    assert not actor_can_grant_teamshifts(
        organizer,
        teamshifts_role='lead',
        all_teamshifts_roles=False,
        limit_teamshifts_roles=[],
        all_events=False,
        limit_event_ids=[event_b.pk],
        user=actor,
    )
    assert actor_can_grant_teamshifts(
        organizer,
        teamshifts_role='lead',
        all_teamshifts_roles=False,
        limit_teamshifts_roles=[],
        all_events=False,
        limit_event_ids=[event_a.pk],
        user=actor,
    )

    # Verify TeamForm rejects TeamShifts escalation when actor has no TeamShifts access
    no_shifts_team = Team.objects.create(
        organizer=organizer,
        name='No Shifts',
        all_events=True,
        can_change_teams=True,
    )
    no_shifts_actor = User.objects.create_user('no-shifts@example.com', 'pass1234')
    no_shifts_team.members.add(no_shifts_actor)
    form = TeamForm(
        data={
            'name': 'Shifts Escalation',
            'all_events': True,
            'teamshifts_role': 'lead',
            'all_teamshifts_roles': True,
        },
        organizer=organizer,
        user=no_shifts_actor,
    )
    # Simulate enabled plugin fields without requiring optional teamshifts package
    form.teamshifts_plugin_enabled = True
    form.fields['teamshifts_role'] = forms.CharField(required=False)
    form.fields['all_teamshifts_roles'] = forms.BooleanField(required=False)
    assert not form.is_valid()
    assert 'teamshifts_role' in form.errors


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_speaker_privacy_cannot_be_shed_by_creating_joining_or_leaving_teams(
    client, org_events, allow_all_entitlements
):
    organizer, event_a, _ = org_events
    flagged_team = Team.objects.create(
        organizer=organizer,
        name='Flagged Reviewers',
        all_events=False,
        can_change_teams=True,
        is_reviewer=True,
        force_hide_speaker_names=True,
        force_hide_speaker_emails=True,
    )
    flagged_team.limit_events.add(event_a)

    unflagged_team = Team.objects.create(
        organizer=organizer,
        name='Unflagged Reviewers',
        all_events=False,
        can_change_teams=True,
        is_reviewer=True,
        force_hide_speaker_names=False,
        force_hide_speaker_emails=False,
    )
    unflagged_team.limit_events.add(event_a)

    other_member = User.objects.create_user('other-rev@example.com', 'pass1234')
    flagged_team.members.add(other_member)
    unflagged_team.members.add(other_member)

    actor = User.objects.create_user('privacy-rev@example.com', 'pass1234')
    flagged_team.members.add(actor)

    # 1. Creating a new reviewer team without force_hide_speaker_names/emails must fail (Form + API)
    form_create = TeamForm(
        data={
            'name': 'Unflagged New Team',
            'limit_events': [event_a.pk],
            'is_reviewer': True,
            'force_hide_speaker_names': False,
            'force_hide_speaker_emails': False,
        },
        organizer=organizer,
        user=actor,
    )
    assert not form_create.is_valid()
    assert 'force_hide_speaker_names' in form_create.errors

    api = APIClient()
    api.force_authenticate(user=actor)
    assert (
        api.post(
            f'/api/v1/organizers/{organizer.slug}/teams/',
            {
                'name': 'API Unflagged New Team',
                'all_events': False,
                'limit_events': [event_a.slug],
                'is_reviewer': True,
                'force_hide_speaker_names': False,
                'force_hide_speaker_emails': False,
            },
            format='json',
        ).status_code
        == 400
    )

    # 2. Inviting oneself to an existing unflagged reviewer team must be denied (UI + API)
    client.force_login(actor)
    teams_url = reverse('eventyay_common:organizer.teams', kwargs={'organizer': organizer.slug})
    invite_resp = client.post(
        teams_url,
        {
            'team_action': 'members',
            'team_id': unflagged_team.pk,
            f'team-{unflagged_team.pk}-invite-user': actor.email,
        },
    )
    assert invite_resp.status_code == 403
    assert (
        api.post(
            f'/api/v1/organizers/{organizer.slug}/teams/{unflagged_team.pk}/invites/',
            {'email': actor.email},
            format='json',
        ).status_code
        == 403
    )

    # 3. Removing oneself from flagged_team while belonging to unflagged_team must be denied (UI + API)
    unflagged_team.members.add(actor)
    leave_resp = client.post(
        teams_url,
        {
            'team_action': 'members',
            'team_id': flagged_team.pk,
            'remove-member': str(actor.pk),
        },
    )
    assert leave_resp.status_code == 403
    assert (
        api.delete(f'/api/v1/organizers/{organizer.slug}/teams/{flagged_team.pk}/members/{actor.pk}/').status_code
        == 403
    )
    assert flagged_team.members.filter(pk=actor.pk).exists()

    # Removing another member remains allowed
    assert (
        api.delete(
            f'/api/v1/organizers/{organizer.slug}/teams/{flagged_team.pk}/members/{other_member.pk}/'
        ).status_code
        == 204
    )


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_organizer_teams_panel_hides_unusable_controls_for_higher_team(client, org_events, scoped_actor, higher_team):
    organizer, _, _ = org_events
    actor, admin_team, _ = scoped_actor
    team_high, _ = higher_team
    token = team_high.tokens.create(name='High Token')

    client.force_login(actor)
    teams_url = reverse('eventyay_common:organizer.teams', kwargs={'organizer': organizer.slug})
    html = client.get(teams_url).content.decode()

    high_start = html.index(f'id="team-accordion-{team_high.pk}"')
    admin_start = html.index(f'id="team-accordion-{admin_team.pk}"')
    # Determine slice bounds regardless of ordering
    if high_start < admin_start:
        high_section = html[high_start:admin_start]
    else:
        high_section = html[high_start:]

    assert 'High Token' in high_section
    assert 'Save permissions' not in high_section
    assert f'name="remove-token" value="{token.pk}"' not in high_section
    assert 'name="remove-member"' not in high_section


@pytest.mark.django_db
def test_permissionless_team_cannot_cover_unheld_events(org_events, scoped_actor, allow_all_entitlements):
    organizer, event_a, event_b = org_events
    actor, _, _ = scoped_actor

    # Permissionless team on Event B still grants event membership (ProductViewSet/QuotaViewSet read).
    event_b_empty = Team.objects.create(organizer=organizer, name='Event B Empty', all_events=False)
    event_b_empty.limit_events.add(event_b)

    api = APIClient()
    api.force_authenticate(user=actor)

    assert (
        api.patch(
            f'/api/v1/organizers/{organizer.slug}/teams/{event_b_empty.pk}/', {'name': 'X'}, format='json'
        ).status_code
        == 403
    )
    assert api.delete(f'/api/v1/organizers/{organizer.slug}/teams/{event_b_empty.pk}/').status_code == 403
    assert (
        api.post(
            f'/api/v1/organizers/{organizer.slug}/teams/',
            {'name': 'Empty B', 'all_events': False, 'limit_events': [event_b.slug]},
            format='json',
        ).status_code
        == 400
    )
    assert (
        api.post(
            f'/api/v1/organizers/{organizer.slug}/teams/',
            {'name': 'Org Perm All', 'all_events': True, 'limit_events': [], 'can_change_teams': True},
            format='json',
        ).status_code
        == 400
    )

    form = TeamForm(
        data={'name': 'Form Org Perm B', 'limit_events': [event_b.pk], 'can_change_teams': True},
        organizer=organizer,
        user=actor,
    )
    assert not form.is_valid()
    assert 'limit_events' in form.errors

    # Assigning a team strictly within Event A remains allowed.
    allowed_form = TeamForm(
        data={'name': 'Form Org Perm A', 'limit_events': [event_a.pk], 'can_change_teams': True},
        organizer=organizer,
        user=actor,
    )
    assert allowed_form.is_valid(), allowed_form.errors


@pytest.mark.django_db
def test_talk_api_serializer_accepts_valid_limit_tracks_and_blocks_escalation(org_events, allow_all_entitlements):
    organizer, event_a, event_b = org_events
    with scopes_disabled():
        track_a = Track.objects.create(event=event_a, name='Track A', color='#112233')
        track_b = Track.objects.create(event=event_b, name='Track B', color='#445566')

    team_a = Team.objects.create(
        organizer=organizer,
        name='Event A Track Reviewer',
        all_events=False,
        can_change_teams=True,
        is_reviewer=True,
    )
    team_a.limit_events.add(event_a)
    team_a.limit_tracks.add(track_a)
    actor = User.objects.create_user('talk-track@example.com', 'pass1234')
    team_a.members.add(actor)

    factory = APIRequestFactory()
    token = UserApiToken.objects.create(
        user=actor,
        name='Talk Track Token',
        endpoints={key: list(WRITE_PERMISSIONS) for key in ENDPOINTS},
    )
    view = TalkTeamViewSet.as_view({'post': 'create'})
    request = factory.post(
        f'/api/organisers/{organizer.slug}/teams/',
        {
            'name': 'Child Reviewer Team',
            'all_events': False,
            'limit_events': [event_a.slug],
            'limit_tracks': [track_a.pk],
            'is_reviewer': True,
        },
        format='json',
    )
    force_authenticate(request, user=actor, token=token)
    request.organizer = organizer
    request.organiser = organizer
    request.resolver_match = SimpleNamespace(kwargs={'organizer': organizer.slug}, namespace=None)
    request.session = SimpleNamespace(session_key=None, get=lambda *a, **k: False)
    resp = view(request, organizer=organizer.slug)
    assert resp.status_code == 201, resp.data

    bad_req = factory.post(
        f'/api/organisers/{organizer.slug}/teams/',
        {
            'name': 'Escalated Track Team',
            'all_events': False,
            'limit_events': [event_a.slug, event_b.slug],
            'limit_tracks': [track_a.pk, track_b.pk],
            'is_reviewer': True,
        },
        format='json',
    )
    force_authenticate(bad_req, user=actor, token=token)
    bad_req.organizer = organizer
    bad_req.organiser = organizer
    bad_req.resolver_match = SimpleNamespace(kwargs={'organizer': organizer.slug}, namespace=None)
    bad_req.session = SimpleNamespace(session_key=None, get=lambda *a, **k: False)
    bad_resp = view(bad_req, organizer=organizer.slug)
    assert bad_resp.status_code == 400


@pytest.mark.django_db
def test_retained_teamshifts_role_blocked_on_scope_expansion(org_events, allow_all_entitlements):
    organizer, event_a, event_b = org_events
    all_orders = Team.objects.create(
        organizer=organizer,
        name='All Orders Manager',
        all_events=True,
        can_change_teams=True,
        can_view_orders=True,
    )
    event_a_coord = Team.objects.create(
        organizer=organizer,
        name='Event A Coordinator',
        all_events=False,
        can_view_orders=True,
        teamshifts_role='coordinator',
    )
    event_a_coord.limit_events.add(event_a)

    actor = User.objects.create_user('shifts-expand@example.com', 'pass1234')
    all_orders.members.add(actor)
    event_a_coord.members.add(actor)

    # Even with hidden TeamShifts fields, TeamForm must block widening a retained role to all_events or Event B.
    form_hidden = TeamForm(
        instance=event_a_coord,
        data={'name': 'Widened Coordinator', 'all_events': True, 'can_view_orders': True},
        organizer=organizer,
        user=actor,
    )
    assert not form_hidden.is_valid()
    assert 'all_events' in form_hidden.errors

    # Organizer API PATCH must block widening to all_events while allowing a rename preserving Event A.
    api = APIClient()
    api.force_authenticate(user=actor)
    team_url = f'/api/v1/organizers/{organizer.slug}/teams/{event_a_coord.pk}/'
    assert api.patch(team_url, {'all_events': True, 'limit_events': []}, format='json').status_code == 400
    assert (
        api.patch(
            team_url,
            {'name': 'Event A Coordinator Renamed', 'all_events': False, 'limit_events': [event_a.slug]},
            format='json',
        ).status_code
        == 200
    )


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_speaker_privacy_enforced_on_delete_invite_accept_and_tokens(client, org_events, allow_all_entitlements):
    organizer, event_a, _ = org_events
    flagged = Team.objects.create(
        organizer=organizer,
        name='Flagged Team',
        all_events=False,
        can_change_teams=True,
        is_reviewer=True,
        force_hide_speaker_names=True,
        force_hide_speaker_emails=True,
    )
    flagged.limit_events.add(event_a)

    unflagged = Team.objects.create(
        organizer=organizer,
        name='Unflagged Talk Team',
        all_events=False,
        can_change_teams=True,
        is_reviewer=True,
        force_hide_speaker_names=False,
        force_hide_speaker_emails=False,
    )
    unflagged.limit_events.add(event_a)

    actor = User.objects.create_user('privacy-guard@example.com', 'pass1234')
    # Pending invite issued before actor became privacy-restricted.
    invite = TeamInvite.objects.create(
        team=unflagged,
        email=actor.email,
        user=actor,
        expires=now() + timedelta(days=1),
    )

    flagged.members.add(actor)

    # 1. Accepting previously issued invite after becoming restricted must fail.
    with pytest.raises(TeamInviteError):
        accept_team_invite(invite, actor)
    assert not unflagged.members.filter(pk=actor.pk).exists()

    # 2. Minting a token for overlapping unflagged team must fail via EventAPIView, OrganizerTeamsView, and REST API.
    client.force_login(actor)
    event_api_url = reverse('eventyay_common:event.api', kwargs={'organizer': organizer.slug, 'event': event_a.slug})
    client.post(
        event_api_url,
        {'token_action': 'create', 'team_id': unflagged.pk, f'token-{unflagged.pk}-name': 'Bypass Token'},
    )
    assert not unflagged.tokens.exists()

    teams_url = reverse('eventyay_common:organizer.teams', kwargs={'organizer': organizer.slug})
    token_resp = client.post(
        teams_url,
        {'team_action': 'tokens', 'team_id': unflagged.pk, f'team-{unflagged.pk}-token-name': 'Bypass Token'},
    )
    assert token_resp.status_code == 403
    assert not unflagged.tokens.exists()

    api = APIClient()
    api.force_authenticate(user=actor)
    assert (
        api.post(
            f'/api/v1/organizers/{organizer.slug}/teams/{unflagged.pk}/tokens/',
            {'name': 'API Bypass Token'},
            format='json',
        ).status_code
        == 403
    )

    # 3. Deleting flagged team while actor belongs to overlapping unflagged team must be blocked everywhere.
    unflagged.members.add(actor)
    assert api.delete(f'/api/v1/organizers/{organizer.slug}/teams/{flagged.pk}/').status_code == 403
    assert Team.objects.filter(pk=flagged.pk).exists()

    req = RequestFactory().post(
        f'/common/organizer/{organizer.slug}/team/{flagged.pk}/delete',
        {},
    )
    req.organizer = organizer
    req.user = actor
    del_view = TeamDeleteView()
    del_view.setup(req, organizer=organizer.slug, team=str(flagged.pk))
    with pytest.raises(PermissionDenied):
        del_view.post(req, organizer=organizer.slug, team=str(flagged.pk))
    assert Team.objects.filter(pk=flagged.pk).exists()

    talk_factory = APIRequestFactory()
    talk_token = UserApiToken.objects.create(
        user=actor,
        name='Talk Delete Token',
        endpoints={key: list(WRITE_PERMISSIONS) for key in ENDPOINTS},
    )
    talk_del_view = TalkTeamViewSet.as_view({'delete': 'destroy'})
    talk_req = talk_factory.delete(f'/api/organisers/{organizer.slug}/teams/{flagged.pk}/')
    force_authenticate(talk_req, user=actor, token=talk_token)
    talk_req.organizer = organizer
    talk_req.organiser = organizer
    talk_req.resolver_match = SimpleNamespace(kwargs={'organizer': organizer.slug}, namespace=None)
    talk_req.session = SimpleNamespace(session_key=None, get=lambda *a, **k: False)
    assert talk_del_view(talk_req, organizer=organizer.slug, pk=flagged.pk).status_code == 403
    assert Team.objects.filter(pk=flagged.pk).exists()


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_core_team_hides_membership_and_token_controls_for_non_core_manager(client, org_events):
    organizer, _, _ = org_events
    owner = User.objects.create_user('core-owner@example.com', 'pass1234')
    core_team = create_core_team(organizer, owner)
    core_token = core_team.tokens.create(name='Core Secret Token')

    # Non-core full-permission manager (not a member of core_team)
    manager_team = Team.objects.create(
        organizer=organizer,
        name='Shadow Admins',
        all_events=True,
        **{perm: True for perm in Team._permission_field_names()},
    )
    manager = User.objects.create_user('shadow-admin@example.com', 'pass1234')
    manager_team.members.add(manager)

    client.force_login(manager)
    teams_url = reverse('eventyay_common:organizer.teams', kwargs={'organizer': organizer.slug})
    resp = client.get(teams_url)
    assert resp.status_code == 200
    panels = {p['team'].pk: p for p in resp.context['team_panels']}
    assert panels[core_team.pk]['can_manage_membership'] is False

    html = resp.content.decode()
    core_start = html.index(f'id="team-accordion-{core_team.pk}"')
    manager_start = html.index(f'id="team-accordion-{manager_team.pk}"')
    if core_start < manager_start:
        core_section = html[core_start:manager_start]
    else:
        core_section = html[core_start:]

    assert 'Core Secret Token' in core_section
    assert f'name="remove-token" value="{core_token.pk}"' not in core_section
    assert 'team_action" value="tokens"' in core_section
    assert f'name="team-{core_team.pk}-token-name"' not in core_section


@pytest.mark.django_db
def test_talk_api_members_and_invites_are_read_only_on_team_patch(org_events, allow_all_entitlements):
    organizer, event_a, event_b = org_events
    owner = User.objects.create_user('talk-owner@example.com', 'pass1234')
    admin_b = Team.objects.create(organizer=organizer, name='Owner Team', all_events=True, can_change_teams=True)
    admin_b.members.add(owner)

    flagged = Team.objects.create(
        organizer=organizer,
        name='Flagged Talk Team',
        all_events=False,
        can_change_teams=True,
        is_reviewer=True,
        force_hide_speaker_names=True,
        force_hide_speaker_emails=True,
    )
    flagged.limit_events.add(event_a)

    other_team = Team.objects.create(
        organizer=organizer,
        name='Other Event A Team',
        all_events=False,
        can_view_orders=True,
    )
    other_team.limit_events.add(event_a)
    other_invite = other_team.invites.create(email='other-invite@example.com')

    actor = User.objects.create_user('talk-readonly@example.com', 'pass1234')
    other_member = User.objects.create_user('other-member@example.com', 'pass1234')
    non_member = User.objects.create_user('non-member@example.com', 'pass1234')
    flagged.members.add(actor, other_member)

    token = UserApiToken.objects.create(
        user=actor,
        name='Talk Patch Token',
        endpoints={key: list(WRITE_PERMISSIONS) for key in ENDPOINTS},
    )
    factory = APIRequestFactory()
    view = TalkTeamViewSet.as_view({'patch': 'partial_update'})
    req = factory.patch(
        f'/api/organisers/{organizer.slug}/teams/{flagged.pk}/',
        {
            'name': 'Renamed Talk Team',
            'members': [non_member.code],
            'invites': [other_invite.pk],
        },
        format='json',
    )
    force_authenticate(req, user=actor, token=token)
    req.organizer = organizer
    req.organiser = organizer
    req.resolver_match = SimpleNamespace(kwargs={'organizer': organizer.slug}, namespace=None)
    req.session = SimpleNamespace(session_key=None, get=lambda *a, **k: False)
    resp = view(req, organizer=organizer.slug, pk=flagged.pk)
    assert resp.status_code == 200, resp.data

    assert set(flagged.members.values_list('pk', flat=True)) == {actor.pk, other_member.pk}
    other_invite.refresh_from_db()
    assert other_invite.team_id == other_team.pk


@pytest.mark.django_db
def test_narrowing_restricted_team_events_cannot_shed_speaker_emails(org_events, allow_all_entitlements):
    organizer, event_a, event_b = org_events
    unflagged_a = Team.objects.create(
        organizer=organizer,
        name='Unflagged Event A Reviewer',
        all_events=False,
        is_reviewer=True,
        force_hide_speaker_emails=False,
    )
    unflagged_a.limit_events.add(event_a)

    email_restricted = Team.objects.create(
        organizer=organizer,
        name='Email Restricted A+B',
        all_events=False,
        can_change_teams=True,
        is_reviewer=True,
        force_hide_speaker_emails=True,
    )
    email_restricted.limit_events.add(event_a, event_b)

    actor = User.objects.create_user('narrow-email@example.com', 'pass1234')
    unflagged_a.members.add(actor)
    email_restricted.members.add(actor)

    # Removing Event A (where actor holds an unflagged reviewer team) must be blocked in TeamForm and API.
    bad_form = TeamForm(
        instance=email_restricted,
        data={
            'name': 'Only B',
            'limit_events': [event_b.pk],
            'can_change_teams': True,
            'is_reviewer': True,
            'force_hide_speaker_emails': True,
        },
        organizer=organizer,
        user=actor,
    )
    assert not bad_form.is_valid()
    assert 'limit_events' in bad_form.errors

    api = APIClient()
    api.force_authenticate(user=actor)
    team_url = f'/api/v1/organizers/{organizer.slug}/teams/{email_restricted.pk}/'
    assert api.patch(team_url, {'limit_events': [event_b.slug]}, format='json').status_code == 400

    # Removing Event B (where actor holds no unflagged reviewer team) remains allowed.
    ok_form = TeamForm(
        instance=email_restricted,
        data={
            'name': 'Only A',
            'limit_events': [event_a.pk],
            'can_change_teams': True,
            'is_reviewer': True,
            'force_hide_speaker_emails': True,
        },
        organizer=organizer,
        user=actor,
    )
    assert ok_form.is_valid(), ok_form.errors

    # Narrowing an all-events email-restricted team to all current events must fail when an unflagged
    # all-events talk/reviewer team remains (otherwise newly created future events lose the restriction).
    unflagged_all = Team.objects.create(
        organizer=organizer,
        name='Unflagged All Reviewer',
        all_events=True,
        is_reviewer=True,
        force_hide_speaker_emails=False,
    )
    restricted_all = Team.objects.create(
        organizer=organizer,
        name='Restricted All',
        all_events=True,
        can_change_teams=True,
        is_reviewer=True,
        force_hide_speaker_emails=True,
    )
    all_actor = User.objects.create_user('all-narrow@example.com', 'pass1234')
    unflagged_all.members.add(all_actor)
    restricted_all.members.add(all_actor)
    narrow_all_form = TeamForm(
        instance=restricted_all,
        data={
            'name': 'Current Events Only',
            'all_events': False,
            'limit_events': [event_a.pk, event_b.pk],
            'can_change_teams': True,
            'is_reviewer': True,
            'force_hide_speaker_emails': True,
        },
        organizer=organizer,
        user=all_actor,
    )
    assert not narrow_all_form.is_valid()
    assert 'limit_events' in narrow_all_form.errors


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_organizer_teams_panel_gates_token_creation_when_speaker_privacy_forbids(
    client, org_events, allow_all_entitlements
):
    organizer, event_a, _ = org_events
    flagged = Team.objects.create(
        organizer=organizer,
        name='Privacy Source Team',
        all_events=False,
        can_change_teams=True,
        is_reviewer=True,
        force_hide_speaker_names=True,
        force_hide_speaker_emails=True,
    )
    flagged.limit_events.add(event_a)

    unflagged = Team.objects.create(
        organizer=organizer,
        name='Unflagged Managed Team',
        all_events=False,
        can_change_teams=True,
        is_reviewer=True,
        force_hide_speaker_names=False,
        force_hide_speaker_emails=False,
    )
    unflagged.limit_events.add(event_a)
    existing_token = unflagged.tokens.create(name='Existing Token')

    actor = User.objects.create_user('panel-token-ui@example.com', 'pass1234')
    flagged.members.add(actor)

    client.force_login(actor)
    teams_url = reverse('eventyay_common:organizer.teams', kwargs={'organizer': organizer.slug})
    resp = client.get(teams_url)
    assert resp.status_code == 200
    panels = {p['team'].pk: p for p in resp.context['team_panels']}
    assert panels[unflagged.pk]['can_manage_membership'] is True
    assert panels[unflagged.pk]['can_create_team_token'] is False

    html = resp.content.decode()
    unflagged_start = html.index(f'id="team-accordion-{unflagged.pk}"')
    flagged_start = html.index(f'id="team-accordion-{flagged.pk}"')
    unflagged_section = (
        html[unflagged_start:flagged_start] if unflagged_start < flagged_start else html[unflagged_start:]
    )
    assert f'name="remove-token" value="{existing_token.pk}"' in unflagged_section
    assert f'name="team-{unflagged.pk}-token-name"' not in unflagged_section


@pytest.mark.django_db
def test_restricted_manager_cannot_grant_talk_access_on_non_member_team_without_privacy(
    org_events, allow_all_entitlements
):
    organizer, event_a, _ = org_events
    flagged = Team.objects.create(
        organizer=organizer,
        name='Restricted Manager Team',
        all_events=False,
        can_change_teams=True,
        can_view_orders=True,
        is_reviewer=True,
        force_hide_speaker_names=True,
        force_hide_speaker_emails=True,
    )
    flagged.limit_events.add(event_a)

    # Non-member team initially without talk permissions (allows token minting before edit).
    non_member_orders = Team.objects.create(
        organizer=organizer,
        name='Orders Only Non Member',
        all_events=False,
        can_view_orders=True,
    )
    non_member_orders.limit_events.add(event_a)
    non_member_orders.tokens.create(name='Pre-minted Token')

    actor = User.objects.create_user('non-member-escalate@example.com', 'pass1234')
    flagged.members.add(actor)

    bad_form = TeamForm(
        instance=non_member_orders,
        data={
            'name': 'Now Reviewer Too',
            'limit_events': [event_a.pk],
            'can_view_orders': True,
            'is_reviewer': True,
            'force_hide_speaker_names': False,
            'force_hide_speaker_emails': False,
        },
        organizer=organizer,
        user=actor,
    )
    assert not bad_form.is_valid()
    assert 'force_hide_speaker_names' in bad_form.errors

    api = APIClient()
    api.force_authenticate(user=actor)
    assert (
        api.patch(
            f'/api/v1/organizers/{organizer.slug}/teams/{non_member_orders.pk}/',
            {'is_reviewer': True},
            format='json',
        ).status_code
        == 400
    )

    good_form = TeamForm(
        instance=non_member_orders,
        data={
            'name': 'Now Properly Flagged Reviewer',
            'limit_events': [event_a.pk],
            'can_view_orders': True,
            'is_reviewer': True,
            'force_hide_speaker_names': True,
            'force_hide_speaker_emails': True,
        },
        organizer=organizer,
        user=actor,
    )
    assert good_form.is_valid(), good_form.errors


@pytest.mark.django_db
def test_narrowing_restricted_team_events_cannot_shed_speaker_names(org_events, allow_all_entitlements):
    organizer, event_a, event_b = org_events
    unflagged_a = Team.objects.create(
        organizer=organizer,
        name='Unflagged Names Event A Reviewer',
        all_events=False,
        is_reviewer=True,
        force_hide_speaker_names=False,
        force_hide_speaker_emails=False,
    )
    unflagged_a.limit_events.add(event_a)

    names_restricted = Team.objects.create(
        organizer=organizer,
        name='Names Restricted A+B',
        all_events=False,
        can_change_teams=True,
        is_reviewer=True,
        force_hide_speaker_names=True,
        force_hide_speaker_emails=False,
    )
    names_restricted.limit_events.add(event_a, event_b)

    actor = User.objects.create_user('narrow-names@example.com', 'pass1234')
    unflagged_a.members.add(actor)
    names_restricted.members.add(actor)

    bad_form = TeamForm(
        instance=names_restricted,
        data={
            'name': 'Only B',
            'limit_events': [event_b.pk],
            'can_change_teams': True,
            'is_reviewer': True,
            'force_hide_speaker_names': True,
        },
        organizer=organizer,
        user=actor,
    )
    assert not bad_form.is_valid()
    assert 'limit_events' in bad_form.errors

    api = APIClient()
    api.force_authenticate(user=actor)
    team_url = f'/api/v1/organizers/{organizer.slug}/teams/{names_restricted.pk}/'
    assert api.patch(team_url, {'limit_events': [event_b.slug]}, format='json').status_code == 400

    ok_form = TeamForm(
        instance=names_restricted,
        data={
            'name': 'Only A',
            'limit_events': [event_a.pk],
            'can_change_teams': True,
            'is_reviewer': True,
            'force_hide_speaker_names': True,
        },
        organizer=organizer,
        user=actor,
    )
    assert ok_form.is_valid(), ok_form.errors

    # Having force_hide_speaker_emails=True on the other team must not satisfy missing force_hide_speaker_names.
    email_only_a = Team.objects.create(
        organizer=organizer,
        name='Email Only Event A Reviewer',
        all_events=False,
        is_reviewer=True,
        force_hide_speaker_names=False,
        force_hide_speaker_emails=True,
    )
    email_only_a.limit_events.add(event_a)
    both_restricted = Team.objects.create(
        organizer=organizer,
        name='Both Restricted A+B',
        all_events=False,
        can_change_teams=True,
        is_reviewer=True,
        force_hide_speaker_names=True,
        force_hide_speaker_emails=True,
    )
    both_restricted.limit_events.add(event_a, event_b)
    mixed_actor = User.objects.create_user('mixed-narrow@example.com', 'pass1234')
    email_only_a.members.add(mixed_actor)
    both_restricted.members.add(mixed_actor)
    mixed_bad_form = TeamForm(
        instance=both_restricted,
        data={
            'name': 'Only B',
            'limit_events': [event_b.pk],
            'can_change_teams': True,
            'is_reviewer': True,
            'force_hide_speaker_names': True,
            'force_hide_speaker_emails': True,
        },
        organizer=organizer,
        user=mixed_actor,
    )
    assert not mixed_bad_form.is_valid()
    assert 'limit_events' in mixed_bad_form.errors

    unflagged_all = Team.objects.create(
        organizer=organizer,
        name='Unflagged Names All Reviewer',
        all_events=True,
        is_reviewer=True,
        force_hide_speaker_names=False,
        force_hide_speaker_emails=False,
    )
    restricted_all = Team.objects.create(
        organizer=organizer,
        name='Names Restricted All',
        all_events=True,
        can_change_teams=True,
        is_reviewer=True,
        force_hide_speaker_names=True,
        force_hide_speaker_emails=False,
    )
    all_actor = User.objects.create_user('all-narrow-names@example.com', 'pass1234')
    unflagged_all.members.add(all_actor)
    restricted_all.members.add(all_actor)
    narrow_all_form = TeamForm(
        instance=restricted_all,
        data={
            'name': 'Current Events Only',
            'all_events': False,
            'limit_events': [event_a.pk, event_b.pk],
            'can_change_teams': True,
            'is_reviewer': True,
            'force_hide_speaker_names': True,
        },
        organizer=organizer,
        user=all_actor,
    )
    assert not narrow_all_form.is_valid()
    assert 'limit_events' in narrow_all_form.errors
