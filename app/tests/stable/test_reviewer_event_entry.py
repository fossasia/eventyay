"""Review-only members open Reviews from the dashboard and the events list."""

from datetime import timedelta

import pytest
from django.contrib.auth import get_user_model
from django.contrib.sessions.middleware import SessionMiddleware
from django.test import Client, RequestFactory
from django.urls import reverse
from django.utils import timezone

from eventyay.base.models import Event, Team
from eventyay.base.models.auth import StaffSession
from eventyay.eventyay_common.permissions import review_only_event_ids


User = get_user_model()


def _urls(event):
    kwargs = {'organizer': event.organizer.slug, 'event': event.slug}
    return (
        reverse('orga:reviews.dashboard', kwargs=kwargs),
        reverse('eventyay_common:event.index', kwargs=kwargs),
    )


def _member(email, organizer, event, **team_flags):
    person = User.objects.create_user(email=email, password='testpass123', fullname='Reviewer', locale='en')
    team = Team.objects.create(
        organizer=organizer,
        name=email,
        all_events=False,
        **team_flags,
    )
    team.limit_events.add(event)
    team.members.add(person)
    return person


def _request_for(user):
    request = RequestFactory().get('/')
    SessionMiddleware(lambda req: None).process_request(request)
    request.session.save()
    request.user = user
    return request


@pytest.mark.django_db
def test_review_only_is_exactly_the_reviewer_permission(organizer, event):
    reviewer = _member('only-reviewer@example.com', organizer, event, is_reviewer=True)
    other = _member('other-event@example.com', organizer, event, is_reviewer=True)
    exhibition = Team.objects.create(
        organizer=organizer,
        name='Exhibition',
        all_events=False,
        is_exhibition_reviewer=True,
    )
    exhibition.limit_events.add(event)
    exhibition.members.add(other)

    assert review_only_event_ids(reviewer, [event]) == frozenset({event.pk})
    assert review_only_event_ids(other, [event]) == frozenset()


@pytest.mark.django_db
def test_second_reviewer_team_stays_review_only(organizer, event):
    reviewer = _member('two-teams@example.com', organizer, event, is_reviewer=True)
    again = Team.objects.create(organizer=organizer, name='Also reviewers', all_events=True, is_reviewer=True)
    again.members.add(reviewer)

    assert review_only_event_ids(reviewer, [event]) == frozenset({event.pk})


@pytest.mark.django_db
def test_review_only_ignores_foreign_limited_events(organizer, event):
    now = timezone.now()
    other_organizer = organizer.__class__.objects.create(name='Other Org', slug='other-org')
    foreign_event = Event.objects.create(
        organizer=other_organizer,
        name='Foreign Event',
        slug='foreign-event',
        date_from=now + timedelta(days=10),
        date_to=now + timedelta(days=11),
        currency='USD',
        locale='en',
        is_public=True,
        live=True,
        email='test@example.com',
    )
    reviewer = _member('foreign-scope@example.com', organizer, event, is_reviewer=True)
    misconfigured = Team.objects.create(
        organizer=organizer,
        name='Misconfigured team',
        all_events=False,
        is_reviewer=True,
    )
    misconfigured.limit_events.add(foreign_event)
    misconfigured.members.add(reviewer)

    assert review_only_event_ids(reviewer, [event]) == frozenset({event.pk})
    assert review_only_event_ids(reviewer, [foreign_event]) == frozenset()


@pytest.mark.django_db
def test_review_only_does_not_leak_across_events(organizer, event):
    now = timezone.now()
    other_event = Event.objects.create(
        organizer=organizer,
        name='Other Event',
        slug='other-event',
        date_from=now + timedelta(days=10),
        date_to=now + timedelta(days=11),
        currency='USD',
        locale='en',
        is_public=True,
        live=True,
        email='test@example.com',
    )
    reviewer = _member('scoped-reviewer@example.com', organizer, event, is_reviewer=True)

    assert review_only_event_ids(reviewer, [event, other_event]) == frozenset({event.pk})


@pytest.mark.django_db
def test_platform_admin_with_only_reviewer_permission_is_review_only(organizer, event):
    admin = User.objects.create_user(
        email='platform-admin@example.com',
        password='testpass123',
        fullname='Platform Admin',
        locale='en',
        is_staff=True,
    )
    admin.is_administrator = True
    admin.save(update_fields=['is_administrator'])
    team = Team.objects.create(organizer=organizer, name='Reviewers', all_events=False, is_reviewer=True)
    team.limit_events.add(event)
    team.members.add(admin)

    assert review_only_event_ids(admin, [event]) == frozenset({event.pk})


@pytest.mark.django_db
def test_staff_session_open_the_event_dashboard(organizer, event):
    staff = User.objects.create_user(
        email='review-staff@example.com',
        password='testpass123',
        fullname='Staff Reviewer',
        locale='en',
        is_staff=True,
    )
    Team.objects.create(organizer=organizer, name='Staff reviewers', all_events=True, is_reviewer=True).members.add(
        staff
    )
    request = _request_for(staff)
    assert review_only_event_ids(staff, [event], request) == frozenset({event.pk})

    StaffSession.objects.create(user=staff, session_key=request.session.session_key, comment='test')
    staff = User.objects.get(pk=staff.pk)
    assert review_only_event_ids(staff, [event], request) == frozenset()


