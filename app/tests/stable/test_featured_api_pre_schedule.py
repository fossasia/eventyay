import base64
import json

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.core.cache import cache
from django.core.files.base import ContentFile
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils.timezone import now
from django_scopes import scope
from rest_framework.request import Request
from rest_framework.test import APIRequestFactory, force_authenticate

from eventyay.api.serializers.legacy import (
    LegacySubmissionReviewerSerializer,
    LegacySubmitterOrgaSerializer,
    LegacySubmitterSerializer,
)
from eventyay.api.versions import LEGACY
from eventyay.base.models import (
    Event,
    Organizer,
    ReviewPhase,
    Room,
    SpeakerProfile,
    Submission,
    SubmissionStates,
    SubmissionType,
    TalkSlot,
    TeamAPIToken,
)


_PNG = base64.b64decode(
    'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=='
)


User = get_user_model()


@pytest.fixture
def pre_schedule_event(event):
    with scope(event=event):
        event.is_public = True
        event.talks_published = False
        event.feature_flags['show_schedule'] = False
        event.feature_flags['show_featured'] = 'until_schedule'
        event.feature_flags['show_featured_speakers'] = 'until_schedule'
        event.save()
    return event


@pytest.fixture
def featured_setup(pre_schedule_event):
    event = pre_schedule_event
    with scope(event=event):
        stype = SubmissionType.objects.create(event=event, name='Talk', default_duration=30)

        # Speaker 1: Featured, position 2, confirmed featured talk
        user1 = User.objects.create_user(
            email='alice@example.com',
            password='testpass123',
            fullname='Alice Speaker',
        )
        profile1 = SpeakerProfile.objects.create(
            event=event,
            user=user1,
            biography='Alice biography.',
            is_featured=True,
            position=2,
        )
        sub1 = Submission.objects.create(
            event=event,
            submission_type=stype,
            title='Featured Confirmed Talk 1',
            state=SubmissionStates.CONFIRMED,
            is_featured=True,
        )
        sub1.speakers.add(user1)

        # Speaker 2: Featured, position 1, confirmed featured talk
        user2 = User.objects.create_user(
            email='bob@example.com',
            password='testpass123',
            fullname='Bob Keynote',
        )
        profile2 = SpeakerProfile.objects.create(
            event=event,
            user=user2,
            biography='Bob biography.',
            is_featured=True,
            position=1,
        )
        sub2 = Submission.objects.create(
            event=event,
            submission_type=stype,
            title='Featured Confirmed Talk 2',
            state=SubmissionStates.ACCEPTED,
            is_featured=True,
        )
        sub2.speakers.add(user2)

        # Speaker 3: Not featured, confirmed talk NOT featured
        user3 = User.objects.create_user(
            email='charlie@example.com',
            password='testpass123',
            fullname='Charlie Regular',
        )
        profile3 = SpeakerProfile.objects.create(
            event=event,
            user=user3,
            biography='Charlie biography.',
            is_featured=False,
            position=None,
        )
        sub3 = Submission.objects.create(
            event=event,
            submission_type=stype,
            title='Regular Confirmed Talk',
            state=SubmissionStates.CONFIRMED,
            is_featured=False,
        )
        sub3.speakers.add(user3)

        # Speaker 4: In-review proposal (SUBMITTED), marked featured on profile & proposal
        user4 = User.objects.create_user(
            email='dave@example.com',
            password='testpass123',
            fullname='Dave Applicant',
        )
        profile4 = SpeakerProfile.objects.create(
            event=event,
            user=user4,
            biography='Dave biography.',
            is_featured=True,
            position=3,
        )
        sub4 = Submission.objects.create(
            event=event,
            submission_type=stype,
            title='Submitted In-Review Talk',
            state=SubmissionStates.SUBMITTED,
            is_featured=True,
        )
        sub4.speakers.add(user4)

    return {
        'event': event,
        'user1': user1,
        'profile1': profile1,
        'sub1': sub1,
        'user2': user2,
        'profile2': profile2,
        'sub2': sub2,
        'user3': user3,
        'profile3': profile3,
        'sub3': sub3,
        'user4': user4,
        'profile4': profile4,
        'sub4': sub4,
    }


@pytest.mark.django_db
def test_featured_submissions_and_speakers_pre_schedule(client, featured_setup):
    """Anonymous client can list featured sessions and featured speakers pre-schedule."""
    event = featured_setup['event']
    sub1 = featured_setup['sub1']
    sub2 = featured_setup['sub2']
    sub3 = featured_setup['sub3']
    sub4 = featured_setup['sub4']
    user1 = featured_setup['user1']
    user2 = featured_setup['user2']
    user3 = featured_setup['user3']
    user4 = featured_setup['user4']

    # 1. GET /api/v1/events/{event}/submissions/
    resp = client.get(event.api_urls.submissions, follow=True)
    assert resp.status_code == 200
    content = json.loads(resp.text)
    assert content['count'] == 2
    returned_codes = {item['code'] for item in content['results']}
    assert returned_codes == {sub1.code, sub2.code}
    assert sub3.code not in returned_codes
    assert sub4.code not in returned_codes

    for item in content['results']:
        assert item['is_featured'] is True
        # Verify private/internal notes are omitted
        assert 'notes' not in item
        assert 'internal_notes' not in item
        assert 'invitation_token' not in item

    # 2. GET /api/v1/events/{event}/speakers/
    resp_spk = client.get(event.api_urls.speakers, follow=True)
    assert resp_spk.status_code == 200
    content_spk = json.loads(resp_spk.text)
    assert content_spk['count'] == 2
    spk_results = content_spk['results']
    # Bob (position=1) should be first, Alice (position=2) second
    assert spk_results[0]['code'] == user2.code
    assert spk_results[0]['fullname'] == user2.fullname
    assert spk_results[0]['is_featured'] is True
    assert spk_results[0]['featured_position'] == 1

    assert spk_results[1]['code'] == user1.code
    assert spk_results[1]['fullname'] == user1.fullname
    assert spk_results[1]['is_featured'] is True
    assert spk_results[1]['featured_position'] == 2

    # Non-featured Charlie and unaccepted Dave should not appear
    spk_codes = {s['code'] for s in spk_results}
    assert user3.code not in spk_codes
    assert user4.code not in spk_codes

    # Email must not leak for public users
    for s in spk_results:
        assert 'email' not in s


@pytest.mark.django_db
def test_featured_detail_endpoints_pre_schedule(client, featured_setup):
    """Retrieve endpoints allow public access to featured items, 404 for unfeatured/unaccepted."""
    event = featured_setup['event']
    sub1 = featured_setup['sub1']
    sub3 = featured_setup['sub3']
    sub4 = featured_setup['sub4']
    user1 = featured_setup['user1']
    user3 = featured_setup['user3']
    user4 = featured_setup['user4']

    # Submissions detail
    resp1 = client.get(f'{event.api_urls.submissions}{sub1.code}/', follow=True)
    assert resp1.status_code == 200
    assert json.loads(resp1.text)['code'] == sub1.code
    assert json.loads(resp1.text)['is_featured'] is True

    # Unfeatured confirmed session -> 404
    resp3 = client.get(f'{event.api_urls.submissions}{sub3.code}/', follow=True)
    assert resp3.status_code == 404

    # Unaccepted submitted session -> 404
    resp4 = client.get(f'{event.api_urls.submissions}{sub4.code}/', follow=True)
    assert resp4.status_code == 404

    # Speakers detail
    resp_spk1 = client.get(f'{event.api_urls.speakers}{user1.code}/', follow=True)
    assert resp_spk1.status_code == 200
    assert json.loads(resp_spk1.text)['code'] == user1.code
    assert json.loads(resp_spk1.text)['is_featured'] is True

    # Unfeatured speaker -> 404
    resp_spk3 = client.get(f'{event.api_urls.speakers}{user3.code}/', follow=True)
    assert resp_spk3.status_code == 404

    # Unaccepted speaker -> 404
    resp_spk4 = client.get(f'{event.api_urls.speakers}{user4.code}/', follow=True)
    assert resp_spk4.status_code == 404


