import json
from types import SimpleNamespace
from unittest import mock
from urllib.parse import parse_qs, urlparse

import pytest
from bs4 import BeautifulSoup
from django.utils.safestring import mark_safe
from django.utils.translation import gettext_lazy
from django_scopes import scope, scopes_disabled
from i18nfield.strings import LazyI18nString

from eventyay.api.serializers.mail import MailTemplateSerializer
from eventyay.base.models import (
    MailTemplate,
    MailTemplateRoles,
    QueuedMail,
    SpeakerProfile,
    Submission,
    SubmissionType,
    Team,
)
from eventyay.base.services.mail import format_html_email_body, render_mail
from eventyay.base.templatetags.rich_text import build_email_preview_context, format_email_preview
from eventyay.helpers.placeholders import escape_stray_braces, find_malformed_placeholders, find_placeholder_names
from eventyay.mail.context import (
    get_mail_context,
    get_malformed_placeholders,
    get_recipient_name,
    get_used_placeholders,
    preloaded_speaker_names,
)


# The subject from the #6251 review recording.
REVIEW_SUBJECT = 'TEST "{"    Chai ki Tapri "}"'


@pytest.fixture
def orga_client(client, user, event, settings):
    """Client of a team member who can edit the event's mail templates."""
    settings.SITE_URL = 'https://testserver'
    settings.SITE_NETLOC = 'testserver'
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


@pytest.mark.django_db
def test_session_mail_uses_the_event_name_for_recipient_and_speakers(event, user):
    with scope(event=event):
        SpeakerProfile.objects.create(event=event, user=user, display_name='Stage Name')
        submission_type = SubmissionType.objects.create(event=event, name='Talk', default_duration=30)
        submission = Submission.objects.create(event=event, submission_type=submission_type, title='Session')
        submission.speakers.add(user)
        template = MailTemplate(event=event, subject='Hi {name}', text='Dear {name}, speakers: {speakers}')
        mail = template.to_mail(
            user, event=event, context_kwargs={'user': user, 'submission': submission}, commit=False
        )

    assert mail.subject == 'Hi Stage Name'
    assert mail.text == 'Dear Stage Name, speakers: Stage Name'


@pytest.mark.django_db
def test_session_mail_recipient_preview_uses_the_event_name(orga_client, event, user):
    with scope(event=event):
        user.fullname = 'Ana Account'
        user.save(update_fields=['fullname'])
        profile, _created = user.profiles.get_or_create(event=event)
        profile.display_name = 'Ana at A'
        profile.save(update_fields=['display_name'])
        submission_type = SubmissionType.objects.create(event=event, name='Talk', default_duration=30)
        submission = Submission.objects.create(event=event, submission_type=submission_type, title='Session')
        submission.speakers.add(user)

    response = orga_client.get(
        f'/orga/event/{event.organizer.slug}/{event.slug}/mails/compose/sessions/recipients',
        {'speakers': user.pk},
    )

    assert response.status_code == 200
    assert response.json()['recipients'][0]['name'] == 'Ana at A'


@pytest.mark.django_db
def test_mail_name_without_speaker_profile_uses_account_name(event, user):
    with scope(event=event):
        assert get_mail_context(event=event, user=user)['name'] == user.fullname
        assert not SpeakerProfile.objects.filter(event=event, user=user).exists()


@pytest.mark.parametrize('context', [{}, {'event': None}])
def test_mail_name_without_event_uses_account_name(context):
    user = SimpleNamespace(fullname='Account Name', email='recipient@example.org')
    assert get_mail_context(user=user, **context)['name'] == 'Account Name'


@pytest.mark.parametrize('fullname', [None, '', '   '])
def test_mail_name_without_event_does_not_render_a_blank_fullname_as_none(fullname):
    user = SimpleNamespace(
        fullname=fullname,
        email='recipient@example.org',
        get_display_name=lambda: 'recipient@example.org',
    )
    assert get_mail_context(user=user)['name'] == 'recipient@example.org'


@pytest.mark.django_db
def test_whitespace_account_name_uses_the_email(user):
    user.fullname = '   '
    user.save(update_fields=['fullname'])
    assert get_mail_context(user=user)['name'] == user.email


