import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django_scopes import scope

from eventyay.plugins.sendmail.models import EmailQueue, EmailQueueToUser


@pytest.fixture
def drafts_url(event, settings):
    settings.SITE_URL = 'https://testserver'
    settings.SITE_NETLOC = 'testserver'
    return reverse('control:event.mail.drafts', kwargs={'event': event.slug, 'organizer': event.organizer.slug})


def test_draft_search_counts_all_recipients_and_orders_by_first_address(organizer_client, event, drafts_url, mocker):
    with scope(event=event):
        second = EmailQueue.objects.create(event=event, is_draft=True, subject='Agenda')
        first = EmailQueue.objects.create(event=event, is_draft=True, subject='Reminder')
        EmailQueue.objects.create(event=event, is_draft=True, subject='Unrelated')
        EmailQueueToUser.objects.bulk_create(
            [
                EmailQueueToUser(mail=first, email='middle@example.org'),
                EmailQueueToUser(mail=first, email='z-match@example.org'),
                EmailQueueToUser(mail=second, email='zulu@example.org'),
                EmailQueueToUser(mail=second, email='a-match@example.org'),
                EmailQueueToUser(mail=second, email='b-match@example.org'),
            ]
        )

    loaded = mocker.spy(EmailQueueToUser, 'from_db')
    previews = mocker.spy(EmailQueue, 'get_recipient_emails')
    response = organizer_client.get(drafts_url, {'q': 'match', 'ordering': 'recipient'})

    assert response.status_code == 200
    assert [draft.pk for draft in response.context['mails']] == [first.pk, second.pk]
    assert response.context['pending_mail_count'] == 3
    assert b'2 recipients' in response.content
    assert b'3 recipients' in response.content
    loaded.assert_not_called()
    previews.assert_not_called()


def test_draft_counts_on_second_page_include_empty_drafts(organizer_client, event, drafts_url):
    with scope(event=event):
        drafts = EmailQueue.objects.bulk_create(
            [EmailQueue(event=event, is_draft=True, subject=f'Draft {i:02}') for i in range(27)]
        )
        EmailQueueToUser.objects.create(mail=drafts[-1], email='only@example.org')

    with CaptureQueriesContext(connection) as queries:
        response = organizer_client.get(drafts_url, {'ordering': 'subject', 'page': 2})

    assert response.status_code == 200
    assert [draft.pk for draft in response.context['mails']] == [drafts[-2].pk, drafts[-1].pk]
    assert b'0 recipients' in response.content
    assert b'1 recipient' in response.content
    assert sum(EmailQueueToUser._meta.db_table in query['sql'] for query in queries) == 1


def test_ajax_drafts_keep_recipient_and_error_previews(organizer_client, event, drafts_url):
    with scope(event=event):
        draft = EmailQueue.objects.create(event=event, is_draft=True, subject='Reminder')
        EmailQueueToUser.objects.create(mail=draft, email='reader@example.org')
        EmailQueueToUser.objects.create(mail=draft, email='failed@example.org', error='Delivery failed')

    response = organizer_client.get(drafts_url, HTTP_X_REQUESTED_WITH='XMLHttpRequest')

    assert response.status_code == 200
    assert response.templates[0].name == 'pretixplugins/sendmail/outbox_list_content.html'
    assert b'reader@example.org' in response.content
    assert b'1 recipient failed' in response.content
    assert b'<li>failed@example.org</li>' in response.content