@pytest.mark.django_db
def test_featured_disabled_returns_empty_or_forbidden(client, featured_setup):
    """When show_featured/show_featured_speakers are 'never', results are hidden."""
    event = featured_setup['event']
    with scope(event=event):
        event.feature_flags['show_featured'] = 'never'
        event.feature_flags['show_featured_speakers'] = 'never'
        event.save()

    # Submissions returns empty list
    resp = client.get(event.api_urls.submissions, follow=True)
    assert resp.status_code == 200
    assert json.loads(resp.text)['count'] == 0

    # Speakers endpoint is not publicly permitted when schedule is not released
    resp_spk = client.get(event.api_urls.speakers, follow=True)
    assert resp_spk.status_code in (200, 401)
    if resp_spk.status_code == 200:
        assert json.loads(resp_spk.text)['count'] == 0


@pytest.mark.django_db
def test_schedule_release_reveals_all_sessions_without_duplicates(client, featured_setup):
    """Once a schedule is released, all scheduled talks and speakers appear correctly."""
    event = featured_setup['event']
    sub1 = featured_setup['sub1']
    sub2 = featured_setup['sub2']
    sub3 = featured_setup['sub3']

    with scope(event=event):
        room = Room.objects.create(event=event, name='Main Hall', position=1)
        for s in (sub1, sub2, sub3):
            s.state = SubmissionStates.CONFIRMED
            s.save()
            TalkSlot.objects.update_or_create(
                submission=s,
                schedule=event.wip_schedule,
                defaults={'is_visible': True, 'room': room, 'start': now()},
            )
        event.feature_flags['show_featured'] = 'always'
        event.feature_flags['show_featured_speakers'] = 'always'
        event.feature_flags['show_schedule'] = True
        event.talks_published = True
        event.save()
        # Release schedule
        event.release_schedule('v1')

    # Submissions
    resp = client.get(event.api_urls.submissions, follow=True)
    assert resp.status_code == 200
    content = json.loads(resp.text)
    codes = [item['code'] for item in content['results']]
    # No duplicates
    assert len(codes) == len(set(codes))
    # All confirmed scheduled talks included
    assert sub1.code in codes
    assert sub2.code in codes
    assert sub3.code in codes

    # Speakers
    resp_spk = client.get(event.api_urls.speakers, follow=True)
    assert resp_spk.status_code == 200
    spk_content = json.loads(resp_spk.text)
    spk_codes = [s['code'] for s in spk_content['results']]
    assert spk_codes == [featured_setup['user1'].code, featured_setup['user2'].code, featured_setup['user3'].code]


@pytest.mark.django_db
def test_legacy_featured_api_pre_schedule(client, featured_setup):
    """Legacy API version returns featured sessions and speakers pre-schedule."""
    event = featured_setup['event']
    sub1 = featured_setup['sub1']
    sub2 = featured_setup['sub2']
    sub3 = featured_setup['sub3']
    user1 = featured_setup['user1']
    user2 = featured_setup['user2']
    user3 = featured_setup['user3']

    # Submissions
    resp = client.get(
        event.api_urls.submissions,
        headers={'eventyay-version': LEGACY},
        follow=True,
    )
    assert resp.status_code == 200
    content = json.loads(resp.text)
    assert content['count'] == 2
    codes = {item['code'] for item in content['results']}
    assert codes == {sub1.code, sub2.code}
    assert sub3.code not in codes
    for item in content['results']:
        assert item['is_featured'] is True
        assert isinstance(item['submission_type'], str)

    # Speakers
    resp_spk = client.get(
        event.api_urls.speakers,
        headers={'eventyay-version': LEGACY},
        follow=True,
    )
    assert resp_spk.status_code == 200
    spk_content = json.loads(resp_spk.text)
    assert spk_content['count'] == 2
    spk_codes = {s['code'] for s in spk_content['results']}
    assert spk_codes == {user1.code, user2.code}
    assert user3.code not in spk_codes
    # Position 1 precedes position 2 in legacy
    assert spk_content['results'][0]['code'] == user2.code
    assert spk_content['results'][1]['code'] == user1.code
    for s in spk_content['results']:
        assert s['is_featured'] is True


@pytest.mark.django_db
def test_organizer_patch_is_featured(organizer_client, featured_setup, team):
    """Organizer can update is_featured via PATCH on the modern submission endpoint."""
    team.can_change_submissions = True
    team.save()

    event = featured_setup['event']
    sub3 = featured_setup['sub3']
    assert sub3.is_featured is False

    url = f'{event.api_urls.submissions}{sub3.code}/'
    resp = organizer_client.patch(
        url,
        data=json.dumps({'is_featured': True}),
        content_type='application/json',
    )
    assert resp.status_code == 200
    sub3.refresh_from_db()
    assert sub3.is_featured is True


@pytest.mark.django_db
def test_legacy_organizer_patch_is_featured(organizer_client, featured_setup, team):
    """Organizer can update is_featured via PATCH on the legacy submission endpoint."""
    team.can_change_submissions = True
    team.save()

    event = featured_setup['event']
    sub3 = featured_setup['sub3']
    assert sub3.is_featured is False

    url = f'{event.api_urls.submissions}{sub3.code}/'
    resp = organizer_client.patch(
        url,
        data=json.dumps({'is_featured': True}),
        content_type='application/json',
        headers={'eventyay-version': LEGACY},
    )
    assert resp.status_code == 200
    sub3.refresh_from_db()
    assert sub3.is_featured is True
    assert json.loads(resp.text)['is_featured'] is True


@pytest.mark.django_db
def test_legacy_biography_and_avatar_privacy(client, organizer_client, featured_setup, team):
    """Legacy speaker list and nested submitter respect public_biography and public_avatar flags."""
    team.can_change_submissions = True
    team.save()

    event = featured_setup['event']
    user1 = User.objects.get(email='alice@example.com')
    user1.profile = {'avatar': {'url': 'https://example.com/alice.png'}}
    user1.save()

    with scope(event=event):
        event.cfp.fields['avatar']['public'] = True
        event.cfp.fields['biography']['public'] = True
        event.cfp.save()

    # Public legacy speaker list and submissions show avatar when public_avatar=True
    client.logout()
    resp = client.get(event.api_urls.speakers, headers={'eventyay-version': LEGACY}, follow=True)
    assert resp.status_code == 200
    content = json.loads(resp.text)
    alice_spk = next(spk for spk in content['results'] if spk['code'] == user1.code)
    assert alice_spk['avatar'] == 'https://example.com/alice.png'

    sub_resp = client.get(event.api_urls.submissions, headers={'eventyay-version': LEGACY}, follow=True)
    assert sub_resp.status_code == 200
    sub_content = json.loads(sub_resp.text)
    featured_sub = next(item for item in sub_content['results'] if item['title'] == 'Featured Confirmed Talk 1')
    alice_nested = next(spk for spk in featured_sub['speakers'] if spk['code'] == user1.code)
    assert alice_nested['avatar'] == 'https://example.com/alice.png'

    with scope(event=event):
        event.cfp.fields['biography']['public'] = False
        event.cfp.fields['avatar']['public'] = False
        event.cfp.save()

    # Public legacy speaker list hides biography and avatar
    client.logout()
    resp = client.get(event.api_urls.speakers, headers={'eventyay-version': LEGACY}, follow=True)
    assert resp.status_code == 200
    content = json.loads(resp.text)
    for spk in content['results']:
        assert 'biography' not in spk or not spk['biography']
        assert spk.get('avatar') is None

    # Organizer legacy speaker list still sees biography
    orga_user = team.members.first()
    organizer_client.force_login(orga_user)
    orga_resp = organizer_client.get(event.api_urls.speakers, headers={'eventyay-version': LEGACY}, follow=True)
    assert orga_resp.status_code == 200
    orga_content = json.loads(orga_resp.text)
    assert any(spk.get('biography') for spk in orga_content['results'])
    orga_alice = next(spk for spk in orga_content['results'] if spk['code'] == user1.code)
    assert orga_alice['email'] == user1.email

    # Public legacy submissions nested speakers hide avatar
    client.logout()
    sub_resp = client.get(event.api_urls.submissions, headers={'eventyay-version': LEGACY}, follow=True)
    assert sub_resp.status_code == 200
    sub_content = json.loads(sub_resp.text)
    for item in sub_content['results']:
        for spk in item.get('speakers', []):
            assert spk.get('avatar') is None


