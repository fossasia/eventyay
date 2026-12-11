import pytest
from bs4 import BeautifulSoup
from django.utils.timezone import now
from django_scopes import scope

from eventyay.base.models import MailTemplate, Team
from eventyay.base.templatetags.rich_text import rich_text_email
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
    field = BeautifulSoup(response.content, 'html.parser').select_one('textarea[name="text"]')
    # Django inserts one newline after <textarea>. Browsers omit it from the value.
    if field.string is not None:
        field.string.replace_with(field.text.removeprefix('\n'))
    return field


def save_outbox_mail(client, mail, body, action='save'):
    response = client.post(
        mail.urls.edit,
        {'to': mail.to, 'subject': mail.subject, 'text': body, 'form': action},
        secure=True,
    )
    assert response.status_code == 302
    with scope(event=mail.event):
        mail.refresh_from_db()


def test_outbox_saves_formatted_body_and_unwraps_resolved_chip(client, outbox_mail, mailoutbox):
    editor = editor_field(client.get(outbox_mail.urls.edit, secure=True))
    assert editor['data-tiptap-profile'] == 'email'
    assert not editor.has_attr('data-tiptap-preserve-chip-content')
    assert editor.has_attr('data-tiptap-preview-url')
    assert not editor.has_attr('data-tiptap-placeholders')
    assert 'data-variable' not in editor.text
    assert 'Alice' in editor.text

    body = editor.text.replace('Hello', '<strong>Welcome</strong>')
    save_outbox_mail(client, outbox_mail, body)

    assert outbox_mail.sent is None
    assert not mailoutbox
    saved = BeautifulSoup(editor_field(client.get(outbox_mail.urls.edit, secure=True)).text, 'html.parser')
    assert saved.strong.text == 'Welcome'
    assert 'Alice' in saved.get_text()
    assert not saved.select('[data-variable]')
    assert 'Alice' in outbox_mail.text
    assert '<span' not in outbox_mail.text


def test_outbox_saves_legacy_text_with_line_breaks(client, outbox_mail):
    with scope(event=outbox_mail.event):
        outbox_mail.text = 'Hello, Alice!\n2 < 3 & 4\n\nSee you soon.'
        outbox_mail.save(update_fields=['text'])

    editor = editor_field(client.get(outbox_mail.urls.edit, secure=True))
    save_outbox_mail(client, outbox_mail, editor.text.replace('Hello, Alice!', 'Welcome, Alice!'))

    saved = BeautifulSoup(editor_field(client.get(outbox_mail.urls.edit, secure=True)).text, 'html.parser')
    assert list(saved.stripped_strings) == ['Welcome, Alice!', '2 < 3 & 4', 'See you soon.']
    assert len(saved.find_all('p')) == 2
    assert saved.p.br is not None


def test_outbox_leaves_unedited_legacy_body_in_its_original_format(client, outbox_mail):
    legacy_body = 'Hello, Alice!\nSee you soon.'
    with scope(event=outbox_mail.event):
        outbox_mail.text = legacy_body
        outbox_mail.save(update_fields=['text'])

    editor = editor_field(client.get(outbox_mail.urls.edit, secure=True))
    save_outbox_mail(client, outbox_mail, editor.text.replace('\n', '\r\n'))

    assert outbox_mail.text == legacy_body


