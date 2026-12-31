import datetime as dt
import json
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event
from unittest.mock import patch

import pytest
from django.apps import apps
from django.core import mail as djmail
from django.db import connections
from django.test import Client, TransactionTestCase
from django.urls import reverse
from django.utils.timezone import now
from django_scopes import scope
from kombu.exceptions import KombuError

from eventyay.base.entitlements import EntitlementDecision
from eventyay.base.models import DraftReminderBatch, MailTemplate, MailTemplateRoles, QueuedMail, User
from eventyay.base.models.draft_reminder import DraftReminderBatchStatus, DraftReminderRecipientStatus
from eventyay.base.models.submission import SubmissionStates
from eventyay.base.signals import entitlement_usage_recorded
from eventyay.common.exceptions import SendMailException
from eventyay.common.tasks import send_draft_reminder_batch
from eventyay.orga.forms.mails import DraftRemindersForm, MailDetailForm, WriteSessionMailForm


@pytest.mark.django_db
def test_orga_can_view_pending_mails(orga_client, event, mail, other_mail):
    response = orga_client.get(event.orga_urls.outbox)
    assert response.status_code == 200
    assert mail.subject in response.text


@pytest.mark.django_db
def test_orga_can_view_sent_mails(orga_client, event, sent_mail):
    response = orga_client.get(event.orga_urls.sent_mails)
    assert response.status_code == 200
    assert sent_mail.subject in response.text


@pytest.mark.django_db
def test_orga_can_view_pending_mail(orga_client, event, mail):
    response = orga_client.get(mail.urls.base)
    assert response.status_code == 200
    assert mail.subject in response.text


@pytest.mark.django_db
def test_orga_can_edit_pending_mail(orga_client, event, mail):
    with scope(event=event):
        count = mail.logged_actions().count()
    djmail.outbox = []
    response = orga_client.post(
        mail.urls.base,
        follow=True,
        data={
            "to": "testWIN@gmail.com",
            "bcc": mail.bcc or "",
            "cc": mail.cc or "",
            "reply_to": mail.reply_to or "",
            "subject": mail.subject,
            "text": mail.text or "",
        },
    )
    assert response.status_code == 200
    assert mail.subject in response.text
    mail.refresh_from_db()
    assert mail.to == "testwin@gmail.com"
    assert len(djmail.outbox) == 0
    with scope(event=event):
        assert mail.logged_actions().count() == count + 1


@pytest.mark.django_db
def test_orga_can_edit_pending_mail_unchanged(orga_client, event, mail):
    with scope(event=event):
        count = mail.logged_actions().count()
    djmail.outbox = []
    response = orga_client.post(
        mail.urls.base,
        follow=True,
        data={
            "to": mail.to or "",
            "bcc": mail.bcc or "",
            "cc": mail.cc or "",
            "reply_to": mail.reply_to or "",
            "subject": mail.subject,
            "text": mail.text or "",
        },
    )
    assert response.status_code == 200
    with scope(event=event):
        assert mail.logged_actions().count() == count


@pytest.mark.django_db
def test_orga_can_edit_and_send_pending_mail(orga_client, event, mail):
    djmail.outbox = []
    response = orga_client.post(
        mail.urls.base,
        follow=True,
        data={
            "to": "testWIN@gmail.com",
            "bcc": "foo@bar.com,bar@bar.com",
            "cc": "",
            "reply_to": mail.reply_to,
            "subject": mail.subject,
            "text": "This is the best test.",
            "form": "send",
        },
    )
    assert response.status_code == 200
    assert (
        mail.subject not in response.text
    )  # Is now in the sent mail view, not in the outbox
    mail.refresh_from_db()
    assert mail.to == "testwin@gmail.com"
    assert mail.cc != "None"
    assert len(djmail.outbox) == 1
    real_mail = djmail.outbox[0]
    assert real_mail.body == "This is the best test."
    assert real_mail.to == ["testwin@gmail.com"]
    assert real_mail.cc == [""]
    assert real_mail.bcc == ["foo@bar.com", "bar@bar.com"]


@pytest.mark.django_db
def test_orga_can_view_sent_mail(orga_client, event, sent_mail):
    response = orga_client.get(sent_mail.urls.base)
    assert response.status_code == 200
    assert sent_mail.subject in response.text


@pytest.mark.django_db
def test_orga_cannot_edit_sent_mail(orga_client, event, sent_mail):
    response = orga_client.post(
        sent_mail.urls.base,
        follow=True,
        data={
            "to": "testfailure@gmail.com",
            "bcc": sent_mail.bcc or "",
            "cc": sent_mail.cc or "",
            "reply_to": sent_mail.reply_to or "",
            "subject": "WILD NEW SUBJECT APPEARS",
            "text": sent_mail.text or "",
        },
    )
    assert response.status_code == 200
    assert sent_mail.subject in response.text
    sent_mail.refresh_from_db()
    assert sent_mail.to != "testfailure@gmail.com"


@pytest.mark.django_db
def test_orga_can_send_all_mails(orga_client, event, mail, other_mail, sent_mail):
    with scope(event=event):
        assert QueuedMail.objects.filter(sent__isnull=True).count() == 2
    response = orga_client.get(event.orga_urls.send_outbox, follow=True)
    assert response.status_code == 200
    with scope(event=event):
        assert QueuedMail.objects.filter(sent__isnull=True).count() == 2
    response = orga_client.post(event.orga_urls.send_outbox, follow=True)
    assert response.status_code == 200
    with scope(event=event):
        assert QueuedMail.objects.filter(sent__isnull=True).count() == 0


@pytest.mark.django_db
def test_orga_can_send_single_mail(orga_client, event, mail, other_mail):
    with scope(event=event):
        assert QueuedMail.objects.filter(sent__isnull=True).count() == 2
    response = orga_client.get(mail.urls.send, follow=True)
    assert response.status_code == 200
    with scope(event=event):
        assert QueuedMail.objects.filter(sent__isnull=True).count() == 1


@pytest.mark.django_db
def test_orga_cannot_send_single_wrong_mail(orga_client, event, mail, other_mail):
    with scope(event=event):
        assert QueuedMail.objects.filter(sent__isnull=True).count() == 2
    response = orga_client.get(
        mail.urls.send.replace(str(mail.pk), str(mail.pk + 100)), follow=True
    )
    assert response.status_code == 200
    with scope(event=event):
        assert QueuedMail.objects.filter(sent__isnull=True).count() == 2


@pytest.mark.django_db
def test_orga_can_discard_all_mails(orga_client, event, mail, other_mail, sent_mail):
    with scope(event=event):
        assert QueuedMail.objects.filter(sent__isnull=True).count() == 2
        assert QueuedMail.objects.count() == 3
    response = orga_client.get(event.orga_urls.purge_outbox, follow=True)
    assert response.status_code == 200
    with scope(event=event):
        assert QueuedMail.objects.filter(sent__isnull=True).count() == 2
        assert QueuedMail.objects.count() == 3
    response = orga_client.post(event.orga_urls.purge_outbox, follow=True)
    assert response.status_code == 200
    with scope(event=event):
        assert QueuedMail.objects.filter(sent__isnull=True).count() == 0
        assert QueuedMail.objects.count() == 1


@pytest.mark.django_db
def test_orga_can_discard_all_mails_by_template(
    orga_client, event, mail, other_mail, sent_mail, mail_template
):
    with scope(event=event):
        QueuedMail.objects.all().update(template=mail_template)
        assert QueuedMail.objects.count() == 3
    response = orga_client.post(mail.urls.delete + "?all=true", follow=True)
    assert response.status_code == 200
    with scope(event=event):
        assert QueuedMail.objects.filter(sent__isnull=True).count() == 0
        assert QueuedMail.objects.count() == 1


@pytest.mark.django_db
def test_orga_can_view_discard_mail_confirm(orga_client, event, mail):
    with scope(event=event):
        assert QueuedMail.objects.count() == 1
    response = orga_client.get(mail.urls.delete, follow=True)
    assert response.status_code == 200


