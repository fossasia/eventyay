import pytest

from eventyay.base.pdf import (
    Renderer,
    _flow_float,
    _flow_textarea_vertical_span,
    _textarea_extent_mm,
    apply_layout_flow,
    drop_line_emptied_by_placeholder,
)
from eventyay.plugins.badges.exporters import BadgeRenderer
from eventyay.plugins.badges.models import BadgeLayout


def _textarea(**kwargs):
    obj = {
        'type': 'textarea',
        'left': '0',
        'bottom': '80',
        'fontsize': '10.0',
        'width': '40',
        'fontfamily': 'Open Sans',
        'bold': False,
        'italic': False,
        'align': 'center',
        'color': [0, 0, 0, 1],
        'flow_group': 'attendee-text',
        'flow_direction': 'down',
        'flow_adopt_slot_style': True,
        'autofit_width': True,
        'content': 'field',
        'text': 'Sample',
    }
    obj.update(kwargs)
    return obj


def _empty_contents(hidden):
    hidden = set(hidden)

    def is_empty(obj):
        return obj.get('content') in hidden

    return is_empty


def _pack(layout, hidden, implicit_groups=True):
    return apply_layout_flow(layout, _empty_contents(hidden), implicit_groups=implicit_groups)


def test_stacked_ungrouped_fields_compact_without_adopting_style():
    layout = [
        _textarea(content='attendee_name', flow_group='', bottom='85', fontsize='16.0', width='80'),
        _textarea(content='home_wiki', flow_group='', bottom='70', fontsize='10.0', width='40'),
    ]
    packed = _pack(layout, ['attendee_name'])
    assert len(packed) == 1
    assert packed[0]['content'] == 'home_wiki'
    assert packed[0]['bottom'] == '85'
    assert packed[0]['fontsize'] == '10.0'
    assert packed[0]['width'] == '40'


def test_distant_ungrouped_fields_are_not_packed():
    layout = [
        _textarea(content='attendee_name', flow_group='', bottom='85', fontsize='16.0'),
        _textarea(content='event_name', flow_group='', bottom='14', fontsize='12.0'),
    ]
    packed = _pack(layout, ['attendee_name'])
    assert packed[0]['content'] == 'attendee_name'
    assert packed[1]['content'] == 'event_name'
    assert packed[1]['bottom'] == '14'


def test_legal_name_and_home_wiki_have_no_blank_gap():
    layout = [
        _textarea(content='attendee_name', flow_group='', bottom='85', fontsize='16.0'),
        _textarea(content='attendee_job_title', flow_group='', bottom='76', fontsize='12.0'),
        _textarea(content='home_wiki', flow_group='', bottom='64', fontsize='10.0'),
    ]
    packed = _pack(layout, ['attendee_job_title'])
    assert [obj['content'] for obj in packed] == ['attendee_name', 'home_wiki']
    assert packed[0]['bottom'] == '85'
    # Preserves the 4.77 mm designed gap between Slot 1 (85.00) and Slot 2 (76..80.23)
    # without overlapping or dropping down to Slot 3 (64.00).
    assert _flow_float(packed[1]['bottom']) == pytest.approx(
        85.0 - (85.0 - (76.0 + _textarea_extent_mm(layout[1]))) - _textarea_extent_mm(packed[1]),
        abs=0.01,
    )


def test_placeholder_blank_lines_are_removed_when_fields_are_empty():
    assert drop_line_emptied_by_placeholder('{home_wiki}', '', True) is True
    assert drop_line_emptied_by_placeholder('', '', False) is False
    assert drop_line_emptied_by_placeholder('{attendee_name}', 'Ada Lovelace', True) is False


def test_all_visible_ungrouped_stacked_fields_keep_slots():
    layout = [
        _textarea(content='attendee_name', flow_group='', bottom='85', fontsize='16.0'),
        _textarea(content='home_wiki', flow_group='', bottom='70', fontsize='10.0'),
    ]
    packed = _pack(layout, [])
    assert [obj['content'] for obj in packed] == ['attendee_name', 'home_wiki']
    assert packed[0]['bottom'] == '85'
    assert packed[1]['bottom'] == '70'


def test_hidden_field_promotes_next_into_first_slot_with_style():
    layout = [
        _textarea(content='attendee_name', bottom='85', fontsize='16.0', bold=True, width='80'),
        _textarea(content='attendee_company', bottom='70', fontsize='10.0', bold=False, width='40'),
    ]
    packed = _pack(layout, ['attendee_name'])
    assert len(packed) == 1
    assert packed[0]['content'] == 'attendee_company'
    assert packed[0]['bottom'] == '85'
    assert packed[0]['fontsize'] == '16.0'
    assert packed[0]['bold'] is True
    assert packed[0]['width'] == '80'


