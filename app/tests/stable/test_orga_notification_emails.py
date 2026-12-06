"""Organizer notification recipients match new-proposal mail resolution (#8000)."""

from unittest.mock import MagicMock, patch

import pytest
from django_scopes import scope

from eventyay.base.models import Submission, SubmissionStates, SubmissionType, Team, User
from eventyay.base.services.mail import SendMailException


@pytest.mark.django_db
def test_orga_notification_emails_use_team_members(event, team, user):
    event.email = None
    event.save(update_fields=['email'])

    assert event.get_orga_notification_emails() == [user.email]


@pytest.mark.django_db
def test_orga_notification_emails_fallback_when_no_team_members(event, organizer):
    event.email = None
    event.save(update_fields=['email'])
    Team.objects.filter(organizer=organizer).delete()

    event.settings.mail_reply_to = ''
    event.settings.mail_from = 'from@example.com'
    organizer.settings.set('contact_mail', 'contact@example.com')

    assert event.get_orga_notification_emails() == ['contact@example.com']

    organizer.settings.set('contact_mail', '')
    event.settings.mail_reply_to = 'reply@example.com'
    assert event.get_orga_notification_emails() == ['reply@example.com']

    event.settings.mail_reply_to = ''
    assert event.get_orga_notification_emails() == ['from@example.com']


@pytest.mark.django_db
def test_orga_notification_emails_ignore_legacy_event_email(event, organizer):
    event.email = 'legacy@example.com'
    event.save(update_fields=['email'])
    Team.objects.filter(organizer=organizer).delete()
    event.settings.mail_reply_to = ''
    event.settings.mail_from = ''
    organizer.settings.set('contact_mail', '')

    # Same as new-proposal organizer mail: event.email alone is not used.
    assert event.get_orga_notification_emails() == []


@pytest.mark.django_db
def test_send_orga_mail_uses_team_recipients_not_event_email(event, team, user):
    event.email = None
    event.save(update_fields=['email'])

    with patch('eventyay.base.models.QueuedMail') as queued_mail_cls:
        event.send_orga_mail('Hi {title}', title='Withdrawn talk')

        assert queued_mail_cls.call_count == 1
        kwargs = queued_mail_cls.call_args.kwargs
        assert kwargs['to'] == user.email
        assert 'Withdrawn talk' in kwargs['text']
        queued_mail_cls.return_value.send.assert_called_once()


@pytest.mark.django_db
def test_send_orga_mail_continues_after_recipient_failure(event, team, user):
    other = User.objects.create_user(
        email='other-orga@example.com',
        password='testpass123',
        fullname='Other Orga',
        locale='en',
    )
    team.members.add(other)
    event.email = None
    event.save(update_fields=['email'])

    sends = []

    def send_side_effect():
        sends.append(True)
        if len(sends) == 1:
            raise SendMailException('boom')

    with patch('eventyay.base.models.QueuedMail') as queued_mail_cls:
        instance = MagicMock()
        instance.send.side_effect = send_side_effect
        queued_mail_cls.return_value = instance
        event.send_orga_mail('Hi')
        assert queued_mail_cls.call_count == 2
        assert instance.send.call_count == 2


@pytest.mark.django_db
def test_send_orga_mail_skips_when_no_recipients(event, organizer):
    event.email = 'legacy@example.com'
    event.save(update_fields=['email'])
    Team.objects.filter(organizer=organizer).delete()
    event.settings.mail_reply_to = ''
    event.settings.mail_from = ''
    organizer.settings.set('contact_mail', '')

    with patch('eventyay.base.models.QueuedMail') as queued_mail_cls:
        event.send_orga_mail('Should not send')
        queued_mail_cls.assert_not_called()


@pytest.mark.django_db
def test_accepted_withdraw_calls_send_orga_mail(event, team, user, client):
    with scope(event=event):
        stype = SubmissionType.objects.create(event=event, name='Talk', default_duration=30)
        submission = Submission.objects.create(
            event=event,
            title='Accepted then withdrawn',
            submission_type=stype,
            state=SubmissionStates.ACCEPTED,
            content_locale=event.locale,
        )
        submission.speakers.add(user)

    client.force_login(user)
    url = f'/{event.organizer.slug}/{event.slug}/me/submissions/{submission.code}/withdraw'

    with patch('eventyay.base.models.event.Event.send_orga_mail') as send_mock:
        response = client.post(url)
        assert response.status_code == 302
        assert send_mock.called

    with scope(event=event):
        submission.refresh_from_db()
        assert submission.state == SubmissionStates.WITHDRAWN


@pytest.mark.django_db
def test_withdraw_of_already_withdrawn_does_not_renotify(event, team, user, client):
    with scope(event=event):
        stype = SubmissionType.objects.create(event=event, name='Talk', default_duration=30)
        submission = Submission.objects.create(
            event=event,
            title='Already withdrawn',
            submission_type=stype,
            state=SubmissionStates.WITHDRAWN,
            content_locale=event.locale,
        )
        submission.speakers.add(user)

    client.force_login(user)
    url = f'/{event.organizer.slug}/{event.slug}/me/submissions/{submission.code}/withdraw'

    with patch('eventyay.base.models.event.Event.send_orga_mail') as send_mock:
        # Permission may fail for withdrawn; either way no accepted→withdraw notice.
        client.post(url)
        send_mock.assert_not_called()