@pytest.mark.django_db
def test_orga_can_discard_single_mail(orga_client, event, mail, other_mail):
    with scope(event=event):
        assert QueuedMail.objects.count() == 2
    response = orga_client.post(mail.urls.delete, follow=True)
    assert response.status_code == 200
    with scope(event=event):
        assert QueuedMail.objects.count() == 1


@pytest.mark.django_db
def test_orga_cannot_send_sent_mail(orga_client, event, sent_mail):
    with scope(event=event):
        assert QueuedMail.objects.filter(sent__isnull=False).count() == 1
    response = orga_client.get(sent_mail.urls.send, follow=True)
    before = sent_mail.sent
    sent_mail.refresh_from_db()
    assert sent_mail.sent == before
    assert response.status_code == 200
    with scope(event=event):
        assert QueuedMail.objects.filter(sent__isnull=False).count() == 1


@pytest.mark.django_db
def test_orga_cannot_discard_sent_mail(orga_client, event, sent_mail):
    with scope(event=event):
        assert QueuedMail.objects.count() == 1
    response = orga_client.get(sent_mail.urls.delete, follow=True)
    assert response.status_code == 200
    with scope(event=event):
        assert QueuedMail.objects.count() == 1


@pytest.mark.django_db
def test_orga_can_copy_sent_mail(orga_client, event, sent_mail):
    with scope(event=event):
        assert QueuedMail.objects.count() == 1
    response = orga_client.get(sent_mail.urls.copy, follow=True)
    assert response.status_code == 200
    with scope(event=event):
        assert QueuedMail.objects.count() == 2


@pytest.mark.django_db
def test_orga_can_view_templates(orga_client, event, mail_template):
    response = orga_client.get(event.orga_urls.mail_templates, follow=True)
    assert response.status_code == 200


@pytest.mark.django_db
def test_orga_can_create_template(orga_client, event, mail_template):
    with scope(event=event):
        assert MailTemplate.objects.count() == len(MailTemplateRoles.choices) + 1
    response = orga_client.post(
        event.orga_urls.new_template,
        follow=True,
        data={"subject_0": "[test] subject", "text_0": "text"},
    )
    assert response.status_code == 200
    with scope(event=event):
        assert MailTemplate.objects.count() == len(MailTemplateRoles.choices) + 2
        assert MailTemplate.objects.get(event=event, subject__contains="[test] subject")


@pytest.mark.django_db
@pytest.mark.parametrize("variant", ("custom", "fixed", "update"))
def test_orga_can_edit_template(orga_client, event, mail_template, variant):
    with scope(event=event):
        if variant == "fixed":
            mail_template = event.get_mail_template("submission.new")
        elif variant == "update":
            mail_template = event.get_mail_template("schedule.new")
        assert MailTemplate.objects.count() == len(MailTemplateRoles.choices) + 1
        count = mail_template.logged_actions().count()
    response = orga_client.get(mail_template.urls.edit, follow=True)
    assert response.status_code == 200
    response = orga_client.post(
        mail_template.urls.edit,
        follow=True,
        data={
            "subject_0": "COMPLETELY NEW AND UNHEARD OF",
            "text_0": mail_template.text,
        },
    )
    assert response.status_code == 200
    with scope(event=event):
        assert MailTemplate.objects.count() == len(MailTemplateRoles.choices) + 1
        assert count + 1 == mail_template.logged_actions().count()
        assert MailTemplate.objects.get(
            event=event, subject__contains="COMPLETELY NEW AND UNHEARD OF"
        )


@pytest.mark.django_db
def test_orga_can_edit_template_without_change(orga_client, event, mail_template):
    with scope(event=event):
        count = mail_template.logged_actions().count()
    response = orga_client.get(mail_template.urls.edit, follow=True)
    assert response.status_code == 200
    response = orga_client.post(
        mail_template.urls.edit,
        follow=True,
        data={
            "subject_0": str(mail_template.subject),
            "text_0": mail_template.text,
            "reply_to": mail_template.reply_to,
        },
    )
    assert response.status_code == 200
    with scope(event=event):
        assert count == mail_template.logged_actions().count()


@pytest.mark.django_db
def test_orga_cannot_add_wrong_placeholder_in_template(orga_client, event):
    with scope(event=event):
        assert MailTemplate.objects.count() == len(MailTemplateRoles.choices)
        mail_template = event.get_mail_template("submission.new")
    response = orga_client.post(
        mail_template.urls.edit,
        follow=True,
        data={
            "subject_0": "COMPLETELY NEW AND UNHEARD OF",
            "text_0": str(mail_template.text) + "{wrong_placeholder}",
        },
    )
    assert response.status_code == 200
    with scope(event=event):
        mail_template.refresh_from_db()
    assert "COMPLETELY" not in str(mail_template.subject)
    assert "{wrong_placeholder}" not in str(mail_template.text)


@pytest.mark.django_db
def test_orga_can_delete_template(orga_client, event, mail_template):
    with scope(event=event):
        assert MailTemplate.objects.count() == len(MailTemplateRoles.choices) + 1
    response = orga_client.get(mail_template.urls.delete, follow=True)
    with scope(event=event):
        assert MailTemplate.objects.count() == len(MailTemplateRoles.choices) + 1
    response = orga_client.post(mail_template.urls.delete, follow=True)
    assert response.status_code == 200
    with scope(event=event):
        assert MailTemplate.objects.count() == len(MailTemplateRoles.choices)


@pytest.mark.django_db
def test_orga_can_compose_single_mail_team(orga_user, orga_client, review_user, event):
    response = orga_client.get(
        event.orga_urls.compose_mails_teams,
        follow=True,
    )
    assert response.status_code == 200
    assert "Reviewer and team member emails are sent directly and are not placed in the outbox first." in response.text
    assert "They will appear in the Sent email list after sending." in response.text
    assert "They also do not show up in the list of sent mails." not in response.text
    djmail.outbox = []
    with scope(event=event):
        assert QueuedMail.objects.filter(sent__isnull=False).count() == 0
    response = orga_client.post(
        event.orga_urls.compose_mails_teams,
        follow=True,
        data={
            "recipients": f"{review_user.teams.first().pk}",
            "subject_0": "foo {name}",
            "text_0": "bar {name}",
        },
    )
    assert response.status_code == 200
    assert response.redirect_chain[-1][0] == event.orga_urls.sent_mails
    with scope(event=event):
        sent_mails = QueuedMail.objects.filter(sent__isnull=False)
        assert sent_mails.count() == 1
        saved_mail = sent_mails.first()
        assert saved_mail.subject == f"foo {review_user.fullname}"
        assert saved_mail.text == f"bar {review_user.fullname}"
        assert review_user in saved_mail.to_users.all()
        assert len(djmail.outbox) == 1
        mail = djmail.outbox[0]
        assert mail.subject == f"foo {review_user.fullname}"
        assert mail.body == f"bar {review_user.fullname}"
        action = saved_mail.logged_actions().filter(action_type="eventyay.mail.sent").first()
        assert action is not None
        assert action.person == orga_user

    # Verify that the sent reviewer email appears in the sent list view
    sent_list_response = orga_client.get(event.orga_urls.sent_mails)
    assert sent_list_response.status_code == 200
    assert f"foo {review_user.fullname}" in sent_list_response.text

    # Verify that the sent reviewer email can be viewed in the mail detail view
    detail_response = orga_client.get(saved_mail.urls.base)
    assert detail_response.status_code == 200
    assert f"foo {review_user.fullname}" in detail_response.text
    assert f"bar {review_user.fullname}" in detail_response.text


