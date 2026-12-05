"""Organisers can give custom Talk email templates an internal name.

See https://github.com/fossasia/eventyay/issues/7906: the Templates list used
to label every custom template "Custom Mail", so the only way to tell several
of them apart was to open each one.
"""

import pytest
from bs4 import BeautifulSoup
from django_scopes import scope, scopes_disabled

from eventyay.api.serializers.mail import MailTemplateSerializer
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


def row_cells(content, template):
    """Return the (Template, Subject) cell text of one template's list row."""
    soup = BeautifulSoup(content, 'lxml')
    for row in soup.select('tbody tr'):
        cells = row.find_all('td')
        if not cells:
            continue
        link = cells[0].find('a')
        if link and link.get('href') == template.urls.edit:
            return cells[0].get_text(strip=True), cells[1].get_text(strip=True)
    raise AssertionError(f'no list row for template {template.pk}')


def page_title(content):
    """Return the text of the page's own heading, not the whole response."""
    soup = BeautifulSoup(content, 'lxml')
    heading = soup.find(['h1', 'h2'])
    return heading.get_text(strip=True) if heading else ''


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
    label, subject = row_cells(response.content.decode(), custom_template)
    assert label == 'Visa letter follow-up'
    # The subject column is untouched.
    assert subject == 'Your talk at Test Event'


@pytest.mark.django_db
def test_clearing_the_name_restores_the_generic_label(mail_client, event, custom_template):
    with scope(event=event):
        custom_template.internal_name = 'Visa letter follow-up'
        custom_template.save()

    mail_client.post(custom_template.urls.edit, template_payload(internal_name=''), follow=True, secure=True)

    custom_template.refresh_from_db()
    assert custom_template.internal_name == ''

    response = mail_client.get(event.orga_urls.mail_templates, secure=True)
    label, subject = row_cells(response.content.decode(), custom_template)
    assert label == 'Custom Mail'
    assert subject == 'Your talk at Test Event'


@pytest.mark.django_db
def test_template_without_a_name_still_shows_the_generic_label(mail_client, event, custom_template):
    """Templates created before this field existed keep their old label."""
    response = mail_client.get(event.orga_urls.mail_templates, secure=True)

    label, _subject = row_cells(response.content.decode(), custom_template)
    assert label == 'Custom Mail'


@pytest.mark.django_db
def test_edit_page_title_prefers_the_name(mail_client, event, custom_template):
    # Without a name the title falls back to the subject. Assert on the
    # heading, because the subject also renders in the form field below it.
    response = mail_client.get(custom_template.urls.edit, secure=True)
    assert page_title(response.content.decode()) == 'Email template: Your talk at Test Event'

    with scope(event=event):
        custom_template.internal_name = 'Visa letter follow-up'
        custom_template.save()

    response = mail_client.get(custom_template.urls.edit, secure=True)
    assert page_title(response.content.decode()) == 'Email template: Visa letter follow-up'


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
    assert page_title(content) == 'Email template: Proposal accepted'


@pytest.mark.django_db
def test_display_name_falls_back_per_template_kind(event, custom_template):
    with scope(event=event):
        assert custom_template.display_name == 'Custom Mail'

        custom_template.internal_name = '  Visa letter follow-up  '
        custom_template.save()
        assert custom_template.display_name == 'Visa letter follow-up'

        role_template = MailTemplate(
            event=event,
            role=MailTemplateRoles.SUBMISSION_REJECT,
            internal_name='ignored',
            subject='Your proposal',
            text='Sorry.',
        )
        assert role_template.display_name == 'Proposal rejected'


@pytest.mark.django_db
def test_whitespace_only_name_falls_back(mail_client, event, custom_template):
    """A name that is only whitespace is treated as no name at all."""
    with scope(event=event):
        custom_template.internal_name = '   '
        custom_template.save()

    # Not merely hidden: the padding never reaches the column, so a later read
    # cannot hand the spaces back out again.
    custom_template.refresh_from_db()
    assert custom_template.internal_name == ''

    response = mail_client.get(event.orga_urls.mail_templates, secure=True)
    label, _subject = row_cells(response.content.decode(), custom_template)
    assert label == 'Custom Mail'

    response = mail_client.get(custom_template.urls.edit, secure=True)
    assert page_title(response.content.decode()) == 'Email template: Your talk at Test Event'


@pytest.mark.django_db
def test_compose_form_does_not_offer_a_name(event):
    """The compose forms inherit MailTemplateForm's field list.

    They build an unsaved template through ``build_send_template()``, which
    does not carry ``internal_name`` over, so the field must not be offered
    there or anything typed into it would be silently dropped.
    """
    from eventyay.orga.forms.mails import WriteSessionMailForm

    with scope(event=event):
        form = WriteSessionMailForm(event=event)

    assert 'internal_name' in WriteSessionMailForm._meta.fields
    assert 'internal_name' not in form.fields


