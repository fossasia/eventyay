import datetime as dt

import pytest
from django.core import mail as djmail
from django.urls import reverse
from django.utils.translation import override
from django_scopes import scope, scopes_disabled
from i18nfield.strings import LazyI18nString
from kombu.exceptions import OperationalError as BrokerOperationalError

from eventyay.base.models import QueuedMail, Room, Submission, SubmissionStates, SubmissionType, User
from eventyay.cfp.views.user import format_slot, get_withdrawal_slots, queue_confirmed_withdrawal_mails
from eventyay.common.mail import mail_send_task


@pytest.fixture
def speaker(db):
    with scopes_disabled():
        return User.objects.create_user(
            email='jane@speaker.org', password='speakerpwd1!', fullname='Jane Speaker', locale='en'
        )


@pytest.fixture
def other_speaker(db):
    with scopes_disabled():
        return User.objects.create_user(
            email='sam@speaker.org', password='speakerpwd1!', fullname='Sam Cospeaker', locale='en'
        )


@pytest.fixture
def confirmed_submission(event, speaker):
    with scope(event=event):
        submission_type = SubmissionType.objects.create(event=event, name='Talk', default_duration=30)
        submission = Submission.objects.create(
            title='Welcome',
            event=event,
            submission_type=submission_type,
            abstract='Abstract',
            content_locale='en',
        )
        submission.speakers.add(speaker)
        submission.accept()
        submission.confirm()
        return submission


@pytest.fixture
def published_slot(event, confirmed_submission):
    with scope(event=event):
        room = Room.objects.create(event=event, name='Main Hall', position=1)
        slot = event.wip_schedule.talks.get(submission=confirmed_submission)
        slot.start = event.datetime_from + dt.timedelta(hours=2)
        slot.end = slot.start + dt.timedelta(minutes=30)
        slot.room = room
        slot.is_visible = True
        slot.save()
        event.release_schedule('v1')
        return event.current_schedule.talks.get(submission=confirmed_submission)


@pytest.fixture
def speaker_client(client, speaker):
    client.force_login(speaker)
    return client


def mails_to(address):
    return [message for message in djmail.outbox if address in message.to]


@pytest.mark.django_db
def test_edit_page_shows_withdraw_section_for_confirmed_session(speaker_client, confirmed_submission):
    response = speaker_client.get(confirmed_submission.urls.user_base)

    assert response.status_code == 200
    content = response.content.decode()
    assert 'Withdraw from this session' in content
    assert 'If you can no longer give this session, you can withdraw here.' in content
    assert str(confirmed_submission.urls.withdraw) in content


@pytest.mark.django_db
def test_confirmation_page_names_remaining_speakers(speaker_client, confirmed_submission, other_speaker):
    with scope(event=confirmed_submission.event):
        confirmed_submission.speakers.add(other_speaker)

    response = speaker_client.get(confirmed_submission.urls.withdraw)

    assert response.status_code == 200
    content = response.content.decode()
    assert 'You will be removed from this session. It stays in the program with Sam Cospeaker.' in content
    # Like the submitted and accepted pages, there is no reason field.
    assert 'name="reason"' not in content


@pytest.mark.django_db
def test_confirmation_page_shows_unreleased_slot(speaker_client, event, confirmed_submission):
    with scope(event=event):
        room = Room.objects.create(event=event, name='Main Hall', position=1)
        slot = event.wip_schedule.talks.get(submission=confirmed_submission)
        slot.start = event.datetime_from + dt.timedelta(hours=2)
        slot.end = slot.start + dt.timedelta(minutes=30)
        slot.room = room
        slot.save()

    response = speaker_client.get(confirmed_submission.urls.withdraw)

    assert response.status_code == 200
    content = response.content.decode()
    # Only the confirmation block renders this label; the page header does not.
    assert 'Schedule slot' in content
    assert 'Main Hall' in content
    # The public schedule keeps the session until the next release, so the
    # page does not promise that it disappears from the program.
    assert 'Do you really want to withdraw from this session? The organizers will be informed.' in content
    assert 'removed from the program' not in content


