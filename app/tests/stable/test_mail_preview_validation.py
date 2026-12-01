import json

import pytest
from django_scopes import scope, scopes_disabled

from eventyay.base.models import Team
from eventyay.common.mail import mail_send_task, send_mail_now


@pytest.fixture
def preview_client(client, user, event, settings):
    settings.SITE_URL = 'https://testserver'
    settings.SITE_NETLOC = 'testserver'
    with scopes_disabled():
        team = Team.objects.create(
            organizer=event.organizer,
            name='Mail editors',
            can_change_event_settings=True,
            can_change_submissions=True,
        )
        team.limit_events.add(event)
        team.members.add(user)
    client.force_login(user)
    return client


def request_preview(client, event, endpoint, text):
    if endpoint == 'talk':
        return client.post(
            event.orga_urls.base + 'mails/compose/preview',
            data=json.dumps({'html': f'<p>{text}</p>', 'locale': 'en'}),
            content_type='application/json',
            secure=True,
        )
    return client.post(
        f'/control/event/{event.organizer.slug}/{event.slug}/settings/email/preview',
        {'product': 'mail_text_order_free', 'mail_text_order_free_0': text},
        secure=True,
    )


@pytest.mark.django_db
@pytest.mark.parametrize('endpoint', ['talk', 'tickets'])
@pytest.mark.parametrize('text', ['See you there :}', 'See you there {', '{"talk": "x"}'])
def test_invalid_template_returns_validation_error(preview_client, event, endpoint, text):
    response = request_preview(preview_client, event, endpoint, text)
    assert response.status_code == 400
    assert 'stray { or }' in response.json()['error']


@pytest.mark.django_db
@pytest.mark.parametrize('endpoint', ['talk', 'tickets'])
def test_escaped_braces_and_placeholder_preview(preview_client, event, endpoint):
    response = request_preview(preview_client, event, endpoint, '{{"talk": "x"}} {event}')
    assert response.status_code == 200
    data = response.json()
    html = data['html'] if endpoint == 'talk' else data['msgs']['en']
    assert '{"talk": "x"}' in html
    if endpoint == 'talk':
        assert '<span class="placeholder"' in html
    else:
        assert 'Test Event' in html


@pytest.mark.django_db
@pytest.mark.parametrize('action', ['save', 'send'])
def test_talk_outbox_editor_keeps_formatting_and_resolved_placeholder(
    preview_client, event, mailoutbox, monkeypatch, action
):
    """Save the rich editor content and verify the email produced by Save and send."""
    with scope(event=event):
        queued = event.queued_mails.create(
            to='recipient@example.test',
            subject='Session details',
            text='<p>Hello <span class="tiptap-placeholder-chip" data-variable="name">Demo &amp; Guest</span>.</p>',
            locale='en',
        )
        edit_url = queued.urls.edit

    response = preview_client.get(edit_url, secure=True)
    assert response.status_code == 200
    assert b'data-tiptap-profile="email"' in response.content
    assert b'data-tiptap-placeholders="[&quot;name&quot;]"' in response.content

    monkeypatch.setattr(mail_send_task, 'apply_async', lambda *, kwargs, **options: send_mail_now(**kwargs))
    response = preview_client.post(
        edit_url,
        {
            'to': queued.to,
            'subject': queued.subject,
            'text': (
                '<p>Hello <span class="tiptap-placeholder-chip" data-variable="name">{name}</span>.'
                '<br><strong>Updated session</strong> <em>details</em>.</p>'
            ),
            'form': action,
        },
        secure=True,
    )
    assert response.status_code == 302
    with scope(event=event):
        queued.refresh_from_db()
    assert 'data-variable="name">Demo &amp; Guest</span>' in queued.text
    assert '<strong>Updated session</strong> <em>details</em>' in queued.text

    if action == 'send':
        assert queued.sent is not None
        assert len(mailoutbox) == 1
        message = mailoutbox[0]
        assert message.to == ['recipient@example.test']
        assert 'Demo & Guest' in message.body
        assert '<strong>' not in message.body
        assert '<strong>Updated session</strong> <em>details</em>' in message.alternatives[0].content
    else:
        assert queued.sent is None
        assert not mailoutbox
        assert b'data-tiptap-profile="email"' in preview_client.get(edit_url, secure=True).content


@pytest.mark.django_db
def test_talk_outbox_editor_opens_and_saves_legacy_message(preview_client, event):
    """Keep legacy plain-text line breaks through an editor round trip."""
    with scope(event=event):
        queued = event.queued_mails.create(
            to='recipient@example.test',
            subject='Legacy message',
            text='Hello, speaker!\nSee you tomorrow.',
            locale='en',
        )
        edit_url = queued.urls.edit

    response = preview_client.get(edit_url, secure=True)
    assert response.status_code == 200
    editor_html = response.context['form']['text'].value()
    assert 'Hello, speaker!<br>\nSee you tomorrow.' in editor_html

    response = preview_client.post(
        edit_url,
        {'to': queued.to, 'subject': queued.subject, 'text': editor_html, 'form': 'save'},
        secure=True,
    )
    assert response.status_code == 302
    with scope(event=event):
        queued.refresh_from_db()
        assert 'Hello, speaker!<br>\nSee you tomorrow.' in queued.text
        assert [line.rstrip() for line in queued.make_text().splitlines()] == [
            'Hello, speaker!',
            'See you tomorrow.',
        ]
