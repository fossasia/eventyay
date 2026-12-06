from bs4 import BeautifulSoup
from django.template.loader import render_to_string
from django.urls import reverse


def test_organizer_field_move_controls():
    rows = [
        {'sort_id': 'field:name', 'label': 'Your name', 'locked': True},
        {'sort_id': 'question:7', 'label': 'Budget', 'is_custom': True, 'edit_url': '/edit/', 'delete_url': '/delete/'},
    ]
    html = render_to_string(
        'pretixcontrol/admin/includes/organizer_forms_panel.html',
        {'organizer_request_enabled': True, 'field_rows': rows},
    )
    table = BeautifulSoup(html, 'lxml').select_one('tbody[dragsort-url]')
    assert table['dragsort-url'] == reverse('eventyay_admin:admin.organizer_forms.order')
    for field in rows:
        row = table.find('tr', attrs={'dragsort-id': field['sort_id']})
        handle = row.select_one('th button.dragsort-button')
        assert handle and handle['aria-label'] == f'Move {field["label"]}'
        label_container = handle.find_next_sibling()
        assert label_container is not None
        assert label_container.find(string=field['label']) is not None
        assert row.select('[draggable="true"]') == [handle]
