import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from django import forms
from django_scopes import scope

import eventyay
from eventyay.base.models import TalkQuestion, TalkQuestionTarget, TalkQuestionVariant
from eventyay.common.forms.mixins import RequestRequire, count_chars, count_words
from eventyay.orga.forms.submission import SubmissionForm
from eventyay.person.forms.profile import SpeakerProfileForm
from eventyay.submission.forms.submission import InfoForm


WORD_COUNTER_JS = Path(eventyay.__file__).parent / 'static' / 'common' / 'js' / 'wordCounter.js'


def set_field_limit(event, field, max_length, min_length=None, count_in='words', visibility='required'):
    with scope(event=event):
        event.cfp.settings['count_length_in'] = count_in
        event.cfp.fields[field] = {
            'visibility': visibility,
            'min_length': min_length,
            'max_length': max_length,
        }
        event.cfp.save()


def set_word_limit(event, field, max_length, min_length=None):
    set_field_limit(event, field, max_length, min_length=min_length, count_in='words')


@pytest.mark.parametrize(
    ('value', 'is_html', 'expected'),
    [
        ('', False, 0),
        (None, True, 0),
        ('one two  three', False, 3),
        ('a <b> c', False, 3),
        ('<p>hello world</p><p>foo bar</p>', True, 4),
        (
            '<p>see <a target="_blank" rel="noopener noreferrer nofollow" href="https://example.org">this</a></p>',
            True,
            2,
        ),
        ('<p>fish&nbsp;&amp;&nbsp;chips</p>', True, 3),
        ('<ul><li><p>one</p></li><li><p>two</p></li></ul>', True, 2),
        ('<p>line<br>break</p>', True, 2),
        ('<p>half<strong>bold</strong> word</p>', True, 2),
        ('a < b > c', True, 5),
        ('<p></p>', True, 0),
        ('<hr>', True, 0),
        ('<p>a</p><hr><p>b</p>', True, 2),
        ('<p>a</p><hr/><p>b</p>', True, 2),
        ('<p>a<hr>b</p>', True, 2),
        ('<title>Talk</title><p>one two</p>', True, 3),
        ('<p>x <title>y</title> z</p>', True, 3),
        ('<p>a<title>b</title></p>', True, 2),
        ('one\x85two', False, 2),
    ],
)
def test_count_words(value, is_html, expected):
    assert count_words(value, is_html=is_html) == expected


def test_browser_counter_splits_on_the_same_whitespace_as_python():
    source = WORD_COUNTER_JS.read_text(encoding='utf-8')
    # A literal U+2028 ends a JS regex literal, so the class must use escapes.
    assert source.isascii()
    js_class = re.search(r'const WHITESPACE_RE = /\[(.+?)\]\+/', source).group(1)
    js_whitespace = re.compile(f'[{js_class}]')
    mismatches = [
        hex(codepoint)
        for codepoint in range(sys.maxunicode + 1)
        if bool(js_whitespace.fullmatch(chr(codepoint))) != chr(codepoint).isspace()
    ]
    assert mismatches == []