@pytest.mark.django_db
def test_blank_newest_profile_does_not_keep_an_older_event_name(event, user):
    with scope(event=event):
        user.fullname = 'Ana Account'
        user.save(update_fields=['fullname'])
        SpeakerProfile.objects.create(event=event, user=user, display_name='Old Stage Name')
        SpeakerProfile.objects.create(event=event, user=user, display_name='   ')
        assert get_mail_context(event=event, user=user)['name'] == 'Ana Account'


@pytest.mark.django_db
def test_newest_named_profile_is_the_event_name(event, user):
    with scope(event=event):
        SpeakerProfile.objects.create(event=event, user=user, display_name='Old Stage Name')
        SpeakerProfile.objects.create(event=event, user=user, display_name='New Stage Name')
        assert get_mail_context(event=event, user=user)['name'] == 'New Stage Name'


def test_preloaded_speaker_names_are_reused_for_each_recipient():
    event = object()
    first = SimpleNamespace(pk=1, fullname='Account One')
    second = SimpleNamespace(pk=2, fullname='Account Two')
    with preloaded_speaker_names({1: 'Stage One'}):
        assert get_recipient_name(first, event) == 'Stage One'
        assert get_recipient_name(second, event) == 'Account Two'
    assert get_recipient_name(first, None) == 'Account One'


def test_used_placeholders_treat_stray_braces_as_text():
    """Only ``{placeholder}`` slots count as used, including Markdown-escaped names."""
    assert get_used_placeholders('TEST {} {event_name} {{name}} {join\\_online\\_event} See you :} {') == {
        'event_name',
        'join_online_event',
    }


def test_malformed_placeholders_checks_every_language():
    """Mistyped placeholders are found in every language of an i18n string."""
    text = LazyI18nString({'en': 'Hi { name }, {draft', 'de': 'Hallo {name'})
    assert get_malformed_placeholders(text, {'name': None}) == ['{ name }', '{name']


def test_malformed_placeholders_are_reported_once():
    """A typo repeated in the text or across languages is reported once."""
    text = LazyI18nString({'en': 'Hi { name }, see you { name }', 'de': 'Hallo { name }, {name'})
    assert get_malformed_placeholders(text, {'name': None}) == ['{ name }', '{name']


def test_excessive_format_width_is_never_evaluated():
    """A format width of five or more digits is never passed to ``format()``."""
    template = '{event_name:>99999} {other:>1000000000}'
    with mock.patch('eventyay.helpers.placeholders.format', create=True, side_effect=AssertionError) as evaluate:
        assert find_placeholder_names(template) == []
        assert find_malformed_placeholders(template, {'event_name'}) == ['{event_name:>99999}']
        assert escape_stray_braces(template) == '{{event_name:>99999}} {{other:>1000000000}}'
    evaluate.assert_not_called()


def test_escape_stray_braces_rewrites_markdown_escaped_names():
    """Markdown-escaped names are rewritten to the name ``format_map`` looks up."""
    assert escape_stray_braces('{join\\_online\\_event:>5} {{a\\_b}}') == '{join_online_event:>5} {{a\\_b}}'


@pytest.mark.django_db
def test_markdown_escaped_placeholder_is_saved_and_expanded(orga_client, event):
    """A Markdown-escaped placeholder is saved and expanded like the plain one."""
    with scope(event=event):
        template = MailTemplate.objects.create(event=event, subject='Old subject', text='Hello')
    response = orga_client.post(
        template.urls.edit,
        {'subject_0': 'About {event\\_name}', 'text_0': 'Welcome to {event\\_name}'},
        follow=True,
        secure=True,
    )
    assert response.status_code == 200
    with scope(event=event):
        template.refresh_from_db()
        mail = template.to_mail(user='speaker@example.org', event=event, commit=False)
    assert 'About Test Event' in mail.subject
    assert mail.text == 'Welcome to Test Event'


@pytest.mark.django_db
def test_mail_template_renders_braces_as_text(event):
    """``to_mail()`` sends stray braces as typed and still unescapes ``{{literal}}``."""
    with scope(event=event):
        template = MailTemplate.objects.create(
            event=event,
            subject=REVIEW_SUBJECT + ' {event_name}',
            text='TEST {} {event_name} {{literal}} See you there :}',
        )
        mail = template.to_mail(user='speaker@example.org', event=event, commit=False)
    assert REVIEW_SUBJECT + ' Test Event' in mail.subject
    assert mail.text == 'TEST {} Test Event {literal} See you there :}'


