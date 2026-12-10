import pytest
from django.contrib.auth import get_user_model
from django_scopes import scope, scopes_disabled

from eventyay.base.models import Submission, SubmissionStates, Team


User = get_user_model()

LIMIT_TEXT = 'the maximum for this event'


@pytest.fixture(autouse=True)
def talks_published(event):
    event.talks_published = True
    event.save(update_fields=['talks_published'])


@pytest.fixture
def speaker(db):
    return User.objects.create_user(
        email='speaker@example.com', password='speakerpass123', fullname='Sam Speaker', locale='en'
    )


@pytest.fixture
def other_speaker(db):
    return User.objects.create_user(email='other@example.com', password='otherpass123', fullname='Olu Other')


@pytest.fixture
def orga_user(db, event):
    user = User.objects.create_user(email='orga@example.com', password='orgapass123', fullname='Orga User')
    with scopes_disabled():
        team = Team.objects.create(
            organizer=event.organizer,
            name='Programme',
            all_events=True,
            can_change_event_settings=True,
            can_change_submissions=True,
        )
        team.members.add(user)
    return user


def set_limit(event, limit):
    event.cfp.settings['max_proposals_per_speaker'] = limit
    event.cfp.save(update_fields=['settings'])


def create_proposal(event, user, state=SubmissionStates.SUBMITTED, orga=None, title='A proposal'):
    """Create a proposal the way the CfP (or, with ``orga``, the organizer area) does."""
    with scope(event=event):
        submission = Submission.all_objects.create(
            title=title,
            event=event,
            submission_type=event.cfp.default_type,
            content_locale='en',
            state=state,
        )
        submission.speakers.add(user)
        if orga:
            submission.log_action('eventyay.submission.create', person=orga, orga=True)
        elif state != SubmissionStates.DRAFT:
            submission.log_action('eventyay.submission.create', person=user)
    return submission


def start_wizard(client, event):
    return client.get(event.cfp.urls.submit, follow=True)


def fill_info_step(client, event, response):
    url = response.redirect_chain[-1][0]
    assert '/info/' in url
    response = client.post(
        url,
        data={
            'title': 'One more talk',
            'content_locale': 'en',
            'abstract': 'Abstract',
            'description': 'Description',
            'notes': '',
            'slot_count': 1,
            'submission_type': event.cfp.default_type.pk,
        },
        follow=True,
    )
    return response, response.redirect_chain[-1][0]


def own_count(event, user):
    return event.cfp.count_own_proposals(user)


@pytest.mark.django_db
def test_no_limit_by_default(client, event, speaker):
    for i in range(5):
        create_proposal(event, speaker, title=f'Talk {i}')
    assert event.cfp.max_proposals_per_speaker is None
    assert not event.cfp.proposal_limit_reached(speaker)

    client.force_login(speaker)
    response = start_wizard(client, event)

    assert '/info/' in response.redirect_chain[-1][0]
    assert 'id="id_title"' in response.content.decode()
    assert LIMIT_TEXT not in response.content.decode()
    assert 'You can submit up to' not in client.get(event.cfp.urls.public).content.decode()


@pytest.mark.django_db
def test_cfp_page_mentions_limit(client, event):
    set_limit(event, 3)

    response = client.get(event.cfp.urls.public)

    assert 'You can submit up to 3 proposals.' in response.content.decode()


@pytest.mark.django_db
def test_limit_reached_blocks_start(client, event, speaker):
    set_limit(event, 2)
    create_proposal(event, speaker, title='Talk 1')
    create_proposal(event, speaker, state=SubmissionStates.ACCEPTED, title='Talk 2')

    client.force_login(speaker)
    response = start_wizard(client, event)
    content = response.content.decode()

    assert response.status_code == 200
    assert 'id="id_title"' not in content
    assert 'You have already submitted 2 proposals, the maximum for this event.' in content
    assert event.urls.user_submissions in content


@pytest.mark.django_db
def test_message_when_limit_is_lowered_below_existing_proposals(client, event, speaker):
    for i in range(5):
        create_proposal(event, speaker, title=f'Talk {i}')
    set_limit(event, 3)

    client.force_login(speaker)
    content = start_wizard(client, event).content.decode()

    assert (
        'You have already submitted 5 proposals. The maximum for this event is 3. '
        'To submit a new one, withdraw proposals until you have fewer than 3.'
    ) in content
    assert 'withdraw one of your existing proposals' not in content


