import json
import re
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2] / 'eventyay'
GRID_SCHEDULE = ROOT / 'webapp/schedule-editor/src/components/GridSchedule.vue'
EN_LOCALE = ROOT / 'webapp/locales/en.json'


def _template_section(source: str) -> str:
    if match := re.search(r'<template lang="pug">(.*?)</template>', source, re.DOTALL):
        return match.group(1)
    raise AssertionError('GridSchedule.vue must contain a Pug template section')


def _style_rule_body(source: str, selector: str) -> str:
    if match := re.search(rf'{re.escape(selector)}\n((?:\t+[^\n]*\n|\n)+)', source):
        return match.group(1)
    raise AssertionError(f'No Stylus rule found for {selector!r}')


def test_hide_room_is_native_accessible_button():
    template = _template_section(GRID_SCHEDULE.read_text(encoding='utf-8'))
    assert (match := re.search(r'button\.hide-room\.no-print\((.*)\)\s*$', template, re.MULTILINE)), (
        'Hide room control must be a native button.hide-room element'
    )
    attrs = match.group(1)
    assert 'type="button"' in attrs
    assert 'v-if="visibleRooms.length > 1"' in attrs
    assert ':aria-label="$t(\'Hide room\')"' in attrs
    assert ':title="$t(\'Hide room\')"' in attrs
    assert '@click.stop="hiddenRooms = rooms.filter(r => hiddenRooms.includes(r) || r === room)"' in attrs
    assert 'i.fa.fa-eye-slash(aria-hidden="true")' in template
    # Ensure no non-semantic clickable .hide-room remains.
    assert not re.search(r'^\s*\.hide-room\b', template, re.MULTILINE)


def test_show_room_button_remains_accessible():
    template = _template_section(GRID_SCHEDULE.read_text(encoding='utf-8'))
    assert (match := re.search(r'button\.show-room-btn\((.*)\)\s*$', template, re.MULTILINE)), (
        'Show room control must remain a native button.show-room-btn element'
    )
    attrs = match.group(1)
    assert 'type="button"' in attrs
    assert ':aria-label="$t(\'Show room\')"' in attrs
    assert ':title="$t(\'Show room\')"' in attrs
    assert '@click.stop="hiddenRooms.splice(hiddenRooms.indexOf(room), 1)"' in attrs
    assert 'i.fa.fa-eye(aria-hidden="true")' in template


def test_hide_room_has_button_reset_and_focus_visible_style():
    source = GRID_SCHEDULE.read_text(encoding='utf-8')
    style_block = source[source.index('<style') :]
    rule = _style_rule_body(style_block, '\t\t\t.hide-room')
    assert 'border: none' in rule
    assert 'background: transparent' in rule
    assert '&:focus-visible' in rule
    assert 'outline: 2px solid' in rule


def test_en_locale_defines_hide_and_show_room_labels():
    messages = json.loads(EN_LOCALE.read_text(encoding='utf-8'))
    assert messages['Hide room'] == 'Hide room'
    assert messages['Show room'] == 'Show room'