def test_adopt_slot_style_can_be_disabled():
    layout = [
        _textarea(
            content='attendee_name',
            bottom='85',
            fontsize='16.0',
            width='80',
            flow_adopt_slot_style=False,
        ),
        _textarea(
            content='attendee_company',
            bottom='70',
            fontsize='10.0',
            width='40',
            flow_adopt_slot_style=False,
        ),
    ]
    packed = _pack(layout, ['attendee_name'])
    assert packed[0]['content'] == 'attendee_company'
    assert packed[0]['bottom'] == '85'
    assert packed[0]['fontsize'] == '10.0'
    assert packed[0]['width'] == '40'


def test_all_visible_fields_keep_order_and_slots():
    layout = [
        _textarea(content='attendee_name', bottom='85', fontsize='16.0'),
        _textarea(content='attendee_company', bottom='70', fontsize='10.0'),
    ]
    packed = _pack(layout, [])
    assert [obj['content'] for obj in packed] == ['attendee_name', 'attendee_company']
    assert packed[0]['bottom'] == '85'
    assert packed[1]['bottom'] == '70'


def test_single_visible_field_uses_first_slot():
    layout = [
        _textarea(content='attendee_name', bottom='85', fontsize='16.0'),
        _textarea(content='job', bottom='76', fontsize='12.0'),
        _textarea(content='wiki', bottom='64', fontsize='8.0'),
    ]
    packed = _pack(layout, ['attendee_name', 'job'])
    assert len(packed) == 1
    assert packed[0]['content'] == 'wiki'
    assert packed[0]['bottom'] == '85'
    assert packed[0]['fontsize'] == '16.0'


def test_middle_hidden_field_promotes_later_field():
    layout = [
        _textarea(content='attendee_name', bottom='85', fontsize='16.0'),
        _textarea(content='job', bottom='76', fontsize='12.0'),
        _textarea(content='wiki', bottom='64', fontsize='8.0'),
    ]
    packed = _pack(layout, ['job'])
    assert [obj['content'] for obj in packed] == ['attendee_name', 'wiki']
    assert packed[0]['bottom'] == '85'
    assert _flow_float(packed[1]['bottom']) == pytest.approx(76.0, abs=0.01)
    assert packed[1]['fontsize'] == '12.0'


def test_packing_preserves_draw_order_around_other_objects():
    layout = [
        _textarea(content='attendee_name', bottom='85', fontsize='16.0'),
        {
            'type': 'barcodearea',
            'left': '20',
            'bottom': '30',
            'size': '25',
            'content': 'secret',
            'flow_group': 'attendee-text',
            'flow_direction': 'down',
        },
        _textarea(content='attendee_company', bottom='70', fontsize='10.0'),
    ]
    packed = _pack(layout, [])
    kinds = [(obj.get('type'), obj.get('content')) for obj in packed]
    assert kinds == [
        ('textarea', 'attendee_name'),
        ('barcodearea', 'secret'),
        ('textarea', 'attendee_company'),
    ]


def test_tightening_leaves_barcode_at_designed_slot():
    layout = [
        _textarea(content='attendee_name', bottom='85', fontsize='10.0', flow_adopt_slot_style=False),
        {
            'type': 'barcodearea',
            'left': '20',
            'bottom': '30',
            'size': '30',
            'content': 'secret',
            'flow_group': 'attendee-text',
            'flow_direction': 'down',
            'flow_adopt_slot_style': False,
        },
        _textarea(content='attendee_company', bottom='20', fontsize='10.0', flow_adopt_slot_style=False),
    ]
    packed = _pack(layout, ['attendee_company'])
    barcode = next(obj for obj in packed if obj['type'] == 'barcodearea')
    assert barcode['bottom'] == '30'


def test_tightening_avoids_locked_barcode_span():
    layout = [
        _textarea(content='attendee_name', bottom='85', fontsize='10.0', flow_adopt_slot_style=False),
        {
            'type': 'barcodearea',
            'left': '20',
            'bottom': '50',
            'size': '30',
            'content': 'secret',
            'flow_group': 'attendee-text',
            'flow_direction': 'down',
            'flow_lock': True,
            'flow_adopt_slot_style': False,
        },
        _textarea(content='wiki', bottom='40', fontsize='10.0', flow_adopt_slot_style=False),
        _textarea(content='home', bottom='30', fontsize='10.0', flow_adopt_slot_style=False),
    ]
    packed = _pack(layout, ['home'])
    barcode = next(obj for obj in packed if obj['type'] == 'barcodearea')
    wiki = next(obj for obj in packed if obj.get('content') == 'wiki')
    assert barcode['bottom'] == '50'
    assert _flow_float(wiki['bottom']) == pytest.approx(40.0)


