import pytest
from bs4 import BeautifulSoup
from django_scopes import scope

from eventyay.base.models import Team
from eventyay.common.mail import mail_send_task


@pytest.fixture
def outbox_mail(client, event, user, settings, allow_all_entitlements):
    settings.SITE_URL = 'https://testserver'
    settings.SITE_NETLOC = 'testserver'
    team = Team.objects.create(
        organizer=event.organizer,
        name='Mail editors',
        can_change_submissions=True,
    )
    team.limit_events.add(event)
    team.members.add(user)
    client.force_login(user)
    with scope(event=event):
        return event.queued_mails.create(
            to='speaker@example.com',
            subject='Speaker information',
            text='<p>Hello <span class="tiptap-placeholder-chip" data-variable="name">Alice</span>.</p>',
        )


def editor_field(response):
    assert response.status_code == 200
    return BeautifulSoup(response.content, 'html.parser').select_one('textarea[name="text"]')


def save_outbox_mail(client, mail, body, action='save'):
    response = client.post(
        mail.urls.edit,
        {'to': mail.to, 'subject': mail.subject, 'text': body, 'form': action},
        secure=True,
    )
    assert response.status_code == 302
    with scope(event=mail.event):
        mail.refresh_from_db()


def test_outbox_saves_formatted_body_and_existing_chip(client, outbox_mail, mailoutbox):
    editor = editor_field(client.get(outbox_mail.urls.edit, secure=True))
    assert editor['data-tiptap-profile'] == 'email'
    assert editor['data-tiptap-preserve-chip-content'] == 'true'
    assert not editor.has_attr('data-tiptap-placeholders')
    assert BeautifulSoup(editor.text, 'html.parser').select_one('[data-variable="name"]').text == 'Alice'

    body = editor.text.replace('Hello', '<strong>Welcome</strong>')
    save_outbox_mail(client, outbox_mail, body)

    assert outbox_mail.sent is None
    assert not mailoutbox
    saved = BeautifulSoup(editor_field(client.get(outbox_mail.urls.edit, secure=True)).text, 'html.parser')
    assert saved.strong.text == 'Welcome'
    assert saved.select_one('[data-variable="name"]').text == 'Alice'


def test_outbox_saves_legacy_text_with_line_breaks(client, outbox_mail):
    with scope(event=outbox_mail.event):
        outbox_mail.text = 'Hello, Alice!\n2 < 3 & 4\n\nSee you soon.'
        outbox_mail.save(update_fields=['text'])

    editor = editor_field(client.get(outbox_mail.urls.edit, secure=True))
    save_outbox_mail(client, outbox_mail, editor.text)

    saved = BeautifulSoup(editor_field(client.get(outbox_mail.urls.edit, secure=True)).text, 'html.parser')
    assert list(saved.stripped_strings) == ['Hello, Alice!', '2 < 3 & 4', 'See you soon.']
    assert len(saved.find_all('p')) == 2
    assert saved.p.br is not None


def test_outbox_save_and_send_delivers_both_email_parts(client, outbox_mail, mailoutbox, mocker):
    mocker.patch.object(mail_send_task, 'apply_async', wraps=mail_send_task.apply)
    body = outbox_mail.text.replace('Hello', '<strong>Welcome</strong>')
    save_outbox_mail(client, outbox_mail, body, action='send')

    assert outbox_mail.sent is not None
    assert len(mailoutbox) == 1
    email = mailoutbox[0]
    assert email.to == ['speaker@example.com']
    assert 'Welcome' in email.body
    assert 'Alice' in email.body
    assert '<strong>' not in email.body
    html = next(part.content for part in email.alternatives if part.mimetype == 'text/html')
    assert '<strong>Welcome</strong>' in html
    assert BeautifulSoup(html, 'html.parser').select_one('[data-variable="name"]').text == 'Alice'
