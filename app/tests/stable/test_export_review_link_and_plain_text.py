import csv
import io
import json
import time
from datetime import timedelta

import pytest
from django.db import connection
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone, translation
from django_scopes import scope

from eventyay.base.models import (
    Answer,
    Event,
    Organizer,
    Review,
    SpeakerProfile,
    Submission,
    TalkQuestion,
    TalkQuestionVariant,
    Team,
    User,
)
from eventyay.orga.forms.review import ReviewExportForm
from eventyay.orga.forms.schedule import ScheduleExportForm
from eventyay.orga.forms.speaker import SpeakerExportForm


def _parse_csv(response) -> list[dict[str, str]]:
    content = response.content.decode('utf-8')
    return list(csv.DictReader(io.StringIO(content)))


@pytest.mark.django_db
@override_settings(SITE_URL='https://talks.example.org')
def test_schedule_export_review_link_for_event_under_different_organizer(user):
    other_organizer = Organizer.objects.create(name='FOSSASIA', slug='fossasia-org')
    now = timezone.now()
    other_event = Event.objects.create(
        organizer=other_organizer,
        name='Summit 2026',
        slug='summit-2026',
        date_from=now + timedelta(days=10),
        date_to=now + timedelta(days=12),
        currency='USD',
        locale='en',
        is_public=True,
        live=True,
        email='summit@example.org',
    )

    with scope(event=other_event), translation.override('en'):
        submission = Submission.objects.create(
            event=other_event,
            title='AI Agents in Production',
            submission_type=other_event.cfp.default_type,
        )
        submission.speakers.add(user)

        unbound = ScheduleExportForm(event=other_event)
        assert 'review_link' in unbound.fields
        assert str(unbound.fields['review_link'].label) == 'Review page link'

        expected_url = (
            f'https://talks.example.org/orga/event/{other_organizer.slug}/'
            f'{other_event.slug}/submissions/{submission.code}/reviews/'
        )

        csv_form = ScheduleExportForm(
            event=other_event,
            data={
                'export_format': 'csv',
                'target': ['all'],
                'title': 'on',
                'review_link': 'on',
            },
        )
        assert csv_form.is_valid(), csv_form.errors
        csv_rows = _parse_csv(csv_form.export_data())
        assert len(csv_rows) == 1
        assert csv_rows[0]['Review page link'] == expected_url

        json_form = ScheduleExportForm(
            event=other_event,
            data={
                'export_format': 'json',
                'target': ['all'],
                'title': 'on',
                'review_link': 'on',
            },
        )
        assert json_form.is_valid(), json_form.errors
        json_rows = json.loads(json_form.export_data().content.decode('utf-8'))
        assert len(json_rows) == 1
        assert json_rows[0]['Review page link'] == expected_url


@pytest.mark.django_db
def test_schedule_export_review_link_avoids_n_plus_one_organizer_queries(event, user):
    with scope(event=event), translation.override('en'):
        for index in range(2):
            submission = Submission.objects.create(
                event=event,
                title=f'Talk {index}',
                submission_type=event.cfp.default_type,
            )
            submission.speakers.add(user)

        def run_export():
            form = ScheduleExportForm(
                event=event,
                data={
                    'export_format': 'csv',
                    'target': ['all'],
                    'title': 'on',
                    'review_link': 'on',
                },
            )
            assert form.is_valid(), form.errors
            return form.export_data()

        run_export()
        with CaptureQueriesContext(connection) as two_submissions:
            run_export()

        submission = Submission.objects.create(
            event=event,
            title='Talk 2',
            submission_type=event.cfp.default_type,
        )
        submission.speakers.add(user)

        with CaptureQueriesContext(connection) as three_submissions:
            run_export()

    assert len(three_submissions) == len(two_submissions)