CHAR_CASES = [
    ('', False, 0),
    (None, True, 0),
    ('hello', False, 5),
    ('  hello  ', False, 5),
    ('  hello   world  ', False, 13),
    ('   ', False, 0),
    ('\u0085hello\u0085', False, 5),
    ('\ufeffhello\ufeff', False, 7),
    ('a\r\nb', False, 3),
    ('\r\n  a\r\nb  \r\n', False, 3),
    ('😀', False, 1),
    ('A😀B', False, 3),
    ('  😀  ', False, 1),
    ('नमस्ते', False, 6),
    ('日本語', False, 3),
    ('<p>A<strong>😀</strong></p>', True, 2),
    (
        '<p>see <a target="_blank" rel="noopener noreferrer nofollow" href="https://example.org">this</a></p>',
        True,
        8,
    ),
    ('<p>fish&nbsp;&amp;&nbsp;chips</p>', True, 12),
    ('<p></p>', True, 0),
    ('<p><br></p>', True, 0),
    ('<p>   </p>', True, 0),
    ('<p>\u0085</p>', True, 0),
    ('<p>\ufeff</p>', True, 1),
    ('<p>Hello</p><p>World</p>', True, 11),
    ('<ul><li><p>one</p></li><li><p>two</p></li></ul>', True, 7),
    ('<p>line<br>break</p>', True, 10),
    ('<p>a</p><p><br></p><p>b</p>', True, 4),
    ('<p>a</p><p></p><p>b</p>', True, 4),
    ('<p>a</p><p></p><p></p><p>b</p>', True, 5),
    ('<div><p>a</p></div><div><p>b</p></div>', True, 3),
    ('<div><p>a</p><p></p><p>b</p></div>', True, 4),
    ('<p>a<br></p><p>b</p>', True, 3),
    ('<p>a</p>  ', True, 1),
    ('<p>abc</p>  ', True, 3),
    ('  <p>abc</p>  ', True, 3),
    ('\u0085<p>a</p>\u0085', True, 1),
    ('<p>  a  </p>', True, 5),
    ('a < b > c', True, 9),
    ('<p>a</p><hr><p>b</p>', True, 4),
    ('<p>a</p><hr/><p>b</p>', True, 4),
    ('<hr>', True, 0),
    ('<p>a<hr>b</p>', True, 5),
    ('<p>a<div>b</div></p>', True, 4),
    ('<p>a<p>b</p></p>', True, 4),
    ('<p>a<ul><li>b</li></ul></p>', True, 4),
    ('<p>a<title>b</title>c</p>', True, 5),
    ('<div><p>a<hr>b</p></div>', True, 5),
    ('<p><hr></p>', True, 0),
    ('a</p>b', True, 4),
    ('<p>a</p><p>b</p>', True, 3),
]


@pytest.mark.parametrize(('value', 'is_html', 'expected'), CHAR_CASES)
def test_count_chars(value, is_html, expected):
    assert count_chars(value, is_html=is_html) == expected


def test_js_plain_text_count_chars_matches_python():
    node = shutil.which('node')
    if not node:
        pytest.skip('node is not installed')
    plain_cases = [(v or '', exp) for v, is_html, exp in CHAR_CASES if not is_html]
    js_source = WORD_COUNTER_JS.read_text(encoding='utf-8')
    # Provide a no-op document so top-level init() does not run; execute countChars directly.
    runner = (
        'const document = { readyState: "complete", addEventListener() {}, querySelectorAll() { return []; } };\n'
        + js_source
        + '\nconst cases = JSON.parse(process.argv[1]);\n'
        + 'const results = cases.map(([val]) => countChars(val, false));\n'
        + 'console.log(JSON.stringify(results));\n'
    )
    proc = subprocess.run(
        [node, '-e', runner, json.dumps(plain_cases)],
        check=True,
        capture_output=True,
        text=True,
    )
    results = json.loads(proc.stdout)
    for (val, expected), js_count in zip(plain_cases, results, strict=True):
        assert js_count == expected == count_chars(val, is_html=False)


def test_js_strip_python_whitespace_handles_unicode_and_large_input():
    node = shutil.which('node')
    if not node:
        pytest.skip('node is not installed')
    js_source = WORD_COUNTER_JS.read_text(encoding='utf-8')
    large = 'a' + ' ' * 50000 + 'b'
    cases = [
        ['  hello   world  ', 'hello   world'],
        ['\u0085hello\u0085', 'hello'],
        ['\ufeffhello\ufeff', '\ufeffhello\ufeff'],
        ['\u0085\t \n', ''],
        [large, large],
    ]
    runner = (
        'const document = { readyState: "complete", addEventListener() {}, querySelectorAll() { return []; } };\n'
        + js_source
        + '\nconst cases = JSON.parse(process.argv[1]);\n'
        + 'const results = cases.map(([val]) => [stripPythonWhitespace(val), countChars(val, false)]);\n'
        + 'console.log(JSON.stringify(results));\n'
    )
    proc = subprocess.run(
        [node, '-e', runner, json.dumps(cases)],
        check=True,
        capture_output=True,
        text=True,
    )
    results = json.loads(proc.stdout)
    for (val, expected_stripped), (js_stripped, js_count) in zip(cases, results, strict=True):
        assert js_stripped == expected_stripped
        assert js_count == count_chars(val, is_html=False)