@pytest.mark.django_db
def test_orga_can_compose_single_mail_team_by_pk(
    orga_user, orga_client, review_user, event
):
    team = orga_user.teams.first()
    assert team in event.teams.all()
    djmail.outbox = []
    with scope(event=event):
        assert QueuedMail.objects.filter(sent__isnull=False).count() == 0
    response = orga_client.post(
        event.orga_urls.compose_mails_teams,
        follow=True,
        data={
            "recipients": [f"{review_user.teams.first().pk}", str(team.pk)],
            "subject_0": "foo {name}",
            "text_0": "bar {email}",
        },
    )
    assert response.status_code == 200
    assert response.redirect_chain[-1][0] == event.orga_urls.sent_mails
    with scope(event=event):
        assert QueuedMail.objects.filter(sent__isnull=False).count() == 2
        assert len(djmail.outbox) == 2
        for user in (orga_user, review_user):
            mail = [m for m in djmail.outbox if m.subject == f"foo {user.fullname}"][0]
            assert mail.body == f"bar {user.email}"
            saved_mail = QueuedMail.objects.filter(to_users=user).first()
            assert saved_mail is not None
            assert saved_mail.sent is not None
            assert saved_mail.subject == f"foo {user.fullname}"
            assert saved_mail.text == f"bar {user.email}"
            action = saved_mail.logged_actions().filter(action_type="eventyay.mail.sent").first()
            assert action is not None
            assert action.person == orga_user


@pytest.mark.django_db
def test_orga_can_compose_team_mail_default_all_teams(
    orga_user, orga_client, review_user, event
):
    team = orga_user.teams.first()
    assert team in event.teams.all()
    djmail.outbox = []
    with scope(event=event):
        assert QueuedMail.objects.filter(sent__isnull=False).count() == 0

    # Test preview without selecting any recipient group
    preview_response = orga_client.post(
        event.orga_urls.compose_mails_teams,
        follow=True,
        data={
            "action": "preview",
            "subject_0": "foo {name}",
            "text_0": "bar {email}",
        },
    )
    assert preview_response.status_code == 200
    assert "There are no recipients matching this selection." not in preview_response.text

    # Test sending without selecting any recipient group
    response = orga_client.post(
        event.orga_urls.compose_mails_teams,
        follow=True,
        data={
            "subject_0": "foo {name}",
            "text_0": "bar {email}",
        },
    )
    assert response.status_code == 200
    assert response.redirect_chain[-1][0] == event.orga_urls.sent_mails
    with scope(event=event):
        assert QueuedMail.objects.filter(sent__isnull=False).count() == 2
        assert len(djmail.outbox) == 2
        for user in (orga_user, review_user):
            saved_mail = QueuedMail.objects.filter(to_users=user).first()
            assert saved_mail is not None
            assert saved_mail.sent is not None
            assert saved_mail.subject == f"foo {user.fullname}"
            assert saved_mail.text == f"bar {user.email}"
            action = saved_mail.logged_actions().filter(action_type="eventyay.mail.sent").first()
            assert action is not None
            assert action.person == orga_user


@pytest.mark.django_db
def test_orga_can_compose_single_mail(
    orga_client, speaker, event, submission, other_submission
):
    response = orga_client.get(
        event.orga_urls.compose_mails_sessions,
        follow=True,
    )
    assert response.status_code == 200
    with scope(event=event):
        assert QueuedMail.objects.filter(sent__isnull=True).count() == 0
        other_submission.accept()
    response = orga_client.post(
        event.orga_urls.compose_mails_sessions,
        follow=True,
        data={
            "state": "submitted",
            "bcc": "",
            "cc": "",
            "reply_to": "",
            "subject_0": "foo {name}",
            "text_0": "bar {submission_title}",
        },
    )
    assert response.status_code == 200
    with scope(event=event):
        mails = QueuedMail.objects.filter(sent__isnull=True)
        assert mails.count() == 2  # one of them is the accept mail!
        mail = [m for m in mails if m.subject == f"foo {speaker.fullname}"][0]
        assert mail.text == f"bar {submission.title}"


@pytest.mark.django_db
def test_orga_can_compose_single_mail_multiple_states_and_missing_placeholders(
    orga_client, orga_user, event, slot, other_submission
):
    with scope(event=event):
        QueuedMail.objects.filter(sent__isnull=True).delete()
    response = orga_client.post(
        event.orga_urls.compose_mails_sessions,
        follow=True,
        data={
            "state": ["submitted", "confirmed"],
            "bcc": "",
            "cc": "",
            "reply_to": "",
            "subject_0": "foo {name}",
            "text_0": "bar {session_room}",
        },
    )
    assert response.status_code == 200
    with scope(event=event):
        # Missing context is rendered as empty text, matching MailTemplate.to_mail.
        assert sorted(QueuedMail.objects.filter(sent__isnull=True).values_list("text", flat=True)) == [
            "bar ", f"bar {slot.room.name}",
        ]


@pytest.mark.django_db
def test_orga_can_compose_single_mail_with_specific_submission(
    orga_client, speaker, event, slot, other_submission
):
    with scope(event=event):
        QueuedMail.objects.filter(sent__isnull=True).delete()
    response = orga_client.post(
        event.orga_urls.compose_mails_sessions,
        follow=True,
        data={
            "state": "submitted",
            "submissions": slot.submission.code,
            "bcc": "",
            "cc": "",
            "reply_to": "",
            "subject_0": "foo {name}",
            "text_0": "bar {submission_title}",
        },
    )
    assert response.status_code == 200
    with scope(event=event):
        mails = QueuedMail.objects.filter(sent__isnull=True)
        assert mails.count() == 2
        for title in (slot.submission.title, other_submission.title):
            mail = [m for m in mails if m.text == f"bar {title}"][0]
            assert mail


@pytest.mark.django_db
def test_orga_can_compose_single_mail_with_specific_submission_immediately(
    orga_client, speaker, event, slot, other_submission
):
    with scope(event=event):
        QueuedMail.objects.all().delete()
    djmail.outbox = []
    response = orga_client.post(
        event.orga_urls.compose_mails_sessions,
        follow=True,
        data={
            "state": "submitted",
            "submissions": slot.submission.code,
            "bcc": "",
            "cc": "",
            "reply_to": "",
            "subject_0": "foo {name}",
            "text_0": "bar {submission_title}",
            "skip_queue": "on",
        },
    )
    assert response.status_code == 200
    with scope(event=event):
        assert QueuedMail.objects.filter(sent__isnull=True).count() == 0
        assert QueuedMail.objects.filter(sent__isnull=False).count() == 2
        assert len(djmail.outbox) == 2
        for title in (slot.submission.title, other_submission.title):
            mail = [m for m in djmail.outbox if m.body == f"bar {title}"][0]
            assert mail


@pytest.mark.django_db
def test_orga_can_compose_mail_for_track(orga_client, event, submission, track):
    with scope(event=event):
        submission.track = track
        submission.save()
    with scope(event=event):
        assert QueuedMail.objects.filter(sent__isnull=True).count() == 0
    response = orga_client.post(
        event.orga_urls.compose_mails_sessions,
        follow=True,
        data={
            "bcc": "",
            "cc": "",
            "reply_to": "",
            "subject_0": "foo",
            "text_0": "bar",
            "track": [track.pk],
        },
    )
    assert response.status_code == 200
    with scope(event=event):
        assert QueuedMail.objects.filter(sent__isnull=True).count() == 1


@pytest.mark.django_db
def test_orga_can_compose_mail_for_submission_type(orga_client, event, submission):
    response = orga_client.get(
        event.orga_urls.compose_mails_sessions,
        follow=True,
    )
    assert response.status_code == 200
    with scope(event=event):
        assert QueuedMail.objects.filter(sent__isnull=True).count() == 0
    response = orga_client.post(
        event.orga_urls.compose_mails_sessions,
        follow=True,
        data={
            "bcc": "",
            "cc": "",
            "reply_to": "",
            "subject_0": "foo",
            "text_0": "bar",
            "submission_type": [submission.submission_type.pk],
        },
    )
    assert response.status_code == 200
    with scope(event=event):
        assert QueuedMail.objects.filter(sent__isnull=True).count() == 1


