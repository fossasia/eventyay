import json
import shutil
import subprocess
from pathlib import Path

import pytest
from django.test import override_settings
from django.urls import reverse
from django_scopes import scopes_disabled

import eventyay
from eventyay.base.models import Team, User
from eventyay.base.services.organizer_creation import create_core_team
from eventyay.eventyay_common.utils import suggest_team_api_token_name


@pytest.mark.django_db
def test_suggest_team_api_token_name_uses_team_name_and_sequence(team):
    with scopes_disabled():
        team.name = 'Wikimedia Admin Team'
        team.save()
        team.tokens.create(name='Wikimedia_Admin_Team_token1')
    assert suggest_team_api_token_name(team) == 'Wikimedia_Admin_Team_token2'


@pytest.mark.django_db
def test_suggest_team_api_token_name_stays_within_the_field_limit(team):
    with scopes_disabled():
        team.name = 'A' * 190
        team.save()
        team.tokens.create(name=('A' * 183) + '_token1')
    suggestion = suggest_team_api_token_name(team)
    assert len(suggestion) <= 190
    assert suggestion.endswith('_token2')


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_core_team_appears_first_on_teams_page(organizer_client, organizer, user, team):
    with scopes_disabled():
        create_core_team(organizer, user)
        helpers = Team.objects.create(organizer=organizer, name='AAA Helpers', can_change_teams=True)
        helpers.members.add(user)
    url = reverse('eventyay_common:organizer.teams', kwargs={'organizer': organizer.slug})
    response = organizer_client.get(url)
    html = response.content.decode()
    core_index = html.index('Core Organizing Team')
    helpers_index = html.index('AAA Helpers')
    assert core_index < helpers_index


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_teams_panel_ajax_token_create_returns_secret_in_json(organizer_client, organizer, team):
    url = reverse('eventyay_common:organizer.teams', kwargs={'organizer': organizer.slug})
    response = organizer_client.post(
        url,
        {
            'team_action': 'tokens',
            'team_id': team.pk,
            f'team-{team.pk}-token-name': 'Panel_token1',
        },
        HTTP_X_TEAM_PANEL_UPDATE='1',
        HTTP_ACCEPT='application/json',
    )
    assert response.status_code == 200
    payload = json.loads(response.content)
    with scopes_disabled():
        token = team.tokens.get(name='Panel_token1')
    assert payload['created_token']['secret'] == token.token
    assert token.token not in payload['html']


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_teams_panel_creates_token_from_suggested_name(organizer_client, organizer, team):
    suggested = suggest_team_api_token_name(team)
    url = reverse('eventyay_common:organizer.teams', kwargs={'organizer': organizer.slug})
    response = organizer_client.post(
        url,
        {
            'team_action': 'tokens',
            'team_id': team.pk,
            f'team-{team.pk}-token-name': suggested,
        },
        HTTP_X_TEAM_PANEL_UPDATE='1',
        HTTP_ACCEPT='application/json',
    )
    assert response.status_code == 200
    payload = json.loads(response.content)
    with scopes_disabled():
        token = team.tokens.get(name=suggested)
    assert payload['created_token']['name'] == suggested
    assert payload['created_token']['secret'] == token.token
    assert payload['message']['level'] != 'error'
    next_suggested = suggest_team_api_token_name(team)
    assert next_suggested != suggested
    assert next_suggested in payload['html']


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_teams_page_shows_pending_invitation_label(organizer_client, organizer, team):
    with scopes_disabled():
        team.invites.create(email='pending@example.com')
    url = reverse('eventyay_common:organizer.teams', kwargs={'organizer': organizer.slug})
    response = organizer_client.get(url)
    html = response.content.decode()
    assert 'Pending' in html
    assert 'fa-envelope-o' not in html


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_teams_panel_ajax_creates_invitation_and_updates_pending_count(organizer_client, organizer, team):
    url = reverse('eventyay_common:organizer.teams', kwargs={'organizer': organizer.slug})
    response = organizer_client.post(
        url,
        {
            'team_action': 'members',
            'team_id': team.pk,
            f'team-{team.pk}-invite-user': 'new-invitee@example.com',
        },
        HTTP_X_TEAM_PANEL_UPDATE='1',
        HTTP_ACCEPT='application/json',
    )
    assert response.status_code == 200
    payload = json.loads(response.content)
    with scopes_disabled():
        assert team.invites.filter(email='new-invitee@example.com').exists()
    assert payload['message']['level'] != 'error'
    assert 'new-invitee@example.com' in payload['html']
    assert '1 invite pending' in payload['html']
    assert 'Pending' in payload['html']


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_teams_panel_non_fragment_empty_invite_shows_error_message(organizer_client, organizer, team):
    url = reverse('eventyay_common:organizer.teams', kwargs={'organizer': organizer.slug})
    response = organizer_client.post(
        url,
        {
            'team_action': 'members',
            'team_id': team.pk,
            f'team-{team.pk}-invite-user': '',
        },
    )
    assert response.status_code == 200
    assert 'Your changes could not be saved.' in response.content.decode()


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_teams_panel_ajax_removes_member_invite_and_token(organizer_client, organizer, team, user):
    with scopes_disabled():
        other = User.objects.create_user('other-member@example.com', 'x')
        team.members.add(other)
        invite = team.invites.create(email='pending-remove@example.com')
        token = team.tokens.create(name='Panel_remove_token')
    url = reverse('eventyay_common:organizer.teams', kwargs={'organizer': organizer.slug})
    headers = {'HTTP_X_TEAM_PANEL_UPDATE': '1', 'HTTP_ACCEPT': 'application/json'}

    member_response = organizer_client.post(
        url,
        {'team_action': 'members', 'team_id': team.pk, 'remove-member': other.pk},
        **headers,
    )
    assert member_response.status_code == 200
    assert json.loads(member_response.content)['message']['level'] != 'error'

    invite_response = organizer_client.post(
        url,
        {'team_action': 'members', 'team_id': team.pk, 'remove-invite': invite.pk},
        **headers,
    )
    assert invite_response.status_code == 200
    assert json.loads(invite_response.content)['message']['level'] != 'error'

    token_response = organizer_client.post(
        url,
        {'team_action': 'tokens', 'team_id': team.pk, 'remove-token': token.pk},
        **headers,
    )
    assert token_response.status_code == 200
    assert json.loads(token_response.content)['message']['level'] != 'error'

    stale_member_response = organizer_client.post(
        url,
        {'team_action': 'members', 'team_id': team.pk, 'remove-member': other.pk},
        **headers,
    )
    assert stale_member_response.status_code == 200
    assert json.loads(stale_member_response.content)['message']['level'] == 'error'

    stale_resend_response = organizer_client.post(
        url,
        {'team_action': 'members', 'team_id': team.pk, 'resend-invite': invite.pk},
        **headers,
    )
    assert stale_resend_response.status_code == 200
    assert json.loads(stale_resend_response.content)['message']['level'] == 'error'

    with scopes_disabled():
        assert not team.members.filter(pk=other.pk).exists()
        assert not team.invites.filter(pk=invite.pk).exists()
        token.refresh_from_db()
        assert token.active is False


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_teams_panel_renders_confirmation_metadata_and_dialogs(organizer_client, organizer, team, user):
    with scopes_disabled():
        other = User.objects.create_user('confirm-member@example.com', 'x')
        team.members.add(other)
        team.invites.create(email='confirm-invite@example.com')
        team.tokens.create(name='Confirm_token')
    url = reverse('eventyay_common:organizer.teams', kwargs={'organizer': organizer.slug})
    response = organizer_client.get(url)
    assert response.status_code == 200
    html = response.content.decode()
    assert 'id="pretix-confirm-dialog"' in html
    assert 'id="team-token-created-dialog"' in html
    assert 'team-token-dialog__secret' in html
    assert html.count('data-confirm-class="btn-danger"') >= 3
    assert 'data-confirm-title="Remove team member"' in html
    assert 'data-confirm-title="Remove invitation"' in html
    assert 'data-confirm-title="Revoke API token"' in html


