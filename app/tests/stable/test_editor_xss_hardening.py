import json

from django.template import Context, Template


def test_pdf_layout_json_script_escapes_script_tag():
    payload = [{'type': 'textarea', 'text': '</script><script>alert(1)</script>'}]
    rendered = Template('{{ layout|json_script:"editor-data" }}').render(Context({'layout': payload}))
    assert '</script><script>alert(1)' not in rendered
    inner = rendered.split('>', 1)[1].rsplit('</script>', 1)[0]
    assert json.loads(inner) == payload
