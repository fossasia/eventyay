import datetime as dt

import pytest
from bs4 import BeautifulSoup
from django.contrib.contenttypes.models import ContentType
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils.timezone import now
from django_scopes import scope, scopes_disabled

from eventyay.base.models import Team, User
from eventyay.base.models.log import LogEntry
from eventyay.base.models.profile import SpeakerProfile
from eventyay.base.models.submission import Submission, SubmissionStates



@pytest.mark.parametrize("test_user", ("orga", "speaker", "None"))
@pytest.mark.django_db
def test_main_dashboard_access(orga_user, orga_client, speaker, event, test_user):
    url = reverse('eventyay_common:dashboard')
    if test_user == "speaker":
        orga_client.force_login(speaker)
    elif test_user == "None":
        orga_client.logout()

    response = orga_client.get(url, follow=True)

    if test_user == 'None':
        current_url = response.redirect_chain[-1][0]
        assert 'login' in current_url
    else:
        assert response.status_code == 200


@pytest.mark.parametrize(
    "test_user", ("orga", "speaker", "superuser", "reviewer", "None")
)
@pytest.mark.parametrize("query", ("", "?q=e"))
@pytest.mark.django_db
def test_event_dashboard(
    orga_user, orga_client, review_user, speaker, event, test_user, slot, query
):
    from eventyay.base.models.log import ActivityLog

    ActivityLog.objects.create(
        event=event,
        person=speaker,
        content_object=slot.submission,
        action_type="eventyay.submission.create",
    )
    if test_user == "speaker":
        orga_client.force_login(speaker)
    elif test_user == "None":
        orga_client.logout()
    elif test_user == "superuser":
        orga_user.is_administrator = True
        orga_user.save()
    elif test_user == "reviewer":
        with scope(event=event):
            event.active_review_phase.can_see_speaker_names = False
            event.active_review_phase.save()
        orga_client.force_login(review_user)

    response = orga_client.get(event.orga_urls.base + query, follow=True)

    if test_user == "speaker":
        assert response.status_code == 404
        assert event.slug not in response.text
    elif test_user == "orga":
        assert response.status_code == 200
        assert event.slug in response.text
        assert speaker.fullname in response.text
    elif test_user == "superuser":
        assert response.status_code == 200
        assert event.slug in response.text, response.text
        assert speaker.fullname in response.text
    elif test_user == "reviewer":
        assert not review_user.has_perm("person.orga_list_speakerprofile", event)
        assert response.status_code == 200
        assert event.slug in response.text, response.text
        assert speaker.fullname not in response.text
    else:
        current_url = response.redirect_chain[-1][0]
        assert "login" in current_url


@pytest.mark.parametrize("test_user", ("orga", "speaker", "superuser", "None"))
@pytest.mark.django_db
def test_dashboard_organiser_list(
    orga_user, orga_client, speaker, event, other_event, test_user
):
    if test_user == "speaker":
        orga_client.force_login(speaker)
    elif test_user == "None":
        orga_client.logout()
    elif test_user == "superuser":
        orga_user.is_administrator = True
        orga_user.save()

    response = orga_client.get(reverse("orga:organiser.list"), follow=True)

    if test_user == "speaker":
        assert response.status_code == 404, response.status_code
    elif test_user == "orga":
        assert event.organiser.name in response.text
        assert other_event.organiser.name not in response.text
    elif test_user == "superuser":
        assert event.organiser.name in response.text, response.text
        assert other_event.organiser.name in response.text, response.text
    else:
        current_url = response.redirect_chain[-1][0]
        assert "login" in current_url


@pytest.mark.django_db
def test_event_dashboard_with_talks(event, orga_client, review_user, review, slot):
    with scope(event=event):
        event.cfp.deadline = now()
        event.save()
    response = orga_client.get(event.orga_urls.base)
    assert response.status_code == 200


