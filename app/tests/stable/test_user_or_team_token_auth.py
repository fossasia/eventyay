import pytest
from django.contrib.auth.models import AnonymousUser
from django.utils.timezone import now
from django_scopes import scope
from rest_framework.exceptions import AuthenticationFailed

from eventyay.api.auth.token import TeamTokenAuthentication
from eventyay.base.models.auth_token import UserApiToken, generate_api_token
from eventyay.base.models.organizer import TeamAPIToken
from eventyay.common.auth import UserOrTeamTokenAuthentication


@pytest.mark.django_db
def test_user_or_team_token_accepts_user_api_token(user, event):
    token_value = generate_api_token()
    token = UserApiToken.objects.create(
        name='user-token',
        user=user,
        token=token_value,
    )
    with scope(event=event):
        token.events.set([event])

    principal, auth = UserOrTeamTokenAuthentication().authenticate_credentials(token_value)
    assert principal == user
    assert auth == token
    assert isinstance(auth, UserApiToken)


@pytest.mark.django_db
def test_user_or_team_token_matches_legacy_team_token_auth(team):
    """Team tokens must keep the same (AnonymousUser, TeamAPIToken) return shape."""
    token_value = generate_api_token()
    token = TeamAPIToken.objects.create(
        name='team-token',
        team=team,
        token=token_value,
    )

    combined = UserOrTeamTokenAuthentication().authenticate_credentials(token_value)
    legacy = TeamTokenAuthentication().authenticate_credentials(token_value)

    assert isinstance(combined[0], AnonymousUser)
    assert combined[1] == token
    assert type(combined[0]) is type(legacy[0])
    assert combined[1] == legacy[1]


@pytest.mark.django_db
def test_user_or_team_token_rejects_inactive_team_token(team):
    token_value = generate_api_token()
    TeamAPIToken.objects.create(
        name='inactive-team-token',
        team=team,
        token=token_value,
        active=False,
    )

    with pytest.raises(AuthenticationFailed, match='inactive'):
        UserOrTeamTokenAuthentication().authenticate_credentials(token_value)


@pytest.mark.django_db
def test_user_or_team_token_rejects_expired_user_token(user, event):
    token_value = generate_api_token()
    token = UserApiToken.objects.create(
        name='expired-user-token',
        user=user,
        token=token_value,
        expires=now(),
    )
    with scope(event=event):
        token.events.set([event])

    with pytest.raises(AuthenticationFailed, match='Invalid token'):
        UserOrTeamTokenAuthentication().authenticate_credentials(token_value)


@pytest.mark.django_db
def test_user_or_team_token_rejects_unknown_token():
    with pytest.raises(AuthenticationFailed, match='Invalid token'):
        UserOrTeamTokenAuthentication().authenticate_credentials('not-a-real-token')


@pytest.mark.django_db
def test_user_or_team_token_ignores_non_token_authorization(rf):
    """Device/OAuth/session headers must not be claimed by this authenticator."""
    request = rf.get('/')
    request.META['HTTP_AUTHORIZATION'] = f'Device {generate_api_token()}'
    assert UserOrTeamTokenAuthentication().authenticate(request) is None


@pytest.mark.parametrize(
    ('actions', 'status', 'published'),
    [
        (['list', 'retrieve'], 403, False),
        (['list', 'retrieve', 'actions'], 200, True),
    ],
)
@pytest.mark.usefixtures('allow_all_entitlements')
def test_publish_talks_requires_events_action_permission(client, user, team, event, actions, status, published):
    with scope(event=event):
        event.talks_published = False
        event.save()
        token = UserApiToken.objects.create(name='publish', user=user, endpoints={'events': actions})
        token.events.set([event])

    response = client.post(
        f'/api/v1/organizers/{event.organizer.slug}/events/{event.slug}/publish-talks/',
        headers={'Authorization': f'Token {token.token}'},
    )

    assert response.status_code == status
    with scope(event=event):
        event.refresh_from_db()
        assert event.talks_published is published
