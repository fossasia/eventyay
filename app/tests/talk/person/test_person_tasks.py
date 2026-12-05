from eventyay.celery_app import app


def test_gravatar_retrieval_task_is_not_registered():
    assert 'eventyay.person.gravatar_cache' not in app.tasks
