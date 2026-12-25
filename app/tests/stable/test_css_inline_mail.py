from types import SimpleNamespace
from unittest.mock import patch

import css_inline
from django.core import mail as django_mail
from django.test import override_settings

from eventyay.common.mail import mail_send_task


def test_css_inline_inlines_styles_and_preserves_media_queries():
    html = (
        '<html><head><style>'
        'p { color: #123456; } '
        '@media (max-width: 600px) { p { font-size: 14px; } }'
        '</style></head><body><p>Hello</p></body></html>'
    )
    result = css_inline.inline(html)
    assert 'color: #123456;' in result
    assert '@media (max-width: 600px)' in result


def test_css_inliner_inline_strips_style_tags():
    html = (
        '<html><head><style>'
        'h1 { color: #abcdef; } '
        '@media (max-width: 600px) { h1 { font-size: 18px; } }'
        '</style></head><body><h1>Title</h1></body></html>'
    )
    inliner = css_inline.CSSInliner(style_tags='inline', keep_uninlined_css='none')
    result = inliner.inline(html)
    assert 'color: #abcdef;' in result
    assert '<style' not in result


@override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend')
def test_common_mail_send_task_inlines_html_without_style_tags():
    django_mail.outbox.clear()
    html = '<html><head><style>p { color: #224466; }</style></head><body><p>Body</p></body></html>'
    fake_settings = SimpleNamespace(settings=SimpleNamespace(mail_from='noreply@example.com'))
    with (
        patch('eventyay.base.settings.GlobalSettingsObject', return_value=fake_settings),
        patch('eventyay.base.services.mail.get_mail_backend', return_value=django_mail.get_connection()),
    ):
        mail_send_task(
            to=['recipient@example.com'],
            subject='CSS inline test',
            body='Body',
            html=html,
        )
    assert len(django_mail.outbox) == 1
    alternatives = django_mail.outbox[0].alternatives
    assert len(alternatives) == 1
    html_body, mimetype = alternatives[0]
    assert mimetype == 'text/html'
    assert 'color: #224466;' in html_body
    assert '<style' not in html_body