@pytest.mark.django_db
@pytest.mark.parametrize('state', [SubmissionStates.REJECTED, SubmissionStates.CONFIRMED, SubmissionStates.CANCELED])
def test_message_when_proposals_cannot_be_withdrawn(client, event, speaker, state):
    set_limit(event, 1)
    create_proposal(event, speaker, state=state)

    client.force_login(speaker)
    content = start_wizard(client, event).content.decode()

    assert (
        'You have already submitted 1 proposal, the maximum for this event. '
        'To submit a new one, please contact the organizers.'
    ) in content
    assert 'withdraw' not in content.lower()


@pytest.mark.django_db
def test_message_when_too_few_proposals_can_be_withdrawn(client, event, speaker):
    create_proposal(event, speaker, title='Talk 1')
    create_proposal(event, speaker, state=SubmissionStates.REJECTED, title='Talk 2')
    create_proposal(event, speaker, state=SubmissionStates.REJECTED, title='Talk 3')
    set_limit(event, 2)

    client.force_login(speaker)
    content = start_wizard(client, event).content.decode()

    assert (
        'You have already submitted 3 proposals. The maximum for this event is 2. '
        'To submit a new one, please contact the organizers.'
    ) in content


@pytest.mark.django_db
@pytest.mark.parametrize('account_name', ['Sam Speaker', ''])
def test_logged_in_speaker_can_submit_with_event_name(client, event, speaker, account_name):
    speaker.fullname = account_name
    speaker.save(update_fields=['fullname'])
    client.force_login(speaker)
    _, url = fill_info_step(client, event, start_wizard(client, event))
    assert '/profile/' in url

    event_name = 'Name at this event'
    response = client.post(url, data={'fullname': event_name, 'biography': 'Bio'})

    assert response.status_code == 302
    assert response.url == event.urls.user_submissions
    with scope(event=event):
        assert event.submissions.filter(title='One more talk', speakers=speaker).exists()
        assert speaker.profiles.get(event=event).display_name == event_name
    speaker.refresh_from_db()
    assert speaker.fullname == (account_name or event_name)


@pytest.mark.django_db
def test_limit_checked_again_at_final_submit(client, event, speaker):
    set_limit(event, 1)
    client.force_login(speaker)
    response, url = fill_info_step(client, event, start_wizard(client, event))
    assert '/profile/' in url

    # Meanwhile the speaker submits a proposal from another tab.
    create_proposal(event, speaker, title='From the other tab')
    response = client.post(url, data={'fullname': 'Sam Speaker', 'biography': 'Bio'}, follow=True)

    assert LIMIT_TEXT in response.content.decode()
    with scope(event=event):
        assert not Submission.all_objects.filter(event=event, title='One more talk').exists()
    assert own_count(event, speaker) == 1


@pytest.mark.django_db
def test_limit_checked_after_login_step(client, event, speaker):
    set_limit(event, 1)
    create_proposal(event, speaker)

    # An anonymous visitor can start; the limit applies once they log in.
    response, url = fill_info_step(client, event, start_wizard(client, event))
    assert '/user/' in url
    response = client.post(url, data={'login_email': speaker.email, 'login_password': 'speakerpass123'}, follow=True)
    url = response.redirect_chain[-1][0]
    assert '/profile/' in url
    response = client.post(url, data={'fullname': 'Sam Speaker', 'biography': 'Bio'}, follow=True)

    assert LIMIT_TEXT in response.content.decode()
    with scope(event=event):
        assert not Submission.all_objects.filter(event=event, title='One more talk').exists()


def submit_draft(client, event, draft):
    return client.post(
        draft.urls.user_base,
        data={
            'title': 'Draft',
            'content_locale': 'en',
            'abstract': 'Abstract',
            'description': 'Description',
            'slot_count': 1,
            'submission_type': event.cfp.default_type.pk,
            'resource-TOTAL_FORMS': 0,
            'resource-INITIAL_FORMS': 0,
            'action': 'dedraft',
        },
        follow=True,
    )


@pytest.mark.django_db
def test_submitting_a_draft_below_the_limit(client, event, speaker):
    set_limit(event, 2)
    create_proposal(event, speaker)
    draft = create_proposal(event, speaker, state=SubmissionStates.DRAFT, title='Draft')

    client.force_login(speaker)
    submit_draft(client, event, draft)

    draft.refresh_from_db()
    assert draft.state == SubmissionStates.SUBMITTED
    assert own_count(event, speaker) == 2


