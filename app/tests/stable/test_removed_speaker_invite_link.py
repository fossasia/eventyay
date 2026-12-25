import pytest
from allauth.account.models import EmailAddress, EmailConfirmationHMAC
from django.core import mail as djmail
from django.test import Client
from django.urls import reverse
from django_scopes import scope

from eventyay.base.models import (
    SpeakerInvitationStates,
    Submission,
    SubmissionStates,
    SubmissionType,
    TalkSlot,
    Team,
    User,
)
from eventyay.base.services import talkimport
from eventyay.orga.views.submission import SubmissionStateChange


def _create_confirmed_user(email):
    person = User.objects.create_user(email=email, password='test-pass-123')
    EmailAddress.objects.create(user=person, email=email, verified=True, primary=True)
    return person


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
        co_speaker = _create_confirmed_user('co@example.org')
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
    pending = _create_confirmed_user('pending@example.org')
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


def _with_token(link, token, current_token):
    assert current_token in link
    return link.replace(current_token, token)


@pytest.mark.django_db
def test_unconfirmed_account_with_an_invited_email_cannot_join_with_wrong_token(event, user, confirmed_session):
    """Anyone can sign up with an invited email and log in without confirming it,
    so the email alone must not replace the token."""
    submission, _co_speaker, old_link = confirmed_session
    with scope(event=event):
        submission.send_invite(to='victim@example.org', _from=user)
    garbage_link = _with_token(old_link, 'notarealtoken', submission.invitation_token)
    password = 'unique-password-776!'
    client = Client()
    client.post(
        reverse('account_signup'),
        {'email': 'victim@example.org', 'password1': password, 'password2': password},
        secure=True,
    )
    impostor = User.objects.get(email='victim@example.org')
    address = EmailAddress.objects.get(user=impostor)
    assert not address.verified
    client.post(reverse('auth.login'), {'email': 'victim@example.org', 'password': password}, secure=True)
    assert int(client.session['_auth_user_id']) == impostor.pk

    response = client.post(garbage_link, secure=True, follow=True)

    assert CONFIRM_EMAIL in _messages(response)
    assert not _is_speaker(event, submission, impostor)

    # Confirming the email proves the invitation is theirs.
    client.post(reverse('account_confirm_email', args=[EmailConfirmationHMAC(address).key]), secure=True)
    client.force_login(impostor)
    client.post(garbage_link, secure=True)
    assert _is_speaker(event, submission, impostor)


@pytest.mark.django_db
def test_unconfirmed_invitee_needs_the_current_link_after_a_removal(client, event, user, confirmed_session):
    submission, co_speaker, old_link = confirmed_session
    pending = User.objects.create_user(email='pending@example.org', password='pending-pass-123')
    with scope(event=event):
        submission.send_invite(to=pending.email, _from=user)
        submission.remove_speaker(co_speaker)
        submission.refresh_from_db()

    _accept(client, pending, old_link)
    assert not _is_speaker(event, submission, pending)

    _accept(client, pending, submission.urls.accept_invitation)
    assert _is_speaker(event, submission, pending)


@pytest.mark.django_db
def test_confirming_another_address_does_not_count(client, event, user, confirmed_session):
    submission, co_speaker, old_link = confirmed_session
    pending = User.objects.create_user(email='pending@example.org', password='pending-pass-123')
    EmailAddress.objects.create(user=pending, email=pending.email, verified=False, primary=True)
    EmailAddress.objects.create(user=pending, email='other@example.org', verified=True)
    with scope(event=event):
        submission.send_invite(to=pending.email, _from=user)
        submission.remove_speaker(co_speaker)

    _accept(client, pending, old_link)

    assert not _is_speaker(event, submission, pending)


@pytest.mark.django_db
def test_stranger_cannot_join_with_wrong_token(client, event, confirmed_session):
    submission, _co_speaker, old_link = confirmed_session
    stranger = User.objects.create_user(email='stranger@example.org', password='stranger-pass-123')
    garbage_link = _with_token(old_link, 'notarealtoken', submission.invitation_token)

    _accept(client, stranger, garbage_link)

    assert not _is_speaker(event, submission, stranger)


@pytest.mark.django_db
def test_removing_someone_who_is_not_a_speaker_keeps_the_link(event, user, confirmed_session):
    submission, _co_speaker, _old_link = confirmed_session
    outsider = User.objects.create_user(email='outsider@example.org', password='outsider-pass-123')
    token = submission.invitation_token
    with scope(event=event):
        submission.remove_speaker(outsider)
        submission.refresh_from_db()
    assert submission.invitation_token == token


