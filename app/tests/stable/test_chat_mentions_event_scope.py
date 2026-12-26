from pathlib import Path


def test_filter_mentions_scopes_users_to_event():
    src = Path('eventyay/base/services/chat.py').read_text(encoding='utf-8')
    assert 'permitted_users = User.objects.filter(id__in=uids, event=self.event)' in src
