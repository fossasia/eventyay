from pathlib import Path


def test_mail_placeholders_cache_meta_data_locally():
    email_src = Path('eventyay/base/email.py').read_text(encoding='utf-8')
    mail_src = Path('eventyay/base/services/mail.py').read_text(encoding='utf-8')
    assert 'meta_data = sender.meta_data' in email_src
    assert 'meta_data = event.meta_data' in mail_src
