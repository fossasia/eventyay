from pathlib import Path

import pytest
from bs4 import BeautifulSoup

import eventyay
from eventyay.common.forms.widgets import SlidesWidget


SLIDES_INPUT_JS = Path(eventyay.__file__).parent / 'static' / 'common' / 'js' / 'slides_input.js'


def render_slides_widget():
    widget = SlidesWidget()
    widget.max_items = 3
    widget.max_size = 10 * 1024 * 1024
    html = widget.render('slides', None, attrs={'id': 'id_slides'})
    return BeautifulSoup(html, 'html.parser')


def test_slides_widget_renders_one_picker_label():
    soup = render_slides_widget()

    labels = soup.find_all('label', attrs={'for': 'id_slides_files'})
    assert len(labels) == 1
    assert labels[0].get_text(strip=True) == 'Choose file'


def test_slides_widget_keeps_its_picker_inside_the_shared_wrapper():
    soup = render_slides_widget()

    wrapper = soup.select_one('.eventyay-file-pick-wrapper')
    assert wrapper is not None

    assert wrapper.find('label', attrs={'for': 'id_slides_files'}) is not None
    assert wrapper.find('input', attrs={'name': 'slides_files', 'id': 'id_slides_files'}) is not None
    assert wrapper.select_one('span.eventyay-file-name') is not None


def test_slides_widget_announces_the_picked_file_name():
    soup = render_slides_widget()

    span = soup.select_one('span.eventyay-file-name')
    assert span['aria-live'] == 'polite'


def launch_chromium(playwright_sync):
    playwright = playwright_sync.sync_playwright().start()
    try:
        browser = playwright.chromium.launch()
    except playwright_sync.Error as exc:
        playwright.stop()
        if "Executable doesn't exist" in str(exc):
            pytest.skip('Playwright Chromium unavailable')
        raise
    return playwright, browser


def test_slides_widget_browser_click_and_reset_behavior():
    playwright_sync = pytest.importorskip('playwright.sync_api')
    js_source = SLIDES_INPUT_JS.read_text(encoding='utf-8')
    playwright, browser = launch_chromium(playwright_sync)
    try:
        page = browser.new_page()
        page.set_content("""
            <form id="slides-form">
              <div class="slides-input-widget"
                   data-id="id_slides_files"
                   data-is-re-render="false">
                <div class="eventyay-file-pick-wrapper">
                  <label for="id_slides_files">Choose file</label>
                  <input type="file"
                         name="slides_files"
                         id="id_slides_files"
                         class="sr-only"
                         accept=".pdf,application/pdf">
                  <span id="id_slides_files_label"
                        class="eventyay-file-name"
                        aria-live="polite">No file chosen</span>
                </div>
                <div id="id_slides_files_error"
                     class="text-danger"
                     style="display: block;">The upload limit is 10 MB.</div>
                <div id="id_slides_files_storage_warning"
                     style="display: block;">This file is too large to retain.</div>
              </div>
            </form>
        """)
        page.add_script_tag(content=js_source)
        page.evaluate(
            """() => {
                window.slidesInputClicks = 0;
                const input = document.getElementById('id_slides_files');
                input.click = () => { window.slidesInputClicks++; };
                document.dispatchEvent(new Event('DOMContentLoaded'));
            }"""
        )

        page.evaluate(
            """() => {
                const wrapper = document.querySelector('.eventyay-file-pick-wrapper');
                wrapper.dispatchEvent(new MouseEvent('click', {bubbles: true}));
                return window.slidesInputClicks;
            }"""
        )
        assert page.evaluate('() => window.slidesInputClicks') == 1

        page.evaluate(
            """() => {
                const label = document.querySelector('label');
                label.dispatchEvent(new MouseEvent('click', {bubbles: true}));
                const input = document.getElementById('id_slides_files');
                input.dispatchEvent(new MouseEvent('click', {bubbles: true}));
            }"""
        )
        assert page.evaluate('() => window.slidesInputClicks') == 1

        page.evaluate(
            """() => {
                const label = document.getElementById('id_slides_files_label');
                label.textContent = 'slides.pdf';
                sessionStorage.setItem('file_upload_id_slides_files', 'stored');
                document.getElementById('id_slides_files_error').style.display = 'block';
                document.getElementById('id_slides_files_storage_warning').style.display = 'block';
                document.getElementById('slides-form').dispatchEvent(
                    new Event('reset', {bubbles: true, cancelable: true})
                );
            }"""
        )
        page.wait_for_timeout(100)
        assert page.locator('#id_slides_files_label').text_content() == 'No file chosen'
        assert page.locator('#id_slides_files_error').evaluate(
            "(element) => getComputedStyle(element).display"
        ) == 'none'
        assert page.locator('#id_slides_files_storage_warning').evaluate(
            "(element) => getComputedStyle(element).display"
        ) == 'none'
        assert page.evaluate(
            "() => sessionStorage.getItem('file_upload_id_slides_files')"
        ) is None
    finally:
        browser.close()
        playwright.stop()
