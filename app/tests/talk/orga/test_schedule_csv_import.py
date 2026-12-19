import csv
from io import BytesIO, StringIO

import pytest
from django.core.files.base import ContentFile
from django.utils.translation import override
from django_scopes import scope, scopes_disabled

from eventyay.base.models import CachedFile, Event, Room, SpeakerProfile, Submission, TalkQuestion, User
from eventyay.base.services.orderimport import parse_csv
from eventyay.base.services.talkimport import (
    ImportExecutionError,
    _set_question_answer,
    import_submission_records,
    import_submissions,
)
from eventyay.orga.forms.schedule import ScheduleExportForm


HEADERS = ['ID', 'Title', 'Abstract', 'Duration', 'Speaker names', 'Session type', 'Room']
DEEPAK_ABSTRACT = 'He said "hello", then we built an app'
ALOSH_ABSTRACT = 'Another talk with "escaped, quotes" and more text'


def export_style_csv(rows, delimiter=',', headers=None):
    """Build CSV the same way schedule export does: unquoted headers, QUOTE_MINIMAL."""
    fieldnames = headers or HEADERS
    output = StringIO()
    writer = csv.DictWriter(output, fieldnames=fieldnames, delimiter=delimiter)
    writer.writeheader()
    writer.writerows(rows)
    return output.getvalue()


def parse_rows(content: str):
    parsed = parse_csv(BytesIO(content.encode('utf-8')))
    assert parsed is not None
    return list(parsed)


def session_row(*, title, abstract, duration, speaker, session_type='Talk (30 minutes)', room='Main Hall', code='ABC12'):
    return {
        'ID': code,
        'Title': title,
        'Abstract': abstract,
        'Duration': duration,
        'Speaker names': speaker,
        'Session type': session_type,
        'Room': room,
    }


def test_parse_csv_accepts_single_column_files():
    rows = parse_rows('ID\nABC12\nXYZ99\n')
    assert [row['ID'] for row in rows] == ['ABC12', 'XYZ99']


def test_parse_csv_keeps_escaped_quotes_with_unquoted_headers():
    content = export_style_csv(
        [
            session_row(
                title="Deepak's Session",
                abstract=DEEPAK_ABSTRACT,
                duration=1,
                speaker='Deepak Koul',
                code='DPK01',
            ),
            session_row(
                title="Alosh's Session",
                abstract=ALOSH_ABSTRACT,
                duration=15,
                speaker='Alosh Denny',
                session_type='Workshop',
                room='Room B',
                code='ALS15',
            ),
        ]
    )

    rows = parse_rows(content)
    assert len(rows) == 2

    deepak, alosh = rows
    assert deepak['Abstract'] == DEEPAK_ABSTRACT
    assert deepak['Duration'] == '1'
    assert deepak['Speaker names'] == 'Deepak Koul'
    assert deepak['Session type'] == 'Talk (30 minutes)'
    assert deepak['Room'] == 'Main Hall'

    assert alosh['Abstract'] == ALOSH_ABSTRACT
    assert alosh['Duration'] == '15'
    assert alosh['Speaker names'] == 'Alosh Denny'
    assert alosh['Session type'] == 'Workshop'
    assert alosh['Room'] == 'Room B'


def test_parse_csv_keeps_multiline_quoted_abstract():
    abstract = 'Line one with "quotes", and a comma.\nLine two still belongs here.'
    content = export_style_csv(
        [session_row(title='Multiline talk', abstract=abstract, duration=30, speaker='Nami')]
    )

    rows = parse_rows(content)
    assert len(rows) == 1
    assert rows[0]['Abstract'] == abstract
    assert rows[0]['Speaker names'] == 'Nami'
    assert rows[0]['Duration'] == '30'


def test_parse_csv_keeps_semicolon_delimited_quoted_fields():
    content = export_style_csv(
        [
            session_row(
                title="Deepak's Session",
                abstract=DEEPAK_ABSTRACT,
                duration=1,
                speaker='Deepak Koul',
            )
        ],
        delimiter=';',
    )

    rows = parse_rows(content)
    assert len(rows) == 1
    assert rows[0]['Abstract'] == DEEPAK_ABSTRACT
    assert rows[0]['Speaker names'] == 'Deepak Koul'
    assert rows[0]['Duration'] == '1'


