from datetime import timedelta
from types import SimpleNamespace

import pytest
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
from eventyay.base.models import Event, Organizer, Team, TeamAPIToken, TeamInvite, User, UserApiToken
from eventyay.base.models.auth import StaffSession
from eventyay.base.models.auth_token import ENDPOINTS, WRITE_PERMISSIONS
from eventyay.control.forms.organizer_forms.team_form import TeamForm
from eventyay.eventyay_common.views.team import TeamUpdateView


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
def test_organizer_teams_view_blocks_editing_and_deleting_higher_team(
    client, org_events, scoped_actor, higher_team
):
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

    # TeamDeleteView GET and POST must return 403 for higher-privileged teams
    for target in (team_high, event_b_orders):
        delete_url = reverse(
            'eventyay_common:organizer.team.delete',
            kwargs={'organizer': organizer.slug, 'team': target.pk},
        )
        assert client.get(delete_url).status_code == 403
        assert client.post(delete_url).status_code == 403
        assert Team.objects.filter(pk=target.pk).exists()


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
    actor, _, _ = scoped_actor

    # Team covering all_events=True (which covers Event B too) with can_view_orders
    all_orders_team = Team.objects.create(
        organizer=organizer,
        name='All Events Orders',
        all_events=True,
        can_view_orders=True,
    )

    client.force_login(actor)
    url = reverse('eventyay_common:event.api', kwargs={'organizer': organizer.slug, 'event': event_a.slug})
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
        assert api.put(
            team_url,
            {'name': 'Hacked', 'all_events': False, 'limit_events': [event_a.slug], 'can_change_teams': True},
            format='json',
        ).status_code == 403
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
def test_organizer_api_blocks_clearing_speaker_privacy_for_team_member(
    org_events, allow_all_entitlements
):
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
    StaffSession.objects.create(user=actor, date_start=now(), session_key='browser-staff-key')

    api_token = UserApiToken.objects.create(
        user=actor,
        name='Scoped Staff Token',
        endpoints={key: list(WRITE_PERMISSIONS) for key in ENDPOINTS},
    )
    api = APIClient()
    api.credentials(HTTP_AUTHORIZATION='Token ' + api_token.token)
    resp = api.delete(f'/api/v1/organizers/{organizer.slug}/teams/{team_high.pk}/')
    assert resp.status_code == 403
    assert Team.objects.filter(pk=team_high.pk).exists()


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
    assert api.patch(
        f'/api/v1/organizers/{organizer.slug}/teams/{team_high.pk}/',
        {'name': 'Renamed by Superuser'},
        format='json',
    ).status_code == 200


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

    # Blocked via TalkTeamViewSet: British spelling alias can_change_organiser_settings not held by strict_actor
    resp = call_talk_viewset(
        'post',
        '/',
        {'post': 'create'},
        data={
            'name': 'Alias Escalation',
            'all_events': True,
            'limit_events': [],
            'can_change_organiser_settings': True,
        },
    )
    assert resp.status_code == 400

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

    # TalkTeamSerializer.validate enforces event-scoped ceiling & British alias directly
    ser_req = SimpleNamespace(
        user=strict_actor,
        auth=strict_token,
        organizer=organizer,
        session=None,
        query_params=QueryDict(''),
    )
    talk_ser = TalkTeamSerializer(context={'request': ser_req})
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