@pytest.mark.django_db
def test_featured_speaker_with_other_event_submission(client, featured_setup, pre_schedule_event):
    """A user who has submissions in other events but none in this event remains eligible as featured speaker."""
    event = featured_setup['event']
    user = User.objects.create_user(email='otherevent@example.com', password='pass', fullname='Other Event Speaker')

    with scope(event=event):
        # Featured profile in this event with 0 submissions in this event
        SpeakerProfile.objects.create(event=event, user=user, is_featured=True, position=5)

    # In another event, user has a rejected submission
    with scope(event=event):
        other_org = Organizer.objects.create(name='Other Org', slug='other-org')
        other_event = Event.objects.create(
            organizer=other_org,
            name='Other Event',
            slug='other-event',
            date_from=event.date_from,
            date_to=event.date_to,
        )
    with scope(event=other_event):
        stype = SubmissionType.objects.create(event=other_event, name='Talk')
        sub = Submission.objects.create(
            event=other_event,
            submission_type=stype,
            title='Rejected elsewhere',
            state=SubmissionStates.REJECTED,
        )
        sub.speakers.add(user)

    resp = client.get(event.api_urls.speakers, follow=True)
    assert resp.status_code == 200
    content = json.loads(resp.text)
    codes = [s['code'] for s in content['results']]
    assert user.code in codes


@pytest.mark.django_db
def test_speaker_profile_without_user_does_not_crash(client, featured_setup):
    """Profiles without an associated user are excluded and do not crash the endpoint."""
    event = featured_setup['event']
    with scope(event=event):
        SpeakerProfile.objects.create(event=event, user=None, is_featured=True)
        removed_user = User.objects.create_user(
            email='removed@example.com',
            password='testpass123',
            fullname='Removed Speaker',
        )
        SpeakerProfile.objects.create(event=event, user=removed_user, is_featured=True, removed_at=now())

    resp = client.get(event.api_urls.speakers, follow=True)
    assert resp.status_code == 200
    content = json.loads(resp.text)
    assert all(s.get('code') for s in content['results'])
    assert removed_user.code not in {s['code'] for s in content['results']}


@pytest.mark.django_db
def test_speakers_not_leaked_when_show_featured_speakers_never(client, featured_setup):
    """When schedule exists but show_schedule=False, and show_featured_speakers='never', no speakers are leaked."""
    event = featured_setup['event']
    with scope(event=event):
        event.feature_flags['show_schedule'] = False
        event.feature_flags['show_featured_speakers'] = 'never'
        event.save()
        event.release_schedule('v1')

    resp = client.get(event.api_urls.speakers, follow=True)
    assert resp.status_code == 200
    content = json.loads(resp.text)
    assert content['count'] == 0


@pytest.mark.django_db
def test_legacy_speaker_submissions_filtered_by_visibility(client, featured_setup):
    """Legacy speaker submissions relation respects request visibility when schedule is not public."""
    event = featured_setup['event']
    sub1 = featured_setup['sub1']
    with scope(event=event):
        # Schedule exists, but schedule is hidden, featured sessions are hidden, featured speakers always visible
        event.feature_flags['show_schedule'] = False
        event.feature_flags['show_featured'] = 'never'
        event.feature_flags['show_featured_speakers'] = 'always'
        event.save()
        room = Room.objects.create(event=event, name='Main Hall')
        event.release_schedule('v1')
        TalkSlot.objects.create(
            submission=sub1,
            schedule=event.current_schedule,
            room=room,
            start=now(),
            is_visible=True,
        )

    resp = client.get(event.api_urls.speakers, headers={'eventyay-version': LEGACY}, follow=True)
    assert resp.status_code == 200
    content = json.loads(resp.text)
    assert content['count'] > 0
    # Because show_schedule=False and show_featured=never, submission codes should not be disclosed
    for spk in content['results']:
        assert spk['submissions'] == []


@pytest.mark.django_db
def test_legacy_submissions_anon_suppresses_featured_speakers(client, featured_setup):
    """Request with ?anon=true suppresses nested speakers even with visible WIP slots."""
    event = featured_setup['event']
    sub1 = featured_setup['sub1']
    with scope(event=event):
        room = Room.objects.create(event=event, name='WIP Room')
        TalkSlot.objects.update_or_create(
            submission=sub1,
            schedule=event.wip_schedule,
            defaults={'room': room, 'start': now(), 'is_visible': True},
        )
    resp = client.get(f'{event.api_urls.submissions}?anon=true', headers={'eventyay-version': LEGACY}, follow=True)
    assert resp.status_code == 200
    content = json.loads(resp.text)
    assert content['count'] > 0
    for item in content['results']:
        assert item['speakers'] == []


@pytest.mark.django_db
def test_legacy_restricted_reviewer_redacts_email_and_speakers(client, featured_setup, pre_schedule_event):
    """Reviewers with force_hide_speaker_emails or force_hide_speaker_names
    have restrictions enforced in legacy endpoints.
    """
    event = featured_setup['event']

    # Create reviewer user and reviewer team
    reviewer_user = User.objects.create_user(email='reviewer@example.com', password='pass', fullname='Reviewer Alice')
    with scope(event=event):
        phase, _ = ReviewPhase.objects.get_or_create(
            event=event,
            name='Review',
            defaults={
                'is_active': True,
                'can_see_speaker_names': True,
            },
        )
        phase.is_active = True
        phase.can_see_speaker_names = True
        phase.save()
        event.__dict__.pop('active_review_phase', None)

        reviewer_team, _ = event.organizer.teams.get_or_create(
            organizer=event.organizer,
            name='Reviewers',
            defaults={
                'all_events': True,
                'is_reviewer': True,
                'can_change_submissions': False,
                'force_hide_speaker_emails': True,
                'force_hide_speaker_names': False,
            },
        )
        reviewer_team.all_events = True
        reviewer_team.is_reviewer = True
        reviewer_team.can_change_submissions = False
        reviewer_team.force_hide_speaker_emails = True
        reviewer_team.force_hide_speaker_names = False
        reviewer_team.save()
        reviewer_team.members.add(reviewer_user)
        event.__dict__.pop('teams', None)

    # 1. Reviewer with force_hide_speaker_emails=True:
    client.force_login(reviewer_user)
    # Legacy speaker endpoint redacts email
    resp = client.get(event.api_urls.speakers, headers={'eventyay-version': LEGACY}, follow=True)
    assert resp.status_code == 200
    content = json.loads(resp.text)
    speaker_codes = {spk['code'] for spk in content['results']}
    assert featured_setup['user1'].code in speaker_codes
    assert featured_setup['user2'].code in speaker_codes
    for spk in content['results']:
        assert 'email' not in spk

    # Legacy submissions endpoint nested speakers redact email
    sub_resp = client.get(event.api_urls.submissions, headers={'eventyay-version': LEGACY}, follow=True)
    assert sub_resp.status_code == 200
    sub_content = json.loads(sub_resp.text)
    returned_codes = {item['code'] for item in sub_content['results']}
    assert featured_setup['sub1'].code in returned_codes
    assert featured_setup['sub2'].code in returned_codes
    assert any(item.get('speakers') for item in sub_content['results'])
    for item in sub_content['results']:
        for spk in item.get('speakers', []):
            assert 'email' not in spk

    # 2. Reviewer with force_hide_speaker_names=True:
    with scope(event=event):
        reviewer_team.force_hide_speaker_names = True
        reviewer_team.save()
        event.__dict__.pop('teams', None)

    # Pre-schedule featured-speaker fallback in submissions is suppressed for restricted reviewer
    sub_resp = client.get(event.api_urls.submissions, headers={'eventyay-version': LEGACY}, follow=True)
    assert sub_resp.status_code == 200
    sub_content = json.loads(sub_resp.text)
    hidden_codes = {item['code'] for item in sub_content['results']}
    assert featured_setup['sub1'].code in hidden_codes
    assert featured_setup['sub2'].code in hidden_codes
    for item in sub_content['results']:
        assert item.get('speakers') == []

    # Unauthenticated public caller still gets featured speakers
    client.logout()
    pub_sub_resp = client.get(event.api_urls.submissions, headers={'eventyay-version': LEGACY}, follow=True)
    assert pub_sub_resp.status_code == 200
    pub_sub_content = json.loads(pub_sub_resp.text)
    featured_items = [i for i in pub_sub_content['results'] if i.get('is_featured')]
    assert len(featured_items) > 0
    for item in featured_items:
        assert len(item.get('speakers', [])) > 0