@pytest.mark.django_db
def test_orga_can_compose_mail_for_track_and_type_no_doubles(
    orga_client, event, submission, track
):
    with scope(event=event):
        submission.track = track
        submission.save()
    response = orga_client.get(
        event.orga_urls.compose_mails_sessions,
        follow=True,
    )
    assert response.status_code == 200
    with scope(event=event):
        assert QueuedMail.objects.filter(sent__isnull=True).count() == 0
    response = orga_client.post(
        event.orga_urls.compose_mails_sessions,
        follow=True,
        data={
            "bcc": "",
            "cc": "",
            "reply_to": "",
            "subject_0": "foo",
            "text_0": "bar",
            "track": [track.pk],
            "submission_type": [submission.submission_type.pk],
        },
    )
    assert response.status_code == 200
    with scope(event=event):
        assert QueuedMail.objects.filter(sent__isnull=True).count() == 1


@pytest.mark.django_db
def test_orga_can_compose_single_mail_selected_submissions(
    orga_client, event, submission, other_submission
):
    with scope(event=event):
        assert QueuedMail.objects.filter(sent__isnull=True).count() == 0
    response = orga_client.post(
        event.orga_urls.compose_mails_sessions,
        follow=True,
        data={
            "submissions": [other_submission.code],
            "bcc": "",
            "cc": "",
            "reply_to": "",
            "subject_0": "foo",
            "text_0": "bar",
        },
    )
    assert response.status_code == 200
    with scope(event=event):
        mails = list(QueuedMail.objects.filter(sent__isnull=True))
        assert len(mails) == 1
        assert not mails[0].to
        assert list(mails[0].to_users.all()) == [other_submission.speakers.first()]


@pytest.mark.django_db
def test_orga_can_compose_single_mail_to_additional_recipients(
    orga_client,
    event,
    speaker,
    other_speaker,
    submission,
    other_submission,
):
    with scope(event=event):
        assert QueuedMail.objects.filter(sent__isnull=True).count() == 0
    response = orga_client.post(
        event.orga_urls.compose_mails_sessions,
        follow=True,
        data={
            "speakers": [speaker.pk, other_speaker.pk],
            "bcc": "",
            "cc": "",
            "reply_to": "",
            "subject_0": "foo",
            "text_0": "bar",
        },
    )
    assert response.status_code == 200
    with scope(event=event):
        mails = list(QueuedMail.objects.filter(sent__isnull=True))
        assert len(mails) == 2


@pytest.mark.django_db
def test_orga_can_compose_mail_to_speakers_with_no_slides(
    orga_client, event, orga_user, slot, confirmed_submission
):
    with scope(event=event):
        assert QueuedMail.objects.filter(sent__isnull=True).count() == 1
    response = orga_client.post(
        event.orga_urls.compose_mails_sessions,
        follow=True,
        data={
            "state": "confirmed",
            "bcc": "",
            "cc": "",
            "reply_to": "",
            "subject_0": "foo",
            "text_0": "bar",
        },
    )
    assert response.status_code == 200
    with scope(event=event):
        mails = list(QueuedMail.objects.filter(sent__isnull=True))
        assert len(mails) == 2
        assert not mails[-1].to
        assert list(mails[-1].to_users.all()) == [confirmed_submission.speakers.first()]


@pytest.mark.django_db
def test_orga_can_compose_single_mail_from_template(
    orga_client, event, submission, orga_user
):
    with scope(event=event):
        mail_template = event.get_mail_template("submission.new")
    response = orga_client.get(
        event.orga_urls.compose_mails_sessions
        + f"?template={mail_template.pk}&submission={submission.code}&email={orga_user.email}",
        follow=True,
    )
    assert response.status_code == 200
    with scope(event=event):
        assert str(mail_template.subject) in response.text


@pytest.mark.django_db
def test_orga_can_compose_single_mail_from_wrong_template(
    orga_client, event, submission
):
    with scope(event=event):
        mail_template = event.get_mail_template("submission.new")
    response = orga_client.get(
        event.orga_urls.compose_mails_sessions
        + f"?template={mail_template.pk}000&submission={submission.code}EEE&email=r",
        follow=True,
    )
    assert response.status_code == 200
    with scope(event=event):
        assert str(mail_template.subject) not in response.text


@pytest.mark.django_db
def test_compose_session_mail_does_not_duplicate_template(
    orga_client, event, mail_template, other_submission
):
    with scope(event=event):
        template_count = event.mail_templates.count()
        QueuedMail.objects.filter(sent__isnull=True).delete()
    response = orga_client.post(
        event.orga_urls.compose_mails_sessions + f'?template={mail_template.pk}',
        follow=True,
        data={
            'submissions': [other_submission.code],
            'bcc': '',
            'reply_to': '',
            'subject_0': str(mail_template.subject),
            'text_0': str(mail_template.text),
        },
    )
    assert response.status_code == 200
    with scope(event=event):
        assert event.mail_templates.count() == template_count
        mail = QueuedMail.objects.get(sent__isnull=True)
        assert mail.template_id == mail_template.pk


@pytest.mark.django_db
def test_compose_session_mail_with_edited_content_does_not_duplicate_template(
    orga_client, event, mail_template, other_submission
):
    with scope(event=event):
        template_count = event.mail_templates.count()
        QueuedMail.objects.filter(sent__isnull=True).delete()
    response = orga_client.post(
        event.orga_urls.compose_mails_sessions + f'?template={mail_template.pk}',
        follow=True,
        data={
            'submissions': [other_submission.code],
            'bcc': '',
            'reply_to': '',
            'subject_0': 'One-off subject {name}',
            'text_0': 'One-off body for {submission_title}',
        },
    )
    assert response.status_code == 200
    with scope(event=event):
        assert event.mail_templates.count() == template_count
        mail_template.refresh_from_db()
        assert str(mail_template.subject) == 'Some Mail'
        mail = QueuedMail.objects.get(sent__isnull=True)
        assert mail.template_id == mail_template.pk
        assert 'One-off body' in mail.text


@pytest.mark.django_db
def test_compose_teams_mail_does_not_duplicate_template(
    orga_client, review_user, event, mail_template
):
    with scope(event=event):
        template_count = event.mail_templates.count()
    djmail.outbox = []
    response = orga_client.post(
        event.orga_urls.compose_mails_teams + f'?template={mail_template.pk}',
        follow=True,
        data={
            'recipients': f'{review_user.teams.first().pk}',
            'subject_0': str(mail_template.subject),
            'text_0': str(mail_template.text),
        },
    )
    assert response.status_code == 200
    with scope(event=event):
        assert event.mail_templates.count() == template_count


@pytest.mark.django_db
def test_mail_template_list_hides_auto_created_templates(orga_client, event, mail_template):
    with scope(event=event):
        MailTemplate.objects.create(
            event=event,
            subject='Hidden duplicate',
            text='Should not appear in list',
            is_auto_created=True,
        )
    response = orga_client.get(event.orga_urls.mail_templates, follow=True)
    assert response.status_code == 200
    assert 'Hidden duplicate' not in response.text
    assert str(mail_template.subject) in response.text


@pytest.mark.django_db
def test_composer_keeps_every_value_of_a_multi_value_filter(orga_client, event, submission, other_submission):
    response = orga_client.get(
        event.orga_urls.compose_mails_sessions + "?state=submitted&state=accepted",
        follow=True,
    )
    assert response.status_code == 200
    assert response.context["form"].initial["state"] == ["submitted", "accepted"]


@pytest.mark.django_db
def test_composer_keeps_a_single_valued_filter_as_a_string(orga_client, event, submission):
    response = orga_client.get(
        event.orga_urls.compose_mails_sessions + "?q=Lametta",
        follow=True,
    )
    assert response.status_code == 200
    assert response.context["form"].initial["q"] == "Lametta"


