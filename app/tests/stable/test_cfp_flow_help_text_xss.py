from pathlib import Path


def test_cfp_flow_sanitizes_help_text_before_inner_html():
    js = Path('eventyay/static/orga/js/cfp_flow.js').read_text(encoding='utf-8')
    assert 'sanitizeHtml(' in js
    assert 'DOMPurify.sanitize(html, { ALLOW_DATA_ATTR: false })' in js
    assert js.count('marked.parse(rawHelpText, markedOptions)') == 2