@pytest.mark.django_db
def test_setting_pending_state_from_stale_copy_keeps_new_link(event, confirmed_session):
    """The organiser's state-change form loads the proposal at the start of the
    request. If a speaker is removed meanwhile, saving the pending state must
    not bring the old invite link back."""

    submission, co_speaker, _old_link = confirmed_session
    old_token = submission.invitation_token
    with scope(event=event):
        stale = Submission.all_objects.get(pk=submission.pk)
        submission.remove_speaker(co_speaker)
        view = SubmissionStateChange()
        view.object = stale
        view.__dict__['_target'] = SubmissionStates.REJECTED
        view.do(pending=True)
        submission.refresh_from_db()

    assert submission.pending_state == SubmissionStates.REJECTED
    assert submission.invitation_token != old_token


@pytest.mark.django_db
def test_clearing_pending_state_from_stale_copy_keeps_new_link(client, event, confirmed_session):
    """Applying pending changes loads every proposal first. If a speaker is
    removed before their proposal's pending state (already equal to its state)
    is cleared, clearing it must not bring the old invite link back."""
    submission, co_speaker, old_link = confirmed_session
    old_token = submission.invitation_token
    with scope(event=event):
        Submission.all_objects.filter(pk=submission.pk).update(pending_state=SubmissionStates.CONFIRMED)
        stale = Submission.all_objects.get(pk=submission.pk)
        submission.remove_speaker(co_speaker)
        stale.apply_pending_state()
        submission.refresh_from_db()

    assert submission.pending_state is None
    assert submission.invitation_token != old_token
    _accept(client, co_speaker, old_link)
    assert not _is_speaker(event, submission, co_speaker)


@pytest.mark.django_db
def test_plain_save_of_stale_copy_keeps_new_link_and_other_edits(client, event, confirmed_session):
    """Any code that loads a proposal, then saves it after a speaker was removed,
    keeps its own edits but must not bring the old invite link back."""
    submission, co_speaker, old_link = confirmed_session
    old_token = submission.invitation_token
    with scope(event=event):
        stale = Submission.all_objects.get(pk=submission.pk)
        submission.remove_speaker(co_speaker)
        stale.title = 'Edited title'
        stale.save()
        submission.refresh_from_db()

    assert submission.title == 'Edited title'
    assert submission.invitation_token != old_token
    _accept(client, co_speaker, old_link)
    assert not _is_speaker(event, submission, co_speaker)


@pytest.mark.django_db
def test_setting_a_new_link_on_purpose_is_still_saved(event, confirmed_session):
    submission, _co_speaker, _old_link = confirmed_session
    with scope(event=event):
        copy = Submission.all_objects.get(pk=submission.pk)
        copy.invitation_token = 'CHOSENTOKEN'
        copy.save()
        submission.refresh_from_db()
    assert submission.invitation_token == 'CHOSENTOKEN'


@pytest.mark.django_db
@pytest.mark.parametrize('step', ['save other fields', 'reload other fields'])
def test_new_link_set_in_code_survives_a_partial_save_or_reload(event, confirmed_session, step):
    submission, _co_speaker, _old_link = confirmed_session
    with scope(event=event):
        copy = Submission.all_objects.get(pk=submission.pk)
        copy.invitation_token = 'CHOSENTOKEN'
        if step == 'save other fields':
            copy.save(update_fields=['title'])
        else:
            copy.refresh_from_db(fields=['title'])
        copy.save()
        submission.refresh_from_db()
    assert submission.invitation_token == 'CHOSENTOKEN'


@pytest.mark.django_db
def test_saving_after_a_removal_does_not_undo_a_later_removal(event, user, confirmed_session):
    submission, co_speaker, _old_link = confirmed_session
    with scope(event=event):
        first = Submission.all_objects.get(pk=submission.pk)
        first.remove_speaker(co_speaker)
        second = Submission.all_objects.get(pk=submission.pk)
        second.remove_speaker(user)
        newest_token = Submission.all_objects.get(pk=submission.pk).invitation_token
        first.title = 'Edited after removal'
        first.save()
        submission.refresh_from_db()
    assert submission.title == 'Edited after removal'
    assert submission.invitation_token == newest_token


