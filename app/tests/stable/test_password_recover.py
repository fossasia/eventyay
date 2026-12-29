"""
Tests for the password recovery link handling.
"""

import logging
from unittest import mock
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest
from bs4 import BeautifulSoup
from django.contrib.auth.tokens import default_token_generator
from django.core import mail as djmail
from django.template import TemplateDoesNotExist, TemplateSyntaxError
from django.template.loader import get_template
from django.test import RequestFactory, override_settings
from django.urls import reverse


def _send_reset_and_capture_logs(user, caplog):
    # The eventyay logger does not propagate to root, so attach caplog to it directly.
    eventyay_logger = logging.getLogger('eventyay')
    eventyay_logger.addHandler(caplog.handler)
    try:
        with (
            caplog.at_level(logging.DEBUG, logger='eventyay'),
            mock.patch.object(default_token_generator, 'make_token', return_value='synthetic-reset-token'),
        ):
            user.send_password_reset(RequestFactory().get('/'), sync_send=True)
    finally:
        eventyay_logger.removeHandler(caplog.handler)

    assert len(djmail.outbox) == 1
    assert 'synthetic-reset-token' in djmail.outbox[0].body
    return caplog.text


@pytest.mark.django_db
@override_settings(DEBUG=False)
def test_password_reset_token_is_not_logged_in_production(user, caplog):
    assert 'synthetic-reset-token' not in _send_reset_and_capture_logs(user, caplog)


@pytest.mark.django_db
@override_settings(DEBUG=True)
def test_password_reset_link_is_logged_in_debug(user, caplog):
    assert 'synthetic-reset-token' in _send_reset_and_capture_logs(user, caplog)


@pytest.mark.django_db
def test_password_reset_email_has_button_and_fallback_link(user):
    user.send_password_reset(RequestFactory().get('/'), sync_send=True)

    message = djmail.outbox[0]
    html_part = next(part for part in message.message().walk() if part.get_content_type() == 'text/html')
    soup = BeautifulSoup(html_part.get_payload(decode=True).decode(), 'html.parser')
    button = soup.select_one('a.button')
    reset_url = button['href']

    assert button.get_text() == 'Reset password'
    reset_url_parts = urlsplit(reset_url)
    query = parse_qs(reset_url_parts.query)
    assert reset_url_parts.path == reverse('eventyay_common:auth.forgot.recover')
    assert query['id'] == [str(user.pk)]
    assert default_token_generator.check_token(user, query['token'][0])
    assert soup.find('a', string=reset_url)['href'] == reset_url
    assert 'If you did not request a new password' in soup.get_text()

    # The plain text part keeps the link and has no markup.
    assert reset_url in message.body
    assert '<' not in message.body


@pytest.mark.django_db
@pytest.mark.parametrize('error', [TemplateDoesNotExist('forgot'), TemplateSyntaxError('forgot')])
def test_password_reset_email_is_sent_without_html_if_its_template_fails(user, error):
    def get_template_without_html(name):
        if name.endswith('.html.jinja'):
            raise error
        return get_template(name)

    with mock.patch('eventyay.base.services.mail.get_template', get_template_without_html):
        user.send_password_reset(RequestFactory().get('/'), sync_send=True)

    message = djmail.outbox[0]
    assert reverse('eventyay_common:auth.forgot.recover') in message.body
    assert 'text/html' not in [part.get_content_type() for part in message.message().walk()]


@pytest.mark.django_db
class TestPasswordRecoverInvalidLink:
    """An unusable reset link sends the user back to the Lost password page."""

    def test_used_token_redirects_to_forgot(self, client, user):
        recover_url = '{}?id={}&token={}'.format(
            reverse('eventyay_common:auth.forgot.recover'), user.pk, default_token_generator.make_token(user)
        )
        response = client.post(recover_url, {'password': 'N3w-Passw0rd!X', 'password_repeat': 'N3w-Passw0rd!X'})
        assert response.status_code == 302
        assert response.url == reverse('auth.login')

        response = client.get(recover_url)
        assert response.status_code == 302
        assert response.url == reverse('eventyay_common:auth.forgot')

    def test_tampered_token_redirects_to_forgot(self, client, user):
        response = client.get(reverse('eventyay_common:auth.forgot.recover'), {'id': user.pk, 'token': 'tampered'})
        assert response.status_code == 302
        assert response.url == reverse('eventyay_common:auth.forgot')

    def test_unknown_user_redirects_to_forgot(self, client, user):
        token = default_token_generator.make_token(user)
        response = client.get(reverse('eventyay_common:auth.forgot.recover'), {'id': user.pk + 1000, 'token': token})
        assert response.status_code == 302
        assert response.url == reverse('eventyay_common:auth.forgot')

    @pytest.mark.parametrize('method', ['get', 'post'])
    @pytest.mark.parametrize('user_id', ['abc', '1e3', ' ', ''])
    def test_non_numeric_id_redirects_to_forgot(self, client, method, user_id):
        recover_url = '{}?{}'.format(
            reverse('eventyay_common:auth.forgot.recover'), urlencode({'id': user_id, 'token': 'x'})
        )
        data = {'password': 'N3w-Passw0rd!X', 'password_repeat': 'N3w-Passw0rd!X'} if method == 'post' else None
        response = getattr(client, method)(recover_url, data, follow=True)
        assert response.redirect_chain == [(reverse('eventyay_common:auth.forgot'), 302)]
        assert 'We were unable to find the user' in response.content.decode()

    def test_invalid_link_shows_message_on_forgot_page(self, client, user):
        response = client.get(
            reverse('eventyay_common:auth.forgot.recover'),
            {'id': user.pk, 'token': 'tampered'},
            follow=True,
        )
        assert response.status_code == 200
        assert response.redirect_chain[-1][0] == reverse('eventyay_common:auth.forgot')
        assert 'You clicked on an invalid link' in response.content.decode()
