from pathlib import Path


def test_schedule_editor_talk_views_not_csrf_exempt():
    src = Path('eventyay/orga/views/schedule.py').read_text(encoding='utf-8')
    assert '@csrf_exempt' not in src
