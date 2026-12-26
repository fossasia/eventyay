from pathlib import Path


def test_update_question_uses_field_allowlist():
    src = Path('eventyay/base/services/question.py').read_text(encoding='utf-8')
    assert 'ALLOWED_QUESTION_UPDATE_FIELDS' in src
    assert 'if key in ALLOWED_QUESTION_UPDATE_FIELDS:' in src