def _launch_chromium(playwright_sync):
    p = playwright_sync.sync_playwright().start()
    try:
        browser = p.chromium.launch()
    except playwright_sync.Error as exc:
        p.stop()
        if "Executable doesn't exist" in str(exc):
            pytest.skip(f'Playwright Chromium unavailable: {exc}')
        raise
    return p, browser


def test_browser_js_count_chars_matches_python_with_real_dom_parser():
    playwright_sync = pytest.importorskip('playwright.sync_api')
    js_source = WORD_COUNTER_JS.read_text(encoding='utf-8')
    cases = [[v or '', is_html, exp] for v, is_html, exp in CHAR_CASES]
    p, browser = _launch_chromium(playwright_sync)
    try:
        page = browser.new_page()
        page.add_script_tag(content=js_source)
        results = page.evaluate(
            '(cases) => cases.map(([val, isHtml]) => countChars(val, isHtml))',
            cases,
        )
    finally:
        browser.close()
        p.stop()
    for (val, is_html, expected), js_count in zip(cases, results, strict=True):
        assert js_count == expected == count_chars(val, is_html=is_html), (
            f'Mismatch for {val!r} (is_html={is_html}): js={js_count}, py={expected}'
        )


def test_browser_renders_char_counter_for_char_configured_field():
    playwright_sync = pytest.importorskip('playwright.sync_api')
    js_source = WORD_COUNTER_JS.read_text(encoding='utf-8')
    p, browser = _launch_chromium(playwright_sync)
    try:
        page = browser.new_page()
        page.set_content(
            '<textarea id="id_abstract"'
            ' data-word-counter-unit="chars"'
            ' data-word-counter-max="10"'
            ' data-word-counter-min="2"'
            ' data-word-counter-text="{count} / 10 characters (minimum 2)">hello world</textarea>'
        )
        page.add_script_tag(content=js_source)
        counter = page.locator('#id_abstract_wordcounter')
        assert counter.text_content() == '11 / 10 characters (minimum 2)'
        assert 'word-counter--over' in (counter.get_attribute('class') or '')

        page.evaluate(
            """(val) => {
                const el = document.getElementById('id_abstract');
                el.value = val;
                el.dispatchEvent(new Event('input'));
            }""",
            '  hi  ',
        )
        assert counter.text_content() == '2 / 10 characters (minimum 2)'
        assert 'word-counter--over' not in (counter.get_attribute('class') or '')
        assert 'word-counter--under' not in (counter.get_attribute('class') or '')

        page.evaluate(
            """(val) => {
                const el = document.getElementById('id_abstract');
                el.value = val;
                el.dispatchEvent(new Event('input'));
            }""",
            '😀',
        )
        assert counter.text_content() == '1 / 10 characters (minimum 2)'
        assert 'word-counter--under' in (counter.get_attribute('class') or '')
    finally:
        browser.close()
        p.stop()


def test_validate_field_length_counts_visible_words_of_rich_text():
    two_paragraphs = '<p>one two</p><p>three four</p>'
    RequestRequire.validate_field_length(two_paragraphs, None, 4, 'words', is_html=True)
    with pytest.raises(forms.ValidationError, match='You wrote 4 words'):
        RequestRequire.validate_field_length(two_paragraphs, None, 3, 'words', is_html=True)