@pytest.mark.django_db
def test_schedule_csv_export_converts_rich_text_fields_with_list_and_link(event, user):
    with scope(event=event), translation.override('en'):
        rich_submission = Submission.objects.create(
            event=event,
            title='Rich Talk',
            submission_type=event.cfp.default_type,
            abstract=(
                '<p>At Sabi, we ran <strong>1,200 AI agents</strong>.</p>'
                '<ul><li>First point</li><li>Second point</li></ul>'
                '<p>See <a href="https://example.com/slides">slides</a>.</p>'
            ),
            description='<p>Line one<br>Line two</p><p>Second paragraph.</p>',
            notes='<p>Need <em>HDMI</em> adapter.</p>',
            internal_notes='<p>Confirmed via <strong>email</strong>.</p>',
        )
        rich_submission.speakers.add(user)

        plain_submission = Submission.objects.create(
            event=event,
            title='Plain Talk',
            submission_type=event.cfp.default_type,
            abstract='**Markdown** stays as written',
            description='Plain text stays unchanged',
            notes='<p><br></p>',
            internal_notes='',
        )
        plain_submission.speakers.add(user)

        indented_submission = Submission.objects.create(
            event=event,
            title='Indented Markdown Talk',
            submission_type=event.cfp.default_type,
            abstract='    code\n',
            description='  padded plain text  ',
            notes='<strong>Inline API</strong> note with <a href="https://example.com/api">docs</a>',
            internal_notes='<strong>x</strong>',
        )
        indented_submission.speakers.add(user)

        form = ScheduleExportForm(
            event=event,
            data={
                'export_format': 'csv',
                'target': ['all'],
                'title': 'on',
                'abstract': 'on',
                'description': 'on',
                'notes': 'on',
                'internal_notes': 'on',
            },
        )
        assert form.is_valid(), form.errors
        rows = {row['Proposal title']: row for row in _parse_csv(form.export_data())}

        json_form = ScheduleExportForm(
            event=event,
            data={
                'export_format': 'json',
                'target': ['all'],
                'title': 'on',
                'abstract': 'on',
                'notes': 'on',
            },
        )
        assert json_form.is_valid(), json_form.errors
        json_rows = {row['Proposal title']: row for row in json.loads(json_form.export_data().content.decode('utf-8'))}

    rich_row = rows['Rich Talk']
    assert rich_row['Abstract'] == (
        'At Sabi, we ran 1,200 AI agents.\n\n- First point\n- Second point\n\nSee slides (https://example.com/slides).'
    )
    assert rich_row['Description'] == 'Line one\nLine two\n\nSecond paragraph.'
    assert rich_row['Notes'] == 'Need HDMI adapter.'
    assert rich_row['Internal notes'] == 'Confirmed via email.'

    plain_row = rows['Plain Talk']
    assert plain_row['Abstract'] == '**Markdown** stays as written'
    assert plain_row['Description'] == 'Plain text stays unchanged'
    assert plain_row['Notes'] == ''
    assert plain_row['Internal notes'] == ''

    indented_row = rows['Indented Markdown Talk']
    assert indented_row['Abstract'] == '    code\n'
    assert indented_row['Description'] == '  padded plain text  '
    assert indented_row['Notes'] == 'Inline API note with docs (https://example.com/api)'
    assert indented_row['Internal notes'] == 'x'

    assert json_rows['Rich Talk']['Abstract'].startswith('<p>At Sabi,')
    assert json_rows['Indented Markdown Talk']['Notes'] == (
        '<strong>Inline API</strong> note with <a href="https://example.com/api">docs</a>'
    )


