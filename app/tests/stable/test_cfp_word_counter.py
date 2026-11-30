import pytest
from django import forms
from django_scopes import scopes_disabled

from eventyay.common.forms.mixins import RequestRequire
from eventyay.submission.forms.submission import InfoForm


@pytest.fixture(autouse=True)
def _disable_scopes():
    with scopes_disabled():
        yield


@pytest.fixture
def word_limited_event(event):
    event.cfp.settings['count_length_in'] = 'words'
    event.cfp.fields['abstract'] = {'visibility': 'required', 'min_length': None, 'max_length': 5}
    event.cfp.save()
    return event


@pytest.mark.parametrize(
    ('value', 'is_html', 'expected'),
    [
        ('', False, 0),
        ('one two  three', False, 3),
        ('<p>hello world</p><p>foo bar</p>', True, 4),
        ('<p>see <a target="_blank" rel="noopener noreferrer nofollow" href="https://example.org">this</a></p>', True, 2),
        ('<p>fish&nbsp;&amp;&nbsp;chips</p>', True, 3),
        ('<ul><li><p>one</p></li><li><p>two</p></li></ul>', True, 2),
        ('<p></p>', True, 0),
        ('a <b> c', False, 3),
    ],
)
def test_count_words(value, is_html, expected):
    assert RequestRequire.count_words(value, is_html=is_html) == expected


def test_validate_field_length_counts_visible_words_of_rich_text():
    two_paragraphs = '<p>one two</p><p>three four</p>'
    RequestRequire.validate_field_length(two_paragraphs, None, 4, 'words', is_html=True)
    with pytest.raises(forms.ValidationError, match='You wrote 4 words'):
        RequestRequire.validate_field_length(two_paragraphs, None, 3, 'words', is_html=True)


@pytest.mark.django_db
def test_abstract_widget_exposes_word_limit(word_limited_event):
    form = InfoForm(event=word_limited_event)
    attrs = form.fields['abstract'].widget.attrs
    assert attrs['data-word-counter-max'] == 5
    assert attrs['data-word-counter-text'] == '{count} / 5 words'
    assert 'maxlength' not in attrs


@pytest.mark.django_db
def test_abstract_without_word_limit_has_no_counter(event):
    event.cfp.settings['count_length_in'] = 'chars'
    event.cfp.fields['abstract'] = {'visibility': 'required', 'min_length': None, 'max_length': 500}
    event.cfp.save()
    form = InfoForm(event=event)
    assert 'data-word-counter-text' not in form.fields['abstract'].widget.attrs


@pytest.mark.django_db
def test_abstract_word_limit_ignores_markup(word_limited_event):
    form = InfoForm(event=word_limited_event)
    field = form.fields['abstract']
    five_words_in_html = '<p>one <strong>two</strong></p><p><a href="https://example.org" rel="noopener">three</a> four five</p>'
    field.run_validators(five_words_in_html)
    with pytest.raises(forms.ValidationError, match='You wrote 6 words'):
        field.run_validators(five_words_in_html.replace('five', 'five six'))