@pytest.mark.django_db
def test_session_import_of_existing_proposal_keeps_new_link(client, event, user, confirmed_session, monkeypatch):
    """The session import loads an existing proposal, applies the CSV values and
    saves it. A speaker removed in between must not get the old link back."""

    submission, co_speaker, old_link = confirmed_session
    old_token = submission.invitation_token
    real_apply = talkimport._apply_submission_fields

    def apply_then_remove(target, **fields):
        with scope(event=event):
            Submission.all_objects.get(pk=target.pk).remove_speaker(co_speaker)
        return real_apply(target, **fields)

    monkeypatch.setattr(talkimport, '_apply_submission_fields', apply_then_remove)
    with scope(event=event):
        created = talkimport._import_submission_row(
            event,
            {'title': 'csv:title', 'abstract': 'csv:abstract'},
            {'title': submission.title, 'abstract': 'Imported abstract'},
            user,
        )
        submission.refresh_from_db()

    assert created is False
    assert submission.abstract == 'Imported abstract'
    assert submission.invitation_token != old_token
    _accept(client, co_speaker, old_link)
    assert not _is_speaker(event, submission, co_speaker)


@pytest.mark.django_db
def test_pending_accept_from_stale_copy_uses_current_slot_count(event, user):
    """Marking a pending acceptance creates talk slots from the slot count. If
    the count was changed after the page loaded the proposal, use the new one."""

    with scope(event=event):
        stype = SubmissionType.objects.create(event=event, name='Talk')
        submission = Submission.objects.create(
            title='Multi slot',
            event=event,
            submission_type=stype,
            state=SubmissionStates.SUBMITTED,
            content_locale='en',
        )
        submission.speakers.add(user)
        stale = Submission.all_objects.get(pk=submission.pk)
        Submission.all_objects.filter(pk=submission.pk).update(slot_count=2)
        view = SubmissionStateChange()
        view.object = stale
        view.__dict__['_target'] = SubmissionStates.ACCEPTED
        view.do(pending=True)
        submission.refresh_from_db()
        slots = TalkSlot.objects.filter(submission=submission, schedule=event.wip_schedule).count()

    assert submission.pending_state == SubmissionStates.ACCEPTED
    assert submission.slot_count == 2
    assert slots == 2


# End-to-end: the same flows driven only through the real organiser and speaker views.

INVALID_LINK = 'This invitation link is invalid or has expired.'
CONFIRM_EMAIL = (
    'This invitation link is invalid or has expired. If you were invited by email, '
    'please confirm your email address in your account settings, then open the link again.'
)


@pytest.fixture
def orga_user(db, organizer):

    orga = User.objects.create_user(email='orga@example.org', password='orga-pass-123')
    team = Team.objects.create(organizer=organizer, name='Programme', all_events=True, can_change_submissions=True)
    team.members.add(orga)
    return orga


@pytest.mark.django_db
def test_bulk_pending_decision_on_review_page_keeps_new_link(event, user, orga_user, monkeypatch):
    """The review page loads each proposal, checks permission, then saves its
    pending state. A speaker removed in between must not get the old link back."""
    with scope(event=event):
        stype = SubmissionType.objects.create(event=event, name='Talk')
        submission = Submission.objects.create(
            title='Under review',
            event=event,
            submission_type=stype,
            state=SubmissionStates.SUBMITTED,
            content_locale='en',
        )
        submission.speakers.add(user)
        co_speaker = User.objects.create_user(email='co2@example.org', password='co-pass-123')
        submission.send_invite(to=co_speaker.email, _from=user).accept(user=co_speaker)
        submission.speakers.add(co_speaker)
        old_link = submission.urls.accept_invitation
        old_token = submission.invitation_token
        review_url = event.orga_urls.reviews

    real_has_perm = User.has_perm
    removed = []

    def has_perm_then_remove(self, perm, obj=None):
        if isinstance(obj, Submission) and perm == 'base.accept_submission' and not removed:
            removed.append(True)
            with scope(event=event):
                Submission.all_objects.get(pk=obj.pk).remove_speaker(co_speaker)
        return real_has_perm(self, perm, obj)

    monkeypatch.setattr(User, 'has_perm', has_perm_then_remove)
    response = _client_for(orga_user).post(review_url, {f's-{submission.code}': 'accept', 'pending': 'on'})
    monkeypatch.setattr(User, 'has_perm', real_has_perm)

    assert response.status_code == 200
    assert removed
    with scope(event=event):
        submission.refresh_from_db()
    assert submission.pending_state == SubmissionStates.ACCEPTED
    assert submission.invitation_token != old_token
    _accept(_client_for(co_speaker), co_speaker, old_link)
    assert not _is_speaker(event, submission, co_speaker)