@pytest.mark.django_db
@pytest.mark.parametrize(
    ('subject', 'saved'),
    [
        (REVIEW_SUBJECT, True),
        ('Volunteer briefing {draft', True),
        ('Volunteer briefing for {event_name', False),
        ('Volunteer briefing for { event_name }', False),
        ('Volunteer briefing for {event_name!x}', False),
    ],
)
def test_mail_template_form_accepts_braces_but_not_mistyped_placeholders(orga_client, event, subject, saved):
    """The template form saves plain-text braces but rejects mistyped placeholders."""
    with scope(event=event):
        template = MailTemplate.objects.create(event=event, subject='Old subject', text='Hello')
    response = orga_client.post(
        template.urls.edit,
        {'subject_0': subject, 'text_0': 'TEST {} {event_name} See you there :}'},
        follow=True,
        secure=True,
    )
    assert response.status_code == 200
    with scope(event=event):
        template.refresh_from_db()
    if saved:
        assert str(template.subject) == subject
        assert str(template.text) == 'TEST {} {event_name} See you there :}'
    else:
        assert str(template.subject) == 'Old subject'
        assert 'Invalid placeholder syntax' in response.content.decode()


@pytest.mark.django_db
@pytest.mark.parametrize(
    ('value', 'error'),
    [
        (REVIEW_SUBJECT, None),
        ('TEST {} {event_name} See you there :}', None),
        ('Volunteer briefing {draft', None),
        ('Volunteer briefing for {event_name', 'Invalid placeholder syntax'),
        ('Volunteer briefing for { event_name }', 'Invalid placeholder syntax'),
        ('Volunteer briefing for {invalidplaceholder}', 'Unknown placeholder'),
    ],
)
def test_mail_template_api_accepts_braces_but_not_mistyped_placeholders(event, value, error):
    """The mail template API accepts plain-text braces but rejects mistyped and unknown placeholders."""
    with scope(event=event):
        template = MailTemplate.objects.create(event=event, subject='Old subject', text='Hello')
        serializer = MailTemplateSerializer(
            template,
            data={'subject': value, 'text': value},
            partial=True,
            context={'request': SimpleNamespace(event=event)},
        )
        is_valid = serializer.is_valid()
    if error is None:
        assert is_valid, serializer.errors
    else:
        assert not is_valid
        assert set(serializer.errors) == {'subject', 'text'}
        assert error in str(serializer.errors['subject'][0])


@pytest.mark.django_db
def test_new_submission_template_allows_full_submission_content_placeholder(orga_client, event):
    with scope(event=event):
        template = event.get_mail_template(MailTemplateRoles.NEW_SUBMISSION)
        assert 'full_submission_content' in template.valid_placeholders
        placeholder = template.valid_placeholders['full_submission_content']
        assert placeholder.explanation
        assert placeholder.render_sample(event)

        other_template = event.get_mail_template(MailTemplateRoles.SUBMISSION_ACCEPT)
        assert 'full_submission_content' not in other_template.valid_placeholders

        serializer = MailTemplateSerializer(
            template,
            data={'text': 'Thanks!\n\n{full_submission_content}'},
            partial=True,
            context={'request': SimpleNamespace(event=event)},
        )
        assert serializer.is_valid(), serializer.errors

        other_serializer = MailTemplateSerializer(
            other_template,
            data={'text': 'Invalid {full_submission_content}'},
            partial=True,
            context={'request': SimpleNamespace(event=event)},
        )
        assert not other_serializer.is_valid()
        assert 'Unknown placeholder' in str(other_serializer.errors['text'][0])

    response = orga_client.post(
        template.urls.edit,
        {
            'subject_0': 'Thanks for submitting',
            'text_0': 'Here is your submission:\n\n{full_submission_content}',
        },
        follow=True,
        secure=True,
    )
    assert response.status_code == 200
    assert 'Unknown placeholder!' not in response.content.decode()
    with scope(event=event):
        template.refresh_from_db()
        assert '{full_submission_content}' in str(template.text)


