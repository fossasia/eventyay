import json
from io import BytesIO

import pytest
from bs4 import BeautifulSoup
from django.urls import reverse
from django_scopes import scope
from pypdf import PdfReader
from reportlab.lib import pagesizes
from reportlab.pdfgen import canvas

from eventyay.base.models import Order, OrderPosition, Product
from eventyay.plugins.badges.exporters import BadgeRenderer
from eventyay.plugins.badges.models import BadgeLayout
from eventyay.plugins.badges.views import _open_layout_background
from eventyay.plugins.ticketoutputpdf.models import TicketLayout


def _enable_pdf_plugins(event):
    plugins = [p for p in event.get_plugins() if p]
    for module in ('eventyay.plugins.badges', 'eventyay.plugins.ticketoutputpdf'):
        if module not in plugins:
            plugins.append(module)
    event.plugins = ','.join(plugins)
    event.save(update_fields=['plugins'])


def _sample_layout(pinned=False):
    return [
        {
            'type': 'textarea',
            'left': '10.00',
            'bottom': '20.00',
            'fontsize': '16.0',
            'color': [0, 0, 0, 1],
            'fontfamily': 'Open Sans',
            'bold': False,
            'italic': False,
            'width': '50.00',
            'downward': False,
            'autofit_width': False,
            'content': 'event_name',
            'text': 'Sample Event',
            'rotation': 0,
            'align': 'left',
            'pinned': pinned,
        }
    ]


@pytest.mark.django_db
@pytest.mark.parametrize('kind', ['badges', 'tickets'])
def test_pdf_editors_expose_pin_and_group_text_controls(organizer_client, organizer, event, kind, settings):
    settings.SITE_URL = 'https://testserver'
    _enable_pdf_plugins(event)
    with scope(organizer=organizer):
        if kind == 'badges':
            layout = BadgeLayout.objects.create(event=event, name='Layout 1', default=True)
            url = reverse(
                'plugins:badges:edit',
                kwargs={'organizer': organizer.slug, 'event': event.slug, 'layout': layout.pk},
            )
        else:
            layout = TicketLayout.objects.create(event=event, name='Layout 1', default=True)
            url = reverse(
                'plugins:ticketoutputpdf:edit',
                kwargs={'organizer': organizer.slug, 'event': event.slug, 'layout': layout.pk},
            )

    response = organizer_client.get(url)
    assert response.status_code == 200
    doc = BeautifulSoup(response.content, 'lxml')

    pin_btn = doc.select_one('#toolbox-pin')
    assert pin_btn is not None
    assert pin_btn.select_one('.fa-thumb-tack') is not None
    assert doc.select_one('.text-format #toolbox-fontsize') is not None
    assert doc.select_one('.text-format #toolbox-col') is not None
    assert doc.select_one('.text-individual #toolbox-content') is not None
    assert doc.select_one('.text-individual #toolbox-textwidth') is not None
    assert doc.select_one('.text-individual #toolbox-textrotation') is not None
    assert doc.select_one('script[src*="editor.js?v=pinned1"]') is not None


@pytest.mark.django_db
@pytest.mark.parametrize('kind', ['badges', 'tickets'])
def test_pdf_editors_persist_pinned_state(organizer_client, organizer, event, kind, settings):
    settings.SITE_URL = 'https://testserver'
    _enable_pdf_plugins(event)
    with scope(organizer=organizer):
        if kind == 'badges':
            layout = BadgeLayout.objects.create(event=event, name='Layout 1', default=True)
            url = reverse(
                'plugins:badges:edit',
                kwargs={'organizer': organizer.slug, 'event': event.slug, 'layout': layout.pk},
            )
        else:
            layout = TicketLayout.objects.create(event=event, name='Layout 1', default=True)
            url = reverse(
                'plugins:ticketoutputpdf:edit',
                kwargs={'organizer': organizer.slug, 'event': event.slug, 'layout': layout.pk},
            )

    posted_data = _sample_layout(pinned=True)
    resp = organizer_client.post(
        url,
        {'data': json.dumps(posted_data)},
        HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        follow=True,
    )
    assert resp.status_code == 200
    assert resp.json().get('status') == 'ok'

    with scope(organizer=organizer):
        layout.refresh_from_db()
        saved_layout = json.loads(layout.layout)
    assert len(saved_layout) == 1
    assert saved_layout[0].get('pinned') is True

    reload_doc = BeautifulSoup(organizer_client.get(url).content, 'lxml')
    reloaded_layout = json.loads(reload_doc.select_one('#editor-data').text)
    assert reloaded_layout[0].get('pinned') is True


@pytest.mark.django_db
def test_pinned_state_does_not_alter_rendered_pdf(organizer, event):
    _enable_pdf_plugins(event)
    with scope(organizer=organizer):
        layout_obj = BadgeLayout.objects.create(event=event, name='Layout 1', default=True)
        product = Product.objects.create(event=event, name='Standard', default_price=0)
        order = Order.objects.create(event=event, status=Order.STATUS_PAID, email='attendee@example.com', total=0)
        position = OrderPosition.objects.create(
            order=order,
            product=product,
            price=0,
            attendee_name_parts={'full_name': 'Alice Example'},
        )
        BadgeRenderer._register_fonts()

        def render_bytes(pinned):
            buf = BytesIO()
            with _open_layout_background(layout_obj) as bg:
                renderer = BadgeRenderer(event, _sample_layout(pinned=pinned), bg)
                pdf_canvas = canvas.Canvas(buf, pagesize=pagesizes.A4)
                renderer.draw_page(pdf_canvas, order, position)
                pdf_canvas.save()
                return renderer.render_background(buf, 'Badge').read()

        unpinned_pdf = render_bytes(pinned=False)
        pinned_pdf = render_bytes(pinned=True)

    unpinned_text = [page.extract_text() for page in PdfReader(BytesIO(unpinned_pdf)).pages]
    pinned_text = [page.extract_text() for page in PdfReader(BytesIO(pinned_pdf)).pages]
    assert len(unpinned_pdf) == len(pinned_pdf)
    assert unpinned_text == pinned_text
