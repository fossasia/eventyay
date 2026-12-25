import pytest

from eventyay.base.pdf import (
    Renderer,
    _flow_float,
    _flow_textarea_vertical_span,
    _textarea_extent_mm,
    apply_layout_flow,
    assign_implicit_flow_groups,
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
    base_layout = [
        _textarea(content='title', bottom='90', fontsize='10.0', downward=True, flow_adopt_slot_style=False),
        _textarea(content='spacer', bottom='86', fontsize='20.0', downward=True, flow_adopt_slot_style=False),
        _textarea(content='wiki', bottom='75', fontsize='10.0', downward=True, flow_adopt_slot_style=False),
        _textarea(content='home', bottom='60', fontsize='10.0', downward=True, flow_adopt_slot_style=False),
    ]
    barcode = {
        'type': 'barcodearea',
        'left': '20',
        'bottom': '76',
        'size': '6',
        'content': 'secret',
        'flow_group': 'attendee-text',
        'flow_direction': 'down',
        'flow_lock': True,
        'flow_adopt_slot_style': False,
    }
    unblocked = _pack(base_layout, ['spacer'])
    unblocked_home = next(obj for obj in unblocked if obj.get('content') == 'home')
    assert _flow_float(unblocked_home['bottom']) == pytest.approx(78.53, abs=0.05)

    packed = _pack(base_layout[:3] + [barcode] + base_layout[3:], ['spacer'])
    packed_barcode = next(obj for obj in packed if obj['type'] == 'barcodearea')
    packed_wiki = next(obj for obj in packed if obj.get('content') == 'wiki')
    packed_home = next(obj for obj in packed if obj.get('content') == 'home')
    assert packed_barcode['bottom'] == '76'
    assert _flow_float(packed_wiki['bottom']) == pytest.approx(86.0)
    assert _flow_float(packed_home['bottom']) == pytest.approx(75.0)


def test_tightening_avoids_locked_barcode_with_upward_rendered_text():
    title = _textarea(content='title', bottom='105', fontsize='10.0', downward=False, flow_adopt_slot_style=False)
    empty_slot = _textarea(
        content='empty_slot',
        bottom='96',
        fontsize='10.0',
        downward=False,
        flow_adopt_slot_style=False,
    )
    large_subtitle = _textarea(
        content='subtitle',
        bottom='70',
        fontsize='28.35',
        downward=False,
        flow_adopt_slot_style=False,
    )
    barcode_tight = {
        'type': 'barcodearea',
        'left': '20',
        'bottom': '99',
        'size': '4',
        'content': 'secret',
        'flow_group': 'attendee-text',
        'flow_direction': 'down',
        'flow_lock': True,
        'flow_adopt_slot_style': False,
    }
    packed_tight = _pack([title, empty_slot, barcode_tight, large_subtitle], ['empty_slot'])
    subtitle_tight = next(obj for obj in packed_tight if obj.get('content') == 'subtitle')
    assert _flow_float(subtitle_tight['bottom']) == pytest.approx(70.0)

    barcode_high = dict(barcode_tight, bottom='100')
    packed_large = _pack([title, empty_slot, barcode_high, large_subtitle], ['empty_slot'])
    large_out = next(obj for obj in packed_large if obj.get('content') == 'subtitle')
    assert _flow_float(large_out['bottom']) == pytest.approx(89.53, abs=0.05)

    small_subtitle = _textarea(
        content='subtitle',
        bottom='70',
        fontsize='10.0',
        downward=False,
        flow_adopt_slot_style=False,
    )
    small_packed = _pack([title, empty_slot, barcode_high, small_subtitle], ['empty_slot'])
    small_out = next(obj for obj in small_packed if obj.get('content') == 'subtitle')
    assert _flow_float(small_out['bottom']) == pytest.approx(96.0)


def test_tightening_respects_locked_text_boundary():
    layout = [
        _textarea(content='attendee_name', bottom='85', fontsize='10.0', flow_adopt_slot_style=False),
        _textarea(
            content='job',
            bottom='75',
            fontsize='10.0',
            flow_adopt_slot_style=False,
            flow_lock=True,
        ),
        _textarea(content='wiki', bottom='60', fontsize='10.0', flow_adopt_slot_style=False),
        _textarea(content='empty_lower', bottom='52', fontsize='10.0', flow_adopt_slot_style=False),
        _textarea(content='home', bottom='44', fontsize='10.0', flow_adopt_slot_style=False),
    ]
    packed = _pack(layout, ['attendee_name', 'empty_lower'])
    job = next(obj for obj in packed if obj.get('content') == 'job')
    wiki = next(obj for obj in packed if obj.get('content') == 'wiki')
    home = next(obj for obj in packed if obj.get('content') == 'home')
    assert _flow_float(job['bottom']) == pytest.approx(75.0)
    assert _flow_float(wiki['bottom']) == pytest.approx(60.0)
    assert _flow_float(home['bottom']) == pytest.approx(52.0)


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
            'evaluate': lambda op, order, ev: 'ExampleWiki',
            'canonical_key': 'home_wiki',
        },
    }
    text = '{attendee_name}\n\n{home_wiki}\nFooter'
    result = renderer._resolve_layout_text_placeholders(text, None, None, None)
    assert result == 'Ada Lovelace\n\nExampleWiki\nFooter'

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