def test_tightening_avoids_locked_barcode_with_upward_rendered_text():
    layout = [
        _textarea(content='title', bottom='100', fontsize='40.0', flow_adopt_slot_style=False),
        {
            'type': 'barcodearea',
            'left': '20',
            'bottom': '88',
            'size': '10',
            'content': 'secret',
            'flow_group': 'attendee-text',
            'flow_direction': 'down',
            'flow_lock': True,
            'flow_adopt_slot_style': False,
        },
        _textarea(content='subtitle', bottom='40', fontsize='20.0', flow_adopt_slot_style=False),
        _textarea(content='footer', bottom='30', fontsize='10.0', flow_adopt_slot_style=False),
    ]
    packed = _pack(layout, ['footer'])
    subtitle = next(obj for obj in packed if obj.get('content') == 'subtitle')
    assert _flow_float(subtitle['bottom']) == pytest.approx(40.0)


def test_tightening_respects_locked_text_boundary():
    layout = [
        _textarea(content='attendee_name', bottom='85', fontsize='10.0', flow_adopt_slot_style=False),
        _textarea(
            content='job',
            bottom='81.47',
            fontsize='10.0',
            flow_adopt_slot_style=False,
            flow_lock=True,
        ),
        _textarea(content='wiki', bottom='70', fontsize='10.0', flow_adopt_slot_style=False),
        _textarea(content='home', bottom='60', fontsize='10.0', flow_adopt_slot_style=False),
    ]
    packed = _pack(layout, ['home'])
    wiki = next(obj for obj in packed if obj.get('content') == 'wiki')
    assert _flow_float(wiki['bottom']) == pytest.approx(70.0)


def test_locked_object_does_not_move():
    layout = [
        _textarea(content='attendee_name', bottom='85', fontsize='16.0'),
        {
            'type': 'barcodearea',
            'left': '20',
            'bottom': '30',
            'size': '25',
            'content': 'secret',
            'flow_group': 'attendee-text',
            'flow_lock': True,
            'flow_direction': 'down',
        },
        _textarea(content='attendee_company', bottom='70', fontsize='10.0'),
    ]
    packed = _pack(layout, ['attendee_name'])
    barcode = next(obj for obj in packed if obj['type'] == 'barcodearea')
    company = next(obj for obj in packed if obj.get('content') == 'attendee_company')
    assert barcode['bottom'] == '30'
    assert company['bottom'] == '85'


def test_larger_skipped_slot_is_used_as_destination():
    layout = [
        _textarea(content='title', bottom='90', fontsize='24.0', width='100'),
        _textarea(content='subtitle', bottom='70', fontsize='8.0', width='50'),
    ]
    packed = _pack(layout, ['title'])
    assert packed[0]['fontsize'] == '24.0'
    assert packed[0]['width'] == '100'


def test_default_badge_layout_compacts_unselected_fields():
    packed = apply_layout_flow(
        BadgeLayout().layout_data,
        _empty_contents(['attendee_job_title']),
        implicit_groups=True,
    )
    text = [obj for obj in packed if obj['type'] == 'textarea']
    assert [obj['content'] for obj in text] == ['attendee_name', 'attendee_company']
    assert text[0]['bottom'] == '85'
    assert _flow_float(text[1]['bottom']) == pytest.approx(83.0, abs=0.01)
    assert text[1]['fontsize'] == '12.0'
    barcode = next(obj for obj in packed if obj['type'] == 'barcodearea')
    assert barcode['bottom'] == '34'


def test_implicit_groups_are_opt_in():
    layout = [
        _textarea(content='attendee_name', flow_group='', bottom='85', fontsize='16.0'),
        _textarea(content='home_wiki', flow_group='', bottom='70', fontsize='10.0'),
    ]
    packed = _pack(layout, ['attendee_name'], implicit_groups=False)
    assert packed[0]['content'] == 'attendee_name'
    assert packed[1]['content'] == 'home_wiki'
    assert packed[1]['bottom'] == '70'


def test_ticket_renderer_keeps_empty_placeholder_lines():
    renderer = Renderer.__new__(Renderer)
    renderer.drop_emptied_placeholder_lines = False
    renderer.variables = {
        'attendee_name': {
            'evaluate': lambda op, order, ev: 'Ada Lovelace',
            'canonical_key': 'attendee_name',
        },
        'attendee_company': {
            'evaluate': lambda op, order, ev: '',
            'canonical_key': 'attendee_company',
        },
    }
    text = '{attendee_name}\n{attendee_company}\nFooter'
    result = renderer._resolve_layout_text_placeholders(text, None, None, None)
    assert result == 'Ada Lovelace\n\nFooter'