@pytest.mark.django_db
@pytest.mark.parametrize('subject', ['Thanks {full_submission_content}', 'Thanks {full_submission_content!s:.3}'])
def test_full_submission_content_is_body_only(orga_client, event, user, subject):
    with scope(event=event):
        template = event.get_mail_template(MailTemplateRoles.NEW_SUBMISSION)
        template.subject = 'Original subject'
        template.save()
        serializer = MailTemplateSerializer(
            template,
            data={'subject': subject, 'text': 'Thanks! {full_submission_content}'},
            partial=True,
            context={'request': SimpleNamespace(event=event)},
        )
        assert not serializer.is_valid()
        assert set(serializer.errors) == {'subject'}
        assert 'only be used in the email body' in str(serializer.errors['subject'][0])

    response = orga_client.post(
        template.urls.edit,
        {'subject_0': subject, 'text_0': 'Thanks! {full_submission_content}'},
        follow=True,
        secure=True,
    )
    assert response.status_code == 200
    assert 'only be used in the email body' in response.content.decode()
    with scope(event=event):
        template.refresh_from_db()
        assert str(template.subject) == 'Original subject'
        submission_type = SubmissionType.objects.create(event=event, name='Talk', default_duration=30)
        submission = Submission.objects.create(
            event=event, submission_type=submission_type, title='My Great Talk', abstract='The abstract.'
        )
        submission.speakers.add(user)
        template.subject = 'Thanks {submission_title}'
        template.text = 'Thanks! {full_submission_content}'
        template.save()
        submission.send_initial_mails(person=user)
        mail = QueuedMail.objects.filter(template=template).latest('pk')
        assert mail.subject.endswith('Thanks My Great Talk')
        assert 'The abstract.' in mail.text
        assert '\n' not in mail.subject


@pytest.mark.django_db
def test_send_initial_mails_renders_explicit_and_fallback_full_submission_content(event, user):
    with scope(event=event):
        submission_type = SubmissionType.objects.create(event=event, name='Talk', default_duration=30)
        submission = Submission.objects.create(
            event=event,
            submission_type=submission_type,
            title='My Great Talk',
            abstract='A detailed abstract.',
        )
        submission.speakers.add(user)

        template = event.get_mail_template(MailTemplateRoles.NEW_SUBMISSION)
        for placeholder_spelling in (
            '{full_submission_content}',
            '{full_submission_content:>5}',
            '{full\\_submission\\_content}',
        ):
            template.text = LazyI18nString({'en': f'Custom header\n\n{placeholder_spelling}\n\nCustom footer'})
            template.save()

            submission.send_initial_mails(person=user)
            explicit_mail = QueuedMail.objects.filter(template=template).order_by('-pk').first()
            assert explicit_mail is not None
            assert 'Custom header' in explicit_mail.text
            assert 'My Great Talk' in explicit_mail.text
            assert explicit_mail.text.count('My Great Talk') == 1
            assert 'Custom footer' in explicit_mail.text
            assert 'Full proposal content:' not in explicit_mail.text

        fallback_body = 'Default acknowledgment without content placeholder.'
        template.text = LazyI18nString({'en': fallback_body})
        template.save()

        submission.send_initial_mails(person=user)
        fallback_mail = QueuedMail.objects.filter(template=template).order_by('-pk').first()
        assert fallback_mail is not None
        assert fallback_body in fallback_mail.text
        assert 'Full proposal content:' in fallback_mail.text
        assert 'My Great Talk' in fallback_mail.text
        template.refresh_from_db()
        assert str(template.text) == fallback_body

        tiptap_explicit = '<p>Custom header</p><p>Content: {full_submission_content}</p>'
        template.text = LazyI18nString({'en': tiptap_explicit})
        template.save()

        submission.send_initial_mails(person=user)
        tiptap_mail = QueuedMail.objects.filter(template=template).order_by('-pk').first()
        assert tiptap_mail is not None
        tiptap_html = tiptap_mail.make_html()
        assert '<strong>' in tiptap_html
        assert '**' not in tiptap_html
        assert 'My Great Talk' in tiptap_html
        assert 'Full proposal content:' not in tiptap_html

        tiptap_fallback = '<p>Tiptap acknowledgment without placeholder.</p>'
        template.text = LazyI18nString({'en': tiptap_fallback})
        template.save()

        submission.send_initial_mails(person=user)
        tiptap_fallback_mail = QueuedMail.objects.filter(template=template).order_by('-pk').first()
        assert tiptap_fallback_mail is not None
        tiptap_fallback_html = tiptap_fallback_mail.make_html()
        assert 'Full proposal content:' in tiptap_fallback_html
        assert '<strong>' in tiptap_fallback_html
        assert '**' not in tiptap_fallback_html
        assert 'My Great Talk' in tiptap_fallback_html


