from pathlib import Path


def test_speaker_serializer_pops_avatar_url_with_default():
    src = Path('eventyay/api/serializers/speaker.py').read_text(encoding='utf-8')
    assert "self.fields.pop('avatar_url', None)" in src
    assert "self.fields.pop('avatar_url')" not in src
