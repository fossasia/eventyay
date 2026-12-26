"""Removal of a speaker racing with that speaker opening the old invite link.

These tests use real database transactions and two connections: the removal
runs on the test's own connection while the accept request runs in a second
thread, started at the moment the removal has taken the speaker off the
proposal but has not replaced the invite link yet.
"""

import threading
from unittest import mock

import pytest
from django.apps import apps
from django.db import connection
from django.test import Client
from django_scopes import scope

from eventyay.base.models import Submission, SubmissionStates, SubmissionType, User
from eventyay.base.models import submission as submission_module
from eventyay.base.models.cache import VersionedModel


ALL_APPS = [config.name for config in apps.get_app_configs()]
JOINED_MESSAGE = 'You are now part of this proposal'


@pytest.fixture(autouse=True)
def no_redis_cache_version_after_commit(monkeypatch):
    # These tests really commit, so models' after-commit hooks run. Under
    # pytest the cache-version write goes through the channels Redis layer,
    # which needs an event loop the test runner does not have. It has nothing
    # to do with what is tested here.
    monkeypatch.setattr(VersionedModel, '_set_cache_version_sync', lambda self: None)


def _accept_in_second_connection(person, link, result):
    try:
        client = Client()
        client.force_login(person)
        response = client.post(link, follow=True)
        result['messages'] = [str(m) for m in response.context['messages']] if response.context else []
    except Exception as exc:  # reported by the test below
        result['error'] = exc
    finally:
        connection.close()


@pytest.mark.django_db(transaction=True, available_apps=ALL_APPS)
@pytest.mark.parametrize('joined_by_invitation', [True, False], ids=['invited-co-speaker', 'directly-added-speaker'])
def test_old_link_used_while_speaker_is_being_removed(event, user, joined_by_invitation):
    with scope(event=event):
        stype = SubmissionType.objects.create(event=event, name='Talk')
        submission = Submission.objects.create(
            title='Two speaker session',
            event=event,
            submission_type=stype,
            state=SubmissionStates.CONFIRMED,
            content_locale='en',
        )
        submission.speakers.add(user)
        co_speaker = User.objects.create_user(email='co@example.org', password='co-pass-123')
        if joined_by_invitation:
            submission.send_invite(to=co_speaker.email, _from=user).accept(user=co_speaker)
        submission.speakers.add(co_speaker)
        old_link = submission.urls.accept_invitation

    result = {}
    accept = threading.Thread(target=_accept_in_second_connection, args=(co_speaker, old_link, result))
    real_generate_invite_code = submission_module.generate_invite_code

    def new_code_with_concurrent_accept(*args, **kwargs):
        # remove_speaker asks for the new link only after it has taken the
        # speaker off. Let the speaker open the old link right now, and give
        # that request time to finish unless it is held back by a lock.
        if not accept.is_alive() and 'started' not in result:
            result['started'] = True
            accept.start()
            accept.join(timeout=3)
        return real_generate_invite_code(*args, **kwargs)

    with mock.patch.object(submission_module, 'generate_invite_code', side_effect=new_code_with_concurrent_accept):
        with scope(event=event):
            submission.remove_speaker(co_speaker, user=user)

    accept.join(timeout=30)
    assert result.get('started'), 'the removal never replaced the invite link'
    assert not accept.is_alive(), 'the accept request never finished'
    assert 'error' not in result, result.get('error')

    with scope(event=event):
        assert not Submission.all_objects.get(pk=submission.pk).speakers.filter(pk=co_speaker.pk).exists()
        assert Submission.all_objects.get(pk=submission.pk).speakers.filter(pk=user.pk).exists()
    # The removed speaker must not be told they joined.
    assert not any(JOINED_MESSAGE in m for m in result['messages']), result['messages']