@pytest.mark.django_db
def test_speaker_csv_export_converts_biography_html_and_preserves_plain_and_empty(event):
    speakers = [
        (
            'html@example.org',
            'HTML Speaker',
            '<p>Engineer at <strong>FOSSASIA</strong>.</p><ul><li>Python</li><li>Django</li></ul>',
        ),
        (
            'markdown@example.org',
            'Markdown Speaker',
            '**Markdown** bio stays unchanged',
        ),
        (
            'empty@example.org',
            'Empty Speaker',
            '<p></p>',
        ),
    ]
    with scope(event=event), translation.override('en'):
        for email, name, bio in speakers:
            speaker = User.objects.create_user(email=email, password='x', fullname=name, locale='en')
            SpeakerProfile.objects.create(user=speaker, event=event, biography=bio)
            submission = Submission.objects.create(
                event=event,
                title=f'Talk by {name}',
                submission_type=event.cfp.default_type,
            )
            submission.speakers.add(speaker)

        form = SpeakerExportForm(
            event=event,
            data={
                'export_format': 'csv',
                'target': 'all',
                'fullname': 'on',
                'biography': 'on',
            },
        )
        assert form.is_valid(), form.errors
        rows = {row['Full name']: row for row in _parse_csv(form.export_data())}

    assert rows['HTML Speaker']['Biography'] == 'Engineer at FOSSASIA.\n\n- Python\n- Django'
    assert rows['Markdown Speaker']['Biography'] == '**Markdown** bio stays unchanged'
    assert rows['Empty Speaker']['Biography'] == ''


@pytest.mark.django_db
def test_review_csv_export_converts_review_text_html_and_preserves_plain_and_empty(organizer, event):
    exporter = User.objects.create_user(email='exporter@example.org', password='x', fullname='Exporter', locale='en')
    reviewer = User.objects.create_user(email='reviewer@example.org', password='x', fullname='Reviewer', locale='en')
    team = Team.objects.create(
        organizer=organizer,
        name='Reviewers',
        all_events=True,
        can_change_event_settings=True,
        can_change_submissions=True,
        is_reviewer=True,
    )
    team.members.add(exporter)

    with scope(event=event), translation.override('en'):
        sub_html = Submission.objects.create(
            event=event,
            title='HTML Review Talk',
            submission_type=event.cfp.default_type,
        )
        sub_plain = Submission.objects.create(
            event=event,
            title='Plain Review Talk',
            submission_type=event.cfp.default_type,
        )
        sub_empty = Submission.objects.create(
            event=event,
            title='Empty Review Talk',
            submission_type=event.cfp.default_type,
        )
        Review.objects.create(
            submission=sub_html,
            user=reviewer,
            text='<p>Strong <strong>proposal</strong>.</p><ul><li>Great scope</li><li>Clear <a href="https://example.com">demo</a></li></ul>',
        )
        Review.objects.create(
            submission=sub_plain,
            user=reviewer,
            text='**Solid** talk, plain text.',
        )
        Review.objects.create(
            submission=sub_empty,
            user=reviewer,
            text=None,
        )

        form = ReviewExportForm(
            event=event,
            user=exporter,
            data={
                'export_format': 'csv',
                'target': 'all',
                'submission_title': 'on',
                'text': 'on',
            },
        )
        assert form.is_valid(), form.errors
        rows = {row['Proposal title']: row for row in _parse_csv(form.export_data())}

    assert rows['HTML Review Talk']['Text'] == ('Strong proposal.\n\n- Great scope\n- Clear demo (https://example.com)')
    assert rows['Plain Review Talk']['Text'] == '**Solid** talk, plain text.'
    assert rows['Empty Review Talk']['Text'] == ''


@pytest.mark.django_db
@override_settings(SITE_URL='https://events.example.org')
def test_import_export_view_offers_and_exports_review_link(client, organizer, event, user, team):
    team.can_change_submissions = True
    team.save(update_fields=['can_change_submissions'])
    client.force_login(user)

    with scope(event=event), translation.override('en'):
        submission = Submission.objects.create(
            event=event,
            title='Session via View',
            abstract='<p>Intro with <strong>bold</strong> text.</p>',
            submission_type=event.cfp.default_type,
        )
        submission.speakers.add(user)

    url = reverse(
        'orga:settings.import_export',
        kwargs={'organizer': organizer.slug, 'event': event.slug},
    )
    get_response = client.get(url)
    assert get_response.status_code == 200
    assert 'Review page link' in get_response.content.decode('utf-8')

    post_response = client.post(
        url,
        data={
            'action': 'export',
            'export_target': 'session',
            'session-export_format': 'csv',
            'session-data_delimiter': 'comma',
            'session-target': ['all'],
            'session-title': 'on',
            'session-abstract': 'on',
            'session-review_link': 'on',
        },
    )
    assert post_response.status_code == 200
    rows = _parse_csv(post_response)
    assert len(rows) == 1
    assert rows[0]['Proposal title'] == 'Session via View'
    assert rows[0]['Abstract'] == 'Intro with bold text.'
    assert rows[0]['Review page link'] == (
        f'https://events.example.org/orga/event/{organizer.slug}/{event.slug}/submissions/{submission.code}/reviews/'
    )


