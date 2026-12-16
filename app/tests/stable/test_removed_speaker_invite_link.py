import pytest
from django.core import mail as djmail
from django_scopes import scope

from eventyay.base.models import SpeakerInvitationStates, Submission, SubmissionStates, SubmissionType
from eventyay.base.models import User


@pytest.fixture
def confirmed_session(db, event, user):
    """A confirmed session with two speakers: ``user`` (lead) and a co-speaker who joined by invitation."""
    with scope(event=event):
        stype = SubmissionType.objects.create(event=event, name='Talk')
        submission = Submission.objects.create(
            title='Two speaker session',
            event=event,
            submission_type=stype,
            state=SubmissionStates.CONFIRMED,
            content_locale='en',
        )
        submission.speakers.add(user)
        co_speaker = User.objects.create_user(email='co@example.org', password='co-pass-123')
        invitation = submission.send_invite(to=co_speaker.email, _from=user)
        invitation.accept(user=co_speaker)
        submission.speakers.add(co_speaker)
        old_link = submission.urls.accept_invitation
    return submission, co_speaker, old_link


def _accept(client, person, link):
    client.force_login(person)
    return client.post(link)


def _is_speaker(event, submission, person):
    with scope(event=event):
        return submission.speakers.filter(pk=person.pk).exists()


@pytest.mark.django_db
def test_organizer_removed_speaker_cannot_rejoin_with_old_link(client, event, confirmed_session):
    submission, co_speaker, old_link = confirmed_session
    with scope(event=event):
        submission.remove_speaker(co_speaker)

    _accept(client, co_speaker, old_link)

    assert not _is_speaker(event, submission, co_speaker)


@pytest.mark.django_db
def test_speaker_who_withdrew_from_confirmed_session_cannot_rejoin_with_old_link(
    client, event, user, confirmed_session
):
    submission, co_speaker, old_link = confirmed_session
    client.force_login(co_speaker)
    client.post(submission.urls.withdraw)
    assert not _is_speaker(event, submission, co_speaker)
    assert _is_speaker(event, submission, user)

    _accept(client, co_speaker, old_link)

    assert not _is_speaker(event, submission, co_speaker)


@pytest.mark.django_db
def test_pending_invitee_can_still_accept_old_link_after_another_speaker_is_removed(
    client, event, user, confirmed_session
):
    submission, co_speaker, old_link = confirmed_session
    pending = User.objects.create_user(email='pending@example.org', password='pending-pass-123')
    with scope(event=event):
        submission.send_invite(to=pending.email, _from=user)
        submission.remove_speaker(co_speaker)

    _accept(client, pending, old_link)

    assert _is_speaker(event, submission, pending)
    with scope(event=event):
        invitation = submission.speaker_invitations.get(email=pending.email)
    assert invitation.status == SpeakerInvitationStates.ACCEPTED


@pytest.mark.django_db
def test_removed_speaker_who_is_invited_again_can_accept(client, event, user, confirmed_session):
    submission, co_speaker, old_link = confirmed_session
    djmail.outbox = []
    with scope(event=event):
        submission.remove_speaker(co_speaker)
        submission.send_invite(to=co_speaker.email, _from=user)
        submission.refresh_from_db()
        new_link = submission.urls.accept_invitation
    assert len(djmail.outbox) == 1
    assert new_link in djmail.outbox[0].body

    _accept(client, co_speaker, old_link)
    assert _is_speaker(event, submission, co_speaker)


@pytest.mark.django_db
def test_current_invite_link_still_lets_new_co_speaker_join(client, event, confirmed_session):
    submission, co_speaker, _old_link = confirmed_session
    with scope(event=event):
        submission.remove_speaker(co_speaker)
        submission.refresh_from_db()
        current_link = submission.urls.accept_invitation
    newcomer = User.objects.create_user(email='newcomer@example.org', password='newcomer-pass-123')

    _accept(client, newcomer, current_link)

    assert _is_speaker(event, submission, newcomer)