@pytest.mark.django_db
def test_released_slot_without_room_wins_over_moved_wip_slot(
    speaker_client, event, confirmed_submission, published_slot
):
    with scope(event=event):
        published_slot.room = None
        published_slot.save()
        # Moved in the draft schedule after the release, not released yet.
        wip_slot = event.wip_schedule.talks.get(submission=confirmed_submission)
        wip_slot.start = published_slot.start + dt.timedelta(hours=3)
        wip_slot.end = wip_slot.start + dt.timedelta(minutes=30)
        wip_slot.save()
        with override(event.locale):
            released_text = format_slot(published_slot)
            wip_text = format_slot(wip_slot)
    assert released_text != wip_text
    djmail.outbox = []

    page = speaker_client.get(confirmed_submission.urls.withdraw)
    assert page.status_code == 200
    assert 'None' not in page.content.decode()
    response = speaker_client.post(confirmed_submission.urls.withdraw)

    assert response.status_code == 302
    with scope(event=event):
        confirmed_submission.refresh_from_db()
        assert confirmed_submission.state == SubmissionStates.WITHDRAWN
    orga_mails = mails_to(event.email)
    assert len(orga_mails) == 1
    body = orga_mails[0].body
    # The released time is reported, without a room, not the draft's time.
    assert f'Schedule slot: {released_text}' in body
    assert wip_text not in body
    assert 'Main Hall' not in body
    assert 'This session is in the published schedule.' in body


@pytest.mark.django_db
def test_withdrawal_with_longest_title_keeps_subjects_in_limit(speaker_client, event, confirmed_submission):
    with scope(event=event):
        confirmed_submission.title = 'T' * Submission._meta.get_field('title').max_length
        confirmed_submission.save()

    response = speaker_client.post(confirmed_submission.urls.withdraw)

    assert response.status_code == 302
    with scope(event=event):
        confirmed_submission.refresh_from_db()
        assert confirmed_submission.state == SubmissionStates.WITHDRAWN
        subjects = list(withdrawal_mails(confirmed_submission).values_list('subject', flat=True))
    assert len(subjects) == 2
    max_length = QueuedMail._meta.get_field('subject').max_length
    assert all(len(subject) <= max_length and subject.endswith('…') for subject in subjects)


def withdrawal_mails(submission):
    return QueuedMail.objects.filter(submissions=submission, subject__contains='withdrew')


@pytest.mark.django_db
def test_withdrawal_emails_are_recorded_in_outbox(speaker_client, event, speaker, confirmed_submission):
    response = speaker_client.post(confirmed_submission.urls.withdraw)

    assert response.status_code == 302
    with scope(event=event):
        mails = withdrawal_mails(confirmed_submission)
        assert mails.count() == 2
        assert all(mail.sent for mail in mails)
        assert mails.get(to=event.email)
        # The speaker's copy is linked to their account, so it is listed
        # under their emails and in the organisers' speaker view.
        speaker_mail = speaker.mails.get(pk__in=mails.values('pk'))
        assert not speaker_mail.to
    assert len(mails_to(speaker.email)) == 1


@pytest.mark.django_db
def test_failed_dispatch_leaves_emails_in_outbox(speaker_client, event, confirmed_submission, monkeypatch):
    def broker_down(*args, **kwargs):
        raise BrokerOperationalError('broker unavailable')

    monkeypatch.setattr(mail_send_task, 'apply_async', broker_down)

    response = speaker_client.post(confirmed_submission.urls.withdraw)

    assert response.status_code == 302
    with scope(event=event):
        confirmed_submission.refresh_from_db()
        assert confirmed_submission.state == SubmissionStates.WITHDRAWN
        mails = withdrawal_mails(confirmed_submission)
        assert mails.count() == 2
        assert not any(mail.sent for mail in mails)


@pytest.mark.django_db
def test_speaker_is_not_told_organizers_were_informed_without_address(
    speaker_client, event, speaker, confirmed_submission
):
    event.email = ''
    event.save()
    djmail.outbox = []

    response = speaker_client.post(confirmed_submission.urls.withdraw)

    assert response.status_code == 302
    speaker_mails = mails_to(speaker.email)
    assert len(speaker_mails) == 1
    assert 'The organizers have been informed.' not in speaker_mails[0].body


@pytest.mark.django_db
def test_single_speaker_withdraws_confirmed_published_session(
    speaker_client, event, speaker, confirmed_submission, published_slot
):
    djmail.outbox = []

    response = speaker_client.post(confirmed_submission.urls.withdraw)

    assert response.status_code == 302
    assert response['Location'] == reverse(
        'cfp:event.user.submissions', kwargs={'organizer': event.organizer.slug, 'event': event.slug}
    )
    with scope(event=event):
        confirmed_submission.refresh_from_db()
        assert confirmed_submission.state == SubmissionStates.WITHDRAWN
        # The published schedule stays as it is until the organizers release a new version.
        assert event.current_schedule.talks.filter(submission=confirmed_submission).exists()
        orga_url = confirmed_submission.orga_urls.edit.full()

    orga_mails = mails_to(event.email)
    assert len(orga_mails) == 1
    body = orga_mails[0].body
    assert 'Welcome' in body
    assert 'Jane Speaker' in body
    assert 'Main Hall' in body
    assert orga_url in body
    assert 'Release a new schedule version to bring the public schedule up to date.' in body
    assert 'Remaining speakers' not in body

    speaker_mails = mails_to(speaker.email)
    assert len(speaker_mails) == 1
    assert 'you have withdrawn your session “Welcome”' in speaker_mails[0].body
    assert 'The organizers have been informed.' in speaker_mails[0].body