@pytest.mark.django_db
@pytest.mark.parametrize('fallback_body', ['Original acknowledgment', '<p>Original acknowledgment</p>'])
def test_new_submission_fallback_preserves_concurrent_template_edit(event, user, fallback_body):
    with scope(event=event):
        submission_type = SubmissionType.objects.create(event=event, name='Talk', default_duration=30)
        submission = Submission.objects.create(
            event=event, submission_type=submission_type, title='My Great Talk', abstract='A detailed abstract.'
        )
        submission.speakers.add(user)
        template = event.get_mail_template(MailTemplateRoles.NEW_SUBMISSION)
        template.text = fallback_body
        template.save()
        send_mail = MailTemplate.to_mail

        def edit_during_send(instance, *args, **kwargs):
            mail = send_mail(instance, *args, **kwargs)
            if instance.pk == template.pk:
                # Simulate an organizer saving new text after this mail has been
                # rendered, but before send_initial_mails returns.
                MailTemplate.objects.filter(pk=template.pk).update(text=LazyI18nString({'en': 'New organizer text'}))
            return mail

        with mock.patch.object(MailTemplate, 'to_mail', autospec=True, side_effect=edit_during_send):
            submission.send_initial_mails(person=user)

        template.refresh_from_db()
        assert str(template.text) == 'New organizer text'
        mail = QueuedMail.objects.filter(template=template).latest('pk')
        assert 'Original acknowledgment' in mail.text
        assert 'My Great Talk' in mail.text
        assert 'New organizer text' not in mail.text


@pytest.mark.django_db
def test_tiptap_mail_applies_format_spec_before_html_escaping(event, user):
    """Format specs like ``{submission_title:.3}`` operate on unescaped text before escaping."""
    with scope(event=event):
        submission_type = SubmissionType.objects.create(event=event, name='Talk', default_duration=30)
        submission = Submission.objects.create(
            event=event,
            submission_type=submission_type,
            title='A&B',
            abstract='Abstract',
        )
        submission.speakers.add(user)
        template = event.get_mail_template(MailTemplateRoles.NEW_SUBMISSION)
        template.text = LazyI18nString(
            {
                'en': (
                    '<p>Short: {submission_title:.3} | Two: {submission_title:.2}</p><p>{full_submission_content}</p>'
                ),
            }
        )
        template.save()

        mail = template.to_mail(
            user=user,
            event=event,
            context_kwargs={'user': user, 'submission': submission},
            context={'full_submission_content': submission.get_content_for_mail(locale='en')},
            commit=False,
        )

    assert 'Short: A&amp;B | Two: A&amp;' in mail.text
    assert 'A&amp;a' not in mail.text
    assert '<strong>' in mail.text
    assert '**' not in mail.text


def test_html_mail_keeps_compound_field_names_literal():
    # Attribute and item traversal are intentionally not part of the mail
    # placeholder grammar. Do not expose arbitrary context object attributes.
    body = '<p>{submission.title} {submission[title]} {event_name}</p>'
    context = {'submission': SimpleNamespace(title='Private attribute'), 'event_name': 'Demo'}
    assert format_html_email_body(body, context) == '<p>{submission.title} {submission[title]} Demo</p>'


def test_tiptap_mail_keeps_numeric_values_for_format_specs():
    assert format_html_email_body('<p>{session_duration_minutes:03}</p>', {'session_duration_minutes': 30}) == (
        '<p>030</p>'
    )


def test_tiptap_mail_keeps_trusted_html_across_str_conversion():
    link = mark_safe('<a href="https://example.com/t.pdf">Download</a>')
    context = {'download_tickets_pdf': link, 'name': '<b>Ana</b>'}

    assert format_html_email_body('<p>{download_tickets_pdf!s}</p>', context) == f'<p>{link}</p>'
    assert format_html_email_body('<p>{download_tickets_pdf!r}</p>', context).count('&lt;a') == 1
    assert format_html_email_body('<p>{name!s}</p>', context) == '<p>&lt;b&gt;Ana&lt;/b&gt;</p>'


@pytest.mark.parametrize(
    'field', ['{download_tickets_pdf:.10}', '{download_tickets_pdf:>100}', '{download_tickets_pdf!s:.10}']
)
def test_html_mail_and_preview_do_not_slice_trusted_markup(field):
    link = mark_safe('<a href="https://example.com/t.pdf">Download</a>')
    context = {'download_tickets_pdf': link}
    body = f'<p>{field}</p>'
    assert format_html_email_body(body, context) == f'<p>{link}</p>'
    assert format_email_preview(body, context) == f'<p>{link}</p>'


