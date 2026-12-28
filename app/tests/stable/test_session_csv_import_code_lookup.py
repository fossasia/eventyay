from datetime import timedelta

import pytest
from django.core.files.base import ContentFile
from django.utils import timezone
from django_scopes import scope, scopes_disabled
from eventyay.base.models import CachedFile, Event, Submission, SubmissionType
from eventyay.base.models.submission import SubmissionStates
from eventyay.base.services.talkimport import import_submission_records, import_submissions


@pytest.fixture
def submission_type(event) -> SubmissionType:
    with scope(event=event):
        return SubmissionType.objects.create(event=event, name='Workshop')


@pytest.fixture
def other_event(db, organizer) -> Event:
    now = timezone.now()
    return Event.objects.create(
        organizer=organizer,
        name='Other Event',
        slug='otherevent',
        date_from=now + timedelta(days=60),
        date_to=now + timedelta(days=62),
        currency='USD',
        locale='en',
        is_public=True,
        live=True,
        email='other@example.com',
    )


@pytest.mark.django_db
def test_csv_import_distinct_codes_with_same_title(event, user, submission_type) -> None:
    csv_content = b'Title,Code,Abstract\nWorkshop,WORKA,First workshop\nWorkshop,WORKB,Second workshop\n'
    cached = CachedFile.objects.create(type='text/csv', filename='sessions.csv')
    cached.file.save('sessions.csv', ContentFile(csv_content))

    result = import_submissions(
        event=event.pk,
        fileid=str(cached.id),
        settings={'title': 'csv:Title', 'code': 'csv:Code', 'abstract': 'csv:Abstract'},
        locale='en',
        user_id=user.pk,
    )

    assert result == {'created': 2, 'updated': 0, 'skipped': 0, 'errors': []}
    with scope(event=event):
        sessions = {sub.code: sub for sub in Submission.objects.filter(event=event)}
        assert set(sessions.keys()) == {'WORKA', 'WORKB'}
        assert sessions['WORKA'].title == 'Workshop'
        assert sessions['WORKA'].abstract == 'First workshop'
        assert sessions['WORKB'].title == 'Workshop'
        assert sessions['WORKB'].abstract == 'Second workshop'


@pytest.mark.django_db
def test_distinct_codes_with_same_title_create_separate_sessions(event, user, submission_type) -> None:
    records = [
        {'title': 'Workshop', 'code': 'WORKA', 'abstract': 'First workshop'},
        {'title': 'Workshop', 'code': 'WORKB', 'abstract': 'Second workshop'},
    ]

    result = import_submission_records(event, records, user)

    assert result == {'created': 2, 'updated': 0, 'skipped': 0, 'errors': []}
    with scope(event=event):
        sessions = {sub.code: sub for sub in Submission.objects.filter(event=event)}
        assert set(sessions.keys()) == {'WORKA', 'WORKB'}
        assert sessions['WORKA'].title == 'Workshop'
        assert sessions['WORKA'].abstract == 'First workshop'
        assert sessions['WORKB'].title == 'Workshop'
        assert sessions['WORKB'].abstract == 'Second workshop'


@pytest.mark.django_db
def test_reimport_matching_code_updates_existing_session(event, user, submission_type) -> None:
    first = import_submission_records(
        event,
        [{'title': 'Workshop', 'code': 'WORKA', 'abstract': 'First workshop'}],
        user,
    )
    second = import_submission_records(
        event,
        [{'title': 'Workshop', 'code': 'worka', 'abstract': 'Updated workshop'}],
        user,
    )

    assert first == {'created': 1, 'updated': 0, 'skipped': 0, 'errors': []}
    assert second == {'created': 0, 'updated': 1, 'skipped': 0, 'errors': []}
    with scope(event=event):
        sub = Submission.objects.get(event=event)
        assert sub.code == 'WORKA'
        assert sub.abstract == 'Updated workshop'


@pytest.mark.django_db
def test_row_without_code_falls_back_to_title_matching(event, user, submission_type) -> None:
    first = import_submission_records(
        event,
        [{'title': 'Workshop', 'code': '', 'abstract': 'First workshop'}],
        user,
    )
    second = import_submission_records(
        event,
        [{'title': 'Workshop', 'code': '', 'abstract': 'Updated workshop'}],
        user,
    )

    assert first == {'created': 1, 'updated': 0, 'skipped': 0, 'errors': []}
    assert second == {'created': 0, 'updated': 1, 'skipped': 0, 'errors': []}
    with scope(event=event):
        sub = Submission.objects.get(event=event)
        assert sub.title == 'Workshop'
        assert sub.abstract == 'Updated workshop'


@pytest.mark.django_db
@pytest.mark.parametrize(
    'other_state',
    [SubmissionStates.SUBMITTED, SubmissionStates.DRAFT, SubmissionStates.DELETED],
)
def test_cross_event_reimport_falls_back_to_title_when_code_exists_elsewhere(
    event, other_event, user, submission_type, other_state
) -> None:
    with scope(event=other_event):
        other_type = SubmissionType.objects.create(event=other_event, name='Workshop')
        other_sub = Submission.all_objects.create(
            event=other_event,
            code='EXT01',
            title='Shared Workshop',
            abstract='Original event abstract',
            submission_type=other_type,
            state=other_state,
        )

    first = import_submission_records(
        event,
        [{'title': 'Shared Workshop', 'code': 'EXT01', 'abstract': 'First import'}],
        user,
    )
    second = import_submission_records(
        event,
        [{'title': 'Shared Workshop', 'code': 'EXT01', 'abstract': 'Updated import'}],
        user,
    )

    assert first == {'created': 1, 'updated': 0, 'skipped': 0, 'errors': []}
    assert second == {'created': 0, 'updated': 1, 'skipped': 0, 'errors': []}
    with scope(event=event):
        imported = Submission.objects.get(event=event)
        assert imported.code != 'EXT01'
        assert imported.title == 'Shared Workshop'
        assert imported.abstract == 'Updated import'
    with scopes_disabled():
        other_sub.refresh_from_db()
        assert other_sub.abstract == 'Original event abstract'


@pytest.mark.django_db
@pytest.mark.parametrize('hidden_state', [SubmissionStates.DRAFT, SubmissionStates.DELETED])
def test_hidden_code_in_same_event_does_not_overwrite_active_session_with_same_title(
    event, user, submission_type, hidden_state
) -> None:
    with scope(event=event):
        active = Submission.objects.create(
            event=event,
            code='WORKA',
            title='Workshop',
            abstract='Active workshop',
            submission_type=submission_type,
            state=SubmissionStates.SUBMITTED,
        )
        Submission.all_objects.create(
            event=event,
            code='WORKB',
            title='Old Workshop',
            abstract='Hidden workshop',
            submission_type=submission_type,
            state=hidden_state,
        )

    result = import_submission_records(
        event,
        [{'title': 'Workshop', 'code': 'WORKB', 'abstract': 'New workshop'}],
        user,
    )

    assert result == {'created': 1, 'updated': 0, 'skipped': 0, 'errors': []}
    with scope(event=event):
        active.refresh_from_db()
        assert active.abstract == 'Active workshop'
        assert Submission.objects.filter(event=event).count() == 2
        created = Submission.objects.exclude(pk=active.pk).get()
        assert created.title == 'Workshop'
        assert created.abstract == 'New workshop'
        assert created.code != 'WORKB'
