import csv
from datetime import datetime, timedelta, timezone
from io import BytesIO, StringIO
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import openpyxl
import pytest
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils.timezone import now
from django_scopes import scope

from eventyay.base.models import WaitingListEntry
from eventyay.features.analytics.graphs.tasks import (
    _safe_xlsx_cell,
    generate_attendee_session_list,
    generate_poll_history,
)
from eventyay.plugins.sendmail.forms import EmailQueueEditForm, _validate_attachment_extension


@pytest.fixture
def item(event):
    with scope(event=event):
        return event.products.create(name='Budget Ticket', default_price=23)


def test_attachment_extension_validation():
    _validate_attachment_extension(SimpleNamespace(name='ticket.pdf'))
    with pytest.raises(ValidationError):
        _validate_attachment_extension(SimpleNamespace(name='evil.html'))


def test_analytics_xlsx_cell_formula_neutralization():
    assert _safe_xlsx_cell('=CMD()') == "'=CMD()"
    assert _safe_xlsx_cell('+1+1') == "'+1+1"
    assert _safe_xlsx_cell('-1+1') == "'-1+1"
    assert _safe_xlsx_cell('@SUM(A1)') == "'@SUM(A1)"
    assert _safe_xlsx_cell('normal') == 'normal'


def test_poll_history_workbook_stores_formulas_as_text():
    captured = {}

    class _FakeStoredFile:
        def __init__(self):
            self.file = MagicMock()
            self.file.url = '/media/report.xlsx'
            self.file.save.side_effect = lambda name, content: captured.setdefault('bytes', content.read())

    fake_vote = SimpleNamespace(
        option=SimpleNamespace(content='=HYPERLINK("http://evil")'),
        sender=SimpleNamespace(pk=1, token_id='+123', profile={'display_name': '=SUM(1,2)'}),
    )
    fake_poll = SimpleNamespace(content='@POLL')
    fake_room = SimpleNamespace(polls=SimpleNamespace(all=lambda: [fake_poll]))
    fake_qs = MagicMock()
    fake_qs.order_by.return_value.select_related.return_value = [fake_vote]

    with (
        patch('eventyay.features.analytics.graphs.tasks.Room.objects.get', return_value=fake_room),
        patch('eventyay.features.analytics.graphs.tasks.PollVote.objects.filter', return_value=fake_qs),
        patch('eventyay.features.analytics.graphs.tasks.StoredFile.objects.create', return_value=_FakeStoredFile()),
    ):
        url = generate_poll_history.run(SimpleNamespace(pk=1), {'room': 1})

    assert url == '/media/report.xlsx'
    wb = openpyxl.load_workbook(BytesIO(captured['bytes']))
    ws = wb.active
    assert ws['A1'].data_type == 's' and ws['A1'].value == "'@POLL"
    assert ws['A4'].data_type == 's' and ws['A4'].value == "'=HYPERLINK(\"http://evil\")"
    assert ws['C4'].data_type == 's' and ws['C4'].value == "'+123"
    assert ws['D4'].data_type == 's' and ws['D4'].value == "'=SUM(1,2)"


def test_attendee_session_list_workbook_stores_formulas_as_text():
    captured = {}

    class _FakeStoredFile:
        def __init__(self):
            self.file = MagicMock()
            self.file.url = '/media/sessions.xlsx'
            self.file.save.side_effect = lambda name, content: captured.setdefault('bytes', content.read())

    start = datetime(2026, 5, 1, 10, 0, tzinfo=timezone.utc)
    end = start + timedelta(minutes=30)
    fake_room = SimpleNamespace(pretalx_id=10, name='=ROOM()')
    fake_event = SimpleNamespace(
        pk=1,
        rooms=SimpleNamespace(filter=lambda deleted=False: [fake_room]),
    )
    fake_user = SimpleNamespace(
        pk=7,
        token_id='-999',
        profile={'display_name': '=CMD()'},
        traits=['=TRAIT1', 'ok'],
        room_views_for_talk=[SimpleNamespace(start=start, end=end)],
    )
    fake_schedule = {'talks': [{'title': '+TALK', 'start': start.isoformat(), 'end': end.isoformat(), 'room': 10}]}
    fake_qs = MagicMock()
    fake_qs.prefetch_related.return_value = [fake_user]

    with (
        patch('eventyay.features.analytics.graphs.tasks.get_event_timezone', return_value=timezone.utc),
        patch('eventyay.features.analytics.graphs.tasks.get_schedule', return_value=fake_schedule),
        patch('eventyay.features.analytics.graphs.tasks.User.objects.filter', return_value=fake_qs),
        patch('eventyay.features.analytics.graphs.tasks.StoredFile.objects.create', return_value=_FakeStoredFile()),
    ):
        url = generate_attendee_session_list.run(fake_event, {})

    assert url == '/media/sessions.xlsx'
    wb = openpyxl.load_workbook(BytesIO(captured['bytes']))
    ws = wb.active
    assert ws['A1'].data_type == 's' and ws['A1'].value == "'+TALK"
    assert ws['A2'].data_type == 's' and ws['A2'].value == "'=ROOM()"
    assert ws['B4'].data_type == 's' and ws['B4'].value == "'-999"
    assert ws['C4'].data_type == 's' and ws['C4'].value == "'=CMD()"
    assert ws['E4'].data_type == 's' and ws['E4'].value == "'=TRAIT1,ok"


@pytest.mark.django_db
def test_waiting_list_csv_export_neutralizes_formulas_and_keeps_negative_priority(event, item, organizer_client):
    with scope(event=event):
        WaitingListEntry.objects.create(
            event=event,
            product=item,
            email='attendee@example.com',
            name_parts={'_legacy': '=SUM(1,2)'},
            priority=-1,
        )
    url = f'/control/event/{event.organizer.slug}/{event.slug}/waitinglist/?download=yes'
    response = organizer_client.get(url)
    assert response.status_code == 200
    rows = list(csv.reader(StringIO(response.content.decode('utf-8')), quotechar='"'))
    assert rows[1][0] == "'=SUM(1,2)"
    assert rows[1][-1] == '-1'


def test_invoice_introductory_text_preserves_br_tags():
    import nh3
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.platypus import Paragraph

    text = 'First line<br />Second line'
    cleaned = nh3.clean(text, tags={'br'}).replace('<br>', '<br/>')
    paragraph = Paragraph(cleaned, getSampleStyleSheet()['Normal'])
    assert 'First line' in paragraph.text and '<br/>' in paragraph.text and 'Second line' in paragraph.text


def test_outbox_attachment_replacement_rejects_unsafe_extension():
    with pytest.raises(ValidationError):
        EmailQueueEditForm.base_fields['new_attachment'].validators[0](SimpleUploadedFile('evil.html', b'x'))


def test_invoice_paragraph_sanitized_br_parses_in_reportlab():
    import nh3
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.platypus import Paragraph

    raw = 'Ticket<br />Attendee: Jane Doe<script>alert(1)</script>'
    cleaned = nh3.clean(raw, tags={'br', 'b', 'i', 'u'}).replace('<br>', '<br/>')
    p = Paragraph(cleaned, getSampleStyleSheet()['Normal'])
    assert '<br/>' in p.text and '<script>' not in p.text