def test_same_row_ungrouped_fields_are_not_implicitly_stacked():
    layout = [
        _textarea(content='first_col', flow_group='', left='10', bottom='80', width='6'),
        _textarea(content='second_col', flow_group='', left='17', bottom='80', width='6'),
    ]
    grouped = assign_implicit_flow_groups(layout)
    assert [obj.get('flow_group') for obj in grouped] == ['', '']

    packed = _pack(layout, ['first_col'])
    assert len(packed) == 2
    assert packed[1]['left'] == '17'
    assert packed[1]['bottom'] == '80'


def test_implicit_flow_group_ids_avoid_existing_saved_names():
    layout = [
        _textarea(content='saved_a', flow_group='implicit-stack-1', left='0', bottom='90'),
        _textarea(content='saved_b', flow_group='implicit-stack-1', left='0', bottom='80'),
        _textarea(content='auto_a', flow_group='', left='0', bottom='60'),
        _textarea(content='auto_b', flow_group='', left='0', bottom='52'),
    ]
    grouped = assign_implicit_flow_groups(layout)
    assert grouped[0]['flow_group'] == 'implicit-stack-1'
    assert grouped[1]['flow_group'] == 'implicit-stack-1'
    assert grouped[2]['flow_group'] == 'implicit-stack-2'
    assert grouped[3]['flow_group'] == 'implicit-stack-2'


def test_non_string_flow_group_values_are_ignored_safely():
    layout = [
        _textarea(content='top', flow_group=['bad'], bottom='85'),
        _textarea(content='bottom', flow_group={'bad': 1}, bottom='77'),
    ]
    packed = _pack(layout, ['top'], implicit_groups=True)
    assert len(packed) == 1
    assert packed[0]['bottom'] == '85'


def test_visible_locked_text_preserves_reading_order_across_boundary():
    layout = [
        _textarea(content='name', bottom='85', fontsize='10.0', flow_adopt_slot_style=False),
        _textarea(
            content='locked_label',
            bottom='75',
            fontsize='10.0',
            flow_lock=True,
            flow_adopt_slot_style=False,
        ),
        _textarea(content='company', bottom='65', fontsize='10.0', flow_adopt_slot_style=False),
    ]
    packed = _pack(layout, ['name'])
    assert [(obj['content'], _flow_float(obj['bottom'])) for obj in packed] == [
        ('locked_label', pytest.approx(75.0)),
        ('company', pytest.approx(65.0)),
    ]


def test_barcode_not_promoted_when_destination_clips_page():
    layout = [
        _textarea(content='empty_header', bottom='104', fontsize='10.0', downward=True, flow_adopt_slot_style=False),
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
    ]
    packed_clip = apply_layout_flow(
        layout,
        _empty_contents(['empty_header']),
        page_size_mm=(148.0, 105.0),
    )
    assert len(packed_clip) == 1
    assert packed_clip[0]['bottom'] == '30'

    layout_fitting = [
        _textarea(content='empty_header', bottom='70', fontsize='10.0', downward=True, flow_adopt_slot_style=False),
        layout[1],
    ]
    packed_fit = apply_layout_flow(
        layout_fitting,
        _empty_contents(['empty_header']),
        page_size_mm=(148.0, 105.0),
    )
    assert len(packed_fit) == 1
    assert packed_fit[0]['bottom'] == '70'


