"""Regression tests for issue #8300: customer order page ticket download banner.

Verifies that the download banner in fragment_downloads.html renders valid HTML
(no <form> nested inside <p>), separates intro text from the combined-download
actions on multi-ticket orders, keeps single-ticket and ticket-page banners
clean, and compiles cleanly in both SCSS and custom.css.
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
class TestOrderDownloadBannerMarkup:
    """Verify valid HTML and clean structure in fragment_downloads.html."""

    def test_multi_ticket_order_banner_separates_text_and_actions_with_valid_html(
        self, authenticated_client, user, event
    ):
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

    def test_single_ticket_order_and_position_page_banners_use_valid_html(self, authenticated_client, user, event):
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

    def test_future_download_date_banner_renders_clean_text_paragraph(self, authenticated_client, user, event):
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


class TestOrderDownloadBannerStyles:
    """Verify SCSS compilation and custom.css parity for the download banner."""

    def test_presale_main_scss_compiles_with_download_banner_layout_rules(self):
        scss_path = Path(settings.BASE_DIR) / 'static' / 'pretixpresale' / 'scss' / 'main.scss'
        compiled = sass.compile(filename=str(scss_path))

        # Keep .alert's horizontal flex flow intact so .alert::before stays in the left gutter.
        assert re.search(r'(?:^|[}\s])\.alert\.info-download\s*\{', compiled, re.MULTILINE) is None

        before_block = extract_css_block(compiled, '.alert.info-download::before')
        assert 'margin: 0' in before_block
        assert 'display: flex' in before_block
        assert 'align-items: center' in before_block
        assert 'justify-content: center' in before_block
        assert 'padding: 0' in before_block

        content_block = extract_css_block(compiled, '.alert.info-download .info-download-content')
        assert 'display: flex' in content_block
        assert 'flex-wrap: wrap' in content_block
        assert 'align-items: center' in content_block
        assert 'gap: 8px 12px' in content_block

        actions_block = extract_css_block(compiled, '.alert.info-download .info-download-actions')
        assert 'display: flex' in actions_block
        assert 'flex-wrap: wrap' in actions_block
        assert 'align-items: center' in actions_block
        assert 'gap: 8px 12px' in actions_block

    def test_presale_custom_css_has_matching_download_banner_layout_rules(self):
        css_path = Path(settings.BASE_DIR) / 'static' / 'pretixpresale' / 'scss' / 'custom.css'
        css_text = css_path.read_text(encoding='utf-8')

        # Keep .alert's horizontal flex flow intact so .alert::before stays in the left gutter.
        assert re.search(r'(?:^|[}\s])\.alert\.info-download\s*\{', css_text, re.MULTILINE) is None

        before_block = extract_css_block(css_text, '.alert.info-download::before')
        assert 'margin: 0;' in before_block
        assert 'display: flex;' in before_block
        assert 'align-items: center;' in before_block
        assert 'justify-content: center;' in before_block
        assert 'padding: 0;' in before_block

        content_block = extract_css_block(css_text, '.alert.info-download .info-download-content')
        assert 'display: flex;' in content_block
        assert 'flex-wrap: wrap;' in content_block
        assert 'align-items: center;' in content_block
        assert 'gap: 8px 12px;' in content_block

        actions_block = extract_css_block(css_text, '.alert.info-download .info-download-actions')
        assert 'display: flex;' in actions_block
        assert 'flex-wrap: wrap;' in actions_block
        assert 'align-items: center;' in actions_block
        assert 'gap: 8px 12px;' in actions_block
