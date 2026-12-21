import asyncio
import os
import sys
from pathlib import Path

import pytest
from bs4 import BeautifulSoup

import eventyay
from eventyay.common.forms.widgets import SlidesWidget


SLIDES_INPUT_JS = Path(eventyay.__file__).parent / 'static' / 'common' / 'js' / 'slides_input.js'
FILE_INPUT_JS = Path(eventyay.__file__).parent / 'static' / 'common' / 'js' / 'fileInput.js'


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
    script = soup.select_one('script[src*="slides_input.js"]')
    assert script is not None
    assert script['type'] == 'module'


def test_slides_widget_announces_the_picked_file_name():
    soup = render_slides_widget()

    span = soup.select_one('span.eventyay-file-name')
    assert span['aria-live'] == 'polite'


def launch_chromium(playwright_sync):
    policy = asyncio.get_event_loop_policy()
    if sys.platform == 'win32' and isinstance(policy, asyncio.WindowsSelectorEventLoopPolicy):
        asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())
    try:
        playwright = playwright_sync.sync_playwright().start()
    finally:
        asyncio.set_event_loop_policy(policy)
    try:
        browser = playwright.chromium.launch()
    except playwright_sync.Error:
        playwright.stop()
        raise
    return playwright, browser


def test_slides_widget_browser_click_and_reset_behavior():
    if not os.environ.get('RUN_SLIDES_BROWSER_TEST'):
        pytest.skip('Browser interaction test runs in its dedicated CI job')

    playwright_sync = pytest.importorskip('playwright.sync_api')
    js_source = SLIDES_INPUT_JS.read_text(encoding='utf-8')
    file_input_js_source = FILE_INPUT_JS.read_text(encoding='utf-8')
    playwright, browser = launch_chromium(playwright_sync)
    try:
        page = browser.new_page()
        page.route('http://slides.test/**', lambda route: route.fulfill(body=''))
        page.goto('http://slides.test/')
        widget = render_slides_widget()
        widget.select_one('script').decompose()
        page.set_content(f'<form id="slides-form">{widget}</form>')
        page.add_script_tag(content=js_source, type='module')
        page.evaluate(
            """() => {
                const input = document.getElementById('id_slides_files');
                window.slidesInputClicks = 0;
                input.addEventListener('click', () => { window.slidesInputClicks++; });
                document.dispatchEvent(new Event('DOMContentLoaded'));
            }"""
        )
        page.add_script_tag(content=file_input_js_source, type='module')
        page.evaluate('() => window.eventyayInitFileInputWrappers()')
        assert page.locator('.eventyay-file-pick-wrapper').count() == 1
        assert page.locator('label[for="id_slides_files"]').count() == 1

        page.locator('.eventyay-file-pick-wrapper').evaluate('(element) => element.click()')
        assert page.evaluate('() => window.slidesInputClicks') == 1

        page.locator('label[for="id_slides_files"]').evaluate('(element) => element.click()')
        assert page.evaluate('() => window.slidesInputClicks') == 2

        page.locator('#id_slides_files_label').evaluate('(element) => element.click()')
        assert page.evaluate('() => window.slidesInputClicks') == 3

        page.locator('#id_slides_files').evaluate('(element) => element.click()')
        assert page.evaluate('() => window.slidesInputClicks') == 4

        page.evaluate(
            """() => {
                window.pendingFileReaders = [];
                window.FileReader = class {
                    readAsDataURL() {
                        window.pendingFileReaders.push(this);
                    }
                };
            }"""
        )
        page.locator('#id_slides_files').set_input_files(
            {'name': 'slides.pdf', 'mimeType': 'application/pdf', 'buffer': b'%PDF-1.4'}
        )
        assert page.locator('#id_slides_files_label').text_content() == 'slides.pdf'
        page.evaluate(
            """() => window.pendingFileReaders[0].onload({
                target: {result: 'data:application/pdf;base64,JVBERi0='}
            })"""
        )
        assert page.evaluate("() => JSON.parse(sessionStorage.getItem('file_upload_id_slides_files'))") == [
            {'name': 'slides.pdf', 'type': 'application/pdf', 'base64': 'JVBERi0='}
        ]

        page.locator('#id_slides_files').set_input_files(
            {'name': 'pending.pdf', 'mimeType': 'application/pdf', 'buffer': b'%PDF-1.4'}
        )
        page.locator('#id_slides_files_error').evaluate("(element) => element.style.display = 'block'")
        page.locator('#id_slides_files_storage_warning').evaluate("(element) => element.style.display = 'block'")
        page.locator('#slides-form').evaluate('(element) => element.reset()')
        page.wait_for_function(
            "() => document.getElementById('id_slides_files_label').textContent === 'No file chosen'"
        )

        assert page.locator('#id_slides_files_label').text_content() == 'No file chosen'
        assert page.locator('#id_slides_files').evaluate('(element) => element.files.length') == 0
        page.evaluate(
            """() => window.pendingFileReaders[1].onload({
                target: {result: 'data:application/pdf;base64,JVBERi0='}
            })"""
        )
        assert (
            page.locator('#id_slides_files_error').evaluate('(element) => getComputedStyle(element).display') == 'none'
        )
        assert (
            page.locator('#id_slides_files_storage_warning').evaluate('(element) => getComputedStyle(element).display')
            == 'none'
        )
        assert page.evaluate("() => sessionStorage.getItem('file_upload_id_slides_files')") is None

        page.locator('#id_slides_files').set_input_files(
            {'name': 'cancel.pdf', 'mimeType': 'application/pdf', 'buffer': b'%PDF-1.4'}
        )
        page.evaluate(
            """() => {
                window.pendingFileReaders[2].onload({
                    target: {result: 'data:application/pdf;base64,Q0FOQ0VM'}
                });
                document.getElementById('id_slides_files_error').style.display = 'block';
                document.getElementById('id_slides_files_storage_warning').style.display = 'block';
                document.getElementById('slides-form').addEventListener(
                    'reset',
                    event => event.preventDefault(),
                    {once: true}
                );
            }"""
        )
        previous_revision = page.locator('#id_slides_files').evaluate(
            '(element) => Number(element.dataset.eventyayPreviewRevision || 0)'
        )
        page.locator('#slides-form').evaluate('(element) => element.reset()')
        page.wait_for_function(
            "(revision) => document.getElementById('id_slides_files').dataset.eventyayPreviewRevision > revision",
            arg=previous_revision,
        )

        assert page.locator('#id_slides_files_label').text_content() == 'cancel.pdf'
        assert page.locator('#id_slides_files').evaluate('(element) => element.files.length') == 1
        assert (
            page.locator('#id_slides_files_error').evaluate('(element) => getComputedStyle(element).display') == 'block'
        )
        assert (
            page.locator('#id_slides_files_storage_warning').evaluate('(element) => getComputedStyle(element).display')
            == 'block'
        )
        assert page.evaluate("() => JSON.parse(sessionStorage.getItem('file_upload_id_slides_files'))") == [
            {'name': 'cancel.pdf', 'type': 'application/pdf', 'base64': 'Q0FOQ0VM'}
        ]

        previous_revision = page.locator('#id_slides_files').evaluate(
            '(element) => Number(element.dataset.eventyayPreviewRevision || 0)'
        )
        page.evaluate(
            """() => {
                const form = document.getElementById('slides-form');
                const input = document.getElementById('id_slides_files');
                form.reset();
                const files = new DataTransfer();
                files.items.add(new File(['%PDF-1.4'], 'new.pdf', {type: 'application/pdf'}));
                input.files = files.files;
                input.dispatchEvent(new Event('change', {bubbles: true}));
                window.pendingFileReaders[3].onload({
                    target: {result: 'data:application/pdf;base64,TkVX'}
                });
                document.getElementById('id_slides_files_error').style.display = 'block';
                document.getElementById('id_slides_files_storage_warning').style.display = 'block';
            }"""
        )
        page.wait_for_function(
            "(revision) => document.getElementById('id_slides_files').dataset.eventyayPreviewRevision > revision",
            arg=previous_revision,
        )

        assert page.locator('#id_slides_files_label').text_content() == 'new.pdf'
        assert page.locator('#id_slides_files').evaluate('(element) => element.files.length') == 1
        assert (
            page.locator('#id_slides_files_error').evaluate('(element) => getComputedStyle(element).display') == 'block'
        )
        assert (
            page.locator('#id_slides_files_storage_warning').evaluate('(element) => getComputedStyle(element).display')
            == 'block'
        )
        assert page.evaluate("() => JSON.parse(sessionStorage.getItem('file_upload_id_slides_files'))") == [
            {'name': 'new.pdf', 'type': 'application/pdf', 'base64': 'TkVX'}
        ]
    finally:
        browser.close()
        playwright.stop()