@pytest.mark.django_db
def test_event_dashboard_with_accepted(
    event, orga_client, review_user, review, slot, accepted_submission
):
    with scope(event=event):
        event.cfp.deadline = now()
        event.save()
    response = orga_client.get(event.orga_urls.base)
    assert response.status_code == 200


@pytest.mark.django_db
@pytest.mark.parametrize(
    "start_diff,end_diff",
    (
        (0, 0),
        (-3, -3),
        (3, 3),
    ),
)
def test_event_dashboard_different_times(event, orga_client, start_diff, end_diff):
    with scope(event=event):
        today = now().date()
        event.date_from = today + dt.timedelta(days=start_diff)
        event.date_end = today + dt.timedelta(days=end_diff)
        event.save()
    response = orga_client.get(event.orga_urls.base)
    assert response.status_code == 200


@pytest.mark.django_db
def test_event_dashboard_internal_note_uses_settings_not_comment(event, orga_client):
    with scope(event=event):
        event.comment = 'tickets comment'
        event.save(update_fields=['comment'])

    response = orga_client.post(
        event.orga_urls.base,
        {'internal_note': 'talks organizer note'},
        follow=True,
    )
    assert response.status_code == 200
    with scope(event=event):
        event.refresh_from_db()
        assert event.comment == 'tickets comment'
        assert event.settings.get('orga_internal_note') == 'talks organizer note'
        assert LogEntry.objects.filter(event=event, action_type='eventyay.orga.internal_note').exists()

    page = orga_client.get(event.orga_urls.base)
    assert 'talks organizer note' in page.text
    assert 'tickets comment' not in page.text


@pytest.mark.django_db
def test_event_dashboard_includes_schedule_releases(event, orga_client, orga_user):
    with scope(event=event):
        LogEntry.objects.create(
            event=event,
            user=orga_user,
            content_object=event,
            action_type='eventyay.schedule.release',
            data='{}',
        )

    response = orga_client.get(event.orga_urls.base)
    assert response.status_code == 200
    assert 'Schedule' in response.text
    assert '<div></div>' not in response.text


@pytest.mark.django_db
def test_event_dashboard_skips_stale_log_content_types(event, orga_client, orga_user, slot):
    with scope(event=event):
        valid_log = LogEntry.objects.create(
            event=event,
            user=orga_user,
            content_object=slot.submission,
            action_type='eventyay.submission.create',
            data='{}',
        )
        stale_ct = ContentType.objects.create(app_label='gone_app', model='ghostmodel')
        stale_log = LogEntry.all.create(
            event=event,
            user=orga_user,
            content_type=stale_ct,
            object_id=1,
            action_type='eventyay.submission.update',
            data='{}',
            visible=True,
        )

    response = orga_client.get(event.orga_urls.base)
    assert response.status_code == 200
    activity_ids = {entry.pk for entry in response.context_data['recent_talk_activity']}
    assert valid_log.pk in activity_ids
    assert stale_log.pk not in activity_ids


@pytest.mark.django_db
def test_dashboard_without_session_event_boundary(event, other_event, orga_client, speaker):
    from eventyay.base.models.submission import SubmissionType

    with scope(event=event):
        SpeakerProfile.objects.create(event=event, user=speaker)
        st1 = SubmissionType.objects.create(event=event, name='Type 1')
        sub1 = Submission.objects.create(event=event, submission_type=st1, state=SubmissionStates.REJECTED, title='talk 1')
        sub1.speakers.add(speaker)

    with scope(event=other_event):
        SpeakerProfile.objects.create(event=other_event, user=speaker)
        st2 = SubmissionType.objects.create(event=other_event, name='Type 2')
        sub2 = Submission.objects.create(event=other_event, submission_type=st2, state=SubmissionStates.ACCEPTED, title='talk 2')
        sub2.speakers.add(speaker)

    response = orga_client.get(event.orga_urls.base)
    assert response.status_code == 200
    speaker_readiness = response.context_data['speaker_readiness']
    assert speaker_readiness['without_session'] == 1


