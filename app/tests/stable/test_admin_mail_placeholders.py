import json

import pytest
from django.core import mail as djmail
from django.urls import resolve

from eventyay.base.models import User
from eventyay.base.models.admin_mail import (
    AdminEmailQueue,
    AdminEmailQueueRecipient,
    AdminEmailStatus,
    AdminRecipientGroup,
)
from eventyay.control.forms.admin.admin_messages import AdminComposeForm
from eventyay.multidomain.urlreverse import mainreverse


@pytest.fixture
def admin_user(db):
    return User.objects.create_adminuser(email='admin@example.com', password='admin-pass')


@pytest.mark.django_db
def test_admin_email_context_has_account_url(admin_user, settings):
    settings.SITE_URL = 'https://eventyay.example/'
    mail = AdminEmailQueue.objects.create(
        user=admin_user,
        recipient_group=AdminRecipientGroup.ALL_USERS,
        subject='Hello',
        message='Hello',
    )
    recipient = AdminEmailQueueRecipient.objects.create(mail=mail, user=admin_user, email=admin_user.email)
    assert mail._build_context(recipient)['account_url'] == 'https://eventyay.example/common/account/'


@pytest.mark.django_db
@pytest.mark.parametrize('registered_user', [True, False])
def test_admin_mail_delivers_all_advertised_placeholders(admin_user, settings, registered_user):
    settings.SITE_URL = 'https://eventyay.example/'
    settings.SUPPORT_URL = 'https://support.example.org/'
    assert mainreverse('common:account') == '/common/account/'
    assert resolve('/common/account/').url_name == 'account'

    form = AdminComposeForm()
    names = json.loads(form.fields['message'].widget.attrs['data-tiptap-placeholders'])
    assert 'account_url' in names
    queued = AdminEmailQueue.objects.create(
        user=admin_user,
        recipient_group=AdminRecipientGroup.ALL_USERS,
        subject='Account: {account_url}',
        message=' '.join(f'{{{name}}}' for name in names),
        status=AdminEmailStatus.QUEUED,
    )
    recipient = AdminEmailQueueRecipient.objects.create(
        mail=queued,
        user=admin_user if registered_user else None,
        email=admin_user.email if registered_user else 'contact@example.org',
        name='Example contact',
    )
    context = queued._build_context(recipient)
    assert set(names) <= context.keys()
    djmail.outbox.clear()
    assert queued.send()
    assert len(djmail.outbox) == 1
    sent = djmail.outbox[0]
    assert sent.to == [recipient.email]
    assert sent.subject == 'Account: https://eventyay.example/common/account/'
    assert 'https://eventyay.example/common/account/' in sent.body
    assert 'https://support.example.org/' in sent.body
    assert all(f'{{{name}}}' not in sent.body for name in names)
