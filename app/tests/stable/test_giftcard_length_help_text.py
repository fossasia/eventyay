from django.conf import settings
from django.utils import translation

from eventyay.base.configurations.default_setting import DEFAULT_SETTINGS


HELP_TEXT = (
    'The system generates by default {}-character long gift card codes. However, if a different length '
    'is required, it can be set here.'
)


def test_giftcard_length_help_text_is_translated_before_formatting(monkeypatch):
    help_text = DEFAULT_SETTINGS['giftcard_length']['form_kwargs']['help_text']
    length = settings.ENTROPY['giftcard_secret']

    with translation.override('en'):
        assert str(help_text) == HELP_TEXT.format(length)

    # Stand-in catalog, because compiled .mo files are not part of the repository.
    catalog = {HELP_TEXT: 'Translated: {} characters'}
    monkeypatch.setattr(translation._trans, 'gettext', lambda message: catalog.get(message, message))

    assert str(help_text) == f'Translated: {length} characters'