@pytest.mark.django_db
def test_teams_link_requires_organizer_settings(orga_client, orga_user, event):
    teams_url = event.organizer.orga_urls.teams
    with scopes_disabled():
        event_settings_user = User.objects.create_user(
            password='eventsettings',
            email='event-settings@orga.org',
            fullname='Event Settings',
        )
        team = Team.objects.create(
            organizer=event.organizer,
            name='Event settings only',
            can_change_event_settings=True,
            can_change_submissions=True,
            can_change_organizer_settings=False,
        )
        team.limit_events.add(event)
        team.members.add(event_settings_user)

    orga_client.force_login(event_settings_user)
    response = orga_client.get(event.orga_urls.base)
    assert response.status_code == 200
    assert response.context_data['can_view_teams'] is False
    timeline_urls = [
        link.get('url')
        for step in response.context_data['timeline']
        for link in step.get('links', [])
    ]
    assert teams_url not in timeline_urls

    orga_client.force_login(orga_user)
    response = orga_client.get(event.orga_urls.base)
    assert response.status_code == 200
    assert response.context_data['can_view_teams'] is True
    assert teams_url in response.content.decode()


@pytest.mark.parametrize(
    'permissions,expected_count',
    [
        ((), 0),
        (('can_update_submission',), 1),
        (('can_update_submission', 'can_view_schedule'), 2),
        (('can_update_submission', 'can_view_schedule', 'can_list_speaker'), 3),
        (('can_update_submission', 'can_view_schedule', 'can_list_speaker', 'can_send_mail'), 4),
    ],
)
@pytest.mark.django_db
def test_dashboard_action_cards_and_upcoming_dom_order(event, permissions, expected_count):
    context = {
        'request': type('Req', (), {'event': event})(),
        'can_update_submission': 'can_update_submission' in permissions,
        'can_view_schedule': 'can_view_schedule' in permissions,
        'can_list_speaker': 'can_list_speaker' in permissions,
        'can_send_mail': 'can_send_mail' in permissions,
        'action_required': {
            'unconfirmed_sessions': 1,
            'unscheduled_sessions': 2,
            'incomplete_speakers': 3,
            'pending_notifications': 4,
        },
        'upcoming_items': [],
    }
    html = render_to_string('orga/includes/dashboard_action_cards.html', context)
    soup = BeautifulSoup(html, 'html.parser')

    attention_layout = soup.select_one('.td-attention-layout')
    assert attention_layout is not None

    direct_children = [el for el in attention_layout.find_all(recursive=False)]
    assert len(direct_children) == 2
    assert 'td-action-grid' in direct_children[0].get('class', [])
    assert 'td-upcoming-card' in direct_children[1].get('class', [])

    action_cards = direct_children[0].select(':scope > .td-action-card')
    assert len(action_cards) == expected_count


@pytest.mark.django_db
def test_event_dashboard_renders_action_cards_by_role(orga_client, orga_user, review_user, event):
    orga_client.force_login(orga_user)
    orga_response = orga_client.get(event.orga_urls.base)
    assert orga_response.status_code == 200
    orga_soup = BeautifulSoup(orga_response.content, 'html.parser')
    assert len(orga_soup.select('.td-attention-layout > .td-action-grid > .td-action-card')) == 4
    assert orga_soup.select_one('.td-attention-layout > .td-action-grid + .td-upcoming-card') is not None

    orga_client.force_login(review_user)
    review_response = orga_client.get(event.orga_urls.base)
    assert review_response.status_code == 200
    review_soup = BeautifulSoup(review_response.content, 'html.parser')
    assert len(review_soup.select('.td-attention-layout > .td-action-grid > .td-action-card')) == 2
    assert review_soup.select_one('.td-attention-layout > .td-action-grid + .td-upcoming-card') is not None


