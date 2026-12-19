import csv
import json
from datetime import timedelta
from io import StringIO

import pytest
import vobject
from django.db import connection
from django.http import HttpResponse
from django.test import Client, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone, translation
from django_scopes import scope

from eventyay.base.models import (
    Answer,
    Event,
    Organizer,
    Review,
    Room,
    Schedule,
    SpeakerProfile,
    Submission,
    TalkQuestion,
    TalkSlot,
    Team,
    User,
)
from eventyay.base.templatetags.rich_text import rich_text_to_plain
from eventyay.common.text.rich_text import parse_markdown_container_prefix, rich_text_to_plain_text
from eventyay.orga.forms.review import ReviewExportForm
from eventyay.orga.forms.schedule import ScheduleExportForm
from eventyay.orga.forms.speaker import SpeakerExportForm


def parse_csv_response(response) -> list[dict[str, str]]:
    text = response.content.decode('utf-8-sig')
    return list(csv.DictReader(StringIO(text)))


@pytest.mark.parametrize('bom', (b'', b'\xef\xbb\xbf'))
def test_parse_csv_response_accepts_utf8_with_or_without_bom(bom):
    response = HttpResponse(
        bom + 'ID,Title\r\n1,Don’t record this session.\r\n'.encode(),
        content_type='text/csv',
    )

    assert parse_csv_response(response) == [{'ID': '1', 'Title': 'Don’t record this session.'}]


@pytest.mark.django_db
def test_csv_export_adds_one_utf8_bom_and_preserves_unicode(event):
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
    rows = parse_csv_response(response)
    assert list(rows[0]) == ['Title', 'Speaker', 'Reviewer', 'City']
    assert rows == [
        {
            'Title': 'Don’t record this session.',
            'Speaker': 'José',
            'Reviewer': 'François',
            'City': '東京',
        }
    ]


def create_organizer_user(organizer, email='export-orga@example.com'):
    user = User.objects.create_user(
        email=email,
        password='testpassword123',
        fullname='Export Organizer',
        locale='en',
    )
    team = Team.objects.create(
        organizer=organizer,
        name='Export Team',
        all_events=True,
        can_change_event_settings=True,
        can_change_submissions=True,
        is_reviewer=True,
    )
    team.members.add(user)
    return user


def create_second_organizer_event():
    other_org = Organizer.objects.create(name='Other Org', slug='other-org')
    now = timezone.now()
    other_event = Event.objects.create(
        organizer=other_org,
        name='Other Conference',
        slug='other-conf',
        date_from=now + timedelta(days=10),
        date_to=now + timedelta(days=12),
        live=True,
    )
    return other_org, other_event


@pytest.mark.django_db
@override_settings(SITE_URL='https://conf.example.org')
def test_review_link_in_csv_and_json_for_other_organizer_and_stable_queries():
    other_org, other_event = create_second_organizer_event()

    with scope(organizer=other_org, event=other_event):
        sub1 = Submission.objects.create(
            title='First Talk',
            event=other_event,
            submission_type=other_event.cfp.default_type,
        )

        # CSV export with review_link selected
        csv_form = ScheduleExportForm(
            event=other_event,
            data={
                'target': ['all'],
                'export_format': 'csv',
                'data_delimiter': 'comma',
                'title': 'on',
                'review_link': 'on',
            },
        )
        assert 'review_link' in csv_form.fields
        assert csv_form.is_valid(), csv_form.errors
        with CaptureQueriesContext(connection) as one_sub_queries:
            csv_resp = csv_form.export_data()

        expected_url_1 = f'https://conf.example.org/orga/event/other-org/other-conf/submissions/{sub1.code}/reviews/'
        csv_rows = parse_csv_response(csv_resp)
        assert len(csv_rows) == 1
        assert csv_rows[0]['Review page link'] == expected_url_1

        # JSON export with review_link selected
        json_form = ScheduleExportForm(
            event=other_event,
            data={
                'target': ['all'],
                'export_format': 'json',
                'title': 'on',
                'review_link': 'on',
            },
        )
        assert json_form.is_valid(), json_form.errors
        json_rows = json.loads(json_form.export_data().content.decode('utf-8'))
        assert len(json_rows) == 1
        assert json_rows[0]['Review page link'] == expected_url_1

        # Add more submissions and verify no per-row organizer N+1 queries occur
        sub2 = Submission.objects.create(
            title='Second Talk',
            event=other_event,
            submission_type=other_event.cfp.default_type,
        )
        sub3 = Submission.objects.create(
            title='Third Talk',
            event=other_event,
            submission_type=other_event.cfp.default_type,
        )
        multi_form = ScheduleExportForm(
            event=other_event,
            data={
                'target': ['all'],
                'export_format': 'csv',
                'data_delimiter': 'comma',
                'title': 'on',
                'review_link': 'on',
            },
        )
        assert multi_form.is_valid(), multi_form.errors
        with CaptureQueriesContext(connection) as three_sub_queries:
            multi_resp = multi_form.export_data()

        assert len(three_sub_queries) == len(one_sub_queries)
        multi_rows = {row['ID']: row['Review page link'] for row in parse_csv_response(multi_resp)}
        assert multi_rows[sub2.code] == (
            f'https://conf.example.org/orga/event/other-org/other-conf/submissions/{sub2.code}/reviews/'
        )
        assert multi_rows[sub3.code] == (
            f'https://conf.example.org/orga/event/other-org/other-conf/submissions/{sub3.code}/reviews/'
        )