def test_validate_field_length_counts_visible_chars_of_rich_text():
    rich_emoji = '<p>A<strong>😀</strong></p>'
    RequestRequire.validate_field_length(rich_emoji, 2, 2, 'chars', is_html=True)
    with pytest.raises(forms.ValidationError, match='You wrote 2 characters'):
        RequestRequire.validate_field_length(rich_emoji, 3, 10, 'chars', is_html=True)
    with pytest.raises(forms.ValidationError, match='You wrote 2 characters'):
        RequestRequire.validate_field_length(rich_emoji, None, 1, 'chars', is_html=True)


@pytest.mark.django_db
def test_abstract_widget_exposes_word_limit(event):
    set_word_limit(event, 'abstract', 5)
    with scope(event=event):
        form = InfoForm(event=event)
    attrs = form.fields['abstract'].widget.attrs
    assert attrs['data-word-counter-max'] == 5
    assert attrs['data-word-counter-text'] == '{count} / 5 words'
    assert 'maxlength' not in attrs


@pytest.mark.django_db
def test_abstract_widget_exposes_char_limit(event):
    set_field_limit(event, 'abstract', 500, count_in='chars')
    with scope(event=event):
        form = InfoForm(event=event)
    attrs = form.fields['abstract'].widget.attrs
    assert attrs['data-word-counter-unit'] == 'chars'
    assert attrs['data-word-counter-max'] == 500
    assert attrs['data-word-counter-text'] == '{count} / 500 characters'
    assert 'maxlength' not in attrs


@pytest.mark.django_db
def test_abstract_word_limit_ignores_markup(event):
    set_word_limit(event, 'abstract', 5)
    with scope(event=event):
        form = InfoForm(event=event)
    field = form.fields['abstract']
    five_words = (
        '<p>one <strong>two</strong></p>'
        '<p><a href="https://example.org" rel="noopener">three</a> four five</p>'
    )
    field.run_validators(five_words)
    with pytest.raises(forms.ValidationError, match='You wrote 6 words'):
        field.run_validators(five_words.replace('five', 'five six'))


@pytest.mark.django_db
def test_biography_word_limit_ignores_markup(event, user):
    set_word_limit(event, 'biography', 3)
    with scope(event=event):
        form = SpeakerProfileForm(event=event, user=user)
    field = form.fields['biography']
    assert field.widget.attrs['data-word-counter-max'] == 3
    field.run_validators('<p>Speaker at <a href="https://example.org" rel="noopener nofollow">PyCon</a></p>')


@pytest.mark.django_db
@pytest.mark.parametrize('variant', (TalkQuestionVariant.STRING, TalkQuestionVariant.TEXT))
def test_custom_question_exposes_word_limit(event, variant):
    with scope(event=event):
        event.cfp.settings['count_length_in'] = 'words'
        event.cfp.save()
        question = TalkQuestion.objects.create(
            event=event,
            question='Why this talk?',
            variant=variant,
            target=TalkQuestionTarget.SUBMISSION,
            max_length=50,
        )
        form = InfoForm(event=event)
    attrs = form.fields[f'question_{question.pk}'].widget.attrs
    assert attrs['data-word-counter-max'] == 50
    assert attrs['data-word-counter-text'] == '{count} / 50 words'


@pytest.mark.django_db
@pytest.mark.parametrize('field_name', ('avatar_source', 'avatar_license'))
def test_photo_credit_fields_expose_word_limit(event, user, field_name):
    """SpeakerProfileForm applies these limits itself, outside RequestRequire."""
    set_word_limit(event, field_name, 8)
    with scope(event=event):
        form = SpeakerProfileForm(event=event, user=user)
    attrs = form.fields[field_name].widget.attrs
    assert attrs['data-word-counter-max'] == 8
    assert attrs['data-word-counter-text'] == '{count} / 8 words'
    assert 'maxlength' not in attrs


