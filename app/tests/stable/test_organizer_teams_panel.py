import json

import pytest
from django.urls import reverse
from django_scopes import scopes_disabled

from eventyay.base.models import Team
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
def test_teams_page_shows_pending_invitation_label(organizer_client, organizer, team):
    with scopes_disabled():
        team.invites.create(email='pending@example.com')
    url = reverse('eventyay_common:organizer.teams', kwargs={'organizer': organizer.slug})
    response = organizer_client.get(url)
    html = response.content.decode()
    assert 'Pending' in html
    assert 'fa-envelope-o' not in html