@pytest.mark.django_db
def test_session_csv_strips_html_preserves_structure_and_keeps_json_and_db_raw(organizer, event):
    raw_abstract = (
        '<p>At Sabi, we ran <strong>1,200 AI agents</strong> &amp; learned a lot.</p>'
        '<ul><li>First point, with "quotes"</li><li>Second point</li></ul>'
        '<p>Read <a href="https://example.org/slides">our slides</a>.</p>'
    )
    raw_description = '<p>Line one<br>Line two</p><p>Second paragraph</p>'
    raw_notes = 'Inline <strong>bold</strong> and <a href="https://example.org/notes">notes link</a>'
    raw_internal_notes = '<ol><li>Check AV</li><li>Confirm &lt;mic&gt;</li></ol>'
    raw_title = '<strong>Not a rich text field</strong>'

    with scope(organizer=organizer, event=event):
        sub = Submission.objects.create(
            title=raw_title,
            abstract=raw_abstract,
            description=raw_description,
            notes=raw_notes,
            internal_notes=raw_internal_notes,
            event=event,
            submission_type=event.cfp.default_type,
        )

        selected_fields = ['title', 'abstract', 'description', 'notes', 'internal_notes']
        csv_form = ScheduleExportForm(
            event=event,
            data={
                'target': ['all'],
                'export_format': 'csv',
                'data_delimiter': 'comma',
                **dict.fromkeys(selected_fields, 'on'),
            },
        )
        assert csv_form.is_valid(), csv_form.errors

        # Shared get_data() must remain unconverted.
        raw_data = csv_form.get_data(csv_form.get_queryset(), selected_fields, [])
        assert raw_data[0]['Abstract'] == raw_abstract
        assert raw_data[0]['Description'] == raw_description

        csv_response = csv_form.export_data()
        assert csv_response.content.startswith(b'\xef\xbb\xbf')
        assert csv_response.content.count(b'\xef\xbb\xbf') == 1
        csv_rows = parse_csv_response(csv_response)
        assert len(csv_rows) == 1
        row = csv_rows[0]

        assert row['Abstract'] == (
            'At Sabi, we ran 1,200 AI agents & learned a lot.\n\n'
            '- First point, with "quotes"\n'
            '- Second point\n\n'
            'Read our slides (https://example.org/slides).'
        )
        assert row['Description'] == 'Line one\nLine two\n\nSecond paragraph'
        assert row['Notes'] == 'Inline bold and notes link (https://example.org/notes)'
        assert row['Internal notes'] == '1. Check AV\n2. Confirm <mic>'
        # Non-rich-text field remains untouched.
        assert row['Proposal title'] == raw_title

        # JSON export retains original rich-text HTML.
        json_form = ScheduleExportForm(
            event=event,
            data={
                'target': ['all'],
                'export_format': 'json',
                **dict.fromkeys(selected_fields, 'on'),
            },
        )
        assert json_form.is_valid(), json_form.errors
        json_response = json_form.export_data()
        assert not json_response.content.startswith(b'\xef\xbb\xbf')
        json_rows = json.loads(json_response.content.decode('utf-8'))
        assert json_rows[0]['Abstract'] == raw_abstract
        assert json_rows[0]['Description'] == raw_description
        assert json_rows[0]['Notes'] == raw_notes
        assert json_rows[0]['Internal notes'] == raw_internal_notes

        # Stored DB values remain unchanged.
        sub.refresh_from_db()
        assert sub.abstract == raw_abstract
        assert sub.description == raw_description
        assert sub.notes == raw_notes
        assert sub.internal_notes == raw_internal_notes


