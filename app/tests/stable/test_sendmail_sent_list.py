import pytest
from django.urls import reverse
from django.utils.timezone import now
from django_scopes import scope

from eventyay.plugins.sendmail.models import EmailQueue, EmailQueueToUser
from eventyay.plugins.sendmail.views import SentMailView


@pytest.mark.django_db
@pytest.mark.parametrize('mail_count', [1, 25])
def test_sent_mail_previews_use_only_the_count_and_page_queries(event, rf, django_assert_num_queries, mail_count):
    request = rf.get('/')
    request.event = event
    view = SentMailView()
    view.setup(request)

    with scope(event=event):
        mails = EmailQueue.objects.bulk_create([EmailQueue(event=event, sent_at=now()) for _ in range(mail_count)])
        EmailQueueToUser.objects.bulk_create(
            [
                EmailQueueToUser(mail=mail, email=f'{name}-{mail.pk}@example.org')
                for mail in mails
                for name in ('zoe', 'ada', 'ben', 'cam')
            ]
        )

        with django_assert_num_queries(2):
            page = view.get(request).context_data['mails']
            previews = {mail.pk: mail.recipient_preview for mail in page}

    assert previews == {
        mail.pk: [f'zoe-{mail.pk}@example.org', f'ada-{mail.pk}@example.org', f'ben-{mail.pk}@example.org']
        for mail in mails
    }


@pytest.mark.django_db
def test_sent_mail_search_includes_recipients_beyond_the_preview(event, organizer_client, settings):
    settings.SITE_URL = 'https://testserver'
    settings.SITE_NETLOC = 'testserver'
    url = reverse('control:event.mail.sent', kwargs={'organizer': event.organizer.slug, 'event': event.slug})
    emails = ['zoe@example.org', 'ada@example.org', 'ben@example.org', 'fourth@example.org']
    with scope(event=event):
        mail = EmailQueue.objects.create(event=event, sent_at=now())
        EmailQueueToUser.objects.bulk_create([EmailQueueToUser(mail=mail, email=email) for email in emails])
        other = EmailQueue.objects.create(event=event, sent_at=now())
        EmailQueueToUser.objects.create(mail=other, email='max@example.org')
        empty = EmailQueue.objects.create(event=event, sent_at=now())

    response = organizer_client.get(url, {'ordering': 'recipient'}, secure=True)
    assert response.status_code == 200
    assert list(response.context['mails']) == [other, mail, empty]
    assert b'No recipients' in response.content

    response = organizer_client.get(url, {'q': 'fourth', 'ordering': 'recipient'}, secure=True)
    assert response.status_code == 200
    assert list(response.context['mails']) == [mail]
    assert ', '.join(emails[:3]) in ' '.join(response.content.decode().split())
    assert b'fourth@example.org' not in response.content
