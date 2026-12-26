"""Content and security contracts shared by the three editor profiles."""

import pytest
from bs4 import BeautifulSoup

from eventyay.common.sanitizers import sanitize_email_html, sanitize_page_rich_text, sanitize_rich_text


PROFILES = (sanitize_rich_text, sanitize_page_rich_text, sanitize_email_html)


@pytest.mark.parametrize('sanitize', PROFILES)
def test_editor_preserves_supported_formatting_and_discards_active_content(sanitize):
    content = (
        '<h1>H1</h1><h2>H2</h2><h3>H3</h3><h4>H4</h4><h5>H5</h5><h6>H6</h6>'
        '<blockquote><p>One<br><strong>two</strong> <em>three</em> <u>four</u></p></blockquote>'
        '<ol><li>first</li></ol><ul><li>item</li></ul>'
    )
    assert sanitize('') == ''
    assert sanitize(content) == content
    assert sanitize('<div><p onclick="evil()" style="color:red">keep</p><script>evil()</script></div>') == '<p>keep</p>'


@pytest.mark.parametrize('sanitize', PROFILES)
def test_editor_keeps_safe_destinations_and_applies_profile_link_policy(sanitize):
    urls = ['http://example.org', 'https://example.org', 'mailto:a@example.org', 'tel:+123456789']
    html = ''.join(f'<a href="{url}">link</a>' for url in urls)
    links = BeautifulSoup(sanitize(html), 'html.parser').find_all('a')
    assert [link['href'] for link in links] == urls
    for link in links:
        assert link.text == 'link'
        if sanitize is sanitize_email_html:
            assert 'rel' not in link.attrs
        else:
            assert {'noopener', 'noreferrer'} <= set(link['rel'])


@pytest.mark.parametrize('sanitize', PROFILES)
@pytest.mark.parametrize(
    'href', ['javascript:alert(1)', 'data:text/html,<script>alert(1)</script>', 'data:image/png;base64,abc']
)
def test_editor_strips_unsafe_links_and_nested_payloads(sanitize, href):
    html = f"""<a href="{href}" title='"><script>alert(1)</script>' onclick="bad()">keep</a>"""
    result = sanitize(html)
    assert 'alert(1)' not in result
    link = BeautifulSoup(result, 'html.parser').a
    assert link.text == 'keep'
    assert not {'href', 'title', 'onclick'} & link.attrs.keys()


@pytest.mark.parametrize('sanitize', [sanitize_page_rich_text, sanitize_email_html])
def test_only_image_data_uris_survive_in_images(sanitize):
    html = (
        '<img src="data:image/png;base64,abc" alt="Ticket QR code">'
        '<img src="javascript:alert(1)" onerror="bad()"><img src="data:text/html,evil">'
    )
    qr, script, document = BeautifulSoup(sanitize(html), 'html.parser').find_all('img')
    assert qr['src'] == 'data:image/png;base64,abc'
    assert qr['alt'] == 'Ticket QR code'
    assert 'src' not in script.attrs and 'onerror' not in script.attrs
    assert 'src' not in document.attrs


def test_email_keeps_placeholder_contents_and_ticket_action_while_rich_text_drops_email_markup():
    html = (
        '<span class="tiptap-placeholder-chip" data-variable="order_qr">'
        '<strong>Ada</strong><br><img src="data:image/png;base64,abc" alt="Ticket QR code">'
        '</span><span data-variable="name">{name}</span>'
        '<a class="button" href="https://example.org/download/pdf">Download</a>'
    )
    email = BeautifulSoup(sanitize_email_html(html), 'html.parser')
    chip = email.select_one('span.tiptap-placeholder-chip[data-variable="order_qr"]')
    assert chip.strong.text == 'Ada'
    assert chip.img['src'] == 'data:image/png;base64,abc'
    assert email.select_one('span[data-variable="name"]').text == '{name}'
    assert email.select_one('a.button')['href'] == 'https://example.org/download/pdf'
    rich_text = BeautifulSoup(sanitize_rich_text(html), 'html.parser')
    assert not rich_text.find_all(['span', 'img'])
    assert rich_text.strong.text == 'Ada'


def test_legacy_email_tables_still_strip_unsafe_attributes():
    html = '<table><tbody><tr><td onclick="evil()">Ticket</td></tr></tbody></table>'
    assert sanitize_email_html(html) == 'Ticket'
    assert sanitize_email_html(html, preserve_legacy_structure=True) == html.replace(' onclick="evil()"', '')