@pytest.mark.django_db
@override_settings(SITE_URL='https://talks.example.org')
def test_schedule_export_colliding_question_titles_preserve_built_in_fields(organizer, event, user):
    with scope(event=event), translation.override('en'):
        submission = Submission.objects.create(
            event=event,
            title='Collision Talk',
            abstract='<p>Built-in <strong>abstract</strong></p>',
            submission_type=event.cfp.default_type,
        )
        submission.speakers.add(user)

        q_review = TalkQuestion.objects.create(
            event=event,
            question='Review page link',
            variant=TalkQuestionVariant.STRING,
            target='submission',
        )
        q_abstract = TalkQuestion.objects.create(
            event=event,
            question='Abstract',
            variant=TalkQuestionVariant.STRING,
            target='submission',
        )
        Answer.objects.create(question=q_review, submission=submission, answer='Custom review note')
        Answer.objects.create(question=q_abstract, submission=submission, answer='<p>example</p>')

        expected_url = (
            f'https://talks.example.org/orga/event/{organizer.slug}/{event.slug}/submissions/{submission.code}/reviews/'
        )

        # Custom question named "Abstract" selected without built-in abstract must stay untouched.
        question_only_form = ScheduleExportForm(
            event=event,
            data={
                'export_format': 'csv',
                'target': ['all'],
                'title': 'on',
                f'question_{q_abstract.pk}': 'on',
            },
        )
        assert question_only_form.is_valid(), question_only_form.errors
        question_only_rows = _parse_csv(question_only_form.export_data())
        assert question_only_rows[0]['Abstract'] == '<p>example</p>'

        # Both built-in fields and colliding custom questions selected: neither overwrites nor converts the other.
        both_csv_form = ScheduleExportForm(
            event=event,
            data={
                'export_format': 'csv',
                'target': ['all'],
                'title': 'on',
                'abstract': 'on',
                'review_link': 'on',
                f'question_{q_abstract.pk}': 'on',
                f'question_{q_review.pk}': 'on',
            },
        )
        assert both_csv_form.is_valid(), both_csv_form.errors
        both_csv_rows = _parse_csv(both_csv_form.export_data())
        assert both_csv_rows[0]['Abstract'] == 'Built-in abstract'
        assert both_csv_rows[0]['Abstract (2)'] == '<p>example</p>'
        assert both_csv_rows[0]['Review page link'] == expected_url
        assert both_csv_rows[0]['Review page link (2)'] == 'Custom review note'

        both_json_form = ScheduleExportForm(
            event=event,
            data={
                'export_format': 'json',
                'target': ['all'],
                'title': 'on',
                'review_link': 'on',
                f'question_{q_review.pk}': 'on',
            },
        )
        assert both_json_form.is_valid(), both_json_form.errors
        both_json_rows = json.loads(both_json_form.export_data().content.decode('utf-8'))
        assert both_json_rows[0]['Review page link'] == expected_url
        assert both_json_rows[0]['Review page link (2)'] == 'Custom review note'