def test_parse_csv_returns_every_row_of_a_21_session_file():
    rows_in = [
        session_row(
            title=f'Session {index}',
            abstract=f'Abstract {index} mentions "quotes", then continues.',
            duration=1 if index == 1 else 15 if index == 15 else 30,
            speaker='Deepak Koul' if index == 1 else 'Alosh Denny' if index == 15 else f'Speaker {index}',
            code=f'S{index:02d}',
        )
        for index in range(1, 22)
    ]
    content = export_style_csv(rows_in)

    rows = parse_rows(content)
    assert len(rows) == 21
    assert rows[0]['Speaker names'] == 'Deepak Koul'
    assert rows[0]['Duration'] == '1'
    assert rows[14]['Speaker names'] == 'Alosh Denny'
    assert rows[14]['Duration'] == '15'
    assert all(row['Room'] == 'Main Hall' for row in rows)


@pytest.mark.django_db
def test_schedule_export_roundtrip_keeps_quoted_abstract_columns(event, speaker):
    with scope(event=event):
        speaker.fullname = 'Deepak Koul'
        speaker.save(update_fields=['fullname'])
        submission = Submission.objects.create(
            event=event,
            title="Deepak's Session",
            abstract=DEEPAK_ABSTRACT,
            duration=1,
            submission_type=event.cfp.default_type,
            content_locale='en',
        )
        submission.speakers.add(speaker)

        form = ScheduleExportForm(
            event=event,
            data={
                'export_format': 'csv',
                'target': ['all'],
                'title': True,
                'abstract': True,
                'duration': True,
                'speaker_names': True,
                'submission_type': True,
            },
        )
        assert form.is_valid(), form.errors
        response = form.export_data()

    rows = parse_rows(response.content.decode('utf-8-sig'))
    assert len(rows) == 1
    exported = rows[0]
    assert exported['Abstract'] == DEEPAK_ABSTRACT
    assert exported['Speaker names'] == 'Deepak Koul'
    assert str(exported['Duration']) == '1'


@pytest.mark.django_db
def test_schedule_csv_export_adds_utf8_bom_and_preserves_unicode(event):
    with scope(event=event):
        form = ScheduleExportForm(event=event)
        form.cleaned_data = {'data_delimiter': 'comma'}
        response = form.csv_export(
            [
                {
                    'Title': 'Don’t record this session.',
                    'Speaker': 'José',
                    'Reviewer': 'François',
                    'City': '東京',
                }
            ]
        )

    assert response.content.startswith(b'\xef\xbb\xbf')
    assert response.content.count(b'\xef\xbb\xbf') == 1
    content = response.content.decode('utf-8-sig')
    rows = list(csv.DictReader(StringIO(content)))
    assert list(rows[0]) == ['Title', 'Speaker', 'Reviewer', 'City']
    assert rows == [
        {
            'Title': 'Don’t record this session.',
            'Speaker': 'José',
            'Reviewer': 'François',
            'City': '東京',
        }
    ]


@pytest.mark.django_db
def test_schedule_import_does_not_create_numeric_speakers(event, orga_user):
    with scopes_disabled():
        target = Event.objects.create(
            name='Going Merry',
            slug='going-merry',
            email='merry@example.org',
            date_from=event.date_from,
            date_to=event.date_to,
            organizer=event.organiser,
        )

    content = export_style_csv(
        [
            session_row(
                title="Deepak's Session",
                abstract=DEEPAK_ABSTRACT,
                duration=1,
                speaker='Deepak Koul',
                code='DPK01',
            ),
            session_row(
                title="Alosh's Session",
                abstract=ALOSH_ABSTRACT,
                duration=15,
                speaker='Alosh Denny',
                session_type='Workshop',
                room='Room B',
                code='ALS15',
            ),
        ]
    )
    cached = CachedFile.objects.create(type='text/csv', filename='sessions.csv')
    cached.file.save('sessions.csv', ContentFile(content.encode('utf-8')))

    settings = {
        'title': 'csv:Title',
        'abstract': 'csv:Abstract',
        'duration': 'csv:Duration',
        'speakers': 'csv:Speaker names',
        'submission_type': 'csv:Session type',
        'room': 'csv:Room',
    }
    result = import_submissions(
        event=target.pk,
        fileid=str(cached.id),
        settings=settings,
        locale='en',
        user_id=orga_user.pk,
    )

    assert result['created'] == 2
    assert result['skipped'] == 0

    with scope(event=target):
        speaker_names = set(
            SpeakerProfile.objects.filter(event=target).values_list('user__fullname', flat=True)
        )
        assert speaker_names == {'Deepak Koul', 'Alosh Denny'}
        assert '1' not in speaker_names
        assert '15' not in speaker_names

        deepak_talk = Submission.objects.get(event=target, title="Deepak's Session")
        alosh_talk = Submission.objects.get(event=target, title="Alosh's Session")
        assert deepak_talk.abstract == DEEPAK_ABSTRACT
        assert alosh_talk.abstract == ALOSH_ABSTRACT
        assert list(deepak_talk.speakers.values_list('fullname', flat=True)) == ['Deepak Koul']
        assert list(alosh_talk.speakers.values_list('fullname', flat=True)) == ['Alosh Denny']
        room_names = {str(room.name) for room in Room.objects.filter(event=target)}
        assert 'Main Hall' in room_names
        assert 'Room B' in room_names