@pytest.mark.django_db
def test_the_form_stores_the_trimmed_name(mail_client, event, custom_template):
    """Padding typed into the form is dropped on the way to the database.

    The name used to be stripped only while rendering, so the list showed
    ``Visa letter`` while the column, the edit input and the API all still
    held ``  Visa letter  ``.
    """
    mail_client.post(
        custom_template.urls.edit,
        template_payload(internal_name='  Visa letter follow-up  '),
        follow=True,
        secure=True,
    )

    custom_template.refresh_from_db()
    assert custom_template.internal_name == 'Visa letter follow-up'

    response = mail_client.get(custom_template.urls.edit, secure=True)
    content = response.content.decode()
    assert 'value="Visa letter follow-up"' in content
    assert 'value="  Visa letter follow-up  "' not in content


@pytest.mark.django_db
def test_a_role_template_does_not_keep_a_name(event):
    """A default template is named after its role, so a stored name is dead data.

    The form never offers the input and the list never shows the value, so a
    name set through another path (the API) would be invisible and impossible
    for an organiser to clear.
    """
    with scope(event=event):
        template = event.mail_templates.filter(role__isnull=False).first()
        assert template is not None
        template.internal_name = 'set behind the form'
        template.save()
        template.refresh_from_db()

    assert template.internal_name == ''
    assert template.display_name == str(template.get_role_display())


@pytest.mark.django_db
def test_a_long_name_may_wrap_in_the_list(mail_client, event, custom_template):
    """The Template cell must not stretch to fit a 200-character name.

    ``.badge`` sets ``white-space: nowrap`` for short fixed labels such as
    "Custom Mail". A free-text name on one line widens the column and pushes
    the Send/edit/delete buttons off the row, so the name badge opts out.
    """
    long_name = 'Visa letter follow-up for speakers who need an embassy appointment'
    with scope(event=event):
        custom_template.internal_name = long_name
        custom_template.save()

    response = mail_client.get(event.orga_urls.mail_templates, secure=True)
    soup = BeautifulSoup(response.content.decode(), 'lxml')
    badge = None
    for candidate in soup.select('tbody td span.badge'):
        if candidate.get_text(strip=True) == long_name:
            badge = candidate
            break

    assert badge is not None, 'the name is not rendered in a badge any more'
    assert 'badge-wrap' in badge.get('class')


@pytest.mark.django_db
def test_the_serializer_stores_the_trimmed_name(event, custom_template):
    """The API path must not store padding that the UI would only hide.

    The name used to be stripped while rendering the Templates list, so a
    padded value stayed in the column and a later read handed it back.
    """
    with scope(event=event):
        serializer = MailTemplateSerializer(
            custom_template,
            data={'internal_name': '  Visa letter  '},
            partial=True,
            context={'event': event},
        )
        assert serializer.is_valid(), serializer.errors
        serializer.save()

        custom_template.refresh_from_db()
        assert custom_template.internal_name == 'Visa letter'


@pytest.mark.django_db
def test_the_serializer_drops_a_name_on_a_role_template(event):
    """The API accepts a name for a default template; it must not keep one.

    The orga form removes the input and the list shows the role label, so a
    name stored this way would be invisible and impossible to clear.
    """
    with scope(event=event):
        role_template = event.mail_templates.filter(role__isnull=False).first()
        assert role_template is not None

        serializer = MailTemplateSerializer(
            role_template,
            data={'internal_name': 'set behind the form'},
            partial=True,
            context={'event': event},
        )
        assert serializer.is_valid(), serializer.errors
        serializer.save()

        role_template.refresh_from_db()
        assert role_template.internal_name == ''


@pytest.mark.django_db
@pytest.mark.usefixtures('allow_all_entitlements')
def test_the_api_search_finds_a_template_by_its_name(client, event, custom_template):
    """``?q=`` on the mail-templates endpoint must match the internal name.

    The subject is written for speakers and rarely says what a template is
    for, so the name is the term an organiser would actually search with.
    """
    with scope(event=event):
        custom_template.internal_name = 'Visa letter'
        custom_template.save()
        other = MailTemplate.objects.create(event=event, subject='Something else', text='Hi there!')
    with scopes_disabled():
        team = Team.objects.create(organizer=event.organizer, name='Program', can_change_submissions=True)
        team.limit_events.add(event)
        token = team.tokens.create(name='Program')

    url = f'/api/v1/organizers/{event.organizer.slug}/events/{event.slug}/mail-templates/'
    response = client.get(url, {'q': 'visa'}, HTTP_AUTHORIZATION=f'Token {token.token}')

    assert response.status_code == 200, response.content
    ids = {result['id'] for result in response.json()['results']}
    assert custom_template.pk in ids
    assert other.pk not in ids
