import json
from copy import copy

import pytest
from bs4 import BeautifulSoup
from django.utils.timezone import now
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
@pytest.mark.parametrize(
    ('order', 'edit'),
    [((0, 1), False), ((0, 1), True), ((1,), False), ((0,), False), ((1, 0), False), ((0, 0, 1), False)],
    ids=['unchanged', 'edited', 'delete-first', 'delete-second', 'reorder', 'copy-first'],
)
def test_talk_outbox_editor_keeps_formatting_and_resolved_placeholder(
    preview_client, event, mailoutbox, monkeypatch, action, order, edit
):
    """Round-trip distinct resolved chip values and log only real edits."""
    original = (
        '<p>Hello <span data-variable="name" class="tiptap-placeholder-chip">Demo &amp; Guest</span>.'
        '<br><strong>Session details</strong>.</p>'
        '<p>Another <span data-variable="name" class="tiptap-placeholder-chip">Other Guest</span>.</p>'
    )
    with scope(event=event):
        queued = event.queued_mails.create(
            to='recipient@example.test',
            subject='Session details',
            text=original,
            locale='en',
        )
        edit_url = queued.urls.edit

    response = preview_client.get(edit_url, secure=True)
    assert response.status_code == 200
    assert b'data-tiptap-profile="email"' in response.content
    assert b'data-tiptap-placeholders="[&quot;name&quot;]"' in response.content
    editor_html = response.context['form']['text'].value()
    version = response.context['form']['version'].value()
    editor_document = BeautifulSoup(editor_html, 'html.parser')
    assert [chip.get_text() for chip in editor_document.select('span[data-variable]')] == [
        'Demo & Guest', 'Other Guest'
    ]
    assert '<br><strong>Session details</strong>' in editor_html
    for chip in editor_document.select('span[data-variable]'):
        chip.string = f'{{{chip["data-variable"]}}}'
    posted_html = str(editor_document)
    if order != (0, 1):
        document = BeautifulSoup(posted_html, 'html.parser')
        chips = document.select('span[data-variable]')
        chips[0].replace_with(*(copy(chips[index]) for index in order))
        chips[1].decompose()
        posted_html = str(document)
    if edit:
        posted_html = posted_html.replace('</p>', ' <em>Updated</em>.</p>')

    monkeypatch.setattr(mail_send_task, 'apply_async', lambda *, kwargs, **options: send_mail_now(**kwargs))
    response = preview_client.post(
        edit_url,
        {
            'to': queued.to,
            'subject': queued.subject,
            'text': posted_html,
            'version': version,
            'form': action,
        },
        secure=True,
    )
    assert response.status_code == 302
    with scope(event=event):
        queued.refresh_from_db()
        assert queued.logged_actions().filter(action_type='eventyay.mail.update').exists() == (edit or order != (0, 1))
    values = ['Demo & Guest', 'Other Guest']
    assert [chip.get_text() for chip in BeautifulSoup(queued.text, 'html.parser').select('span[data-variable]')] == [
        values[index] for index in order
    ]
    assert '<strong>Session details</strong>' in queued.text
    if edit:
        assert '<em>Updated</em>' in queued.text
    elif order == (0, 1):
        assert queued.text == original

    if action == 'send':
        assert queued.sent is not None
        assert len(mailoutbox) == 1
        message = mailoutbox[0]
        assert message.to == ['recipient@example.test']
        assert ('Demo & Guest' in message.body) == (0 in order)
        assert ('Other Guest' in message.body) == (1 in order)
        assert '<strong>' not in message.body
        assert '<strong>Session details</strong>' in message.alternatives[0].content
        assert ('<em>Updated</em>' in message.alternatives[0].content) == edit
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
    version = response.context['form']['version'].value()
    assert 'Hello, speaker!<br>\nSee you tomorrow.' in editor_html

    response = preview_client.post(
        edit_url,
        {
            'to': queued.to,
            'subject': queued.subject,
            'text': editor_html.replace('tomorrow', 'on Friday'),
            'version': version,
            'form': 'save',
        },
        secure=True,
    )
    assert response.status_code == 302
    with scope(event=event):
        queued.refresh_from_db()
        assert [line.rstrip() for line in queued.make_text().splitlines()] == [
            'Hello, speaker!',
            'See you on Friday.',
        ]


@pytest.mark.django_db
def test_sent_legacy_talk_email_displays_line_breaks(preview_client, event):
    """Show a sent legacy email with its original line breaks and no editable widget."""
    with scope(event=event):
        sent = event.queued_mails.create(
            to='recipient@example.test',
            subject='Sent legacy message',
            text='Hello, speaker!\nSee you tomorrow.',
            sent=now(),
            locale='en',
        )
        detail_url = sent.urls.base

    response = preview_client.get(detail_url, secure=True)
    assert response.status_code == 200
    rendered = BeautifulSoup(response.content, 'html.parser').decode(formatter='html5')
    assert 'Hello, speaker!<br>\nSee you tomorrow.' in rendered
    assert b'data-tiptap-profile="email"' not in response.content