@pytest.mark.django_db
def test_featured_sessions_do_not_leak_speakers_when_speakers_hidden(client, featured_setup):
    """Featured sessions stay public while the speaker list stays empty when speakers are hidden."""
    event = featured_setup['event']
    with scope(event=event):
        event.feature_flags['show_featured'] = 'until_schedule'
        event.feature_flags['show_featured_speakers'] = 'never'
        event.save()

    submissions = client.get(event.api_urls.submissions, follow=True)
    assert submissions.status_code == 200
    assert json.loads(submissions.text)['count'] == 2

    for headers in ({}, {'eventyay-version': LEGACY}):
        speakers = client.get(event.api_urls.speakers, headers=headers, follow=True)
        assert speakers.status_code == 200
        assert json.loads(speakers.text)['count'] == 0


@pytest.mark.django_db
def test_featured_speaker_with_accepted_unfeatured_session(client, featured_setup):
    """A featured profile with an accepted session is listed even when that session is not featured."""
    event = featured_setup['event']
    user = User.objects.create_user(email='erin@example.com', password='pass', fullname='Erin Featured')
    with scope(event=event):
        SpeakerProfile.objects.create(event=event, user=user, biography='Erin biography.', is_featured=True, position=4)
        stype = featured_setup['sub1'].submission_type
        session = Submission.objects.create(
            event=event,
            submission_type=stype,
            title='Accepted But Not Featured',
            state=SubmissionStates.ACCEPTED,
            is_featured=False,
        )
        session.speakers.add(user)

    speakers = client.get(event.api_urls.speakers, follow=True)
    assert speakers.status_code == 200
    codes = {item['code'] for item in json.loads(speakers.text)['results']}
    assert user.code in codes

    submissions = client.get(event.api_urls.submissions, follow=True)
    assert session.code not in {item['code'] for item in json.loads(submissions.text)['results']}

    legacy = client.get(event.api_urls.speakers, headers={'eventyay-version': LEGACY}, follow=True)
    assert user.code in {item['code'] for item in json.loads(legacy.text)['results']}


@pytest.mark.django_db
def test_unfeatured_speaker_of_featured_session_is_not_listed(client, featured_setup):
    """A featured session does not put an unfeatured co-speaker on the public speaker list."""
    event = featured_setup['event']
    sub1 = featured_setup['sub1']
    user = User.objects.create_user(email='frank@example.com', password='pass', fullname='Frank CoSpeaker')
    with scope(event=event):
        SpeakerProfile.objects.create(event=event, user=user, biography='Frank biography.', is_featured=False)
        sub1.speakers.add(user)

    speakers = client.get(event.api_urls.speakers, follow=True)
    assert speakers.status_code == 200
    assert user.code not in {item['code'] for item in json.loads(speakers.text)['results']}

    legacy = client.get(event.api_urls.speakers, headers={'eventyay-version': LEGACY}, follow=True)
    assert user.code not in {item['code'] for item in json.loads(legacy.text)['results']}

    submissions = client.get(event.api_urls.submissions, follow=True)
    featured = next(item for item in json.loads(submissions.text)['results'] if item['code'] == sub1.code)
    assert user.code in featured['speakers']


@pytest.mark.django_db
def test_legacy_private_session_image_stays_hidden(client, organizer_client, featured_setup, team):
    """Anonymous legacy responses omit a session image when it is not public. Organizers still receive it."""
    team.can_change_submissions = True
    team.save()
    event = featured_setup['event']
    sub1 = featured_setup['sub1']
    with scope(event=event):
        event.cfp.fields['image']['public'] = False
        event.cfp.save()
        sub1.image.save('session.png', ContentFile(_PNG), save=True)

    client.logout()
    public = client.get(event.api_urls.submissions, headers={'eventyay-version': LEGACY}, follow=True)
    assert public.status_code == 200
    featured = next(item for item in json.loads(public.text)['results'] if item['code'] == sub1.code)
    assert not featured.get('image')

    modern = client.get(event.api_urls.submissions, follow=True)
    modern_item = next(item for item in json.loads(modern.text)['results'] if item['code'] == sub1.code)
    assert 'image' not in modern_item

    organizer_client.force_login(team.members.first())
    orga = organizer_client.get(event.api_urls.submissions, headers={'eventyay-version': LEGACY}, follow=True)
    orga_item = next(item for item in json.loads(orga.text)['results'] if item['code'] == sub1.code)
    assert orga_item.get('image')


@pytest.mark.django_db
def test_legacy_nested_avatar_uses_event_photo(client, featured_setup):
    """Nested legacy speakers use the event profile photo, matching the speaker endpoint."""
    event = featured_setup['event']
    user1 = featured_setup['user1']
    profile1 = featured_setup['profile1']
    sub1 = featured_setup['sub1']
    user1.avatar.save('account.png', ContentFile(_PNG), save=True)
    with scope(event=event):
        profile1.photo.save('event-photo.png', ContentFile(_PNG), save=True)
        event.cfp.fields['avatar']['public'] = True
        event.cfp.save()
        event_photo = profile1.avatar_url

    speakers = client.get(event.api_urls.speakers, headers={'eventyay-version': LEGACY}, follow=True)
    alice = next(item for item in json.loads(speakers.text)['results'] if item['code'] == user1.code)
    submissions = client.get(event.api_urls.submissions, headers={'eventyay-version': LEGACY}, follow=True)
    featured = next(item for item in json.loads(submissions.text)['results'] if item['code'] == sub1.code)
    nested = next(item for item in featured['speakers'] if item['code'] == user1.code)
    assert nested['avatar'] == alice['avatar'] == event_photo
    assert 'account' not in nested['avatar']