@pytest.mark.django_db
def test_schedule_csv_export_matches_rich_text_by_field_name_under_translation(event, user):
    with scope(event=event), translation.override('de'):
        submission = Submission.objects.create(
            event=event,
            title='Translated Talk',
            abstract='<p>Built-in <strong>text</strong></p>',
            submission_type=event.cfp.default_type,
        )
        submission.speakers.add(user)

        translated_abstract_label = str(ScheduleExportForm(event=event).fields['abstract'].label)
        q_translated = TalkQuestion.objects.create(
            event=event,
            question=translated_abstract_label,
            variant=TalkQuestionVariant.STRING,
            target='submission',
        )
        Answer.objects.create(question=q_translated, submission=submission, answer='<p>raw question</p>')

        form = ScheduleExportForm(
            event=event,
            data={
                'export_format': 'csv',
                'target': ['all'],
                'title': 'on',
                'abstract': 'on',
                f'question_{q_translated.pk}': 'on',
            },
        )
        assert form.is_valid(), form.errors
        rows = _parse_csv(form.export_data())

    assert rows[0][translated_abstract_label] == 'Built-in text'
    assert rows[0][f'{translated_abstract_label} (2)'] == '<p>raw question</p>'


@pytest.mark.django_db
def test_schedule_csv_export_quotes_formula_injection_and_raw_get_data(event, user):
    with scope(event=event), translation.override('en'):
        submission = Submission.objects.create(
            event=event,
            title='Security Talk',
            submission_type=event.cfp.default_type,
            abstract='<p>Say "Hello, world"</p>',
            description='<p>=SUM(A1:A2)</p>',
            notes='<p>+cmd</p>',
            internal_notes='<p>@mention</p>',
        )
        submission.speakers.add(user)

        csv_form = ScheduleExportForm(
            event=event,
            data={
                'export_format': 'csv',
                'target': ['all'],
                'title': 'on',
                'abstract': 'on',
                'description': 'on',
                'notes': 'on',
                'internal_notes': 'on',
            },
        )
        assert csv_form.is_valid(), csv_form.errors

        raw_get_data = csv_form.get_data(
            csv_form.get_queryset(),
            ['title', 'abstract', 'description', 'notes', 'internal_notes'],
            [],
        )
        assert raw_get_data[0]['Abstract'] == '<p>Say "Hello, world"</p>'
        assert raw_get_data[0]['Description'] == '<p>=SUM(A1:A2)</p>'

        csv_response = csv_form.export_data()
        raw_csv = csv_response.content.decode('utf-8')
        assert '"Say ""Hello, world"""' in raw_csv

        csv_rows = _parse_csv(csv_response)
        assert csv_rows[0]['Abstract'] == 'Say "Hello, world"'
        assert csv_rows[0]['Description'] == "'=SUM(A1:A2)"
        assert csv_rows[0]['Notes'] == "'+cmd"
        assert csv_rows[0]['Internal notes'] == "'@mention"

        json_form = ScheduleExportForm(
            event=event,
            data={
                'export_format': 'json',
                'target': ['all'],
                'title': 'on',
                'abstract': 'on',
                'description': 'on',
            },
        )
        assert json_form.is_valid(), json_form.errors
        json_rows = json.loads(json_form.export_data().content.decode('utf-8'))
        assert json_rows[0]['Abstract'] == '<p>Say "Hello, world"</p>'
        assert json_rows[0]['Description'] == '<p>=SUM(A1:A2)</p>'