TEAM_PANEL_UPDATE_JS = Path(eventyay.__file__).parent / 'static' / 'eventyay-common' / 'js' / 'organizerTeams.js'

TEAM_PANEL_UPDATE_RUNNER = r"""
globalThis.document = {
    readyState: 'complete',
    querySelectorAll: () => [],
    addEventListener: () => {},
};
const { applyTeamSectionUpdate, dynamicSectionSelector } = await import(process.argv[1]);

function element(name, children = {}, classes = []) {
    return {
        name,
        replacedBy: null,
        querySelector: (selector) => children[selector] || null,
        matches: (selector) => classes.some((cls) => selector === `.${cls}`),
        replaceWith(next) {
            this.replacedBy = next.name;
        },
    };
}

function panel(prefix, { withTokenForm = true } = {}) {
    const parts = {
        '[data-team-meta]': element(`${prefix}-meta`),
        '.team-permissions-form': element(`${prefix}-permissions`, {}, ['team-permissions-form']),
        '#team-members-1': element(`${prefix}-members-collapse`),
        '.team-members-form': element(`${prefix}-members`, {}, ['team-members-form', 'team-panel-dynamic-form']),
    };
    if (withTokenForm) {
        parts['.team-token-form'] = element(`${prefix}-tokens`, {}, ['team-token-form', 'team-panel-dynamic-form']);
    }
    return { root: element(prefix, parts), parts };
}

const replacements = (parts) =>
    Object.fromEntries(Object.entries(parts).map(([selector, el]) => [selector, el.replacedBy]));

const live = panel('live');
const tokenUpdate = applyTeamSectionUpdate(
    live.root,
    panel('fresh').root,
    dynamicSectionSelector(live.parts['.team-token-form']),
);

const stale = panel('stale');
const incompleteUpdate = applyTeamSectionUpdate(
    stale.root,
    panel('fresh', { withTokenForm: false }).root,
    dynamicSectionSelector(stale.parts['.team-token-form']),
);

console.log(JSON.stringify({
    tokenUpdate,
    tokenReplacements: replacements(live.parts),
    incompleteUpdate,
    incompleteReplacements: replacements(stale.parts),
    permissionsSelector: dynamicSectionSelector(live.parts['.team-permissions-form']),
    membersSelector: dynamicSectionSelector(live.parts['.team-members-form']),
}));
"""


