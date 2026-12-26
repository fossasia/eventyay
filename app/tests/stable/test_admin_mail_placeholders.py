import pytest

from eventyay.base.models import User
from eventyay.base.models.admin_mail import AdminEmailQueue, AdminEmailQueueRecipient, AdminRecipientGroup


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