@pytest.mark.django_db
def test_speaker_biography_csv_strips_html_and_keeps_json_raw(organizer, event):
    speaker_user = User.objects.create_user(
        email='speaker-bio@example.com',
        password='testpassword123',
        fullname='Ada Lovelace',
    )
    raw_bio = '<p>Mathematician &amp; <em>pioneer</em>.</p><p>See <a href="https://ada.example">profile</a>.</p>'

    with scope(organizer=organizer, event=event):
        profile = SpeakerProfile.objects.create(user=speaker_user, event=event, biography=raw_bio)
        sub = Submission.objects.create(
            title='Analytical Engine',
            event=event,
            submission_type=event.cfp.default_type,
        )
        sub.speakers.add(speaker_user)

        csv_form = SpeakerExportForm(
            event=event,
            data={'target': 'all', 'export_format': 'csv', 'data_delimiter': 'comma', 'biography': 'on'},
        )
        assert csv_form.is_valid(), csv_form.errors
        csv_response = csv_form.export_data()
        assert csv_response.content.startswith(b'\xef\xbb\xbf')
        assert csv_response.content.count(b'\xef\xbb\xbf') == 1
        csv_rows = parse_csv_response(csv_response)
        assert csv_rows[0]['Biography'] == 'Mathematician & pioneer.\n\nSee profile (https://ada.example).'

        json_form = SpeakerExportForm(
            event=event,
            data={'target': 'all', 'export_format': 'json', 'biography': 'on'},
        )
        assert json_form.is_valid(), json_form.errors
        json_response = json_form.export_data()
        assert not json_response.content.startswith(b'\xef\xbb\xbf')
        json_rows = json.loads(json_response.content.decode('utf-8'))
        assert json_rows[0]['Biography'] == raw_bio

        profile.refresh_from_db()
        assert profile.biography == raw_bio


@pytest.mark.django_db
def test_review_text_csv_strips_html_and_keeps_json_raw(organizer, event):
    orga_user = create_organizer_user(organizer, email='review-export-orga@example.com')
    raw_review = '<p>Strong <strong>technical depth</strong>!</p><ul><li>Clear examples</li><li>Good pacing</li></ul>'

    with scope(organizer=organizer, event=event):
        sub = Submission.objects.create(
            title='Reviewed Talk',
            event=event,
            submission_type=event.cfp.default_type,
        )
        review = Review.objects.create(submission=sub, user=orga_user, text=raw_review)

        csv_form = ReviewExportForm(
            event=event,
            user=orga_user,
            data={'target': 'all', 'export_format': 'csv', 'text': 'on'},
        )
        assert csv_form.is_valid(), csv_form.errors
        csv_response = csv_form.export_data()
        assert csv_response.content.startswith(b'\xef\xbb\xbf')
        assert csv_response.content.count(b'\xef\xbb\xbf') == 1
        csv_rows = parse_csv_response(csv_response)
        assert csv_rows[0]['Text'] == 'Strong technical depth!\n\n- Clear examples\n- Good pacing'

        json_form = ReviewExportForm(
            event=event,
            user=orga_user,
            data={'target': 'all', 'export_format': 'json', 'text': 'on'},
        )
        assert json_form.is_valid(), json_form.errors
        json_response = json_form.export_data()
        assert not json_response.content.startswith(b'\xef\xbb\xbf')
        json_rows = json.loads(json_response.content.decode('utf-8'))
        assert json_rows[0]['Text'] == raw_review

        review.refresh_from_db()
        assert review.text == raw_review


