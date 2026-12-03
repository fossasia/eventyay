"""Organisers can give custom Talk email templates an internal name.

See https://github.com/fossasia/eventyay/issues/7906: the Templates list used
to label every custom template "Custom Mail", so the only way to tell several
of them apart was to open each one.
"""

import pytest
from django_scopes import scope, scopes_disabled

from eventyay.base.models import MailTemplate, Team
from eventyay.base.models.mail import MailTemplateRoles


@pytest.fixture
def mail_client(client, user, event):
    with scopes_disabled():
        team = Team.objects.create(
            organizer=event.organizer,
            name='Mail editors',
            can_change_event_settings=True,
            can_change_submissions=True,
        )
        team.limit_events.add(event)
        team.members.add(user)
    client.force_login(user)
    return client


@pytest.fixture
def custom_template(event):
    with scope(event=event):
        return MailTemplate.objects.create(
            event=event,
            subject='Your talk at Test Event',
            text='Hi there!',
        )


def template_payload(**kwargs):
    data = {
        'internal_name': '',
        'subject_0': 'Your talk at Test Event',
        'text_0': 'Hi there!',
        'reply_to': '',
        'bcc': '',
    }
    data.update(kwargs)
    return data


@pytest.mark.django_db
def test_custom_template_form_offers_a_name_field(mail_client, event):
    response = mail_client.get(event.orga_urls.new_template, secure=True)

    assert response.status_code == 200
    content = response.content.decode()
    assert 'name="internal_name"' in content
    assert 'Only visible to organizers. Not sent in the email.' in content


@pytest.mark.django_db
def test_name_is_optional(mail_client, event):
    response = mail_client.post(event.orga_urls.new_template, template_payload(), follow=True, secure=True)

    assert response.status_code == 200
    with scope(event=event):
        template = event.mail_templates.get(role=None, is_auto_created=False)
    assert str(template.subject) == 'Your talk at Test Event'
    assert template.internal_name == ''


@pytest.mark.django_db
def test_named_template_shows_its_name_in_the_list(mail_client, event, custom_template):
    mail_client.post(
        custom_template.urls.edit,
        template_payload(internal_name='Visa letter follow-up'),
        follow=True,
        secure=True,
    )

    custom_template.refresh_from_db()
    assert custom_template.internal_name == 'Visa letter follow-up'

    response = mail_client.get(event.orga_urls.mail_templates, secure=True)
    content = response.content.decode()
    assert 'Visa letter follow-up' in content
    assert 'Custom Mail' not in content
    # The subject column is untouched.
    assert 'Your talk at Test Event' in content


@pytest.mark.django_db
def test_clearing_the_name_restores_the_generic_label(mail_client, event, custom_template):
    with scope(event=event):
        custom_template.internal_name = 'Visa letter follow-up'
        custom_template.save()

    mail_client.post(custom_template.urls.edit, template_payload(internal_name=''), follow=True, secure=True)

    custom_template.refresh_from_db()
    assert custom_template.internal_name == ''

    response = mail_client.get(event.orga_urls.mail_templates, secure=True)
    content = response.content.decode()
    assert 'Custom Mail' in content
    assert 'Visa letter follow-up' not in content


@pytest.mark.django_db
def test_template_without_a_name_still_shows_the_generic_label(mail_client, event, custom_template):
    """Templates created before this field existed keep their old label."""
    response = mail_client.get(event.orga_urls.mail_templates, secure=True)

    assert 'Custom Mail' in response.content.decode()


@pytest.mark.django_db
def test_edit_page_title_prefers_the_name(mail_client, event, custom_template):
    response = mail_client.get(custom_template.urls.edit, secure=True)
    assert 'Your talk at Test Event' in response.content.decode()

    with scope(event=event):
        custom_template.internal_name = 'Visa letter follow-up'
        custom_template.save()

    response = mail_client.get(custom_template.urls.edit, secure=True)
    assert 'Email template: Visa letter follow-up' in response.content.decode()


@pytest.mark.django_db
def test_default_templates_have_no_name_field(mail_client, event):
    with scope(event=event):
        template = event.mail_templates.filter(role=MailTemplateRoles.SUBMISSION_ACCEPT).first()
        if template is None:
            template = MailTemplate.objects.create(
                event=event,
                role=MailTemplateRoles.SUBMISSION_ACCEPT,
                subject='Your proposal was accepted',
                text='Congratulations!',
            )

    response = mail_client.get(template.urls.edit, secure=True)

    assert response.status_code == 200
    content = response.content.decode()
    assert 'name="internal_name"' not in content
    assert 'Email template: Proposal accepted' in content


@pytest.mark.django_db
def test_display_name_falls_back_per_template_kind(event, custom_template):
    with scope(event=event):
        assert custom_template.display_name == 'Custom Mail'

        custom_template.internal_name = '  Visa letter follow-up  '
        assert custom_template.display_name == 'Visa letter follow-up'

        role_template = MailTemplate(
            event=event,
            role=MailTemplateRoles.SUBMISSION_REJECT,
            internal_name='ignored',
            subject='Your proposal',
            text='Sorry.',
        )
        assert role_template.display_name == 'Proposal rejected'