@pytest.mark.parametrize('conversion', ['!r', '!a'])
def test_trusted_html_repr_is_escaped_as_text_in_mail_and_preview(conversion):
    link = mark_safe('<a href="https://example.com/t.pdf">Café</a>')
    context = {'download_tickets_pdf': link}
    body = '<p>{download_tickets_pdf' + conversion + ':.12}</p>'
    rendered = format_html_email_body(body, context)
    assert '&lt;a' in rendered
    assert format_email_preview(body, context) == rendered


def test_tagless_safe_html_is_preserved_for_mail_preview_and_chips():
    safe = mark_safe('A &amp; B')
    context = {'name': safe}
    for field in ('{name}', '{name!s}'):
        body = f'<p>{field}</p>'
        assert format_html_email_body(body, context) == '<p>A &amp; B</p>'
        assert format_email_preview(body, context) == '<p>A &amp; B</p>'
    chip_body = '<p><span class="tiptap-placeholder-chip" data-variable="name">Name</span></p>'
    assert render_mail(LazyI18nString({'en': chip_body}), context) == '<p>A &amp; B</p>'
    assert format_email_preview(chip_body, context) == '<p>A &amp; B</p>'
    assert format_html_email_body('<p>{name}</p>', {'name': 'A & B'}) == '<p>A &amp; B</p>'


@pytest.mark.django_db
def test_new_submission_preview_context_resolves_full_submission_content_only_for_role(orga_client, event):
    """Preview resolves ``{full_submission_content}`` only when scoped to ``NEW_SUBMISSION``."""
    default_ctx = build_email_preview_context(event, ['event', 'submission', 'user', 'slot'])
    assert 'full_submission_content' not in default_ctx

    accept_ctx = build_email_preview_context(
        event,
        ['event', 'submission', 'user', 'slot'],
        role=MailTemplateRoles.SUBMISSION_ACCEPT,
    )
    assert 'full_submission_content' not in accept_ctx

    new_sub_ctx = build_email_preview_context(
        event,
        ['event', 'submission', 'user', 'slot'],
        role=MailTemplateRoles.NEW_SUBMISSION,
    )
    assert 'full_submission_content' in new_sub_ctx
    assert '<strong>' in new_sub_ctx['full_submission_content']
    assert '**' not in new_sub_ctx['full_submission_content']
    assert '<strong>' in str(new_sub_ctx['full_submission_content'])

    def editor_preview_url(role):
        with scope(event=event):
            template = event.get_mail_template(role)
        editor_page = orga_client.get(template.urls.edit, secure=True)
        assert editor_page.status_code == 200
        textareas = BeautifulSoup(editor_page.content, 'html.parser').select('textarea[data-tiptap-profile="email"]')
        assert textareas
        urls = {textarea['data-tiptap-preview-url'] for textarea in textareas}
        assert len(urls) == 1
        url = urls.pop()
        assert parse_qs(urlparse(url).query) == {'role': [role]}
        return url

    chip_html = (
        '<p>{full_submission_content}</p>'
        '<p><span class="tiptap-placeholder-chip" data-variable="full_submission_content">'
        '{full_submission_content}</span></p>'
        '<p><span class="tiptap-placeholder-chip" data-variable="full_submission_content">'
        'Full proposal content</span></p>'
    )
    scoped_resp = orga_client.post(
        editor_preview_url(MailTemplateRoles.NEW_SUBMISSION),
        data=json.dumps({'html': chip_html}),
        content_type='application/json',
        secure=True,
    )
    assert scoped_resp.status_code == 200
    scoped_html = scoped_resp.json()['html']
    assert '{full_submission_content}' not in scoped_html
    # Each of the three placements (raw token, chip with token, chip with
    # label only) must render both fields from the preview sample.
    assert scoped_html.count('This Is a Proposal Title') == 3
    assert scoped_html.count('An abstract of the proposal') == 3
    assert scoped_html.count('<strong>') == 6
    assert '**' not in scoped_html

    unrelated_resp = orga_client.post(
        editor_preview_url(MailTemplateRoles.SUBMISSION_ACCEPT),
        data=json.dumps({'html': '<p>{full_submission_content}</p>'}),
        content_type='application/json',
        secure=True,
    )
    assert unrelated_resp.status_code == 200
    assert '{full_submission_content}' in unrelated_resp.json()['html']


