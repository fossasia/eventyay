from datetime import timedelta
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest
from django.urls import reverse
from django.utils.timezone import now

from eventyay.api.models import OAuthAccessToken, OAuthApplication, OAuthGrant, OAuthRefreshToken
from eventyay.base.models import Organizer, User


REDIRECT_URI = 'https://example.org/callback'


@pytest.fixture
def application(user):
    return OAuthApplication.objects.create(
        name='Badge Printer',
        client_type='confidential',
        authorization_grant_type='authorization-code',
        redirect_uris=REDIRECT_URI,
        user=user,
    )


@pytest.fixture
def token(user, application):
    return OAuthAccessToken.objects.create(
        user=user,
        application=application,
        token='access-token-value',
        expires=now() + timedelta(hours=24),
        scope='read',
    )


@pytest.fixture
def refresh_token(token):
    return OAuthRefreshToken.objects.create(
        user=token.user,
        application=token.application,
        token='refresh-token-value',
        access_token=token,
    )


def test_authorization_issues_a_code_only_for_the_users_organizers(organizer_client, organizer, application, user):
    other = Organizer.objects.create(name='Other Org', slug='other')
    params = {
        'client_id': application.client_id,
        'response_type': 'code',
        'redirect_uri': REDIRECT_URI,
        'scope': 'read',
        'approval_prompt': 'force',
        'state': 'xyz',
    }
    url = f'{reverse("api-v1:authorize")}?{urlencode(params)}'
    consent = organizer_client.get(url)
    assert consent.status_code == 200
    assert application.name in consent.content.decode()
    assert str(organizer.name) in consent.content.decode()
    assert str(other.name) not in consent.content.decode()

    denied = organizer_client.post(url, {**params, 'organizers': [other.pk], 'allow': 'Authorize'})
    assert denied.status_code == 200
    assert 'organizers' in denied.context['form'].errors
    assert not OAuthGrant.objects.filter(application=application).exists()

    response = organizer_client.post(url, {**params, 'organizers': [organizer.pk], 'allow': 'Authorize'})
    assert response.status_code == 302
    location = urlsplit(response.url)
    assert location._replace(query='').geturl() == REDIRECT_URI
    query = parse_qs(location.query)
    assert query['state'] == ['xyz']
    grant = OAuthGrant.objects.get(code=query['code'][0], application=application, user=user)
    assert list(grant.organizers.all()) == [organizer]


def test_revoking_access_removes_tokens_and_keeps_application(authenticated_client, token, refresh_token, application):
    apps = reverse('eventyay_common:account.oauth.authorized-apps')
    revoke = reverse('eventyay_common:account.oauth.authorized-app.revoke', kwargs={'pk': token.pk})
    listing = authenticated_client.get(apps)
    assert listing.status_code == 200
    assert revoke in listing.content.decode()

    confirmation = authenticated_client.get(revoke)
    assert confirmation.status_code == 200
    assert application.name in confirmation.content.decode()
    assert '%(application)s' not in confirmation.content.decode()

    response = authenticated_client.post(revoke)
    assert response.status_code == 302
    assert response.url == apps
    assert not OAuthAccessToken.objects.filter(pk=token.pk).exists()
    refresh_token.refresh_from_db()
    assert refresh_token.revoked is not None
    application.refresh_from_db()
    assert application.active


def test_application_deletion_preserves_log_and_revokes_both_tokens(
    authenticated_client, user, application, token, refresh_token
):
    user.log_action('eventyay.user.settings.changed', user=user)
    entry = user.all_logentries.get(action_type='eventyay.user.settings.changed')
    entry.oauth_application = application
    entry.save(update_fields=['oauth_application'])
    assert token.is_valid(['read'])

    response = authenticated_client.post(
        reverse('eventyay_common:account.oauth.own-app.delete', kwargs={'pk': application.pk})
    )
    assert response.status_code == 302
    assert response.url == reverse('eventyay_common:account.oauth.own-apps')

    entry.refresh_from_db()
    assert entry.oauth_application_id == application.pk
    application.refresh_from_db()
    assert not application.active
    assert not application.is_usable(None)
    token.refresh_from_db()
    refresh_token.refresh_from_db()
    assert not token.is_valid(['read'])
    assert refresh_token.revoked is not None
    assert refresh_token.access_token_id is None
    listing = authenticated_client.get(response.url)
    assert listing.status_code == 200
    assert application.name not in listing.content.decode()


def test_other_user_cannot_delete_application_or_revoke_access(client, application, token):
    client.force_login(User.objects.create_user(email='other@example.org'))
    assert (
        client.post(reverse('eventyay_common:account.oauth.own-app.delete', kwargs={'pk': application.pk})).status_code
        == 404
    )
    assert (
        client.post(reverse('eventyay_common:account.oauth.authorized-app.revoke', kwargs={'pk': token.pk})).status_code
        == 404
    )
    application.refresh_from_db()
    token.refresh_from_db()
    assert application.active
    assert token.is_valid(['read'])
