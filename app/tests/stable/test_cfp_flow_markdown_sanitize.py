from pathlib import Path


def test_cfp_flow_sanitizes_markdown_with_dompurify():
    js = Path('eventyay/static/orga/js/cfp_flow.js').read_text(encoding='utf-8')
    assert 'sanitize: false' not in js
    assert 'sanitizer: null' not in js
    assert 'DOMPurify.sanitize(html, purifyOptions)' in js
    assert 'ALLOW_DATA_ATTR: false' in js
    assert 'return renderSafeMarkdown(value)' in js


def test_cfp_flow_template_loads_dompurify_before_script():
    tpl = Path('eventyay/orga/templates/orga/cfp/flow.html').read_text(encoding='utf-8')
    purify_pos = tpl.find('vendored/purify.min.js')
    script_pos = tpl.find('orga/js/cfp_flow.js')
    assert purify_pos != -1
    assert script_pos != -1
    assert purify_pos < script_pos