@pytest.mark.django_db
def test_import_submission_records_keep_quoted_speaker_columns(event, orga_user):
    records = parse_rows(
        export_style_csv(
            [
                session_row(
                    title="Deepak's Session",
                    abstract=DEEPAK_ABSTRACT,
                    duration=1,
                    speaker='Deepak Koul',
                )
            ]
        )
    )
    mapped = [
        {
            'title': row['Title'],
            'abstract': row['Abstract'],
            'duration': row['Duration'],
            'speakers': row['Speaker names'],
            'submission_type': row['Session type'],
            'room': row['Room'],
        }
        for row in records
    ]

    with scope(event=event):
        result = import_submission_records(event, mapped, orga_user)
        assert result['created'] == 1
        assert result['skipped'] == 0
        submission = Submission.objects.get(event=event, title="Deepak's Session")
        assert submission.abstract == DEEPAK_ABSTRACT
        assert list(submission.speakers.values_list('fullname', flat=True)) == ['Deepak Koul']
        assert not User.objects.filter(fullname='1').exists()


@pytest.mark.django_db
@pytest.mark.parametrize('variant', ('choices', 'multiple_choice', 'select'))
@pytest.mark.parametrize('locale,value,error', [
    ('en', ' OTHER ', 'ambiguous'),
    ('en', 'Vegn', 'Unknown choice'),
    ('de', 'Unbekannt', 'Unknown choice'),
    ('en', 'Unique', None),
    ('de', 'Andere', None),
])
def test_csv_import_rejects_invalid_translated_answers(
    event, orga_user, submission, variant, locale, value, error,
):
    """Reject unknown or ambiguous choices before saving any changes to a row."""
    with scope(event=event):
        question = TalkQuestion.objects.create(event=event, question='Choice', variant=variant, target='submission')
        first = question.options.create(answer={'en': 'Other', 'de': 'Andere'}, position=1)
        question.options.create(answer={'en': ' other ', 'de': 'Sonstige'}, position=2)
        unique = question.options.create(answer={'en': 'Unique', 'de': 'Einzigartig'}, position=3)
        answer = question.answers.create(submission=submission, answer='Original')
        answer.options.add(unique)
        original_title = submission.title

    content = export_style_csv(
        [{'ID': submission.code, 'Title': 'Updated title', 'Choice': value}],
        headers=['ID', 'Title', 'Choice'],
    )
    cached = CachedFile.objects.create(type='text/csv', filename='choices.csv')
    cached.file.save('choices.csv', ContentFile(content.encode('utf-8')))
    result = import_submissions(
        event=event.pk, fileid=str(cached.pk), locale=locale, user_id=orga_user.pk,
        settings={'code': 'csv:ID', 'title': 'csv:Title', f'question_{question.pk}': 'csv:Choice'},
    )

    with scope(event=event):
        submission.refresh_from_db()
        answer.refresh_from_db()
        if error:
            assert result['skipped'] == 1
            assert result['updated'] == 0
            assert error.lower() in str(result['errors'][0]).lower()
            assert submission.title == original_title
            assert answer.answer == 'Original'
            assert list(answer.options.values_list('pk', flat=True)) == [unique.pk]
        else:
            assert result['updated'] == 1
            assert result['skipped'] == 0
            assert not result['errors']
            assert submission.title == 'Updated title'
            expected = first if locale == 'de' else unique
            assert list(answer.options.values_list('pk', flat=True)) == [expected.pk]