@pytest.mark.django_db
def test_csv_export_preserves_plain_text_markdown_whitespace_and_empty_values(organizer, event):
    plain_with_whitespace = '  Plain text with spaces  '
    markdown_value = '**Bold** markdown with `<strong>code</strong>`\n\n```html\n<p>Literal block</p>\n```'

    with scope(organizer=organizer, event=event):
        Submission.objects.create(
            title='Markdown Talk',
            abstract=plain_with_whitespace,
            description=markdown_value,
            notes='',
            internal_notes=None,
            event=event,
            submission_type=event.cfp.default_type,
        )

        form = ScheduleExportForm(
            event=event,
            data={
                'target': ['all'],
                'export_format': 'csv',
                'data_delimiter': 'comma',
                'abstract': 'on',
                'description': 'on',
                'notes': 'on',
                'internal_notes': 'on',
            },
        )
        assert form.is_valid(), form.errors
        rows = parse_csv_response(form.export_data())
        assert rows[0]['Abstract'] == plain_with_whitespace
        assert rows[0]['Description'] == markdown_value
        assert rows[0]['Notes'] == ''
        assert rows[0]['Internal notes'] == ''


@pytest.mark.django_db
def test_csv_formula_injection_protection_applies_after_html_conversion(organizer, event):
    with scope(organizer=organizer, event=event):
        Submission.objects.create(
            title='Formula Talk',
            abstract='<p>=SUM(A1:A2)</p>',
            description='<strong>+1+1</strong>',
            notes='<p>@cmd("calc")</p>',
            internal_notes='<p>  =HYPERLINK("http://evil.invalid")</p>',
            event=event,
            submission_type=event.cfp.default_type,
        )

        form = ScheduleExportForm(
            event=event,
            data={
                'target': ['all'],
                'export_format': 'csv',
                'data_delimiter': 'comma',
                'abstract': 'on',
                'description': 'on',
                'notes': 'on',
                'internal_notes': 'on',
            },
        )
        assert form.is_valid(), form.errors
        rows = parse_csv_response(form.export_data())
        assert rows[0]['Abstract'] == "'=SUM(A1:A2)"
        assert rows[0]['Description'] == "'+1+1"
        assert rows[0]['Notes'] == '\'@cmd("calc")'
        assert rows[0]['Internal notes'] == '\'=HYPERLINK("http://evil.invalid")'


@pytest.mark.django_db
def test_csv_conversion_uses_internal_field_names_independent_of_locale_and_question_labels(organizer, event):
    with scope(organizer=organizer, event=event):
        sub = Submission.objects.create(
            title='Translated Talk',
            abstract='<p>Converted <strong>abstract</strong></p>',
            event=event,
            submission_type=event.cfp.default_type,
        )
        question = TalkQuestion.objects.create(
            event=event,
            question='Abstract',
            variant='string',
            target='submission',
        )
        Answer.objects.create(
            question=question,
            submission=sub,
            answer='<p>Custom question HTML stays raw</p>',
        )

        # Test in English where question label collides with built-in "Abstract"
        en_form = ScheduleExportForm(
            event=event,
            data={
                'target': ['all'],
                'export_format': 'csv',
                'data_delimiter': 'comma',
                'abstract': 'on',
                f'question_{question.pk}': 'on',
            },
        )
        assert en_form.is_valid(), en_form.errors
        en_rows = parse_csv_response(en_form.export_data())
        assert en_rows[0]['Abstract'] == 'Converted abstract'
        assert en_rows[0]['Abstract (2)'] == '<p>Custom question HTML stays raw</p>'

        # Test under German locale where "Abstract" label is translated
        with translation.override('de'):
            de_form = ScheduleExportForm(
                event=event,
                data={
                    'target': ['all'],
                    'export_format': 'csv',
                    'data_delimiter': 'comma',
                    'abstract': 'on',
                    f'question_{question.pk}': 'on',
                },
            )
            assert de_form.is_valid(), de_form.errors
            abstract_label = str(de_form.fields['abstract'].label)
            de_rows = parse_csv_response(de_form.export_data())
            assert de_rows[0][abstract_label] == 'Converted abstract'


