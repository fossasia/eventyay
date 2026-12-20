from datetime import timedelta
from pathlib import Path
from urllib.parse import urlparse

import pytest
from django.test import override_settings
from django.utils import timezone
from django_scopes import scope
from playwright.sync_api import expect, sync_playwright

from eventyay.base.models import SpeakerProfile, Submission, SubmissionType, User
from eventyay.base.models.speaker_voucher import SpeakerVoucherSettings


STATIC_ROOT = Path(__file__).resolve().parents[2] / 'eventyay' / 'static'
LONG_NAME = 'Alexandra Fernández de la Cruz Montgomery ' + 'Constantinopoulos' * 4
LONG_TITLE = 'Building accessible event software with ' + 'UnbrokenLongSessionTitle' * 5


@pytest.mark.django_db
@override_settings(COMPRESS_ENABLED=False)
@pytest.mark.parametrize('vouchers', [False, True], ids=['without-vouchers', 'with-vouchers'])
def test_speaker_table_fits_and_wraps(client, event, team, user, vouchers):
    team.can_change_submissions = True
    team.save(update_fields=['can_change_submissions'])
    event.date_from = timezone.now() - timedelta(hours=1)
    event.date_to = timezone.now() + timedelta(days=1)
    event.save(update_fields=['date_from', 'date_to'])
    speaker = User.objects.create_user(email='responsive-speaker@example.org', fullname=LONG_NAME)

    with scope(event=event):
        SpeakerProfile.objects.create(event=event, user=speaker, display_name=LONG_NAME)
        kind = SubmissionType.objects.create(event=event, name='Talk', default_duration=30)
        proposal = Submission.objects.create(
            event=event, title=LONG_TITLE, submission_type=kind, state='accepted', content_locale='en'
        )
        proposal.speakers.add(speaker)
        if vouchers:
            SpeakerVoucherSettings.objects.create(event=event, enabled=True, voucher_tag='test')

    client.force_login(user)
    response = client.get(event.orga_urls.speakers)
    assert response.status_code == 200
    html = response.content.decode()
    assert LONG_NAME in html and LONG_TITLE in html

    def serve_static(route):
        path = urlparse(route.request.url).path
        if path == '/preview':
            route.fulfill(content_type='text/html', body=html)
            return
        if path.startswith('/static/'):
            local = (STATIC_ROOT / path.removeprefix('/static/')).resolve()
            if local.is_relative_to(STATIC_ROOT) and local.is_file():
                route.fulfill(path=local)
                return
        route.abort()

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page = browser.new_page(viewport={'width': 1280, 'height': 720})
            page.route('**/*', serve_static)
            page.goto('http://responsive.test/preview', wait_until='load')
            page.evaluate("document.querySelector('aside.sidebar').classList.add('sidebar-uncollapsed')")
            table = page.locator('.speaker-list-table')
            assert table.locator('.speaker-actions-cell button').count() == 1

            for width, height in [(1280, 720), (1366, 768), (1024, 768), (900, 768), (769, 768), (390, 844)]:
                page.set_viewport_size({'width': width, 'height': height})
                for expanded in ([True, False] if width > 768 else [False]):
                    page.evaluate(
                        "expanded => document.querySelector('aside.sidebar').classList"
                        ".toggle('sidebar-uncollapsed', expanded)",
                        expanded,
                    )
                    expect(table.locator('tbody .speaker-actions-cell button')).to_be_visible()
                    if width <= 768:
                        expect(table.locator('tbody td.numeric').first).to_have_attribute(
                            'data-label', 'Accepted Proposals'
                        )
                        expect(table.locator('tbody .submission_featured').first).to_have_attribute(
                            'data-label', 'Featured'
                        )
                        expect(table.locator('tbody .speaker-sessions-cell').first).to_have_attribute(
                            'data-label', 'Sessions'
                        )
                        expect(table.locator('tbody .speaker-actions-cell').first).to_have_attribute(
                            'data-label', 'Arrival'
                        )
                        if vouchers:
                            expect(table.locator('tbody .speaker-voucher-cell').first).to_have_attribute(
                                'data-label', 'Voucher'
                            )
                    metrics = table.evaluate("""table => {
                        const container = table.parentElement;
                        const rect = container.getBoundingClientRect();
                        const controls = [...table.querySelectorAll('tbody a, tbody button, tbody input, thead a')];
                        const visible = controls.filter(el => el.getClientRects().length);
                        const clipped = visible.filter(el => {
                            const box = el.getBoundingClientRect();
                            return box.left < rect.left - 1 || box.right > rect.right + 1;
                        });
                        const texts = [...table.querySelectorAll('.speaker-list-name-cell a, .speaker-session-list a')];
                        return {
                            overflow: container.scrollWidth - container.clientWidth,
                            pageOverflow: document.documentElement.scrollWidth - innerWidth,
                            clipped: clipped.length,
                            nowrap: texts.filter(el => getComputedStyle(el).whiteSpace === 'nowrap'
                                || getComputedStyle(el).textOverflow === 'ellipsis').length,
                            headerWrap: getComputedStyle(table.querySelector('th.numeric')).whiteSpace,
                        };
                    }""")
                    assert metrics == {
                        'overflow': 0, 'pageOverflow': 0, 'clipped': 0, 'nowrap': 0, 'headerWrap': 'normal'
                    }, (width, expanded, vouchers, metrics)

            page.set_viewport_size({'width': 1280, 'height': 720})
            page.evaluate("document.querySelector('aside.sidebar').classList.add('sidebar-uncollapsed')")
            assert table.locator('th.numeric').first.bounding_box()['width'] < (
                table.locator('th.speaker-list-name-cell').bounding_box()['width']
            )
            assert table.locator('tbody tr').first.bounding_box()['height'] > 40
            assert table.locator('tbody .speaker-list-name-cell a').first.inner_text() == LONG_NAME
            assert table.locator('.speaker-session-list a').first.inner_text() == LONG_TITLE
            assert table.locator('tbody[dragsort-url] button.dragsort-handle').count() == 1
            assert table.locator('thead a.sort-link').count() >= 8
        finally:
            browser.close()