@pytest.mark.django_db
def test_schedule_csv_export_preserves_html_examples_in_markdown_code_while_converting_inline_html(event, user):
    with scope(event=event), translation.override('en'):
        code_talk = Submission.objects.create(
            event=event,
            title='Markdown Code Talk',
            submission_type=event.cfp.default_type,
            abstract='Use `<strong>x</strong>` in docs',
            description='```html\n<p>Example</p>\n<strong>x</strong>\n```',
        )
        code_talk.speakers.add(user)

        inline_html_talk = Submission.objects.create(
            event=event,
            title='Inline HTML Talk',
            submission_type=event.cfp.default_type,
            abstract='<strong>x</strong>',
        )
        inline_html_talk.speakers.add(user)

        mixed_talk = Submission.objects.create(
            event=event,
            title='Mixed Code And HTML Talk',
            submission_type=event.cfp.default_type,
            abstract='Use `<strong>x</strong>` and <strong>y</strong>',
            description='<p>Intro</p>\n```html\n<p>Example</p>\n```\n<p>Outro</p>',
        )
        mixed_talk.speakers.add(user)

        form = ScheduleExportForm(
            event=event,
            data={
                'export_format': 'csv',
                'target': ['all'],
                'title': 'on',
                'abstract': 'on',
                'description': 'on',
            },
        )
        assert form.is_valid(), form.errors
        rows = {row['Proposal title']: row for row in _parse_csv(form.export_data())}

    assert rows['Markdown Code Talk']['Abstract'] == 'Use `<strong>x</strong>` in docs'
    assert rows['Markdown Code Talk']['Description'] == '```html\n<p>Example</p>\n<strong>x</strong>\n```'
    assert rows['Inline HTML Talk']['Abstract'] == 'x'
    assert rows['Mixed Code And HTML Talk']['Abstract'] == 'Use `<strong>x</strong>` and y'
    assert rows['Mixed Code And HTML Talk']['Description'] == 'Intro\n\n```html\n<p>Example</p>\n```\n\nOutro'


@pytest.mark.django_db
def test_schedule_csv_export_handles_large_unclosed_fences_in_linear_time(event, user):
    unclosed_fences = '~~~x\n~~~x\n' * 2500
    with scope(event=event), translation.override('en'):
        submission = Submission.objects.create(
            event=event,
            title='Unclosed Fences Talk',
            submission_type=event.cfp.default_type,
            abstract=unclosed_fences,
        )
        submission.speakers.add(user)

        form = ScheduleExportForm(
            event=event,
            data={
                'export_format': 'csv',
                'target': ['all'],
                'title': 'on',
                'abstract': 'on',
            },
        )
        assert form.is_valid(), form.errors
        started = time.monotonic()
        rows = _parse_csv(form.export_data())
        elapsed = time.monotonic() - started

    assert elapsed < 2.0
    assert rows[0]['Abstract'] == unclosed_fences


@pytest.mark.django_db
def test_schedule_csv_export_keeps_paragraph_boundaries_and_entity_tokens_intact(event, user):
    with scope(event=event), translation.override('en'):
        boundary_talk = Submission.objects.create(
            event=event,
            title='Paragraph Boundary Talk',
            submission_type=event.cfp.default_type,
            abstract='<p>Use `a</p><p>b`</p>',
            description='<p>&#57346;0&#57347;</p><p>`<x>`</p>',
        )
        boundary_talk.speakers.add(user)

        form = ScheduleExportForm(
            event=event,
            data={
                'export_format': 'csv',
                'target': ['all'],
                'title': 'on',
                'abstract': 'on',
                'description': 'on',
            },
        )
        assert form.is_valid(), form.errors
        rows = _parse_csv(form.export_data())

    assert rows[0]['Abstract'] == 'Use `a\n\nb`'
    assert rows[0]['Description'] == '\ue0020\ue003\n\n`<x>`'


@pytest.mark.django_db
def test_schedule_csv_export_handles_many_unmatched_closing_tags_in_linear_time(event, user):
    payload = '`a`' + ('<div>' * 5000) + ('</p>' * 5000) + '`b`'
    with scope(event=event), translation.override('en'):
        submission = Submission.objects.create(
            event=event,
            title='Unmatched Closing Tags Talk',
            submission_type=event.cfp.default_type,
            abstract=payload,
        )
        submission.speakers.add(user)

        form = ScheduleExportForm(
            event=event,
            data={
                'export_format': 'csv',
                'target': ['all'],
                'title': 'on',
                'abstract': 'on',
            },
        )
        assert form.is_valid(), form.errors
        started = time.monotonic()
        rows = _parse_csv(form.export_data())
        elapsed = time.monotonic() - started

    assert elapsed < 2.0
    assert rows[0]['Abstract'] == '`a`\n\n`b`'