@pytest.mark.parametrize(
    ('value', 'expected'),
    [
        ('  keep leading/trailing  ', '  keep leading/trailing  '),
        ('Intro\n\nUse <a> tags carefully', 'Intro\n\nUse <a> tags carefully'),
        ('At Sabi, we ran <strong>1,200 AI agents</strong>', 'At Sabi, we ran 1,200 AI agents'),
        ('See <a href="https://example.org">docs</a> &amp; guides', 'See docs (https://example.org) & guides'),
        ('<p>Part 1</p><hr><p>Part 2</p>', 'Part 1\n\nPart 2'),
        ('Use `<strong>inline</strong>` in Markdown', 'Use `<strong>inline</strong>` in Markdown'),
        ('```html\n<p>unclosed fence\n', '```html\n<p>unclosed fence\n'),
        ('<p>Run `<b>cmd</b>` now</p>', 'Run `<b>cmd</b>` now'),
        # Sourcery & CodeRabbit edge cases
        ('Use <p> tags carefully', 'Use <p> tags carefully'),
        ('Use <br> tags carefully', 'Use <br> tags carefully'),
        ('Use <img> tags carefully', 'Use <img> tags carefully'),
        ('<font color="red">Alert</font>', 'Alert'),
        ('<img src="https://example.org/logo.png" alt="Logo">', 'Logo'),
        ('<img src="https://example.org/pixel.png">', ''),
        ('> ```html\n> <p>Quoted fence</p>\n> ```', '> ```html\n> <p>Quoted fence</p>\n> ```'),
        ('- ```html\n  <p>List fence</p>\n  ```', '- ```html\n  <p>List fence</p>\n  ```'),
        ('- ~~~html\n  x\n\n<p>After</p>', '- ~~~html\n  x\n\nAfter'),
        ('- ~~~html\n  x\n\n  y\n  ~~~\n<p>After</p>', '- ~~~html\n  x\n\n  y\n  ~~~\n\nAfter'),
        ('> - ~~~html\n>   x\n>\n>   ~~~\n<p>After</p>', '> - ~~~html\n>   x\n>\n>   ~~~\n\nAfter'),
        (r'\`<strong>escaped backticks</strong>\`', r'\`escaped backticks\`'),
        ('<p>`one</p><p>two`</p>', '`one\n\ntwo`'),
        ('<p>Use `&lt;tag&gt; &amp; value`.</p>', 'Use `<tag> & value`.'),
        ('Use `<p>example</p>` in Markdown', 'Use `<p>example</p>` in Markdown'),
        ('<section>One</section><section>Two</section>', 'One\n\nTwo'),
        ('<p title="x<y">Hello</p>', 'Hello'),
        ('<img src="https://example.org/a.png" alt="a < b">', 'a < b'),
        ('<img/>', ''),
        ('```md\n> ```\n<p>Still inside fence</p>\n```', '```md\n> ```\n<p>Still inside fence</p>\n```'),
        (
            '-   > ```html\n    > <p>Inside</p>\n    > ```\n<p>After</p>',
            '-   > ```html\n    > <p>Inside</p>\n    > ```\n\nAfter',
        ),
        ('> ```html\n> <p>Quoted</p>\n\n<p>After quote</p>', '> ```html\n> <p>Quoted</p>\n\nAfter quote'),
        ('<pre><code>\n```\nhello\n</code></pre>', '```\nhello'),
        (
            '<pre><code>\n```\nhello\n</code></pre>\n\n```html\n<p>Still inside fence</p>\n```',
            '```\nhello\n\n```html\n<p>Still inside fence</p>\n```',
        ),
        (
            'Use <pre> for code:\n\n```html\n<pre>\nhello\n</pre>\n```',
            'Use <pre> for code:\n\n```html\n<pre>\nhello\n</pre>\n```',
        ),
        ('Use `<pre>\nx\n</pre>`', 'Use `<pre>\nx\n</pre>`'),
        (
            'Use `<pre>\nx\n</pre>`\n\n```python\ny = 1\n```',
            'Use `<pre>\nx\n</pre>`\n\n```python\ny = 1\n```',
        ),
        (
            '<p>Intro</p>\n\nUse `<pre>\nx\n</pre>`\n\n```python\ny = 1\n```',
            'Intro\n\nUse `<pre>\nx\n</pre>` ```python\ny = 1\n```',
        ),
        ('<style>\n```\nbody {}\n</style><p>Hello</p>', 'Hello'),
        ('<p>&#xE010;0&#xE011;</p><p>`x`</p>', '\ue0100\ue011\n\n`x`'),
        ('<p title="`">Hello `world`.</p>', 'Hello `world`.'),
        ('<p>Use `<div>` here</p>', 'Use `<div>` here'),
        ('First <b>bold</b>.\n\nSecond paragraph.', 'First bold.\n\nSecond paragraph.'),
        ('Line one <em>emphasis</em>\nLine two', 'Line one emphasis\nLine two'),
    ],
)
def test_rich_text_to_plain_text_inline_html_and_markdown_edge_cases(value, expected):
    assert rich_text_to_plain_text(value) == expected


