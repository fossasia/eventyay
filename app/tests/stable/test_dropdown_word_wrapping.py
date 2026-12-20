"""Dropdown labels must wrap between words, not split in the middle of one.

The vendored Choices.js stylesheet sets ``word-break: break-all`` on the
dropdown list and on multi-select chips. The shared form styles override it so
that every enhanced select (Talks, CfP, reviews, account forms) wraps labels
such as "Confirmed speakers" between words.
"""

import re
from pathlib import Path

STATIC_DIR = Path(__file__).resolve().parents[2] / 'eventyay' / 'static'
CSS_COMMENT_RE = re.compile(r'/\*.*?\*/', re.DOTALL)


def _read(relative_path: str) -> str:
    return (STATIC_DIR / relative_path).read_text(encoding='utf-8')


def _block_after(css: str, selector: str) -> str:
    """Return the declarations of a nested CSS block, up to its first nested rule."""
    css = CSS_COMMENT_RE.sub('', css)
    start = css.index(selector + ' {') + len(selector) + 2
    end = css.find('{', start)
    return css[start:end if end != -1 else None]


def test_vendored_choices_still_needs_override():
    """If upstream Choices.js drops break-all, these overrides can go."""
    vendored = _read('vendored/choices/choices.min.css')
    assert 'word-break:break-all' in vendored


def test_choices_dropdown_wraps_between_words():
    forms_css = _read('common/css/_forms.css')
    dropdown = _block_after(forms_css, '.choices__list.choices__list--dropdown')
    assert 'word-break: normal;' in dropdown
    assert 'overflow-wrap: break-word;' in dropdown
    assert 'break-all' not in dropdown


def test_choices_dropdown_can_grow_but_stays_within_viewport():
    forms_css = _read('common/css/_forms.css')
    dropdown = _block_after(forms_css, '.choices__list.choices__list--dropdown')
    assert 'width: max-content;' in dropdown
    assert 'min-width: 100%;' in dropdown
    assert 'calc(100vw - 2rem)' in dropdown


def test_choices_dropdown_drops_select_text_padding():
    forms_css = CSS_COMMENT_RE.sub('', _read('common/css/_forms.css'))
    rule = re.search(r'&\.choices__item--selectable\[data-select-text\]\s*\{([^}]*)\}', forms_css)
    assert rule, 'override for the vendored 100px padding-right is missing'
    assert 'padding-right: 10px;' in rule.group(1)


def test_choices_multiselect_chips_wrap_between_words():
    forms_css = _read('common/css/_forms.css')
    multiple = forms_css[forms_css.index('.choices__list.choices__list--multiple {'):]
    chip = _block_after(multiple, '.choices__item')
    assert 'word-break: normal;' in chip
    assert 'overflow-wrap: break-word;' in chip
    assert 'max-width: 100%;' in chip


def test_searchable_select_value_is_not_truncated():
    css = CSS_COMMENT_RE.sub('', _read('common/css/searchable-select.css'))
    value = re.search(r'\.searchable-select__value\s*\{([^}]*)\}', css).group(1)
    assert 'text-overflow: ellipsis' not in value
    assert 'white-space: nowrap' not in value
    assert 'overflow-wrap: break-word;' in value


def test_form_tools_keeps_open_dropdown_in_view():
    js = _read('common/js/formTools.js')
    assert 'document.addEventListener("showDropdown"' in js
    assert 'document.addEventListener("hideDropdown"' in js
    assert 'const fitChoicesDropdown' in js