@pytest.mark.django_db
def test_composer_offers_the_exclude_pending_filter(orga_client, event, submission):
    response = orga_client.get(
        event.orga_urls.compose_mails_sessions + "?state=submitted&pending_state__isnull=on",
        follow=True,
    )
    assert response.status_code == 200
    assert 'name="pending_state__isnull"' in response.text
    assert response.context["form"].initial["pending_state__isnull"] == "on"


@pytest.mark.django_db
def test_composer_excludes_pending_proposals_when_asked(orga_client, event, speaker, submission):
    with scope(event=event):
        submission.pending_state = "accepted"
        submission.save(update_fields=["pending_state"])
    response = orga_client.post(
        event.orga_urls.compose_mails_sessions,
        follow=True,
        data={
            "state": "submitted",
            "pending_state__isnull": "on",
            "bcc": "",
            "reply_to": "",
            "subject_0": "foo",
            "text_0": "bar",
        },
    )
    assert response.status_code == 200
    with scope(event=event):
        assert not QueuedMail.objects.filter(sent__isnull=True).exists()


@pytest.mark.django_db
def test_excluding_pending_still_filters_alongside_a_chosen_proposal(
    orga_client, event, speaker, other_speaker, submission, other_submission
):
    with scope(event=event):
        other_submission.pending_state = "accepted"
        other_submission.save(update_fields=["pending_state"])
    response = orga_client.post(
        event.orga_urls.compose_mails_sessions,
        follow=True,
        data={
            "pending_state__isnull": "on",
            "submissions": [other_submission.code],
            "bcc": "",
            "reply_to": "",
            "subject_0": "foo",
            "text_0": "bar",
        },
    )
    assert response.status_code == 200
    with scope(event=event):
        addressed = {
            user
            for mail in QueuedMail.objects.filter(sent__isnull=True)
            for user in mail.to_users.all()
        }
    assert addressed == {speaker, other_speaker}


@pytest.mark.django_db
def test_orga_can_see_session_mail_recipients(orga_client, event, speaker, submission):
    response = orga_client.get(
        event.orga_urls.compose_mails_sessions_recipients,
        {"state": submission.state},
        follow=True,
    )
    assert response.status_code == 200
    content = response.json()
    assert content["count"] == 1
    assert content["recipients"][0]["email"] == speaker.email
    assert content["recipients"][0]["submissions"][0]["title"] == submission.title


@pytest.mark.django_db
def test_session_mail_recipients_follow_the_state_filter(
    orga_client, event, submission
):
    matching = orga_client.get(
        event.orga_urls.compose_mails_sessions_recipients,
        {"state": submission.state},
        follow=True,
    )
    assert matching.json()["count"] == 1

    other = orga_client.get(
        event.orga_urls.compose_mails_sessions_recipients,
        {"state": "rejected"},
        follow=True,
    )
    assert other.json()["count"] == 0
    assert other.json()["recipients"] == []


@pytest.mark.django_db
def test_session_mail_recipients_are_empty_without_a_selection(orga_client, event, speaker, submission):
    response = orga_client.get(
        event.orga_urls.compose_mails_sessions_recipients,
        follow=True,
    )
    assert response.status_code == 200
    assert response.json() == {"count": 0, "recipients": []}


@pytest.mark.django_db
def test_session_mail_recipient_count_follows_selection_and_clearing(orga_client, event, speaker, submission):
    selected = orga_client.get(
        event.orga_urls.compose_mails_sessions_recipients,
        {"state": submission.state},
        follow=True,
    )
    assert selected.json()["count"] == 1

    cleared = orga_client.get(
        event.orga_urls.compose_mails_sessions_recipients,
        follow=True,
    )
    assert cleared.json()["count"] == 0


@pytest.mark.django_db
def test_session_mail_cannot_be_sent_without_a_selection(orga_client, event, speaker, submission):
    djmail.outbox = []
    response = orga_client.post(
        event.orga_urls.compose_mails_sessions,
        follow=True,
        data={
            "action": "send",
            "bcc": "",
            "reply_to": "",
            "subject_0": "foo",
            "text_0": "bar",
        },
    )
    assert response.status_code == 200
    assert (
        "Select at least one recipient or audience filter before sending this email."
        in response.context["form"].non_field_errors()
    )
    with scope(event=event):
        assert not QueuedMail.objects.exists()
    assert djmail.outbox == []


@pytest.mark.django_db
def test_session_mail_cannot_be_saved_as_draft_without_a_selection(orga_client, event, speaker, submission):
    response = orga_client.post(
        event.orga_urls.compose_mails_sessions,
        follow=True,
        data={
            "action": "draft",
            "bcc": "",
            "reply_to": "",
            "subject_0": "foo",
            "text_0": "bar",
        },
    )
    assert response.status_code == 200
    assert (
        "Select at least one recipient or audience filter before saving this draft."
        in response.context["form"].non_field_errors()
    )
    with scope(event=event):
        assert not QueuedMail.objects.exists()


@pytest.mark.django_db
def test_session_mail_preview_works_without_a_selection(orga_client, event, speaker, submission):
    response = orga_client.post(
        event.orga_urls.compose_mails_sessions,
        follow=True,
        data={
            "action": "preview",
            "bcc": "",
            "reply_to": "",
            "subject_0": "",
            "text_0": "",
        },
    )
    assert response.status_code == 200
    assert "Roughly 0 emails will be generated" in response.text
    assert "sample recipient data" in response.text
    assert "Example Subject" in response.text
    assert "example preview email" in response.text.lower()
    with scope(event=event):
        assert not QueuedMail.objects.exists()


@pytest.mark.django_db
def test_teams_composer_shows_test_email_and_send_email_label(orga_client, event):
    response = orga_client.get(event.orga_urls.compose_mails_teams, follow=True)
    assert response.status_code == 200
    assert 'name="test_email"' in response.text or 'id="id_test_email"' in response.text
    assert "Send test email" in response.text
    assert "Send email" in response.text
    assert "mail-composer" in response.text
    assert 'class="form-with-placeholder mail-composer mail-composer-horizontal" data-always-immediate' in response.text
    assert "Save draft" not in response.text
    assert 'id="delivery-mode-later"' not in response.text
    assert 'id="id_skip_queue"' not in response.text
    assert response.context["form"].always_send_immediately is True


@pytest.mark.django_db
def test_session_composer_opens_with_a_custom_field_filter(orga_client, event, answer, question):
    response = orga_client.get(
        event.orga_urls.compose_mails_sessions,
        {"question": question.pk, "answer": answer.answer},
        follow=True,
    )
    assert response.status_code == 200
    assert str(question.question) in response.text


@pytest.mark.django_db
def test_session_mail_recipients_follow_a_custom_field_answer(
    orga_client, event, speaker, answer, question, other_submission
):
    matching = orga_client.get(
        event.orga_urls.compose_mails_sessions_recipients,
        {"question": question.pk, "answer": answer.answer},
        follow=True,
    )
    assert matching.status_code == 200
    assert [entry["email"] for entry in matching.json()["recipients"]] == [speaker.email]

    other = orga_client.get(
        event.orga_urls.compose_mails_sessions_recipients,
        {"question": question.pk, "answer": "something else"},
        follow=True,
    )
    assert other.json()["count"] == 0


@pytest.mark.django_db
def test_session_mail_recipients_can_select_the_unanswered(
    orga_client, event, other_speaker, answer, question, other_submission
):
    response = orga_client.get(
        event.orga_urls.compose_mails_sessions_recipients,
        {"question": question.pk, "unanswered": "1"},
        follow=True,
    )
    assert response.status_code == 200
    assert [entry["email"] for entry in response.json()["recipients"]] == [other_speaker.email]