@pytest.mark.django_db
def test_legacy_nested_speaker_uses_event_display_name(client, featured_setup):
    """Nested legacy speakers use the event profile name, including when the profile was removed."""
    event = featured_setup['event']
    user1 = featured_setup['user1']
    profile1 = featured_setup['profile1']
    sub1 = featured_setup['sub1']
    removed = User.objects.create_user(email='gone@example.com', password='pass', fullname='Account Name')
    with scope(event=event):
        profile1.display_name = 'Alice On Stage'
        profile1.save()
        SpeakerProfile.objects.create(event=event, user=removed, biography='Hidden biography.', removed_at=now())
        sub1.speakers.add(removed)

    client.logout()
    submissions = client.get(event.api_urls.submissions, headers={'eventyay-version': LEGACY}, follow=True)
    featured = next(item for item in json.loads(submissions.text)['results'] if item['code'] == sub1.code)
    alice = next(item for item in featured['speakers'] if item['code'] == user1.code)
    assert alice['name'] == 'Alice On Stage'
    hidden = next(item for item in featured['speakers'] if item['code'] == removed.code)
    assert hidden['name'] == 'Removed speaker'
    assert hidden['name'] != 'Account Name'
    assert not hidden.get('biography')


@pytest.mark.django_db
def test_legacy_restricted_reviewer_cannot_link_names_to_private_proposals(client, featured_setup):
    """Name hiding keeps review-only proposal codes off the legacy speaker list and slotted talks unnamed."""
    event = featured_setup['event']
    user1 = featured_setup['user1']
    sub1 = featured_setup['sub1']
    reviewer = User.objects.create_user(email='names@example.com', password='pass', fullname='Name Reviewer')
    with scope(event=event):
        phase, _ = ReviewPhase.objects.get_or_create(
            event=event,
            name='Review',
            defaults={'is_active': True, 'can_see_speaker_names': True, 'proposal_visibility': 'all'},
        )
        phase.is_active = True
        phase.can_see_speaker_names = True
        phase.proposal_visibility = 'all'
        phase.save()
        event.__dict__.pop('active_review_phase', None)
        team, _ = event.organizer.teams.get_or_create(
            organizer=event.organizer,
            name='Name Reviewers',
            defaults={
                'all_events': True,
                'is_reviewer': True,
                'can_change_submissions': False,
                'force_hide_speaker_names': True,
            },
        )
        team.all_events = True
        team.is_reviewer = True
        team.can_change_submissions = False
        team.force_hide_speaker_names = True
        team.save()
        team.members.add(reviewer)
        event.__dict__.pop('teams', None)
        private = Submission.objects.create(
            event=event,
            submission_type=sub1.submission_type,
            title='Still In Review',
            state=SubmissionStates.SUBMITTED,
            is_featured=False,
        )
        private.speakers.add(user1)
        featured_setup['profile1'].biography = 'Alice Speaker wrote this biography.'
        featured_setup['profile1'].save()
        user1.profile = {'avatar': {'url': 'https://example.com/alice-review.png'}}
        user1.save()
        event.cfp.fields['biography']['public'] = True
        event.cfp.fields['avatar']['public'] = True
        event.cfp.save()
        room = Room.objects.create(event=event, name='Hall', position=1)
        event.feature_flags['show_schedule'] = True
        event.talks_published = True
        event.save()
        event.release_schedule('v1')
        TalkSlot.objects.create(
            submission=sub1,
            schedule=event.current_schedule,
            room=room,
            start=now(),
            is_visible=True,
        )

    client.force_login(reviewer)
    speakers = client.get(event.api_urls.speakers, headers={'eventyay-version': LEGACY}, follow=True)
    assert speakers.status_code == 200
    alice = next(item for item in json.loads(speakers.text)['results'] if item['code'] == user1.code)
    assert not alice.get('name')
    assert not alice.get('biography')
    assert alice.get('avatar') is None
    assert private.code not in alice['submissions']

    submissions = client.get(event.api_urls.submissions, headers={'eventyay-version': LEGACY}, follow=True)
    slotted = next(item for item in json.loads(submissions.text)['results'] if item['code'] == sub1.code)
    assert slotted.get('speakers') == []

    client.logout()
    public = client.get(event.api_urls.speakers, headers={'eventyay-version': LEGACY}, follow=True)
    public_alice = next(item for item in json.loads(public.text)['results'] if item['code'] == user1.code)
    assert public_alice['name'] == user1.fullname
    assert public_alice['biography'] == 'Alice Speaker wrote this biography.'
    assert public_alice['avatar'] == 'https://example.com/alice-review.png'


@pytest.mark.django_db
def test_legacy_speaker_submissions_omit_invisible_schedule_talks(client, featured_setup):
    """Legacy speaker submission codes include only publicly visible scheduled talks."""
    event = featured_setup['event']
    user1 = featured_setup['user1']
    user3 = featured_setup['user3']
    sub1 = featured_setup['sub1']
    sub3 = featured_setup['sub3']
    with scope(event=event):
        room = Room.objects.create(event=event, name='Hall', position=1)
        event.feature_flags['show_schedule'] = True
        event.talks_published = True
        event.save()
        event.release_schedule('v1')
        TalkSlot.objects.create(
            submission=sub1,
            schedule=event.current_schedule,
            room=room,
            start=now(),
            is_visible=True,
        )
        TalkSlot.objects.create(
            submission=sub3,
            schedule=event.current_schedule,
            room=room,
            start=now(),
            is_visible=False,
        )

    client.logout()
    speakers = client.get(event.api_urls.speakers, headers={'eventyay-version': LEGACY}, follow=True)
    assert speakers.status_code == 200
    results = json.loads(speakers.text)['results']
    alice = next(item for item in results if item['code'] == user1.code)
    assert sub1.code in alice['submissions']
    assert sub3.code not in alice['submissions']
    assert all(item['code'] != user3.code for item in results)
    assert all(sub3.code not in item['submissions'] for item in results)


@pytest.mark.django_db
def test_team_token_sees_stored_featured_flags_when_public_setting_is_off(client, featured_setup):
    """A team token with submission access sees stored featured flags when the public setting is off."""
    event = featured_setup['event']
    sub1 = featured_setup['sub1']
    sub3 = featured_setup['sub3']
    user1 = featured_setup['user1']
    with scope(event=event):
        event.feature_flags['show_featured'] = 'never'
        event.feature_flags['show_featured_speakers'] = 'never'
        event.save()
        team = event.organizer.teams.create(name='Submission API', can_change_submissions=True)
        team.limit_events.add(event)
        token = TeamAPIToken.objects.create(team=team, name='Submission API')
    headers = {'Authorization': f'Token {token.token}'}

    client.logout()
    public = client.get(event.api_urls.submissions, follow=True)
    assert json.loads(public.text)['count'] == 0

    for version_headers in ({}, {'eventyay-version': LEGACY}):
        response = client.get(event.api_urls.submissions, headers={**headers, **version_headers}, follow=True)
        assert response.status_code == 200
        by_code = {item['code']: item for item in json.loads(response.text)['results']}
        assert by_code[sub1.code]['is_featured'] is True
        assert by_code[sub3.code]['is_featured'] is False

    with scope(event=event):
        room = Room.objects.create(event=event, name='Hall', position=1)
        event.feature_flags['show_schedule'] = True
        event.talks_published = True
        event.save()
        TalkSlot.objects.create(
            submission=sub1,
            schedule=event.wip_schedule,
            room=room,
            start=now(),
            is_visible=True,
        )
        event.release_schedule('v1')

    for version_headers in ({}, {'eventyay-version': LEGACY}):
        public_speakers = client.get(event.api_urls.speakers, headers=version_headers, follow=True)
        public_alice = next(item for item in json.loads(public_speakers.text)['results'] if item['code'] == user1.code)
        assert public_alice['is_featured'] is False
        assert public_alice['featured_position'] is None

        token_speakers = client.get(event.api_urls.speakers, headers={**headers, **version_headers}, follow=True)
        token_alice = next(item for item in json.loads(token_speakers.text)['results'] if item['code'] == user1.code)
        assert token_alice['is_featured'] is True
        assert token_alice['featured_position'] == 2