@pytest.mark.django_db
def test_photo_credit_fields_expose_char_limit(event, user):
    set_field_limit(event, 'avatar_source', 60, min_length=3, count_in='chars')
    with scope(event=event):
        form = SpeakerProfileForm(event=event, user=user)
    field = form.fields['avatar_source']
    attrs = field.widget.attrs
    assert attrs['data-word-counter-unit'] == 'chars'
    assert attrs['data-word-counter-max'] == 60
    assert attrs['data-word-counter-min'] == 3
    assert attrs['data-word-counter-text'] == '{count} / 60 characters (minimum 3)'
    assert 'maxlength' not in attrs
    assert 'minlength' not in attrs
    with pytest.raises(forms.ValidationError, match='You wrote 2 characters'):
        field.clean('  ab  ')
    with pytest.raises(forms.ValidationError, match='You wrote 2 characters'):
        field.clean('😀😀')
    assert field.clean('  abc  ') == 'abc'


@pytest.mark.django_db
def test_additional_speaker_has_no_counter(event, user):
    """It shares the loop with the photo credits but takes no length limit."""
    set_word_limit(event, 'avatar_source', 8)
    with scope(event=event):
        form = SpeakerProfileForm(event=event, user=user)
    field = form.fields.get('additional_speaker')
    assert field is None or 'data-word-counter-text' not in field.widget.attrs


@pytest.mark.django_db
def test_counter_text_names_the_minimum_as_well_as_the_maximum(event):
    set_word_limit(event, 'abstract', 500, min_length=100)
    with scope(event=event):
        form = InfoForm(event=event)
    attrs = form.fields['abstract'].widget.attrs
    assert attrs['data-word-counter-min'] == 100
    assert attrs['data-word-counter-max'] == 500
    assert attrs['data-word-counter-text'] == '{count} / 500 words (minimum 100)'


def test_browser_counter_reads_both_bounds():
    """data-word-counter-min is only worth writing if the counter reacts to it."""
    source = WORD_COUNTER_JS.read_text(encoding='utf-8')
    assert 'wordCounterMin' in source
    assert 'wordCounterUnit' in source
    assert 'Array.from' in source
    assert 'word-counter--under' in source


@pytest.mark.django_db
@pytest.mark.parametrize(
    ('min_length', 'max_length', 'expected_text'),
    [
        (None, 500, '{count} / 500 characters'),
        (100, None, 'Character count: {count} (minimum 100)'),
        (100, 500, '{count} / 500 characters (minimum 100)'),
    ],
)
def test_char_limit_counter_text_variants(event, min_length, max_length, expected_text):
    set_field_limit(event, 'abstract', max_length, min_length=min_length, count_in='chars')
    with scope(event=event):
        form = InfoForm(event=event)
    attrs = form.fields['abstract'].widget.attrs
    assert attrs['data-word-counter-unit'] == 'chars'
    assert attrs['data-word-counter-text'] == expected_text


