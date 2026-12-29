"""Regression tests for issue #8300: customer order page ticket download banner.

Verifies that the download banner in fragment_downloads.html renders valid HTML
(no <form> nested inside <p>), separates intro text from the combined-download
actions on multi-ticket orders, keeps single-ticket and ticket-page banners
clean, and compiles cleanly in presale SCSS.
"""

import re
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import pytest
import sass
from bs4 import BeautifulSoup
from django.conf import settings
from django.test import override_settings
from django.utils import timezone
from django.utils.formats import date_format
from django_scopes import scope

from eventyay.base.models import Order, OrderPosition, Product


TEST_SETTINGS = {
    'SITE_URL': 'https://testserver',
    'SITE_NETLOC': 'testserver',
    'COMPRESS_ENABLED': False,
    'COMPRESS_OFFLINE': False,
    'CELERY_TASK_ALWAYS_EAGER': True,
    'CELERY_ALWAYS_EAGER': True,
    'HAS_CELERY': False,
}


@pytest.fixture(autouse=True)
def banner_test_settings():
    with override_settings(**TEST_SETTINGS):
        yield


def setup_ticket_event(event):
    event.tickets_published = True
    event.save(update_fields=['tickets_published'])
    event.settings.ticket_download = True
    event.settings.ticketoutput_pdf__enabled = True


def create_paid_order(event, email, code, count):
    now = timezone.now()
    with scope(organizer=event.organizer, event=event):
        product = Product.objects.create(
            event=event,
            name='General Admission',
            default_price=Decimal('10.00'),
            admission=True,
        )
        order = Order.objects.create(
            event=event,
            code=code,
            email=email,
            status=Order.STATUS_PAID,
            datetime=now,
            expires=now + timedelta(days=7),
            total=Decimal('10.00') * count,
            locale='en',
            email_known_to_work=True,
        )
        positions = [
            OrderPosition.objects.create(
                order=order,
                product=product,
                price=Decimal('10.00'),
                attendee_name_parts={'full_name': f'Attendee {idx}', '_scheme': 'full'},
                attendee_email=email,
                secret=f'secret-{code.lower()}-{idx}',
            )
            for idx in range(1, count + 1)
        ]
    return order, positions


def extract_css_block(css_text: str, selector: str) -> str:
    match = re.search(rf'(?:^|[}}\s]){re.escape(selector)}\s*\{{([^}}]*)\}}', css_text, re.MULTILINE)
    assert match is not None, f'Expected CSS rule block for selector {selector!r}'
    return match.group(1)


@pytest.mark.django_db
def test_multi_ticket_order_banner_separates_text_and_actions_with_valid_html(authenticated_client, user, event):
    setup_ticket_event(event)
    order, _positions = create_paid_order(event, user.email, code='MULTI8300', count=2)

    url = f'/{event.organizer.slug}/{event.slug}/order/{order.code}/{order.secret}/'
    response = authenticated_client.get(url)
    assert response.status_code == 200

    soup = BeautifulSoup(response.content, 'html.parser')
    banner = soup.select_one('.alert.alert-info.info-download')
    assert banner is not None

    # Valid HTML: no <form> may be nested inside any <p> element.
    assert banner.select('p form') == []
    # No inner <p class="info-download"> duplicating the outer banner class.
    assert banner.select('p.info-download') == []

    content = banner.select_one('div.info-download-content')
    assert content is not None

    intro = content.select_one('p.info-download-text')
    assert intro is not None
    intro_text = ' '.join(intro.get_text().split())
    assert 'Please have your ticket ready when entering the event.' in intro_text
    assert 'Download your tickets here:' in intro_text
    assert 'Download all tickets at once:' not in banner.get_text()

    actions = content.select_one('div.info-download-actions')
    assert actions is not None
    assert actions.select_one('.info-download-label') is None

    forms = actions.select('form.download-btn-form')
    assert len(forms) == 1
    assert forms[0]['action'].endswith(f'/order/{order.code}/{order.secret}/download/pdf')
    assert 'Download tickets (PDF)' in forms[0].get_text()


@pytest.mark.django_db
def test_multi_ticket_order_banner_lists_pdf_and_badge_buttons_together(authenticated_client, user, event):
    setup_ticket_event(event)
    event.plugins += ',eventyay.plugins.badges'
    event.save(update_fields=['plugins'])
    event.settings.ticketoutput_badge__enabled = True
    with scope(organizer=event.organizer, event=event):
        event.badge_layouts.create(name='Default Badge', default=True)
    order, _positions = create_paid_order(event, user.email, code='BADGE8300', count=2)

    url = f'/{event.organizer.slug}/{event.slug}/order/{order.code}/{order.secret}/'
    response = authenticated_client.get(url)
    assert response.status_code == 200

    soup = BeautifulSoup(response.content, 'html.parser')
    banner = soup.select_one('.alert.alert-info.info-download')
    assert banner is not None
    assert banner.select('p form') == []

    # Both combined-download buttons share one actions row, so they line up.
    actions = banner.select('div.info-download-actions')
    assert len(actions) == 1
    forms = actions[0].select('form.download-btn-form')
    assert sorted(form['action'].rsplit('/', 1)[-1] for form in forms) == ['badge', 'pdf']
    assert all(form.parent is actions[0] for form in forms)