def profile_query_count(captured_queries) -> int:
    table = SpeakerProfile._meta.db_table
    return sum(1 for query in captured_queries if table in query['sql'])


def release_featured_schedule(event, submissions):
    with scope(event=event):
        room = Room.objects.create(event=event, name='Main Hall', position=1)
        for submission in submissions:
            submission.state = SubmissionStates.CONFIRMED
            submission.save()
            TalkSlot.objects.update_or_create(
                submission=submission,
                schedule=event.wip_schedule,
                defaults={'is_visible': True, 'room': room, 'start': now()},
            )
        event.feature_flags['show_schedule'] = True
        event.talks_published = True
        event.save()
        event.release_schedule('v1')
        event.cfp.fields['avatar']['public'] = True
        event.cfp.fields['biography']['public'] = True
        event.cfp.save()


@pytest.mark.django_db
def test_legacy_submitter_serializer_reuses_one_event_profile(featured_setup):
    """Name, biography, and avatar share one event-profile lookup per nested speaker."""
    event = featured_setup['event']
    user1 = featured_setup['user1']
    request = APIRequestFactory().get('/')
    request.user = AnonymousUser()
    with scope(event=event):
        event.cfp.fields['avatar']['public'] = True
        event.cfp.fields['biography']['public'] = True
        event.cfp.save()
        serializer = LegacySubmitterSerializer(user1, event=event, context={'request': request})
        with CaptureQueriesContext(connection) as captured:
            data = serializer.data
    assert data['name'] == user1.fullname
    assert data['biography'] == 'Alice biography.'
    assert profile_query_count(captured.captured_queries) == 1


@pytest.mark.django_db
def test_legacy_submission_list_prefetches_nested_speaker_profiles(client, featured_setup):
    """Published legacy submission lists load nested speaker profiles in a constant number of queries."""
    event = featured_setup['event']
    release_featured_schedule(event, (featured_setup['sub1'], featured_setup['sub2'], featured_setup['sub3']))

    client.logout()
    with CaptureQueriesContext(connection) as first:
        first_response = client.get(event.api_urls.submissions, headers={'eventyay-version': LEGACY}, follow=True)
    assert first_response.status_code == 200
    first_results = json.loads(first_response.text)['results']
    nested_speakers = [speaker for item in first_results for speaker in item.get('speakers', [])]
    assert len(nested_speakers) >= 3
    first_profile_queries = profile_query_count(first.captured_queries)
    assert first_profile_queries <= 2

    with scope(event=event):
        extra = User.objects.create_user(email='erin@example.com', password='pass', fullname='Erin Extra')
        SpeakerProfile.objects.create(
            event=event,
            user=extra,
            biography='Erin biography.',
            display_name='Erin On Stage',
        )
        featured_setup['sub1'].speakers.add(extra)

    with CaptureQueriesContext(connection) as second:
        second_response = client.get(event.api_urls.submissions, headers={'eventyay-version': LEGACY}, follow=True)
    assert second_response.status_code == 200
    second_results = json.loads(second_response.text)['results']
    featured = next(item for item in second_results if item['code'] == featured_setup['sub1'].code)
    erin = next(speaker for speaker in featured['speakers'] if speaker['code'] == extra.code)
    assert erin['name'] == 'Erin On Stage'
    assert profile_query_count(second.captured_queries) == first_profile_queries


@pytest.mark.django_db
def test_legacy_schedule_prefetches_nested_speaker_profiles(client, featured_setup):
    """Published legacy schedules load nested speaker profiles in a constant number of queries."""
    event = featured_setup['event']
    release_featured_schedule(event, (featured_setup['sub1'], featured_setup['sub2'], featured_setup['sub3']))
    schedule_url = event.api_urls.schedules + 'latest/?expand=slots.submission.speakers'

    client.logout()
    cache.clear()
    with CaptureQueriesContext(connection) as first:
        first_response = client.get(schedule_url, headers={'eventyay-version': LEGACY}, follow=True)
    assert first_response.status_code == 200
    nested_speakers = [
        speaker for item in json.loads(first_response.text)['slots'] for speaker in item.get('speakers', [])
    ]
    assert len(nested_speakers) >= 3
    first_profile_queries = profile_query_count(first.captured_queries)
    assert first_profile_queries <= 2

    with scope(event=event):
        extra = User.objects.create_user(email='erin-schedule@example.com', password='pass', fullname='Erin Extra')
        SpeakerProfile.objects.create(
            event=event,
            user=extra,
            biography='Erin biography.',
            display_name='Erin On Stage',
        )
        featured_setup['sub1'].speakers.add(extra)

    cache.clear()
    with CaptureQueriesContext(connection) as second:
        second_response = client.get(schedule_url, headers={'eventyay-version': LEGACY}, follow=True)
    assert second_response.status_code == 200
    scheduled = next(
        item for item in json.loads(second_response.text)['slots'] if item['code'] == featured_setup['sub1'].code
    )
    erin = next(speaker for speaker in scheduled['speakers'] if speaker['code'] == extra.code)
    assert erin['name'] == 'Erin On Stage'
    assert profile_query_count(second.captured_queries) == first_profile_queries


@pytest.mark.django_db
def test_legacy_nested_speaker_ignores_other_event_profile(client, featured_setup):
    """Nested legacy speakers use this event's profile, not a profile from another event."""
    event = featured_setup['event']
    user1 = featured_setup['user1']
    sub1 = featured_setup['sub1']
    with scope(event=event):
        other_org = Organizer.objects.create(name='Other Nested Org', slug='other-nested-org')
        other_event = Event.objects.create(
            organizer=other_org,
            name='Other Nested Event',
            slug='other-nested-event',
            date_from=event.date_from,
            date_to=event.date_to,
        )
        featured_setup['profile1'].display_name = 'Alice On Stage'
        featured_setup['profile1'].save()
        event.cfp.fields['biography']['public'] = True
        event.cfp.save()
    with scope(event=other_event):
        SpeakerProfile.objects.create(
            event=other_event,
            user=user1,
            display_name='Alice Elsewhere',
            biography='Other event biography.',
        )

    client.logout()
    submissions = client.get(event.api_urls.submissions, headers={'eventyay-version': LEGACY}, follow=True)
    featured = next(item for item in json.loads(submissions.text)['results'] if item['code'] == sub1.code)
    alice = next(item for item in featured['speakers'] if item['code'] == user1.code)
    assert alice['name'] == 'Alice On Stage'
    assert alice['biography'] == 'Alice biography.'


def _release_featured_schedule(event, submissions):
    with scope(event=event):
        room = Room.objects.create(event=event, name='Main Hall', position=1)
        for submission in submissions:
            submission.state = SubmissionStates.CONFIRMED
            submission.save()
            TalkSlot.objects.update_or_create(
                submission=submission,
                schedule=event.wip_schedule,
                defaults={'is_visible': True, 'room': room, 'start': now()},
            )
        event.feature_flags['show_schedule'] = True
        event.talks_published = True
        event.save()
        event.release_schedule('v1')