@pytest.mark.django_db
@pytest.mark.parametrize('variant', ('choices', 'multiple_choice', 'select'))
@pytest.mark.parametrize('value,error', [('Other', 'ambiguous'), ('Vegn', 'Unknown choice')])
def test_import_answer_rejects_invalid_choices_without_cache(event, submission, variant, value, error):
    """Uncached imports preserve answers when a choice is unknown or ambiguous."""
    with scope(event=event), override('en'):
        question = TalkQuestion.objects.create(event=event, question='Choice', variant=variant, target='submission')
        first = question.options.create(answer={'en': 'Other', 'de': 'Andere'}, position=1)
        question.options.create(answer={'en': 'Other', 'de': 'Sonstige'}, position=2)
        answer = question.answers.create(submission=submission, answer='Original')
        answer.options.add(first)
        with pytest.raises(ImportExecutionError, match=error):
            _set_question_answer(question.pk, value, submission=submission, event=event)
        answer.refresh_from_db()
        assert answer.answer == 'Original'
        assert list(answer.options.values_list('pk', flat=True)) == [first.pk]


@pytest.mark.django_db
@pytest.mark.parametrize('invalid_label', ('Other', 'Vegn'))
def test_csv_import_skips_new_invalid_row_and_continues(event, orga_user, invalid_label):
    """A checkbox answer containing an invalid label must reject the whole row."""
    with scope(event=event):
        question = TalkQuestion.objects.create(
            event=event, question='Choice', variant='multiple_choice', target='submission',
        )
        question.options.create(answer={'en': 'Other', 'de': 'Andere'}, position=1)
        question.options.create(answer={'en': 'Other', 'de': 'Sonstige'}, position=2)
        unique = question.options.create(answer='Unique', position=3)
    content = export_style_csv([
        {'Title': 'Rejected session', 'Choice': f'Unique, {invalid_label}'},
        {'Title': 'Imported session', 'Choice': 'Unique'},
    ], headers=['Title', 'Choice'])
    cached = CachedFile.objects.create(type='text/csv', filename='choices.csv')
    cached.file.save('choices.csv', ContentFile(content.encode('utf-8')))
    result = import_submissions(
        event=event.pk, fileid=str(cached.pk), locale='en', user_id=orga_user.pk,
        settings={'title': 'csv:Title', f'question_{question.pk}': 'csv:Choice'},
    )
    assert result['created'] == 1
    assert result['skipped'] == 1
    assert len(result['errors']) == 1
    assert 'Row 2:' in str(result['errors'][0])
    with scope(event=event):
        assert not Submission.objects.filter(title='Rejected session').exists()
        answer = question.answers.get(submission__title='Imported session')
        assert list(answer.options.values_list('pk', flat=True)) == [unique.pk]


@pytest.mark.django_db
@pytest.mark.parametrize('variant', ('choices', 'multiple_choice', 'select'))
def test_csv_import_creates_choices_for_new_mapped_fields(event, orga_user, variant):
    """Allow new CSV fields to generate choices without bypassing label validation."""
    content = export_style_csv([
        {'Title': 'First mapped session', 'Choice': 'New'},
        {'Title': 'Second mapped session', 'Choice': 'New'},
    ], headers=['Title', 'Choice'])
    cached = CachedFile.objects.create(type='text/csv', filename='new-choices.csv')
    cached.file.save('new-choices.csv', ContentFile(content.encode('utf-8')))
    result = import_submissions(
        event=event.pk, fileid=str(cached.pk), locale='en', user_id=orga_user.pk,
        settings={
            'title': 'csv:Title',
            'new_questions': [{
                'header': 'Choice', 'label': 'Imported choice', 'variant': variant, 'mapping': 'csv:Choice',
            }],
        },
    )
    assert result['created'] == 2
    assert result['skipped'] == 0
    assert not result['errors']
    with scope(event=event):
        question = TalkQuestion.objects.get(question__icontains='Imported choice')
        option = question.options.get()
        assert str(option.answer) == 'New'
        assert question.answers.count() == 2
        assert all(list(answer.options.all()) == [option] for answer in question.answers.all())


@pytest.mark.django_db
def test_import_answer_keeps_generated_choice_creation(event, submission):
    """Import-generated fields still create and cache new choices after validation changes."""
    with scope(event=event), override('en'):
        question = TalkQuestion.objects.create(
            event=event, question='Imported choice', variant='multiple_choice',
            target='submission', import_key='csv-choice',
        )
        existing = question.options.create(answer='Existing')
        option_lookup = {'existing': existing}
        created_options = []
        for _ in range(2):
            _set_question_answer(
                question.pk, 'Existing, New', question_cache={question.pk: (question, option_lookup)},
                submission=submission, event=event, created_options=created_options,
            )
        answer = question.answers.get(submission=submission)
        assert {str(option.answer) for option in answer.options.all()} == {'Existing', 'New'}
        assert question.options.count() == 2
        assert created_options == [(option_lookup, 'new')]