@pytest.mark.django_db
def test_single_ticket_order_and_position_page_banners_use_valid_html(authenticated_client, user, event):
    setup_ticket_event(event)
    order, positions = create_paid_order(event, user.email, code='SINGLE8300', count=1)
    pos = positions[0]

    for page_url, expected_suffix in (
        (
            f'/{event.organizer.slug}/{event.slug}/order/{order.code}/{order.secret}/',
            f'/order/{order.code}/{order.secret}/download/{pos.pk}/pdf',
        ),
        (
            f'/{event.organizer.slug}/{event.slug}/ticket/{order.code}/{pos.positionid}/{pos.web_secret}/',
            f'/ticket/{order.code}/{pos.positionid}/{pos.web_secret}/download/{pos.pk}/pdf',
        ),
    ):
        response = authenticated_client.get(page_url)
        assert response.status_code == 200

        soup = BeautifulSoup(response.content, 'html.parser')
        banner = soup.select_one('.alert.alert-info.info-download')
        assert banner is not None
        assert banner.select('p form') == []
        assert banner.select('p.info-download') == []

        content = banner.select_one('div.info-download-content')
        assert content is not None

        intro = content.select_one('p.info-download-text')
        assert intro is not None
        assert 'Download your ticket here:' in intro.get_text()

        actions = content.select_one('div.info-download-actions')
        assert actions is not None
        assert actions.select_one('.info-download-label') is None

        forms = actions.select('form.download-btn-form')
        assert len(forms) == 1
        assert forms[0]['action'].endswith(expected_suffix)
        assert 'Download ticket (PDF)' in forms[0].get_text()


@pytest.mark.django_db
def test_future_download_date_banner_renders_clean_text_paragraph(authenticated_client, user, event):
    setup_ticket_event(event)
    future_date = timezone.now() + timedelta(days=5)
    event.settings.ticket_download_date = future_date
    event.settings.ticketoutput_pdf__enabled = False
    order, _positions = create_paid_order(event, user.email, code='WAIT8300', count=1)

    url = f'/{event.organizer.slug}/{event.slug}/order/{order.code}/{order.secret}/'
    response = authenticated_client.get(url)
    assert response.status_code == 200

    soup = BeautifulSoup(response.content, 'html.parser')
    banner = soup.select_one('.alert.alert-info.info-download')
    assert banner is not None
    content = banner.select_one('div.info-download-content')
    assert content is not None
    intro = content.select_one('p.info-download-text')
    assert intro is not None
    expected_date = date_format(timezone.localtime(order.ticket_download_date, event.tz), 'SHORT_DATE_FORMAT')
    intro_text = ' '.join(intro.get_text().split())
    assert f'You will be able to download your tickets here starting on {expected_date}.' in intro_text


def css_declarations(block: str) -> dict[str, str]:
    declarations = {}
    for declaration in block.split(';'):
        if ':' in declaration:
            name, value = declaration.split(':', 1)
            declarations[name.strip()] = ' '.join(value.split())
    return declarations


def test_presale_main_scss_compiles_with_download_banner_layout_rules():
    scss_path = Path(settings.BASE_DIR) / 'static' / 'pretixpresale' / 'scss' / 'main.scss'
    compiled = sass.compile(filename=str(scss_path))

    # The banner keeps the shared .alert layout, including the icon in the left gutter.
    assert re.search(r'(?:^|[}\s])\.alert\.info-download\s*\{', compiled, re.MULTILINE) is None
    assert re.search(r'(?:^|[}\s])\.alert\.info-download::?before\s*\{', compiled, re.MULTILINE) is None

    row_layout = {'display': 'flex', 'flex-wrap': 'wrap', 'align-items': 'center', 'gap': '8px 12px'}
    content = css_declarations(extract_css_block(compiled, '.alert.info-download .info-download-content'))
    assert content == {**row_layout}
    assert css_declarations(extract_css_block(compiled, '.alert.info-download .info-download-text')) == {'margin': '0'}

    actions = css_declarations(extract_css_block(compiled, '.alert.info-download .info-download-actions'))
    assert actions == {**row_layout, 'margin': '0'}
    form = extract_css_block(compiled, '.alert.info-download .info-download-actions .download-btn-form')
    assert css_declarations(form) == {'display': 'inline-flex', 'margin': '0'}