@pytest.mark.django_db
def test_legacy_schedule_nested_speakers_use_event_profile(client, featured_setup):
    """Legacy schedule speakers keep event names, biographies, and avatars."""
    event = featured_setup['event']
    user1 = featured_setup['user1']
    profile1 = featured_setup['profile1']
    sub1 = featured_setup['sub1']
    user1.profile = {'avatar': {'url': 'https://example.com/alice-schedule.png'}}
    user1.save()
    with scope(event=event):
        profile1.display_name = 'Alice On Stage'
        profile1.save()
        event.cfp.fields['avatar']['public'] = True
        event.cfp.fields['biography']['public'] = True
        event.cfp.save()
    _release_featured_schedule(event, (sub1, featured_setup['sub2'], featured_setup['sub3']))

    schedule_url = event.api_urls.schedules + 'latest/?expand=slots.submission.speakers'
    client.logout()
    cache.clear()
    public = client.get(schedule_url, headers={'eventyay-version': LEGACY}, follow=True)
    assert public.status_code == 200
    scheduled = next(item for item in json.loads(public.text)['slots'] if item['code'] == sub1.code)
    alice = next(speaker for speaker in scheduled['speakers'] if speaker['code'] == user1.code)
    assert alice['name'] == 'Alice On Stage'
    assert alice['biography'] == 'Alice biography.'
    assert alice['avatar'] == 'https://example.com/alice-schedule.png'

    with scope(event=event):
        event.cfp.fields['avatar']['public'] = False
        event.cfp.fields['biography']['public'] = False
        event.cfp.save()
    cache.clear()
    hidden = client.get(schedule_url, headers={'eventyay-version': LEGACY}, follow=True)
    hidden_slot = next(item for item in json.loads(hidden.text)['slots'] if item['code'] == sub1.code)
    hidden_alice = next(speaker for speaker in hidden_slot['speakers'] if speaker['code'] == user1.code)
    assert not hidden_alice.get('biography')
    assert hidden_alice.get('avatar') is None


@pytest.mark.django_db
def test_legacy_organizer_sees_speakers_without_active_review_phase(organizer_client, featured_setup, team):
    """Full organizers still receive nested speakers when no review phase is active."""
    team.can_change_submissions = True
    team.save()
    event = featured_setup['event']
    user1 = featured_setup['user1']
    sub1 = featured_setup['sub1']
    with scope(event=event):
        ReviewPhase.objects.filter(event=event).update(is_active=False)
        event.__dict__.pop('active_review_phase', None)

    organizer_client.force_login(team.members.first())
    submissions = organizer_client.get(event.api_urls.submissions, headers={'eventyay-version': LEGACY}, follow=True)
    assert submissions.status_code == 200
    featured = next(item for item in json.loads(submissions.text)['results'] if item['code'] == sub1.code)
    assert any(speaker['code'] == user1.code for speaker in featured['speakers'])

    _release_featured_schedule(event, (sub1, featured_setup['sub2'], featured_setup['sub3']))
    scheduled = organizer_client.get(event.api_urls.submissions, headers={'eventyay-version': LEGACY}, follow=True)
    slotted = next(item for item in json.loads(scheduled.text)['results'] if item['code'] == sub1.code)
    assert any(speaker['code'] == user1.code for speaker in slotted['speakers'])
    assert any(speaker.get('name') for speaker in slotted['speakers'])


def _release_unpublished_schedule(event, submissions):
    with scope(event=event):
        room = Room.objects.create(event=event, name='Secret Hall', position=1)
        for submission in submissions:
            TalkSlot.objects.update_or_create(
                submission=submission,
                schedule=event.wip_schedule,
                defaults={'is_visible': True, 'room': room, 'start': now()},
            )
        event.feature_flags['show_featured'] = 'always'
        event.feature_flags['show_featured_speakers'] = 'always'
        event.save()
        event.release_schedule('v1')
        event.feature_flags['show_schedule'] = False
        event.talks_published = False
        event.save()


@pytest.mark.django_db
def test_featured_sessions_hide_slots_while_schedule_unpublished(client, organizer_client, featured_setup, team):
    """Public featured sessions must not reveal rooms or times of a schedule that is not public."""
    event = featured_setup['event']
    sub1 = featured_setup['sub1']
    _release_unpublished_schedule(event, (sub1,))

    client.logout()
    modern_list = client.get(f'{event.api_urls.submissions}?expand=slots.room', follow=True)
    assert modern_list.status_code == 200
    featured = next(item for item in json.loads(modern_list.text)['results'] if item['code'] == sub1.code)
    assert featured['slots'] == []
    modern_detail = client.get(f'{event.api_urls.submissions}{sub1.code}/?expand=slots.room', follow=True)
    assert modern_detail.status_code == 200
    assert json.loads(modern_detail.text)['slots'] == []
    assert 'Secret Hall' not in modern_list.text + modern_detail.text

    legacy_list = client.get(event.api_urls.submissions, headers={'eventyay-version': LEGACY}, follow=True)
    assert legacy_list.status_code == 200
    legacy_featured = next(item for item in json.loads(legacy_list.text)['results'] if item['code'] == sub1.code)
    assert legacy_featured['slot'] is None
    legacy_detail = client.get(
        f'{event.api_urls.submissions}{sub1.code}/', headers={'eventyay-version': LEGACY}, follow=True
    )
    assert legacy_detail.status_code == 200
    assert json.loads(legacy_detail.text)['slot'] is None
    assert 'Secret Hall' not in legacy_list.text + legacy_detail.text

    team.can_change_submissions = True
    team.save()
    organizer_client.force_login(team.members.first())
    orga_modern = organizer_client.get(f'{event.api_urls.submissions}{sub1.code}/?expand=slots.room', follow=True)
    assert orga_modern.status_code == 200
    assert len(json.loads(orga_modern.text)['slots']) == 1
    orga_legacy = organizer_client.get(
        f'{event.api_urls.submissions}{sub1.code}/', headers={'eventyay-version': LEGACY}, follow=True
    )
    assert orga_legacy.status_code == 200
    assert json.loads(orga_legacy.text)['slot'] is not None


@pytest.mark.django_db
def test_duplicate_featured_profiles_return_one_speaker(client, featured_setup):
    """A speaker with several active featured profiles is listed once and still resolvable by code."""
    event = featured_setup['event']
    user1 = featured_setup['user1']
    with scope(event=event):
        SpeakerProfile.objects.create(
            event=event,
            user=user1,
            biography='Duplicate Alice biography.',
            is_featured=True,
            position=9,
        )

    client.logout()
    for headers in ({}, {'eventyay-version': LEGACY}):
        listing = client.get(event.api_urls.speakers, headers=headers, follow=True)
        assert listing.status_code == 200
        codes = [item['code'] for item in json.loads(listing.text)['results']]
        assert codes.count(user1.code) == 1
        assert len(codes) == len(set(codes))

        detail = client.get(f'{event.api_urls.speakers}{user1.code}/', headers=headers, follow=True)
        assert detail.status_code == 200
        assert json.loads(detail.text)['code'] == user1.code


@pytest.mark.django_db
def test_expanded_speaker_submissions_respect_public_filter(client, featured_setup):
    """Expanded speaker submissions must only include the caller's allowed public proposals."""
    event = featured_setup['event']
    user1 = featured_setup['user1']
    sub1 = featured_setup['sub1']
    with scope(event=event):
        nonpublic_sub = Submission.objects.create(
            event=event,
            submission_type=sub1.submission_type,
            title='Unpublished Rejected Proposal',
            state=SubmissionStates.REJECTED,
            is_featured=False,
        )
        nonpublic_sub.speakers.add(user1)

    client.logout()
    list_resp = client.get(f'{event.api_urls.speakers}?expand=submissions', follow=True)
    assert list_resp.status_code == 200
    speaker_data = next(item for item in json.loads(list_resp.text)['results'] if item['code'] == user1.code)
    assert [sub['code'] for sub in speaker_data['submissions']] == [sub1.code]
    assert nonpublic_sub.code not in list_resp.text

    detail_resp = client.get(f'{event.api_urls.speakers}{user1.code}/?expand=submissions', follow=True)
    assert detail_resp.status_code == 200
    detail_data = json.loads(detail_resp.text)
    assert [sub['code'] for sub in detail_data['submissions']] == [sub1.code]
    assert nonpublic_sub.code not in detail_resp.text