@pytest.mark.django_db
def test_dashboard_event_name_opens_reviews_for_platform_admin_reviewer(client, organizer, event):
    admin = User.objects.create_user(
        email='dash-admin-reviewer@example.com',
        password='testpass123',
        locale='en',
    )
    admin.is_administrator = True
    admin.save(update_fields=['is_administrator'])
    team = Team.objects.create(organizer=organizer, name='Admin reviewers', all_events=False, is_reviewer=True)
    team.limit_events.add(event)
    team.members.add(admin)
    client.force_login(admin)
    reviews_url, dashboard_url = _urls(event)

    response = client.get(reverse('eventyay_common:dashboard'))

    assert response.status_code == 200
    content = response.content.decode()
    assert f'href="{reviews_url}"' in content
    assert f'href="{dashboard_url}"' not in content


@pytest.mark.django_db
def test_platform_admin_talks_access_follows_admin_mode(client, organizer, event):
    admin = User.objects.create_user(
        email='talks-admin@example.com',
        password='testpass123',
        locale='en',
        is_staff=True,
    )
    admin.is_administrator = True
    admin.save(update_fields=['is_administrator'])
    team = Team.objects.create(organizer=organizer, name='Talks reviewers', all_events=False, is_reviewer=True)
    team.limit_events.add(event)
    team.members.add(admin)
    client.force_login(admin)

    kwargs = {'organizer': organizer.slug, 'event': event.slug}
    settings_url = reverse('orga:settings.event.view', kwargs=kwargs)
    reviews_url = reverse('orga:reviews.dashboard', kwargs=kwargs)

    assert client.get(reviews_url).status_code == 200
    assert client.get(settings_url).status_code in (403, 404)

    session = client.session
    session.save()
    StaffSession.objects.create(user=admin, session_key=session.session_key, comment='test')
    admin = User.objects.get(pk=admin.pk)
    admin.permission_cache.clear()
    admin.event_permission_cache.clear()

    assert client.get(settings_url).status_code == 200


@pytest.mark.django_db
def test_review_only_lookup_is_one_team_query_per_list(organizer, event, django_assert_num_queries):
    reviewer = _member('batch-reviewer@example.com', organizer, event, is_reviewer=True)
    with django_assert_num_queries(2):
        assert review_only_event_ids(reviewer, [event, event]) == frozenset({event.pk})


@pytest.mark.django_db
def test_dashboard_event_name_opens_reviews_for_reviewer(client, organizer, event):
    reviewer = _member('dash-reviewer@example.com', organizer, event, is_reviewer=True)
    client.force_login(reviewer)
    reviews_url, dashboard_url = _urls(event)

    response = client.get(reverse('eventyay_common:dashboard'))

    assert response.status_code == 200
    content = response.content.decode()
    assert f'href="{reviews_url}"' in content
    assert f'href="{dashboard_url}"' not in content
    talks_url = reverse('orga:event.dashboard', kwargs={'organizer': organizer.slug, 'event': event.slug})
    assert f'href="{talks_url}"' in content


@pytest.mark.django_db
def test_dashboard_event_name_stays_on_event_dashboard_for_organizer(organizer_client, organizer, event):
    reviews_url, dashboard_url = _urls(event)

    response = organizer_client.get(reverse('eventyay_common:dashboard'))

    assert response.status_code == 200
    content = response.content.decode()
    assert f'href="{dashboard_url}"' in content
    assert f'href="{reviews_url}"' not in content


@pytest.mark.django_db
def test_dashboard_event_name_stays_on_event_dashboard_with_a_second_permission(client, organizer, event):
    reviewer = _member('dash-both@example.com', organizer, event, is_reviewer=True)
    exhibition = Team.objects.create(
        organizer=organizer,
        name='Exhibition reviewers',
        all_events=False,
        is_exhibition_reviewer=True,
    )
    exhibition.limit_events.add(event)
    exhibition.members.add(reviewer)
    client.force_login(reviewer)
    reviews_url, dashboard_url = _urls(event)

    response = client.get(reverse('eventyay_common:dashboard'))

    assert response.status_code == 200
    content = response.content.decode()
    assert f'href="{dashboard_url}"' in content
    assert f'href="{reviews_url}"' not in content


@pytest.mark.django_db
def test_events_list_name_follows_the_same_rule(organizer_client, organizer, event):
    reviewer = _member('list-reviewer@example.com', organizer, event, is_reviewer=True)
    reviews_url, dashboard_url = _urls(event)
    reviewer_client = Client()
    reviewer_client.force_login(reviewer)

    reviewer_page = reviewer_client.get(reverse('eventyay_common:events'))
    assert reviewer_page.status_code == 200
    reviewer_html = reviewer_page.content.decode()
    assert f'href="{reviews_url}"' in reviewer_html
    assert f'href="{dashboard_url}"' not in reviewer_html

    organizer_page = organizer_client.get(reverse('eventyay_common:events'))
    assert organizer_page.status_code == 200
    organizer_html = organizer_page.content.decode()
    assert f'href="{dashboard_url}"' in organizer_html
    assert f'href="{reviews_url}"' not in organizer_html