@pytest.mark.django_db
def test_reviewer_cannot_see_session_mail_recipients(review_client, event, submission):
    # EventPermissionRequired refuses a login redirect and raises Http404 instead.
    response = review_client.get(event.orga_urls.compose_mails_sessions_recipients)
    assert response.status_code == 404


@pytest.mark.django_db
def test_orga_can_save_session_mail_draft(orga_client, event, speaker, submission):
    djmail.outbox = []
    response = orga_client.post(
        event.orga_urls.compose_mails_sessions,
        follow=True,
        data={
            "action": "draft",
            # Saving a draft must win over an immediate send.
            "skip_queue": "on",
            "state": submission.state,
            "bcc": "",
            "reply_to": "",
            "subject_0": "draft subject",
            "text_0": "draft body",
        },
    )
    assert response.status_code == 200
    with scope(event=event):
        mails = QueuedMail.objects.all()
        assert mails.count() == 1
        assert mails.first().subject == "draft subject"
        assert mails.first().sent is None
        assert mails.first().is_draft is True
    assert djmail.outbox == []


@pytest.mark.django_db
def test_session_mail_draft_drops_its_send_time(orga_client, event, speaker, submission):
    # A draft is never dispatched, so a send time left in the form must not
    # survive the save and schedule the mail behind the organiser's back.
    djmail.outbox = []
    scheduled_at = now() + dt.timedelta(days=1)
    response = orga_client.post(
        event.orga_urls.compose_mails_sessions,
        follow=True,
        data={
            "action": "draft",
            "scheduled_at_0": f"{scheduled_at:%Y-%m-%d}",
            "scheduled_at_1": f"{scheduled_at:%H:%M}",
            "state": submission.state,
            "bcc": "",
            "reply_to": "",
            "subject_0": "draft subject",
            "text_0": "draft body",
        },
    )
    assert response.status_code == 200
    with scope(event=event):
        draft = QueuedMail.objects.get()
        assert draft.is_draft is True
        assert draft.scheduled_at is None
        assert draft.sent is None
    assert djmail.outbox == []


@pytest.mark.django_db
def test_teams_mail_cannot_be_sent_to_a_team_without_members(orga_client, event):
    djmail.outbox = []
    with scope(event=event):
        empty_team = event.organizer.teams.create(name="Nobody here", all_events=False)
        empty_team.limit_events.add(event)
    response = orga_client.post(
        event.orga_urls.compose_mails_teams,
        follow=True,
        data={
            "recipients": [empty_team.pk],
            "subject_0": "foo",
            "text_0": "bar",
        },
    )
    assert response.status_code == 200
    assert (
        "The selected teams have no active members with an email address."
        in response.context["form"].non_field_errors()
    )
    assert djmail.outbox == []
    with scope(event=event):
        assert QueuedMail.objects.filter(sent__isnull=False).count() == 0


@pytest.mark.django_db
def test_teams_mail_cannot_be_saved_as_a_draft(orga_client, review_user, event):
    # Team messages are immediate-only; rejecting this action prevents a misleading draft.
    djmail.outbox = []
    response = orga_client.post(
        event.orga_urls.compose_mails_teams,
        follow=True,
        data={
            "action": "draft",
            "recipients": f"{review_user.teams.first().pk}",
            "subject_0": "draft subject",
            "text_0": "draft body",
        },
    )
    assert response.status_code == 200
    assert djmail.outbox == []
    with scope(event=event):
        assert QueuedMail.objects.count() == 0


@pytest.mark.django_db
def test_teams_composer_offers_no_draft_button(orga_client, event):
    response = orga_client.get(event.orga_urls.compose_mails_teams, follow=True)
    assert response.status_code == 200
    assert 'value="draft"' not in response.text


@pytest.mark.django_db
def test_drafts_are_not_listed_or_sent_with_the_outbox(orga_client, event, mail):
    with scope(event=event):
        mail.is_draft = True
        mail.save()

    outbox = orga_client.get(event.orga_urls.outbox, follow=True)
    assert outbox.status_code == 200
    assert mail.subject not in outbox.text

    drafts = orga_client.get(event.orga_urls.drafts, follow=True)
    assert drafts.status_code == 200
    assert mail.subject in drafts.text

    djmail.outbox = []
    orga_client.post(event.orga_urls.send_outbox, follow=True)
    with scope(event=event):
        mail.refresh_from_db()
        assert mail.sent is None
    assert djmail.outbox == []


@pytest.mark.django_db
def test_orga_can_send_session_test_mail(orga_client, event, speaker, submission):
    djmail.outbox = []
    response = orga_client.post(
        event.orga_urls.compose_mails_sessions,
        follow=True,
        data={
            "action": "test",
            "test_email": "tester@example.org",
            "state": submission.state,
            "bcc": "",
            "reply_to": "",
            "subject_0": "test subject",
            "text_0": "test body",
        },
    )
    assert response.status_code == 200
    assert len(djmail.outbox) == 1
    assert djmail.outbox[0].to == ["tester@example.org"]
    with scope(event=event):
        assert QueuedMail.objects.count() == 0


@pytest.mark.django_db
def test_session_test_mail_requires_an_address(orga_client, event, submission):
    djmail.outbox = []
    response = orga_client.post(
        event.orga_urls.compose_mails_sessions,
        follow=True,
        data={
            "action": "test",
            "test_email": "",
            "state": submission.state,
            "bcc": "",
            "reply_to": "",
            "subject_0": "test subject",
            "text_0": "test body",
        },
    )
    assert response.status_code == 200
    assert djmail.outbox == []
    with scope(event=event):
        assert QueuedMail.objects.count() == 0


@pytest.mark.django_db
def test_orga_can_move_a_draft_to_the_outbox(orga_client, event, mail):
    with scope(event=event):
        mail.is_draft = True
        mail.save()

    response = orga_client.post(mail.urls.to_outbox, follow=True)
    assert response.status_code == 200
    with scope(event=event):
        mail.refresh_from_db()
        assert mail.is_draft is False
        assert mail.sent is None

    outbox = orga_client.get(event.orga_urls.outbox, follow=True)
    assert mail.subject in outbox.text


@pytest.mark.django_db
def test_mail_detail_form_preserves_external_historical_to_users(event, mail, other_speaker):
    with scope(event=event):
        mail.to_users.add(other_speaker)
        form = MailDetailForm(instance=mail)
        assert other_speaker in form.fields['to_users'].queryset


@pytest.mark.django_db
def test_compose_mail_preview_endpoint(orga_client, event):
    url = event.orga_urls.base + 'mails/compose/preview'
    # Test valid JSON with placeholder
    response = orga_client.post(
        url,
        data=json.dumps({"html": "<p>Hello {event}</p>", "locale": "en"}),
        content_type="application/json"
    )
    assert response.status_code == 200
    data = response.json()
    assert 'html' in data
    assert '<p>Hello <span class="placeholder"' in data['html']

    # Test invalid JSON
    response = orga_client.post(
        url,
        data="invalid json",
        content_type="application/json"
    )
    assert response.status_code == 400


@pytest.mark.django_db
def test_session_test_mail_uses_fallbacks_for_empty_subject_and_body(orga_client, event, submission):
    djmail.outbox = []
    response = orga_client.post(
        event.orga_urls.compose_mails_sessions,
        follow=True,
        data={
            "action": "test",
            "test_email": "tester@example.org",
            "state": submission.state,
            "bcc": "",
            "reply_to": "",
            "subject_0": "",
            "text_0": "",
        },
    )
    assert response.status_code == 200
    assert len(djmail.outbox) == 1
    assert djmail.outbox[0].to == ["tester@example.org"]
    assert "Example Subject" in djmail.outbox[0].subject
    assert "example test email" in djmail.outbox[0].body
    with scope(event=event):
        assert QueuedMail.objects.count() == 0