@pytest.mark.django_db
def test_private_talk_testmode_blocks_always_featured_api(client, organizer_client, featured_setup, team):
    """Private talk test mode hides pre-release featured API data even when set to always."""
    event = featured_setup['event']
    sub1 = featured_setup['sub1']
    user1 = featured_setup['user1']
    with scope(event=event):
        event.private_testmode = True
        event.settings.private_testmode_talks = True
        event.feature_flags['show_featured'] = 'always'
        event.feature_flags['show_featured_speakers'] = 'always'
        event.save()

    client.logout()
    for headers in ({}, {'eventyay-version': LEGACY}):
        subs_list = client.get(event.api_urls.submissions, headers=headers, follow=True)
        assert subs_list.status_code == 200
        assert json.loads(subs_list.text)['results'] == []
        subs_detail = client.get(f'{event.api_urls.submissions}{sub1.code}/', headers=headers, follow=True)
        assert subs_detail.status_code == 404

        spk_list = client.get(event.api_urls.speakers, headers=headers, follow=True)
        assert spk_list.status_code == 200
        assert json.loads(spk_list.text)['results'] == []
        spk_detail = client.get(f'{event.api_urls.speakers}{user1.code}/', headers=headers, follow=True)
        assert spk_detail.status_code == 404

    team.can_change_submissions = True
    team.save()
    organizer_client.force_login(team.members.first())
    for headers in ({}, {'eventyay-version': LEGACY}):
        orga_subs = organizer_client.get(event.api_urls.submissions, headers=headers, follow=True)
        assert orga_subs.status_code == 200
        assert sub1.code in [item['code'] for item in json.loads(orga_subs.text)['results']]
        orga_sub_detail = organizer_client.get(
            f'{event.api_urls.submissions}{sub1.code}/', headers=headers, follow=True
        )
        assert orga_sub_detail.status_code == 200

        orga_spks = organizer_client.get(event.api_urls.speakers, headers=headers, follow=True)
        assert orga_spks.status_code == 200
        assert user1.code in [item['code'] for item in json.loads(orga_spks.text)['results']]
        orga_spk_detail = organizer_client.get(
            f'{event.api_urls.speakers}{user1.code}/', headers=headers, follow=True
        )
        assert orga_spk_detail.status_code == 200


def add_private_proposal(event, submission, speaker):
    with scope(event=event):
        proposal = Submission.objects.create(
            event=event,
            submission_type=submission.submission_type,
            title='Private Proposal',
            state=SubmissionStates.SUBMITTED,
        )
        proposal.speakers.add(speaker)
    return proposal


@pytest.mark.django_db
def test_legacy_submitter_serializers_enforce_hidden_names(featured_setup):
    """Hidden speaker names stay hidden even when a caller enables can_view_speakers."""
    event = featured_setup['event']
    user1 = featured_setup['user1']
    sub1 = featured_setup['sub1']
    reviewer = User.objects.create_user(email='guard@example.com', password='pass', fullname='Guard Reviewer')
    with scope(event=event):
        team = event.organizer.teams.create(
            name='Guarded Reviewers', all_events=True, is_reviewer=True, force_hide_speaker_names=True
        )
        team.members.add(reviewer)
        event = Event.objects.get(pk=event.pk)
        django_request = APIRequestFactory().get('/')
        force_authenticate(django_request, user=reviewer)
        request = Request(django_request)
        context = {'request': request}

        speaker = LegacySubmitterOrgaSerializer(user1, event=event, context=context).data
        submission = LegacySubmissionReviewerSerializer(sub1, event=event, context=context, can_view_speakers=True).data

    assert dict(speaker) == {'code': user1.code}
    assert submission['speakers'] == []


@pytest.mark.django_db
def test_organizer_can_expand_speaker_submissions(organizer_client, featured_setup, team):
    team.can_change_submissions = True
    team.save()
    event = featured_setup['event']
    user1 = featured_setup['user1']
    sub1 = featured_setup['sub1']
    proposal = add_private_proposal(event, sub1, user1)
    detail_url = f'{event.api_urls.speakers}{user1.code}/?expand=submissions'

    listed = organizer_client.get(f'{event.api_urls.speakers}?expand=submissions', follow=True)
    assert listed.status_code == 200
    speaker = next(item for item in listed.json()['results'] if item['code'] == user1.code)
    assert 'email' in speaker
    assert {sub['code']: sub['title'] for sub in speaker['submissions']} == {
        sub1.code: sub1.title,
        proposal.code: proposal.title,
    }

    detail = organizer_client.get(detail_url, follow=True)
    assert detail.status_code == 200
    assert {sub['code'] for sub in detail.json()['submissions']} == {sub1.code, proposal.code}

    patched = organizer_client.patch(
        detail_url, data=json.dumps({'biography': 'Updated.'}), content_type='application/json'
    )
    assert patched.status_code == 200
    assert {sub['code'] for sub in patched.json()['submissions']} == {sub1.code, proposal.code}


@pytest.mark.django_db
@pytest.mark.parametrize('expand', ['submissions', '*', '~all'])
def test_expanded_speaker_submissions_after_schedule_release(client, featured_setup, expand):
    event = featured_setup['event']
    user1 = featured_setup['user1']
    sub1 = featured_setup['sub1']
    add_private_proposal(event, sub1, user1)
    _release_featured_schedule(event, (sub1,))

    response = client.get(f'{event.api_urls.speakers}{user1.code}/', {'expand': expand}, follow=True)
    assert response.status_code == 200
    assert [(sub['code'], sub['title']) for sub in response.json()['submissions']] == [(sub1.code, sub1.title)]


@pytest.mark.django_db
def test_nested_expansion_options_do_not_leak_between_requests(client, featured_setup):
    event = featured_setup['event']
    sub1 = featured_setup['sub1']
    url = f'{event.api_urls.speakers}{featured_setup["user1"].code}/'

    nested = client.get(url, {'expand': 'submissions.submission_type', 'omit': 'submissions.title'}, follow=True)
    assert nested.status_code == 200
    [submission] = nested.json()['submissions']
    assert submission['submission_type']['id'] == sub1.submission_type_id
    assert 'title' not in submission

    plain = client.get(url, {'expand': 'submissions'}, follow=True)
    assert plain.status_code == 200
    [submission] = plain.json()['submissions']
    assert submission['submission_type'] == sub1.submission_type_id
    assert submission['title'] == sub1.title


@pytest.mark.django_db
@pytest.mark.parametrize(
    ('team_fields', 'sees_private'),
    [
        ({'can_change_submissions': True}, True),
        ({'can_change_submissions': True, 'force_hide_speaker_names': True}, False),
        ({'can_change_submissions': False}, False),
    ],
)
def test_team_token_expanded_speaker_submissions(client, featured_setup, team_fields, sees_private):
    event = featured_setup['event']
    user1 = featured_setup['user1']
    sub1 = featured_setup['sub1']
    proposal = add_private_proposal(event, sub1, user1)
    _release_featured_schedule(event, (sub1,))
    with scope(event=event):
        team = event.organizer.teams.create(name='Expansion API', **team_fields)
        team.limit_events.add(event)
        token = TeamAPIToken.objects.create(team=team, name='Expansion API')
    headers = {'Authorization': f'Token {token.token}'}
    url = f'{event.api_urls.speakers}{user1.code}/'

    plain = client.get(url, headers=headers, follow=True)
    assert plain.json()['submissions'] == [sub1.code]

    expanded = client.get(url, {'expand': 'submissions'}, headers=headers, follow=True)
    assert expanded.status_code == 200
    expected = {sub1.code, proposal.code} if sees_private else {sub1.code}
    assert {sub['code'] for sub in expanded.json()['submissions']} == expected