@pytest.mark.django_db
def test_organizer_email_uses_event_language_for_slot(event, speaker, confirmed_submission, published_slot):
    with scope(event=event):
        published_slot.room.name = LazyI18nString({'en': 'Main Hall', 'de': 'Großer Saal'})
        published_slot.room.save()
        slots, is_published = get_withdrawal_slots(confirmed_submission)
        # The speaker's request runs in German, the event language is English.
        with override('de'):
            mails = queue_confirmed_withdrawal_mails(
                submission=confirmed_submission,
                user=speaker,
                remaining_speakers=[],
                slots=slots,
                is_published=is_published,
            )
        orga_text = next(mail.text for mail in mails if mail.to == event.email)

    assert event.locale == 'en'
    assert 'Main Hall' in orga_text
    assert 'Großer Saal' not in orga_text


@pytest.mark.django_db
def test_speaker_email_uses_a_language_of_the_event(event, speaker, confirmed_submission):
    speaker.locale = 'fr'
    speaker.save()
    with scope(event=event):
        mails = queue_confirmed_withdrawal_mails(
            submission=confirmed_submission,
            user=speaker,
            remaining_speakers=[],
            slots=[],
            is_published=False,
        )
        speaker_mail = speaker.mails.get(pk__in=[mail.pk for mail in mails])

    assert 'fr' not in event.locales
    assert speaker_mail.locale == 'en'


@pytest.mark.django_db
def test_organizer_email_html_keeps_fields_apart(speaker_client, event, confirmed_submission):
    response = speaker_client.post(confirmed_submission.urls.withdraw)

    assert response.status_code == 302
    with scope(event=event):
        orga_mail = withdrawal_mails(confirmed_submission).get(to=event.email)
        html = orga_mail.make_html()
    # Each field is its own list item instead of one run-on paragraph.
    assert html.count('<li>') >= 3


@pytest.mark.django_db
def test_one_of_two_speakers_withdraws_from_confirmed_session(
    speaker_client, event, speaker, other_speaker, confirmed_submission
):
    with scope(event=event):
        confirmed_submission.speakers.add(other_speaker)
    djmail.outbox = []

    response = speaker_client.post(confirmed_submission.urls.withdraw)

    # Talk pages are unpublished and the speaker has no other session or
    # profile here, so the event's speaker area is closed to them now.
    assert response.status_code == 302
    assert response['Location'] == reverse('eventyay_common:dashboard')
    with scope(event=event):
        confirmed_submission.refresh_from_db()
        assert confirmed_submission.state == SubmissionStates.CONFIRMED
        assert list(confirmed_submission.speakers.all()) == [other_speaker]

    orga_mails = mails_to(event.email)
    assert len(orga_mails) == 1
    body = orga_mails[0].body
    assert 'Remaining speakers: Sam Cospeaker' in body
    # Not scheduled, so no slot and no request to release a new schedule.
    assert 'Schedule slot' not in body
    assert 'published schedule' not in body

    speaker_mails = mails_to(speaker.email)
    assert len(speaker_mails) == 1
    assert 'The session stays in the program with Sam Cospeaker.' in speaker_mails[0].body
    assert not mails_to(other_speaker.email)


@pytest.mark.django_db
def test_withdrawing_accepted_session_keeps_existing_behaviour(speaker_client, event, speaker):
    with scope(event=event):
        submission_type = SubmissionType.objects.create(event=event, name='Talk')
        submission = Submission.objects.create(
            title='Accepted talk',
            event=event,
            submission_type=submission_type,
            abstract='Abstract',
            content_locale='en',
        )
        submission.speakers.add(speaker)
        submission.accept()
    djmail.outbox = []

    response = speaker_client.post(submission.urls.withdraw)

    assert response.status_code == 302
    with scope(event=event):
        submission.refresh_from_db()
        assert submission.state == SubmissionStates.WITHDRAWN
    assert not mails_to(speaker.email)
