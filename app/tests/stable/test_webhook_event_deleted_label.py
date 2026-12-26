from pathlib import Path


def test_event_deleted_webhook_label():
    src = Path('eventyay/api/webhooks.py').read_text(encoding='utf-8')
    assert "'pretix.event.deleted',\n            _('Event deleted')," in src