@pytest.mark.django_db
def test_sent_talk_email_renders_image_as_a_link(preview_client, event):
    """Use the email history renderer so remote image markup is displayed as a safe link."""
    with scope(event=event):
        sent = event.queued_mails.create(
            to='recipient@example.test', subject='Image',
            text='<p><img src="https://example.test/logo.png" alt="Event logo"></p>', sent=now(), locale='en',
        )
        detail_url = sent.urls.base
    response = preview_client.get(detail_url, secure=True)
    assert response.status_code == 200
    image_link = BeautifulSoup(response.content, 'html.parser').find('a', string='Event logo')
    assert image_link['href'] == 'https://example.test/logo.png'


@pytest.mark.django_db
def test_talk_outbox_editor_keeps_line_breaks_with_literal_data_variable(preview_client, event):
    """Do not treat literal data-variable= plain text as Tiptap HTML."""
    original = 'Set data-variable="name".\nThen restart.'
    with scope(event=event):
        queued = event.queued_mails.create(
            to='recipient@example.test',
            subject='Literal attribute text',
            text=original,
            locale='en',
        )
        edit_url = queued.urls.edit

    response = preview_client.get(edit_url, secure=True)
    assert response.status_code == 200
    editor_html = response.context['form']['text'].value()
    version = response.context['form']['version'].value()
    assert 'Set data-variable="name".<br>\nThen restart.' in editor_html

    response = preview_client.post(
        edit_url,
        {
            'to': queued.to,
            'subject': queued.subject,
            'text': editor_html.replace('restart', 'continue'),
            'version': version,
            'form': 'save',
        },
        secure=True,
    )
    assert response.status_code == 302
    with scope(event=event):
        queued.refresh_from_db()
        assert [line.rstrip() for line in queued.make_text().splitlines()] == [
            'Set data-variable="name".',
            'Then continue.',
        ]


@pytest.mark.django_db
@pytest.mark.parametrize(
    ('original', 'suffix', 'changed'),
    [
        ('See https://example.com', '', False),
        ('First paragraph.\n\nSecond paragraph.', '', False),
        ('<ul><li><p>First item.</p></li></ul>', '<p></p>', False),
        ('First paragraph.\n\nSecond paragraph.', '<p></p>', True),
    ],
)
def test_talk_outbox_editor_normalizes_structure_without_hiding_edits(preview_client, event, original, suffix, changed):
    """Ignore serialized spacing and automatic trailing nodes while keeping deliberate paragraph edits."""
    with scope(event=event):
        queued = event.queued_mails.create(
            to='recipient@example.test',
            subject='Legacy link',
            text=original,
            locale='en',
        )
        edit_url = queued.urls.edit

    response = preview_client.get(edit_url, secure=True)
    assert response.status_code == 200
    editor_html = response.context['form']['text'].value()
    version = response.context['form']['version'].value()

    response = preview_client.post(
        edit_url,
        {
            'to': queued.to,
            'subject': queued.subject,
            'text': editor_html.replace('>\n<', '><') + suffix,
            'version': version,
            'form': 'save',
        },
        secure=True,
    )
    assert response.status_code == 302
    with scope(event=event):
        queued.refresh_from_db()
        assert (queued.text != original) == changed
        assert queued.logged_actions().filter(action_type='eventyay.mail.update').exists() == changed


@pytest.mark.django_db
@pytest.mark.parametrize('action', ['save', 'send'])
@pytest.mark.parametrize('changed_field', ['text', 'subject', 'sent'])
def test_talk_outbox_rejects_stale_edits(preview_client, event, mailoutbox, action, changed_field):
    """Reject stale saves and sends after another request edits or sends the queued mail."""
    with scope(event=event):
        queued = event.queued_mails.create(
            to='recipient@example.test', subject='Original subject', text='Original body', locale='en'
        )
        edit_url = queued.urls.edit

    response = preview_client.get(edit_url, secure=True)
    version = response.context['form']['version'].value()
    newer_value = now() if changed_field == 'sent' else 'Newer content'
    with scope(event=event):
        event.queued_mails.filter(pk=queued.pk).update(**{changed_field: newer_value})

    response = preview_client.post(
        edit_url,
        {'to': queued.to, 'subject': queued.subject, 'text': '<p>My edit</p>', 'version': version, 'form': action},
        secure=True,
    )
    assert response.status_code in (200, 403)
    if response.status_code == 200:
        assert response.context['form'].errors
    with scope(event=event):
        queued.refresh_from_db()
        assert getattr(queued, changed_field) == newer_value
        assert not queued.logged_actions().filter(action_type='eventyay.mail.update').exists()
    assert not mailoutbox


@pytest.mark.django_db
def test_talk_outbox_missing_version_shows_reload_error(preview_client, event):
    """Show a visible reload error when an older open page submits without a version."""
    with scope(event=event):
        queued = event.queued_mails.create(
            to='recipient@example.test', subject='Original subject', text='Original body', locale='en'
        )
        edit_url = queued.urls.edit
    response = preview_client.post(
        edit_url, {'to': queued.to, 'subject': queued.subject, 'text': '<p>My edit</p>', 'form': 'save'}, secure=True
    )
    assert response.status_code == 200
    assert response.context['form'].non_field_errors()
    assert b'This email has changed. Please reload the page and try again.' in response.content
    with scope(event=event):
        queued.refresh_from_db()
        assert queued.text == 'Original body'