@pytest.mark.django_db
def test_builtin_fields_and_orga_submission_form_expose_char_limit(event, user):
    for field_name in ('title', 'abstract', 'description', 'biography', 'job_title', 'organization'):
        set_field_limit(event, field_name, 10, min_length=2, count_in='chars')
    with scope(event=event):
        info_form = InfoForm(event=event)
        orga_form = SubmissionForm(event=event)
        profile_form = SpeakerProfileForm(event=event, user=user)

    for form, field_names in (
        (info_form, ('title', 'abstract', 'description')),
        (orga_form, ('title', 'abstract', 'description')),
        (profile_form, ('biography', 'job_title', 'organization')),
    ):
        for name in field_names:
            attrs = form.fields[name].widget.attrs
            assert attrs['data-word-counter-unit'] == 'chars'
            assert attrs['data-word-counter-max'] == 10
            assert attrs['data-word-counter-min'] == 2
            assert attrs.get('maxlength') != 10
            assert 'minlength' not in attrs
            if name in ('abstract', 'description', 'biography'):
                assert 'maxlength' not in attrs

    info_form.fields['abstract'].run_validators('<p>A<strong>😀</strong></p>')
    orga_form.fields['description'].run_validators('<p>A<strong>😀</strong></p>')
    profile_form.fields['biography'].run_validators('<p>A<strong>😀</strong></p>')
    assert info_form.fields['abstract'].clean('<p>abc</p>  ') == '<p>abc</p>'
    assert info_form.fields['abstract'].clean('  <p>  a  </p>  ') == '<p>  a  </p>'

    over_limit_html = '<p>12345<strong>67890😀</strong></p>'
    for field in (
        info_form.fields['abstract'],
        orga_form.fields['description'],
        profile_form.fields['biography'],
    ):
        with pytest.raises(forms.ValidationError, match='You wrote 11 characters'):
            field.run_validators(over_limit_html)
    with pytest.raises(forms.ValidationError, match='You wrote 1 character'):
        info_form.fields['abstract'].run_validators('<p><strong>😀</strong></p>')


@pytest.mark.django_db
@pytest.mark.parametrize('variant', (TalkQuestionVariant.STRING, TalkQuestionVariant.TEXT))
def test_custom_question_exposes_char_limit_and_normalizes_crlf(event, variant):
    with scope(event=event):
        event.cfp.settings['count_length_in'] = 'chars'
        event.cfp.save()
        question = TalkQuestion.objects.create(
            event=event,
            question='Tell us more',
            variant=variant,
            target=TalkQuestionTarget.SUBMISSION,
            min_length=2,
            max_length=5,
        )
        form = InfoForm(event=event)
    field = form.fields[f'question_{question.pk}']
    attrs = field.widget.attrs
    assert attrs['data-word-counter-unit'] == 'chars'
    assert attrs['data-word-counter-max'] == 5
    assert attrs['data-word-counter-min'] == 2
    assert attrs['data-word-counter-text'] == '{count} / 5 characters (minimum 2)'
    assert 'maxlength' not in attrs
    assert 'minlength' not in attrs
    # 5 characters after CRLF -> LF normalization (would be 6 if CRLF counted as 2)
    field.run_validators('ab\r\ncd')
    # Surrounding whitespace is stripped like Django CharField; internal whitespace preserved
    assert field.clean('  a b  ') == 'a b'
    assert field.clean('\u0085ab\u0085') == 'ab'
    with pytest.raises(forms.ValidationError, match='You wrote 1 character'):
        field.clean('  a  ')
    # 5 emoji code points (10 UTF-16 code units in JS, 5 in Python)
    field.run_validators('😀😀😀😀😀')
    with pytest.raises(forms.ValidationError, match='You wrote 6 characters'):
        field.run_validators('😀😀😀😀😀😀')


@pytest.mark.django_db
@pytest.mark.parametrize('count_in', ('chars', 'words'))
def test_optional_richtext_field_with_min_length_allows_empty_but_rejects_short(event, count_in):
    set_field_limit(event, 'description', None, min_length=5, count_in=count_in, visibility='optional')
    with scope(event=event):
        optional_form = InfoForm(event=event)
    optional_field = optional_form.fields['description']
    assert optional_field.required is False
    assert optional_field.clean('') == ''
    assert optional_field.clean('<p></p>') == '<p></p>'
    assert optional_field.clean('<p><br></p>') == '<p><br></p>'
    with pytest.raises(forms.ValidationError):
        optional_field.clean('<p>ab</p>')

    set_field_limit(event, 'description', None, min_length=5, count_in=count_in, visibility='required')
    with scope(event=event):
        required_form = InfoForm(event=event)
    required_field = required_form.fields['description']
    assert required_field.required is True
    with pytest.raises(forms.ValidationError):
        required_field.clean('<p></p>')