@pytest.mark.django_db
@pytest.mark.parametrize('error', [ValueError, KeyError, IndexError])
def test_new_submission_preview_invalid_format_returns_bad_request(orga_client, event, error):
    preview_url = f'/orga/event/{event.organizer.slug}/{event.slug}/mails/compose/preview'
    # Unsupported string formats are already escaped as literal text by the
    # shared grammar. Exercise a formatter exception as a defensive regression.
    with mock.patch('eventyay.base.templatetags.rich_text.format_email_preview', side_effect=error):
        resp = orga_client.post(
            f'{preview_url}?role={MailTemplateRoles.NEW_SUBMISSION}',
            data=json.dumps({'html': '<p>{full_submission_content}</p>'}),
            content_type='application/json',
            secure=True,
        )
    assert resp.status_code == 400
    assert resp.json() == {'error': 'Invalid placeholder format'}


@pytest.mark.django_db
@pytest.mark.parametrize('conversion', ['', '!s', '!r', '!a'])
@pytest.mark.parametrize('spec', ['', ':.9', ':^100'])
def test_new_submission_preview_applies_conversion_and_spec_before_compiling_markdown(
    orga_client, event, conversion, spec
):
    """Preview uses exactly the same raw sample formatting as delivered HTML."""
    preview_url = f'/orga/event/{event.organizer.slug}/{event.slug}/mails/compose/preview'
    with scope(event=event):
        template = event.get_mail_template(MailTemplateRoles.NEW_SUBMISSION)
        sample = str(template.valid_placeholders['full_submission_content'].render_sample(event))
    body = '<p>{full_submission_content' + conversion + spec + '}</p>'
    resp = orga_client.post(
        f'{preview_url}?role={MailTemplateRoles.NEW_SUBMISSION}',
        data=json.dumps({'html': body}),
        content_type='application/json',
        secure=True,
    )
    assert resp.status_code == 200
    expected = format_html_email_body(body, {'full_submission_content': sample})
    assert resp.json()['html'] == expected
    if spec == ':.9' and conversion in ('', '!s'):
        assert '<strong>Title</strong>' in expected
        assert 'Proposal' not in expected


@pytest.mark.django_db
def test_new_submission_preview_ascii_conversion_matches_unicode_markdown(orga_client, event):
    raw_sample = '**Café**: Étude'
    body = '<p>{full_submission_content!a:.15}</p>'
    preview_url = f'/orga/event/{event.organizer.slug}/{event.slug}/mails/compose/preview'
    with mock.patch(
        'eventyay.base.models.mail.get_role_placeholders',
        return_value={'full_submission_content': SimpleNamespace(render_sample=lambda event: raw_sample)},
    ):
        resp = orga_client.post(
            f'{preview_url}?role={MailTemplateRoles.NEW_SUBMISSION}',
            data=json.dumps({'html': body}),
            content_type='application/json',
            secure=True,
        )
    assert resp.status_code == 200
    rendered = resp.json()['html']
    assert rendered == format_html_email_body(body, {'full_submission_content': raw_sample})
    assert r'\xe9' in rendered
    assert 'Café' not in rendered
    assert rendered.isascii()


@pytest.mark.django_db
def test_new_submission_fallback_escapes_translated_heading(event, user):
    with scope(event=event):
        submission_type = SubmissionType.objects.create(event=event, name='Talk', default_duration=30)
        submission = Submission.objects.create(
            event=event, submission_type=submission_type, title='My Talk', abstract='Abstract'
        )
        submission.speakers.add(user)
        template = event.get_mail_template(MailTemplateRoles.NEW_SUBMISSION)
        template.text = LazyI18nString({'en': '<p>Acknowledgment</p>'})
        template.save()
        translated_heading = 'Full <em>proposal</em> & content:'
        with mock.patch(
            'eventyay.base.models.submission._',
            side_effect=lambda msg: translated_heading if msg == 'Full proposal content:' else gettext_lazy(msg),
        ):
            submission.send_initial_mails(person=user)
        mail = QueuedMail.objects.filter(template=template).latest('pk')
        assert '&lt;em&gt;proposal&lt;/em&gt; &amp; content:' in mail.text
        html = BeautifulSoup(mail.make_html(), 'html.parser')
        assert translated_heading in html.get_text()
        assert not html.find('em', string='proposal')