@pytest.mark.parametrize(('tag', 'structure', 'leading_newline', 'plain_fragment'), [
    ('table', '<table><tr><th>Time</th></tr><tr><td>09:00</td></tr></table>', '', '| 09:00 |'),
    ('pre', '<pre>  09:00\n  10:00</pre>', '\n', '  09:00\n  10:00'),
])
def test_outbox_preserves_unsupported_email_structure(
    client, outbox_mail, tag, structure, leading_newline, plain_fragment
):
    body = f'{leading_newline}<p>Hello, Alice!</p>\n{structure}'
    with scope(event=outbox_mail.event):
        outbox_mail.text = body
        outbox_mail.save(update_fields=['text'])

    assert plain_fragment in outbox_mail.make_text()
    editor = editor_field(client.get(outbox_mail.urls.edit, secure=True))
    assert not editor.has_attr('data-tiptap-profile')
    assert editor.text == body
    updated_body = body.replace('Hello, Alice!', 'Welcome, Alice!')
    save_outbox_mail(client, outbox_mail, updated_body)

    assert outbox_mail.body_source == updated_body
    assert '<' not in outbox_mail.text
    assert BeautifulSoup(outbox_mail.make_html(), 'html.parser').find(tag)
    assert BeautifulSoup(rich_text_email(outbox_mail.body_source), 'html.parser').find(tag)
    assert plain_fragment in outbox_mail.make_text()


def test_outbox_uses_legacy_body_when_an_older_version_replaces_it(client, outbox_mail):
    save_outbox_mail(client, outbox_mail, '<p><strong>Welcome</strong></p>')
    with scope(event=outbox_mail.event):
        outbox_mail.text = 'Edited by an older version.'
        outbox_mail.save(update_fields=['text'])

    assert outbox_mail.body_source == 'Edited by an older version.'
    assert 'Edited by an older version.' in outbox_mail.make_html()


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
    assert 'Alice' in html
    assert 'data-variable' not in html


def test_outbox_converts_inline_html_from_source_mode_to_plain_text(client, outbox_mail):
    save_outbox_mail(client, outbox_mail, '<strong>Welcome</strong>')

    assert outbox_mail.body_source == '<p><strong>Welcome</strong></p>'
    assert '<strong>' not in outbox_mail.text
    assert '<strong>' not in outbox_mail.make_text()
    assert 'Welcome' in outbox_mail.make_text()


def test_mail_template_to_mail_unwraps_resolved_placeholder_chips(event, user):
    user.fullname = 'Alice'
    user.save(update_fields=['fullname'])
    with scope(event=event):
        template = MailTemplate.objects.create(
            event=event,
            subject='Speaker briefing',
            text='<p>Hello <span class="tiptap-placeholder-chip" data-variable="name">{name}</span>.</p>',
        )
        mail = template.to_mail(user=user, event=event, context_kwargs={'user': user}, commit=False)
    assert mail.text == '<p>Hello Alice.</p>'
    assert 'data-variable' not in mail.text


def test_sent_mail_is_read_only_even_for_superuser(client, event, user):
    user.is_superuser = True
    user.save(update_fields=['is_superuser'])
    client.force_login(user)
    with scope(event=event):
        sent_mail = event.queued_mails.create(
            to='speaker@example.com',
            subject='Already sent',
            text='<p><strong>Done</strong></p>',
            sent=now(),
        )

    response = client.get(sent_mail.urls.edit, secure=True)
    assert response.status_code == 200
    soup = BeautifulSoup(response.content, 'html.parser')
    assert not soup.select('textarea[name="text"]')
    assert soup.select_one('strong').text == 'Done'
    assert not soup.select('button[name="form"][value="save"]')

    post_response = client.post(
        sent_mail.urls.edit,
        {'to': sent_mail.to, 'subject': 'Tampered', 'text': '<p>Changed</p>', 'form': 'save'},
        secure=True,
    )
    assert post_response.status_code == 200
    with scope(event=event):
        sent_mail.refresh_from_db()
    assert sent_mail.subject == 'Already sent'
    assert sent_mail.text == '<p><strong>Done</strong></p>'


def test_copy_to_draft_preserves_outbox_body(client, outbox_mail):
    save_outbox_mail(client, outbox_mail, '<p><u>Formatted</u> update</p>')
    with scope(event=outbox_mail.event):
        copied = outbox_mail.copy_to_draft()
        assert copied.outbox_body == outbox_mail.outbox_body
        assert copied.body_source == '<p><u>Formatted</u> update</p>'
