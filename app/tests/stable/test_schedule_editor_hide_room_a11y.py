import json
import re
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2] / 'eventyay'
GRID_SCHEDULE = ROOT / 'webapp/schedule-editor/src/components/GridSchedule.vue'
EN_LOCALE = ROOT / 'webapp/locales/en.json'


def _template_section(source: str) -> str:
    if match := re.search(r'<template lang="pug">(.*?)</template>', source, re.DOTALL):
        return match[1]
    raise AssertionError('GridSchedule.vue must contain a Pug template section')


def _indentation_width(line: str) -> int:
    return len(line) - len(line.lstrip('\t '))


def _style_rule_body(source: str, selector: str) -> str:
    lines = source.splitlines()
    start_index = None
    for idx, line in enumerate(lines):
        if line == selector:
            start_index = idx
            break
    if start_index is None:
        raise AssertionError(f'No Stylus rule found for {selector!r}')

    base_indent = _indentation_width(selector)
    body_lines = []
    for line in lines[start_index + 1 :]:
        if not line.strip():
            body_lines.append(line)
            continue
        if _indentation_width(line) <= base_indent:
            break
        body_lines.append(line)
    return '\n'.join(body_lines)


def test_hide_room_is_native_accessible_button():
    template = _template_section(GRID_SCHEDULE.read_text(encoding='utf-8'))
    assert (match := re.search(r'button\.hide-room\.no-print\((.*)\)\s*$', template, re.MULTILINE)), (
        'Hide room control must be a native button.hide-room element'
    )
    attrs = match[1]
    assert 'type="button"' in attrs
    assert 'v-if="visibleRooms.length > 1"' in attrs
    assert not re.search(r'(?:^|[\s,])(?::|v-bind:)?disabled(?:\s*=|\s|,|$)', attrs)
    expected_label = "$t('Hide room {{room}}', { room: getLocalizedString(room.name) })"
    assert f':aria-label="{expected_label}"' in attrs
    assert f':title="{expected_label}"' in attrs
    assert '@click.stop="hiddenRooms = rooms.filter(r => hiddenRooms.includes(r) || r === room)"' in attrs
    assert 'i.fa.fa-eye-slash(aria-hidden="true")' in template
    # Ensure no non-semantic clickable .hide-room remains.
    assert not re.search(r'^\s*\.hide-room\b', template, re.MULTILINE)


def test_show_room_button_remains_accessible():
    template = _template_section(GRID_SCHEDULE.read_text(encoding='utf-8'))
    assert (match := re.search(r'button\.show-room-btn\((.*)\)\s*$', template, re.MULTILINE)), (
        'Show room control must remain a native button.show-room-btn element'
    )
    attrs = match[1]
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

    focus_rule = _style_rule_body(rule, '\t\t\t\t&:focus-visible')
    assert (match := re.search(r'outline:\s*2px\s+solid\s+(.+)', focus_rule)), (
        'Focus-visible rule must declare a 2px solid outline with an explicit color'
    )
    outline_color = match[1].strip()
    assert outline_color
    assert outline_color.lower() not in {'transparent', 'none', 'currentcolor'}
    assert 'var(--color-primary, #2185d0)' in outline_color


def test_style_rule_body_stops_at_sibling_and_ancestor_rules():
    sample = (
        '\t\t.room\n'
        '\t\t\t.hide-room\n'
        '\t\t\t\tborder: none\n'
        '\t\t\t\tbackground: transparent\n'
        '\n'
        '\t\t\t&:focus-visible\n'
        '\t\t\t\toutline: 2px solid var(--color-primary, #2185d0)\n'
        '\t\t.other\n'
        '\t\t\t&:focus-visible\n'
        '\t\t\t\toutline: 2px solid red\n'
    )
    hide_room_body = _style_rule_body(sample, '\t\t\t.hide-room')
    assert 'border: none' in hide_room_body
    assert '&:focus-visible' not in hide_room_body
    assert 'outline:' not in hide_room_body


def test_en_locale_defines_hide_and_show_room_labels():
    messages = json.loads(EN_LOCALE.read_text(encoding='utf-8'))
    assert messages['Hide room {{room}}'] == 'Hide room {{room}}'
    assert messages['Show room'] == 'Show room'