@pytest.mark.django_db
def test_compose_session_mail_denied_by_entitlement(
    orga_client, event, speaker, submission
):
    with patch(
        "eventyay.orga.views.mails.check_entitlement",
        return_value=EntitlementDecision(
            allowed=False,
            reason_code="tier_limit_exceeded",
            message="Monthly email limit reached for this plan.",
        ),
    ) as mock_check, patch.object(WriteSessionMailForm, "save") as mock_save:
        response = orga_client.post(
            event.orga_urls.compose_mails_sessions,
            follow=True,
            data={
                "state": "submitted",
                "bcc": "",
                "cc": "",
                "reply_to": "",
                "subject_0": "foo {name}",
                "text_0": "bar {submission_title}",
            },
        )
        assert response.status_code == 200
        assert (
            "Monthly email limit reached for this plan."
            in response.context["form"].non_field_errors()
        )
        mock_check.assert_called_once_with(
            event.organizer,
            "email.bulk.monthly",
            event=event,
            quantity=1,
        )
        mock_save.assert_not_called()
        with scope(event=event):
            assert not QueuedMail.objects.filter(sent__isnull=True).exists()


@pytest.mark.django_db
def test_draft_to_outbox_denied_by_entitlement(orga_client, event, mail):
    with scope(event=event):
        mail.is_draft = True
        mail.save()

    with patch(
        "eventyay.orga.views.mails.check_entitlement",
        return_value=EntitlementDecision(
            allowed=False,
            reason_code="tier_limit_exceeded",
            message="Monthly email limit reached for this plan.",
        ),
    ) as mock_check:
        response = orga_client.post(mail.urls.to_outbox, follow=True)
        assert response.status_code == 200
        with scope(event=event):
            mail.refresh_from_db()
            assert mail.is_draft is True
            assert mail.sent is None

        mock_check.assert_called_once_with(
            event.organizer,
            "email.bulk.monthly",
            event=event,
            quantity=1,
        )


def _draft_reminders_url(event):
    return reverse(
        "orga:mails.compose.draft_reminders",
        kwargs={"organizer": event.organizer.slug, "event": event.slug},
    )


@pytest.mark.django_db
def test_draft_reminders_denied_by_entitlement(orga_client, event, speaker, submission):
    with scope(event=event):
        submission.state = SubmissionStates.DRAFT
        submission.save()
    djmail.outbox = []

    with patch(
        "eventyay.orga.views.mails.check_entitlement",
        return_value=EntitlementDecision(
            allowed=False,
            reason_code="tier_limit_exceeded",
            message="Monthly email limit reached for this plan.",
        ),
    ) as mock_check, patch("eventyay.orga.views.mails.record_usage") as mock_record:
        response = orga_client.post(
            _draft_reminders_url(event),
            follow=True,
            data={"subject_0": "Reminder", "text_0": "Please submit your draft."},
        )

    assert response.status_code == 200
    assert (
        "Monthly email limit reached for this plan."
        in response.context["form"].non_field_errors()
    )
    mock_check.assert_called_once_with(
        event.organizer,
        "email.bulk.monthly",
        event=event,
        quantity=1,
    )
    mock_record.assert_not_called()
    assert djmail.outbox == []


@pytest.mark.django_db
def test_draft_reminders_record_bulk_mail_usage(
    orga_client, event, speaker, submission, other_speaker,
):
    with scope(event=event):
        submission.state = SubmissionStates.DRAFT
        submission.save()
        submission.speakers.add(other_speaker)
    djmail.outbox = []

    with patch(
        "eventyay.orga.views.mails.check_entitlement",
        return_value=EntitlementDecision(allowed=True),
    ) as mock_check, patch(
        "eventyay.common.tasks.record_usage"
    ) as mock_record, patch(
        "eventyay.orga.views.mails.send_draft_reminder_batch.apply_async",
        side_effect=lambda args: send_draft_reminder_batch(*args),
    ):
        response = orga_client.post(
            _draft_reminders_url(event),
            follow=True,
            data={"subject_0": "Reminder", "text_0": "Please submit your draft."},
        )

    assert response.status_code == 200
    assert len(djmail.outbox) == 2
    mock_check.assert_called_once_with(
        event.organizer, "email.bulk.monthly", event=event, quantity=2,
    )
    mock_record.assert_called_once()
    args, kwargs = mock_record.call_args
    assert args == (event.organizer, "email.bulk.monthly")
    assert kwargs["quantity"] == 2
    assert kwargs["unit"] == "emails"
    assert kwargs["event"] == event
    assert kwargs["idempotency_key"].startswith("bulk_mail_draft_reminders_")
    with scope(event=event):
        assert not QueuedMail.objects.exists()


@pytest.mark.django_db
def test_draft_reminders_without_drafts_skip_entitlement(orga_client, event, submission):
    with patch("eventyay.orga.views.mails.check_entitlement") as mock_check, patch(
        "eventyay.common.tasks.record_usage"
    ) as mock_record:
        response = orga_client.post(
            _draft_reminders_url(event),
            follow=True,
            data={"subject_0": "Reminder", "text_0": "Please submit your draft."},
        )

    assert response.status_code == 200
    mock_check.assert_not_called()
    mock_record.assert_not_called()


@pytest.mark.django_db
@pytest.mark.parametrize("initially_empty", [False, True])
def test_draft_reminders_dispatch_only_checked_recipients(
    orga_client, event, submission, speaker, initially_empty,
):
    """A changed audience must not add unchecked reminders, even after an empty check."""
    if not initially_empty:
        with scope(event=event):
            submission.state = SubmissionStates.DRAFT
            submission.save()
    recipients = [] if initially_empty else [(submission, speaker)]
    djmail.outbox = []
    with patch.object(
        DraftRemindersForm, "get_recipients",
        side_effect=[recipients, [(submission, speaker), (submission, speaker)]],
    ) as mock_recipients, patch(
        "eventyay.orga.views.mails.check_entitlement",
        return_value=EntitlementDecision(allowed=True),
    ) as mock_check, patch(
        "eventyay.common.tasks.record_usage"
    ) as mock_record, patch(
        "eventyay.orga.views.mails.send_draft_reminder_batch.apply_async",
        side_effect=lambda args: send_draft_reminder_batch(*args),
    ):
        response = orga_client.post(
            _draft_reminders_url(event),
            data={"subject_0": "Reminder", "text_0": "Please submit your draft."},
        )

    assert response.status_code == 302
    mock_recipients.assert_called_once()
    assert len(djmail.outbox) == len(recipients)
    if initially_empty:
        mock_check.assert_not_called()
        mock_record.assert_not_called()
    else:
        assert mock_check.call_args.kwargs["quantity"] == 1
        assert mock_record.call_args.kwargs["quantity"] == 1


class TestConcurrentDraftReminders(TransactionTestCase):
    """Use committed fixtures and cascade cleanup across the legacy talk tables."""

    available_apps = [app.name for app in apps.get_app_configs()]

    @pytest.fixture(autouse=True)
    def bind_test_fixtures(self, request, monkeypatch):
        self.fixture_request = request
        monkeypatch.setattr(
            "eventyay.base.models.cache.VersionedModel._set_cache_version_sync",
            lambda self: None,
        )

    def test_concurrent_draft_reminders_share_remaining_allowance(self):
        """Concurrent requests cannot both reserve the last available reminder."""
        request = self.fixture_request
        orga_client = request.getfixturevalue("orga_client")
        event = request.getfixturevalue("event")
        submission = request.getfixturevalue("submission")
        with scope(event=event):
            submission.state = SubmissionStates.DRAFT
            submission.save()
        start = Barrier(2)
        first_check = Event()
        second_check = Event()
        release_first = Event()

        def check_allowance(organizer, capability, *, event, quantity):
            if not first_check.is_set():
                first_check.set()
                assert release_first.wait(timeout=10)
            else:
                second_check.set()
            return EntitlementDecision(allowed=quantity <= 1)

        def send_reminders():
            client = Client()
            client.cookies = orga_client.cookies.copy()
            try:
                start.wait(timeout=10)
                return client.post(
                    _draft_reminders_url(event),
                    data={"subject_0": "Reminder", "text_0": "Please submit your draft."},
                ).status_code
            finally:
                connections.close_all()

        with (
            patch("eventyay.orga.views.mails.check_entitlement", side_effect=check_allowance),
            patch("eventyay.orga.views.mails.send_draft_reminder_batch.apply_async"),
            ThreadPoolExecutor(max_workers=2) as executor,
        ):
            futures = [executor.submit(send_reminders) for _ in range(2)]
            try:
                assert first_check.wait(timeout=10)
                # Without the organizer lock, the second check runs against the same allowance.
                assert not second_check.wait(timeout=0.5)
            finally:
                release_first.set()
            assert sorted(future.result(timeout=10) for future in futures) == [200, 302]

        with scope(event=event):
            assert DraftReminderBatch.all_objects.filter(event=event).count() == 1
            assert not QueuedMail.objects.exists()


