import pytest
from django.core import mail

from eventyay.base.email import ClassicMailRenderer, UnembellishedMailRenderer
from eventyay.common.mail import mail_send_task


STYLED_HTML = (
    '<html><head><style>'
    'p { color: #123456; }'
    '@media (max-width: 480px) { p { color: #654321; } }'
    '</style></head><body><p>Hello</p></body></html>'
)


@pytest.mark.django_db
def test_talk_mail_inlines_css_and_drops_uninlined_rules(event):
    mail_send_task('speaker@example.com', 'Subject', 'Body', STYLED_HTML, [], event.pk)

    html, mimetype = mail.outbox[0].alternatives[0]
    assert mimetype == 'text/html'
    assert 'color: #123456' in html
    assert '<style' not in html
    assert '@media' not in html


@pytest.mark.django_db
@pytest.mark.parametrize('renderer_class', [ClassicMailRenderer, UnembellishedMailRenderer])
def test_ticket_mail_renderers_inline_css(event, renderer_class):
    html = renderer_class(event).render('Hello', '', 'Subject', None, None)

    assert 'style="' in html
    assert 'a:hover' not in html
