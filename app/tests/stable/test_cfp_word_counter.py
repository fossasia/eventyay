import re
import sys
from pathlib import Path

import pytest
from django import forms
from django_scopes import scope

import eventyay
from eventyay.base.models import TalkQuestion, TalkQuestionTarget, TalkQuestionVariant
from eventyay.common.forms.mixins import RequestRequire, count_words
from eventyay.person.forms.profile import SpeakerProfileForm
from eventyay.submission.forms.submission import InfoForm

WORD_COUNTER_JS = Path(eventyay.__file__).parent / 'static' / 'common' / 'js' / 'wordCounter.js'


def set_word_limit(event, field, max_length, min_length=None):
    with scope(event=event):
        event.cfp.settings['count_length_in'] = 'words'
        event.cfp.fields[field] = {
            'visibility': 'required',
            'min_length': min_length,
            'max_length': max_length,
        }
        event.cfp.save()


@pytest.mark.parametrize(
    ('value', 'is_html', 'expected'),
    [
        ('', False, 0),
        (None, True, 0),
        ('one two  three', False, 3),
        ('a <b> c', False, 3),
        ('<p>hello world</p><p>foo bar</p>', True, 4),
        ('<p>see <a target="_blank" rel="noopener noreferrer nofollow" href="https://example.org">this</a></p>', True, 2),
        ('<p>fish&nbsp;&amp;&nbsp;chips</p>', True, 3),
        ('<ul><li><p>one</p></li><li><p>two</p></li></ul>', True, 2),
        ('<p>line<br>break</p>', True, 2),
        ('<p>half<strong>bold</strong> word</p>', True, 2),
        ('a < b > c', True, 5),
        ('<p></p>', True, 0),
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


def test_validate_field_length_counts_visible_words_of_rich_text():
    two_paragraphs = '<p>one two</p><p>three four</p>'
    RequestRequire.validate_field_length(two_paragraphs, None, 4, 'words', is_html=True)
    with pytest.raises(forms.ValidationError, match='You wrote 4 words'):
        RequestRequire.validate_field_length(two_paragraphs, None, 3, 'words', is_html=True)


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
def test_abstract_without_word_limit_has_no_counter(event):
    with scope(event=event):
        event.cfp.settings['count_length_in'] = 'chars'
        event.cfp.fields['abstract'] = {'visibility': 'required', 'min_length': None, 'max_length': 500}
        event.cfp.save()
        form = InfoForm(event=event)
    assert 'data-word-counter-text' not in form.fields['abstract'].widget.attrs


@pytest.mark.django_db
def test_abstract_word_limit_ignores_markup(event):
    set_word_limit(event, 'abstract', 5)
    with scope(event=event):
        form = InfoForm(event=event)
    field = form.fields['abstract']
    five_words = '<p>one <strong>two</strong></p><p><a href="https://example.org" rel="noopener">three</a> four five</p>'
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
def test_photo_credit_counter_is_absent_when_counting_characters(event, user):
    with scope(event=event):
        event.cfp.settings['count_length_in'] = 'chars'
        event.cfp.fields['avatar_source'] = {'visibility': 'required', 'min_length': None, 'max_length': 60}
        event.cfp.save()
        form = SpeakerProfileForm(event=event, user=user)
    attrs = form.fields['avatar_source'].widget.attrs
    assert 'data-word-counter-text' not in attrs
    assert attrs['maxlength'] == 60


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
    assert 'word-counter--under' in source