@pytest.mark.django_db
@pytest.mark.parametrize("fail_at", [1, 2])
def test_draft_reminders_release_unsent_usage_after_partial_failure(
    orga_client, event, submission, speaker, other_speaker, fail_at,
):
    """Confirmed reminder deliveries are recorded while failed deliveries are not charged."""
    with scope(event=event):
        submission.state = SubmissionStates.DRAFT
        submission.save()
        submission.speakers.add(other_speaker)
    djmail.outbox = []
    original_send = QueuedMail.send
    dispatch_count = 0

    def dispatch(mail_obj, *args, **kwargs):
        nonlocal dispatch_count
        dispatch_count += 1
        if dispatch_count == fail_at:
            raise SendMailException("Reminder failed")
        return original_send(mail_obj, *args, **kwargs)

    with patch(
        "eventyay.orga.views.mails.check_entitlement",
        return_value=EntitlementDecision(allowed=True),
    ), patch("eventyay.common.tasks.record_usage") as mock_record, patch.object(
        QueuedMail, "send", autospec=True, side_effect=dispatch,
    ), patch(
        "eventyay.orga.views.mails.send_draft_reminder_batch.apply_async",
        side_effect=lambda args: send_draft_reminder_batch(*args),
    ):
        response = orga_client.post(
            _draft_reminders_url(event),
            data={"subject_0": "Reminder", "text_0": "Please submit your draft."},
        )

    assert response.status_code == 302
    assert len(djmail.outbox) == 1
    with scope(event=event):
        batch = DraftReminderBatch.objects.get()
        assert batch.sent_count == 1
        assert batch.failed_count == 1
        assert batch.recipients.filter(status=DraftReminderRecipientStatus.SENT).count() == 1
        assert batch.recipients.filter(status=DraftReminderRecipientStatus.FAILED).count() == 1
        assert not QueuedMail.objects.exists()

    mock_record.assert_called_once()
    recorded = mock_record.call_args.kwargs
    assert recorded["quantity"] == 1
    assert recorded["source_id"] == batch.uuid.hex
    assert recorded["idempotency_key"].startswith(f"bulk_mail_draft_reminders_{batch.uuid.hex}_")


@pytest.mark.django_db
def test_draft_reminders_usage_failure_prevents_dispatch(orga_client, event, submission, speaker):
    """Failed enqueue prevents dispatch and billing, and billing failure stays retryable without resend."""
    with scope(event=event):
        submission.state = SubmissionStates.DRAFT
        submission.save()
    djmail.outbox = []
    with patch(
        "eventyay.orga.views.mails.check_entitlement",
        return_value=EntitlementDecision(allowed=True),
    ), patch("eventyay.common.tasks.record_usage") as mock_record, patch(
        "eventyay.orga.views.mails.send_draft_reminder_batch.apply_async",
        side_effect=KombuError("Broker unavailable"),
    ):
        response = orga_client.post(
            _draft_reminders_url(event),
            data={"subject_0": "Reminder", "text_0": "Please submit your draft."},
        )
    assert response.status_code == 302
    assert djmail.outbox == []
    mock_record.assert_not_called()
    with scope(event=event):
        batch = DraftReminderBatch.objects.get()
        assert batch.status == DraftReminderBatchStatus.PENDING
        assert batch.reconciled is False
        assert batch.failed_count == 0
        assert not QueuedMail.objects.exists()


@pytest.mark.django_db
@pytest.mark.parametrize("audience", ["sessions", "teams"])
def test_immediate_compose_usage_failure_prevents_dispatch(
    orga_client, event, submission, audience,
):
    """Both stored-mail composers commit usage before handing mail to Celery."""
    djmail.outbox = []
    urls = {
        "sessions": event.orga_urls.compose_mails_sessions,
        "teams": event.orga_urls.compose_mails_teams,
    }
    with patch(
        "eventyay.orga.views.mails.check_entitlement",
        return_value=EntitlementDecision(allowed=True),
    ), patch(
        "eventyay.orga.views.mails.entitlement_usage_recorded.send",
        side_effect=RuntimeError("Usage unavailable"),
    ), pytest.raises(RuntimeError, match="Usage unavailable"):
        orga_client.post(
            urls[audience],
            data={
                "state": "submitted", "skip_queue": "on",
                "subject_0": "Reminder", "text_0": "Hello!",
            },
        )
    assert djmail.outbox == []
    with scope(event=event):
        assert not QueuedMail.objects.exists()


@pytest.mark.django_db
def test_teams_mail_saves_the_checked_audience(orga_client, review_user, event):
    """Users joining a team after the entitlement check must not be mailed."""
    with scope(event=event):
        team = review_user.teams.first()
    late_user = User.objects.create_user(email="late@example.com", password="test")
    checked = []

    def check(*args, quantity, **kwargs):
        checked.append(quantity)
        team.members.add(late_user)
        return EntitlementDecision(allowed=True)

    djmail.outbox = []
    with patch("eventyay.orga.views.mails.check_entitlement", side_effect=check):
        response = orga_client.post(
            event.orga_urls.compose_mails_teams,
            follow=True,
            data={"recipients": f"{team.pk}", "subject_0": "foo", "text_0": "bar"},
        )
    assert response.status_code == 200
    with scope(event=event):
        mails = QueuedMail.objects.all()
        assert mails.count() == checked[0]
        assert not mails.filter(to_users=late_user).exists()


@pytest.mark.django_db
def test_compose_does_not_resend_mail_sent_from_outbox(orga_client, event, submission):
    """A row sent elsewhere between save and dispatch must not be queued again."""
    def send_from_outbox(sender, **kwargs):
        with scope(event=event):
            for mail in QueuedMail.objects.filter(sent__isnull=True):
                mail.send()

    entitlement_usage_recorded.connect(send_from_outbox, dispatch_uid="test_outbox_race")
    djmail.outbox = []
    try:
        with patch(
            "eventyay.orga.views.mails.check_entitlement",
            return_value=EntitlementDecision(allowed=True),
        ):
            response = orga_client.post(
                event.orga_urls.compose_mails_sessions,
                follow=True,
                data={
                    "state": "submitted", "skip_queue": "on",
                    "subject_0": "Reminder", "text_0": "Hello!",
                },
            )
    finally:
        entitlement_usage_recorded.disconnect(dispatch_uid="test_outbox_race")
    assert response.status_code == 200
    with scope(event=event):
        mail_count = QueuedMail.objects.filter(sent__isnull=False).count()
    assert mail_count >= 1
    assert len(djmail.outbox) == mail_count


@pytest.mark.django_db
def test_stale_mail_instance_is_not_sent_twice(event, submission):
    with scope(event=event):
        mail = QueuedMail.objects.create(event=event, to="a@example.com", subject="s", text="t")
        stale = QueuedMail.objects.get(pk=mail.pk)
        djmail.outbox = []
        mail.send()
        stale.send()
        assert len(djmail.outbox) == 1
        assert stale.sent == QueuedMail.objects.get(pk=mail.pk).sent