@pytest.mark.django_db
def test_submitting_a_draft_is_blocked_at_the_limit(client, event, speaker):
    set_limit(event, 1)
    create_proposal(event, speaker)
    draft = create_proposal(event, speaker, state=SubmissionStates.DRAFT, title='Draft')

    client.force_login(speaker)
    response = submit_draft(client, event, draft)

    assert 'You have already submitted 1 proposal, the maximum for this event.' in response.content.decode()
    draft.refresh_from_db()
    assert draft.state == SubmissionStates.DRAFT


@pytest.mark.django_db
def test_withdrawn_drafts_and_deleted_do_not_count(client, event, speaker):
    set_limit(event, 1)
    proposal = create_proposal(event, speaker)
    create_proposal(event, speaker, state=SubmissionStates.DRAFT, title='Draft')
    create_proposal(event, speaker, state=SubmissionStates.DELETED, title='Deleted')
    assert event.cfp.proposal_limit_reached(speaker)

    with scope(event=event):
        proposal.withdraw(person=speaker)

    assert own_count(event, speaker) == 0
    client.force_login(speaker)
    assert '/info/' in start_wizard(client, event).redirect_chain[-1][0]


@pytest.mark.django_db
def test_co_speaker_proposals_do_not_count(client, event, speaker, other_speaker):
    set_limit(event, 1)
    proposal = create_proposal(event, other_speaker)
    with scope(event=event):
        proposal.speakers.add(speaker)

    assert own_count(event, speaker) == 0
    assert own_count(event, other_speaker) == 1
    client.force_login(speaker)
    assert '/info/' in start_wizard(client, event).redirect_chain[-1][0]


@pytest.mark.django_db
def test_organizer_can_create_proposals_beyond_the_limit(client, event, speaker, orga_user):
    set_limit(event, 1)
    create_proposal(event, speaker)

    client.force_login(orga_user)
    response = client.post(
        event.orga_urls.new_submission,
        data={
            'title': 'Organizer proposal',
            'abstract': 'Abstract',
            'description': 'Description',
            'content_locale': 'en',
            'slot_count': 1,
            'submission_type': event.cfp.default_type.pk,
            'state': 'submitted',
            'add_new_speaker': 'on',
            'speaker-email': speaker.email,
            'speaker-name': speaker.fullname,
            'speaker-locale': 'en',
            'speaker-biography': 'Bio',
        },
        follow=True,
    )

    assert response.status_code == 200
    with scope(event=event):
        created = Submission.objects.get(event=event, title='Organizer proposal')
        assert speaker in created.speakers.all()
    # The organizer's proposal does not use up one of the speaker's places.
    assert own_count(event, speaker) == 1


@pytest.mark.django_db
def test_organizer_can_set_the_limit(client, event, orga_user):
    client.force_login(orga_user)
    url = str(event.cfp.urls.text).rstrip('/') + '/'
    response = client.get(url)
    assert 'Maximum proposals per speaker' in response.content.decode()

    data = {
        'headline_0': 'CfP',
        'text_0': 'Send us your talks',
        'deadline': '',
        'show_deadline': 'on',
        'settings-max_proposals_per_speaker': '3',
    }
    client.post(url, data=data, follow=True)
    event.cfp.refresh_from_db()
    assert event.cfp.max_proposals_per_speaker == 3

    data['settings-max_proposals_per_speaker'] = ''
    client.post(url, data=data, follow=True)
    event.cfp.refresh_from_db()
    assert event.cfp.max_proposals_per_speaker is None


@pytest.mark.django_db
def test_proposals_logged_with_legacy_action_names_count(event, speaker):
    set_limit(event, 2)
    for action in ('pretalx.submission.create', 'pretalx.submission.make_submitted'):
        with scope(event=event):
            submission = Submission.all_objects.create(
                title=action,
                event=event,
                submission_type=event.cfp.default_type,
                content_locale='en',
                state=SubmissionStates.SUBMITTED,
            )
            submission.speakers.add(speaker)
            submission.log_action(action, person=speaker)

    assert own_count(event, speaker) == 2
    assert event.cfp.proposal_limit_reached(speaker)