def test_single_promoted_textarea_avoids_locked_barcode_overlap():
    layout = [
        _textarea(
            content='empty_top',
            bottom='85',
            fontsize='10.0',
            downward=True,
            flow_adopt_slot_style=False,
        ),
        {
            'type': 'barcodearea',
            'left': '20',
            'bottom': '75',
            'size': '7',
            'content': 'secret',
            'flow_group': 'attendee-text',
            'flow_direction': 'down',
            'flow_lock': True,
            'flow_adopt_slot_style': False,
        },
        _textarea(
            content='long_company',
            bottom='50',
            fontsize='28.35',
            downward=True,
            flow_adopt_slot_style=False,
        ),
    ]
    packed = _pack(layout, ['empty_top'])
    company = next(obj for obj in packed if obj.get('content') == 'long_company')
    assert _flow_float(company['bottom']) == pytest.approx(50.0)


def test_implicit_packing_keeps_wider_field_clear_of_adjacent_barcode():
    layout = [
        _textarea(
            content='attendee_job_title',
            flow_group='',
            left='10',
            bottom='85',
            width='40',
            fontsize='12.0',
            downward=True,
        ),
        _textarea(
            content='attendee_name',
            flow_group='',
            left='10',
            bottom='70',
            width='90',
            fontsize='14.0',
            downward=True,
        ),
        {
            'type': 'barcodearea',
            'left': '55',
            'bottom': '78',
            'size': '25',
            'content': 'secret',
        },
    ]
    packed_without_barcode = _pack(layout[:2], ['attendee_job_title'])
    assert packed_without_barcode[0]['content'] == 'attendee_name'
    assert packed_without_barcode[0]['bottom'] == '85'

    packed = _pack(layout, ['attendee_job_title'])
    name = next(obj for obj in packed if obj.get('content') == 'attendee_name')
    barcode = next(obj for obj in packed if obj['type'] == 'barcodearea')
    assert name['bottom'] == '70'
    assert name['width'] == '90'
    assert barcode['bottom'] == '78'
    name_x0, name_x1, name_y0, name_y1 = (
        float(name['left']),
        float(name['left']) + float(name['width']),
        float(name['bottom']) - float(name['fontsize']) * 25.4 / 72,
        float(name['bottom']),
    )
    qr_x0, qr_x1 = float(barcode['left']), float(barcode['left']) + float(barcode['size'])
    qr_y0, qr_y1 = float(barcode['bottom']), float(barcode['bottom']) + float(barcode['size'])
    assert not (name_x0 < qr_x1 and qr_x0 < name_x1 and name_y0 < qr_y1 and qr_y0 < name_y1)


def test_implicit_packing_keeps_wider_field_clear_of_adjacent_logo():
    layout = [
        _textarea(
            content='attendee_job_title',
            flow_group='',
            left='10',
            bottom='85',
            width='40',
            fontsize='12.0',
            downward=True,
        ),
        _textarea(
            content='attendee_name',
            flow_group='',
            left='10',
            bottom='70',
            width='90',
            fontsize='14.0',
            downward=True,
        ),
        {
            'type': 'imagearea',
            'left': '55',
            'bottom': '78',
            'width': '25',
            'height': '25',
            'content': 'logo',
        },
    ]
    packed_without_logo = _pack(layout[:2], ['attendee_job_title'])
    assert packed_without_logo[0]['bottom'] == '85'

    packed = _pack(layout, ['attendee_job_title'])
    name = next(obj for obj in packed if obj.get('content') == 'attendee_name')
    assert name['bottom'] == '70'


def test_textarea_not_promoted_when_destination_clips_page():
    layout = [
        _textarea(
            content='empty_header',
            flow_group='',
            bottom='104',
            fontsize='10.0',
            downward=False,
        ),
        _textarea(
            content='attendee_name',
            flow_group='',
            bottom='96',
            fontsize='10.0',
            downward=False,
        ),
    ]
    packed = apply_layout_flow(
        layout,
        _empty_contents(['empty_header']),
        implicit_groups=True,
        page_size_mm=(148.0, 105.0),
    )
    assert len(packed) == 1
    assert packed[0]['content'] == 'attendee_name'
    assert packed[0]['bottom'] == '96'


def test_ticket_renderer_preserves_multiline_placeholder():
    renderer = Renderer.__new__(Renderer)
    renderer.variables = {
        'attendee_name': {
            'evaluate': lambda op, order, ev: 'Ada Lovelace',
            'canonical_key': 'attendee_name',
        },
    }
    text = '{attendee_name\n}Footer'
    assert renderer._resolve_layout_text_placeholders(text, None, None, None) == 'Ada LovelaceFooter'