def test_resolve_layout_text_placeholders_drops_empty_line_keeps_spacing():
    renderer = BadgeRenderer.__new__(BadgeRenderer)
    renderer.variables = {
        'attendee_name': {
            'evaluate': lambda op, order, ev: 'Ada Lovelace',
            'canonical_key': 'attendee_name',
        },
        'home_wiki': {
            'evaluate': lambda op, order, ev: '',
            'canonical_key': 'home_wiki',
        },
    }
    text = '{attendee_name}\n\n{home_wiki}\nFooter'
    result = renderer._resolve_layout_text_placeholders(text, None, None, None)
    assert result == 'Ada Lovelace\n\nFooter'

    hidden = renderer._resolve_layout_text_placeholders(
        text,
        None,
        None,
        None,
        hidden_fields={'home_wiki'},
    )
    assert hidden == 'Ada Lovelace\n\nFooter'


def test_badge_renderer_opts_into_implicit_groups():
    assert BadgeRenderer.implicit_flow_groups is True
    assert BadgeRenderer.drop_emptied_placeholder_lines is True
    assert Renderer.implicit_flow_groups is False
    assert Renderer.drop_emptied_placeholder_lines is False


def test_layout_for_page_compacts_on_badge_renderer():
    renderer = BadgeRenderer.__new__(BadgeRenderer)
    renderer.layout = [
        _textarea(content='attendee_name', flow_group='', bottom='85', fontsize='16.0', width='80'),
        _textarea(content='home_wiki', flow_group='', bottom='70', fontsize='10.0', width='40'),
    ]

    def resolved_text(_op, _order, obj):
        return '' if obj.get('content') == 'attendee_name' else 'Wiki'

    renderer._cached_text_content = resolved_text
    packed = renderer.layout_for_page(None, None)
    assert [obj['content'] for obj in packed] == ['home_wiki']
    assert packed[0]['bottom'] == '85'
    assert packed[0]['fontsize'] == '10.0'
    assert packed[0]['width'] == '40'


def test_layout_for_page_does_not_implicitly_pack_tickets():
    renderer = Renderer.__new__(Renderer)
    renderer.layout = [
        _textarea(content='attendee_name', flow_group='', bottom='85', fontsize='16.0'),
        _textarea(content='home_wiki', flow_group='', bottom='70', fontsize='10.0'),
    ]

    def resolved_text(_op, _order, obj):
        return '' if obj.get('content') == 'attendee_name' else 'Wiki'

    renderer._cached_text_content = resolved_text
    packed = renderer.layout_for_page(None, None)
    assert [obj['content'] for obj in packed] == ['attendee_name', 'home_wiki']
    assert packed[1]['bottom'] == '70'


def test_empty_value_compacts_like_unselected_field():
    packed = _pack(BadgeLayout().layout_data, ['attendee_name', 'attendee_job_title'])
    text = [obj for obj in packed if obj['type'] == 'textarea']
    assert [obj['content'] for obj in text] == ['attendee_company']
    assert text[0]['bottom'] == '85'
    assert text[0]['fontsize'] == '12.0'


def test_mixed_downward_flow_does_not_overlap():
    layout = [
        _textarea(
            content='a',
            bottom='85',
            fontsize='12.0',
            downward=True,
            flow_adopt_slot_style=False,
        ),
        _textarea(
            content='b',
            bottom='75',
            fontsize='12.0',
            downward=False,
            flow_adopt_slot_style=False,
        ),
        _textarea(
            content='c',
            bottom='65',
            fontsize='12.0',
            downward=False,
            flow_adopt_slot_style=False,
        ),
    ]
    packed = _pack(layout, ['c'], implicit_groups=False)
    assert [obj['content'] for obj in packed] == ['a', 'b']
    span_a = _flow_textarea_vertical_span(packed[0])
    span_b = _flow_textarea_vertical_span(packed[1])
    assert span_b[1] <= span_a[0] + 0.01


def test_downward_flow_preserves_consistent_inter_slot_spacing():
    layout = [
        _textarea(content='name', flow_group='', bottom='86', fontsize='14.0', downward=True),
        _textarea(content='job', flow_group='', bottom='77', fontsize='10.5', downward=True),
        _textarea(content='company', flow_group='', bottom='70', fontsize='10.5', downward=True),
        _textarea(content='wiki', flow_group='', bottom='63', fontsize='9.0', downward=True),
    ]
    full = _pack(layout, [])
    missing_job = _pack(layout, ['job'])
    missing_name = _pack(layout, ['name'])

    def gaps(items):
        spans = [_flow_textarea_vertical_span(item) for item in items]
        return [round(prev[0] - cur[1], 2) for prev, cur in zip(spans, spans[1:])]

    assert gaps(full)[:2] == gaps(missing_job) == gaps(missing_name)