def _client_for(person):

    client = Client()
    client.force_login(person)
    return client


def _messages(response):
    return [str(m) for m in response.context['messages']] if response.context else []


def _invite_through_speaker_ui(client, submission, email):
    djmail.outbox = []
    response = client.post(submission.urls.invite, {'speaker': email})
    assert response.status_code == 302
    assert len(djmail.outbox) == 1
    assert djmail.outbox[0].to == [email]
    return djmail.outbox[0].body


def _remove_through_orga_ui(orga_client, submission, speaker):
    page = orga_client.get(submission.orga_urls.speakers)
    assert page.status_code == 200
    html = page.content.decode()
    assert f'action="{submission.orga_urls.delete_speaker}"' in html
    assert f'name="id" value="{speaker.id}"' in html

    response = orga_client.post(submission.orga_urls.delete_speaker, {'id': speaker.id}, follow=True)
    assert response.redirect_chain[0] == (submission.orga_urls.speakers, 302)
    assert 'The speaker has been removed from the proposal.' in _messages(response)


@pytest.mark.django_db
def test_organiser_removal_through_ui_end_to_end(event, user, orga_user, confirmed_session):
    """Organiser removes a co-speaker in the orga UI; the old invite link then
    refuses the removed speaker, still works for someone invited before the
    removal, and works again for the removed speaker once re-invited."""
    submission, co_speaker, old_link = confirmed_session
    lead = _client_for(user)
    pending = _create_confirmed_user('pending@example.org')
    invite_mail = _invite_through_speaker_ui(lead, submission, pending.email)
    assert old_link in invite_mail

    _remove_through_orga_ui(_client_for(orga_user), submission, co_speaker)
    assert not _is_speaker(event, submission, co_speaker)
    submission.refresh_from_db()
    assert submission.urls.accept_invitation != old_link

    # The removed speaker opens the old link and tries to accept: refused.
    removed = _client_for(co_speaker)
    response = removed.get(old_link, follow=True)
    assert response.redirect_chain, 'the old link must not show the removed speaker the accept page'
    assert response.redirect_chain[-1][0] == event.urls.user
    assert INVALID_LINK in _messages(response)
    response = removed.post(old_link, follow=True)
    assert INVALID_LINK in _messages(response)
    assert not _is_speaker(event, submission, co_speaker)

    # Someone invited before the removal accepts the link from their email.
    invitee = _client_for(pending)
    response = invitee.get(old_link)
    assert response.status_code == 200
    assert response.context['can_accept_invite']
    response = invitee.post(old_link)
    assert response.status_code == 302
    assert _is_speaker(event, submission, pending)
    with scope(event=event):
        assert submission.speaker_invitations.get(email=pending.email).status == SpeakerInvitationStates.ACCEPTED

    # The lead speaker invites the removed speaker again; the email carries the new link.
    reinvite_mail = _invite_through_speaker_ui(lead, submission, co_speaker.email)
    submission.refresh_from_db()
    new_link = submission.urls.accept_invitation
    assert new_link != old_link
    assert new_link in reinvite_mail
    response = removed.post(new_link)
    assert response.status_code == 302
    assert _is_speaker(event, submission, co_speaker)


@pytest.mark.django_db
def test_withdrawal_through_speaker_ui_end_to_end(event, user, confirmed_session):
    """A co-speaker withdraws from a confirmed session through the speaker UI;
    the session stays with the lead speaker and the old link refuses them."""
    submission, co_speaker, old_link = confirmed_session
    co = _client_for(co_speaker)
    assert co.get(submission.urls.withdraw).status_code == 200
    co.post(submission.urls.withdraw)

    assert not _is_speaker(event, submission, co_speaker)
    assert _is_speaker(event, submission, user)
    submission.refresh_from_db()
    assert submission.state == SubmissionStates.CONFIRMED
    assert submission.urls.accept_invitation != old_link

    response = co.post(old_link, follow=True)
    assert INVALID_LINK in _messages(response)
    assert not _is_speaker(event, submission, co_speaker)