def test_team_section_update_keeps_unsaved_permissions_and_open_section():
    """An async token response swaps only the token form and counters, never the permission draft."""
    node = shutil.which('node')
    if not node:
        pytest.skip('node is not installed')
    proc = subprocess.run(
        [node, '--input-type=module', '-e', TEAM_PANEL_UPDATE_RUNNER, TEAM_PANEL_UPDATE_JS.as_uri()],
        capture_output=True,
        text=True,
        check=True,
    )
    result = json.loads(proc.stdout)

    assert result['tokenUpdate'] is True
    assert result['tokenReplacements'] == {
        '[data-team-meta]': 'fresh-meta',
        '.team-permissions-form': None,
        '#team-members-1': None,
        '.team-members-form': None,
        '.team-token-form': 'fresh-tokens',
    }
    assert result['incompleteUpdate'] is False
    assert set(result['incompleteReplacements'].values()) == {None}
    assert result['permissionsSelector'] is None
    assert result['membersSelector'] == '.team-members-form'


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_teams_panel_fragment_has_one_of_each_partially_updated_section(organizer_client, organizer, team):
    url = reverse('eventyay_common:organizer.teams', kwargs={'organizer': organizer.slug})
    response = organizer_client.post(
        url,
        {
            'team_action': 'members',
            'team_id': team.pk,
            f'team-{team.pk}-invite-user': 'section-invitee@example.com',
        },
        HTTP_X_TEAM_PANEL_UPDATE='1',
        HTTP_ACCEPT='application/json',
    )
    assert response.status_code == 200
    html = json.loads(response.content)['html']
    assert html.count('data-team-meta') == 1
    assert html.count('team-members-form') == 1
    assert html.count('team-token-form') == 1
    assert html.count('data-team-panel-root') == 1
