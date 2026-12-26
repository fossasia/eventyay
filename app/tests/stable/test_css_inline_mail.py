from contextlib import nullcontext
from html.parser import HTMLParser
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import css_inline
from django.core import mail as django_mail
from django.test import override_settings

from eventyay.base.email import ClassicMailRenderer
from eventyay.base.services.notifications import notify_organizer_followers, send_notification_mail
from eventyay.common.mail import mail_send_task


class _ElementInspector(HTMLParser):
    def __init__(self):
        super().__init__()
        self.styles_by_tag = {}
        self.style_tag_count = 0
        self.style_tag_content = []
        self._in_style = False

    def handle_starttag(self, tag, attrs):
        attr_map = dict(attrs)
        if tag == 'style':
            self.style_tag_count += 1
            self._in_style = True
        if 'style' in attr_map:
            self.styles_by_tag.setdefault(tag, []).append(attr_map['style'])

    def handle_endtag(self, tag):
        if tag == 'style':
            self._in_style = False

    def handle_data(self, data):
        if self._in_style:
            self.style_tag_content.append(data)


def _inspect_html(html):
    parser = _ElementInspector()
    parser.feed(html)
    return parser


def test_css_inline_inlines_styles_and_preserves_media_queries():
    html = (
        '<html><head><style>'
        'p { color: #123456; } '
        '@media (max-width: 600px) { p { font-size: 14px; } }'
        '</style></head><body><p>Hello</p></body></html>'
    )
    parsed = _inspect_html(css_inline.inline(html))
    assert parsed.styles_by_tag.get('p')
    assert any('color: #123456' in style for style in parsed.styles_by_tag['p'])
    assert parsed.style_tag_count == 1
    assert '@media (max-width: 600px)' in ''.join(parsed.style_tag_content)


def test_css_inliner_inline_strips_style_tags():
    html = (
        '<html><head><style>'
        'h1 { color: #abcdef; } '
        '@media (max-width: 600px) { h1 { font-size: 18px; } }'
        '</style></head><body><h1>Title</h1></body></html>'
    )
    inliner = css_inline.CSSInliner(style_tags='inline', keep_uninlined_css='none')
    parsed = _inspect_html(inliner.inline(html))
    assert parsed.styles_by_tag.get('h1')
    assert any('color: #abcdef' in style for style in parsed.styles_by_tag['h1'])
    assert parsed.style_tag_count == 0


@override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend')
def test_common_mail_send_task_inlines_html_without_style_tags(mailoutbox):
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
    assert len(mailoutbox) == 1
    alternatives = mailoutbox[0].alternatives
    assert len(alternatives) == 1
    html_body, mimetype = alternatives[0]
    assert mimetype == 'text/html'
    parsed = _inspect_html(html_body)
    assert parsed.styles_by_tag.get('p')
    assert any('color: #224466' in style for style in parsed.styles_by_tag['p'])
    assert parsed.style_tag_count == 0


def test_classic_mail_renderer_inlines_template_styles():
    renderer = ClassicMailRenderer(event=None)
    html_body = renderer.render(
        plain_body='Hello from renderer',
        plain_signature='',
        subject='Renderer Subject',
        order=None,
        position=None,
    )
    parsed = _inspect_html(html_body)
    assert parsed.styles_by_tag.get('body')
    assert any('background-color: #eee' in style and 'color: #333' in style for style in parsed.styles_by_tag['body'])
    assert parsed.styles_by_tag.get('p')
    assert any('margin: 0 0 10px' in style for style in parsed.styles_by_tag['p'])
    assert parsed.styles_by_tag.get('a')
    assert any('font-weight: bold' in style for style in parsed.styles_by_tag['a'])
    assert 'Hello from renderer' in html_body


def test_send_notification_mail_inlines_template_styles():
    notification = SimpleNamespace(
        title='Order updated',
        detail='Your order has been updated.',
        url='https://example.com/orders/1/',
        event=SimpleNamespace(settings=SimpleNamespace(mail_prefix='TEST'), slug='test'),
        attributes=[],
        actions=[SimpleNamespace(url='https://example.com/orders/1/', label='View order')],
    )
    user = SimpleNamespace(
        pk=1,
        email='user@example.com',
        notifications_token='tok123',
    )
    with (
        patch('eventyay.base.services.notifications.build_absolute_uri', return_value='https://example.com/settings/'),
        patch('eventyay.base.services.notifications.mail_send_task.apply_async') as mock_send,
    ):
        send_notification_mail(notification, user)

    assert mock_send.call_count == 1
    html_body = mock_send.call_args.kwargs['kwargs']['html']
    parsed = _inspect_html(html_body)
    assert parsed.styles_by_tag.get('body')
    assert any('background-color: #eee' in style and 'color: #333' in style for style in parsed.styles_by_tag['body'])
    assert parsed.styles_by_tag.get('p')
    assert any('margin: 0 0 10px' in style for style in parsed.styles_by_tag['p'])
    assert parsed.styles_by_tag.get('a')
    assert any('font-weight: bold' in style for style in parsed.styles_by_tag['a'])
    assert 'Order updated' in html_body


def test_notify_organizer_followers_inlines_template_styles():
    fake_organizer = SimpleNamespace(name='FOSSASIA')
    fake_event = SimpleNamespace(
        pk=99,
        name='FOSSASIA Summit',
        live=True,
        is_public=True,
        testmode=False,
        organizer=fake_organizer,
        log_action=MagicMock(),
    )
    fake_user = SimpleNamespace(
        pk=2,
        email='follower@example.com',
        is_active=True,
        notifications_send=True,
        locale='en',
    )
    fake_follower = SimpleNamespace(user=fake_user)

    with (
        patch('eventyay.base.services.notifications.transaction.atomic', return_value=nullcontext()),
        patch(
            'eventyay.base.services.notifications.Event.objects.select_for_update',
            return_value=MagicMock(
                select_related=MagicMock(return_value=MagicMock(get=MagicMock(return_value=fake_event)))
            ),
        ),
        patch(
            'eventyay.base.services.notifications.LogEntry.objects.filter',
            return_value=MagicMock(exists=MagicMock(return_value=False)),
        ),
        patch(
            'eventyay.base.services.notifications.OrganizerFollower.objects.filter',
            return_value=MagicMock(
                select_related=MagicMock(return_value=MagicMock(iterator=MagicMock(return_value=[fake_follower])))
            ),
        ),
        patch(
            'eventyay.base.services.notifications.multidomain_build_absolute_uri',
            return_value='https://example.com/event/',
        ),
        patch('eventyay.base.services.notifications.mail_send_task.apply_async') as mock_send,
    ):
        notify_organizer_followers(fake_event.pk)

    assert mock_send.call_count == 1
    html_body = mock_send.call_args.kwargs['kwargs']['html']
    parsed = _inspect_html(html_body)
    assert parsed.styles_by_tag.get('body')
    assert any('background-color: #eee' in style and 'color: #333' in style for style in parsed.styles_by_tag['body'])
    assert parsed.styles_by_tag.get('p')
    assert any('margin: 0 0 10px' in style for style in parsed.styles_by_tag['p'])
    assert parsed.styles_by_tag.get('a')
    assert any('font-weight: bold' in style for style in parsed.styles_by_tag['a'])
    assert 'FOSSASIA Summit' in html_body