def test_rich_text_to_plain_text_coalesces_repeated_indent_steps():
    _, coalesced_steps = parse_markdown_container_prefix(('    ' * 10000) + '~~~')
    assert coalesced_steps == (('indent', 40000),)
    _, mixed_steps = parse_markdown_container_prefix('-   >     -   ~~~')
    assert mixed_steps == (('indent', 4), ('quote', 1), ('indent', 8))
    repeated_indent_unclosed = ('    ' * 10000) + '~~~\n' + ('x\n' * 10000)
    assert rich_text_to_plain_text(repeated_indent_unclosed) == repeated_indent_unclosed
    repeated_indent_blanks = ('    ' * 10000) + '~~~\n' + ('\n' * 10000)
    assert rich_text_to_plain_text(repeated_indent_blanks) == repeated_indent_blanks


@pytest.mark.django_db
@override_settings(SITE_URL='https://conf.example.org')
def test_ical_description_and_page_description_filter_remain_functional(organizer, event):
    with scope(organizer=organizer, event=event):
        sub = Submission.objects.create(
            title='iCal Talk',
            abstract='First <b>bold</b>.\n\nSecond paragraph &amp; <a href="https://example.org">slides</a>.',
            event=event,
            submission_type=event.cfp.default_type,
        )
        room = Room.objects.create(event=event, name='Main Hall')
        schedule = Schedule.objects.create(event=event, version='1.0')
        start = timezone.now()
        slot = TalkSlot.objects.create(
            submission=sub,
            schedule=schedule,
            room=room,
            start=start,
            end=start + timedelta(minutes=30),
            is_visible=True,
        )

        calendar = vobject.iCalendar()
        slot.build_ical(calendar)
        assert calendar.vevent.description.value == (
            'First bold.\n\nSecond paragraph & slides (https://example.org).'
        )
        assert '<' not in calendar.serialize()

        # Page-description template filter continues producing clean single-line text
        assert rich_text_to_plain('<p>First <strong>bold</strong>.</p><p>Second paragraph.</p>') == (
            'First bold. Second paragraph.'
        )


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_organizer_import_export_view_renders_review_link_and_exports_csv(organizer, event):
    orga_user = create_organizer_user(organizer, email='view-export-orga@example.com')

    with scope(organizer=organizer, event=event):
        sub = Submission.objects.create(
            title='View Export Talk',
            abstract='<p>Clean <strong>CSV</strong> view export</p>',
            event=event,
            submission_type=event.cfp.default_type,
        )

    client = Client()
    client.force_login(orga_user)
    url = reverse('orga:settings.import_export', kwargs={'organizer': organizer.slug, 'event': event.slug})

    get_resp = client.get(url)
    assert get_resp.status_code == 200
    body = get_resp.content.decode('utf-8')
    assert 'session-review_link' in body
    assert 'Review page link' in body

    post_resp = client.post(
        url,
        data={
            'action': 'export',
            'export_target': 'session',
            'session-target': ['all'],
            'session-export_format': 'csv',
            'session-data_delimiter': 'comma',
            'session-title': 'on',
            'session-abstract': 'on',
            'session-review_link': 'on',
        },
    )
    assert post_resp.status_code == 200
    rows = parse_csv_response(post_resp)
    assert len(rows) == 1
    assert rows[0]['Abstract'] == 'Clean CSV view export'
    assert rows[0]['Review page link'] == (
        f'https://testserver/orga/event/{organizer.slug}/{event.slug}/submissions/{sub.code}/reviews/'
    )
