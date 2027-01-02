from types import SimpleNamespace
from unittest import mock

import pytest
from django_scopes import scope, scopes_disabled
from i18nfield.strings import LazyI18nString

from eventyay.api.serializers.mail import MailTemplateSerializer
from eventyay.base.models import MailTemplate, SpeakerProfile, Submission, SubmissionType, Team
from eventyay.base.models.mail import MailTemplateRoles
from eventyay.helpers.placeholders import escape_stray_braces, find_malformed_placeholders, find_placeholder_names
from eventyay.mail.context import (
    get_available_placeholders,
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


@pytest.mark.django_db
def test_new_submission_internal_orga_url_renders_without_sender_override(event, team, user):
    """The organizer notification renders its link from the declared context."""
    with scope(event=event):
        submission_type = SubmissionType.objects.create(event=event, name='Talk', default_duration=30)
        submission = Submission.objects.create(event=event, submission_type=submission_type, title='Session')
        mails = event.create_orga_notice_mails(
            MailTemplateRoles.NEW_SUBMISSION_INTERNAL,
            context_kwargs={'submission': submission},
            submission=submission,
        )

    assert len(mails) == 1
    assert submission.orga_urls.base.full() in mails[0].text


@pytest.mark.django_db
@pytest.mark.parametrize(
    ('role', 'placeholder'),
    [
        (MailTemplateRoles.NEW_SUBMISSION_INTERNAL, 'orga_url'),
        (MailTemplateRoles.SUBMISSION_WITHDRAWN, 'speaker'),
    ],
)
def test_role_placeholder_ignores_explicit_none_required_context(event, role, placeholder):
    template = MailTemplate(event=event, role=role, subject='Notice', text='Value: {' + placeholder + '}')
    with scope(event=event):
        queued = template.to_mail(
            user='orga@example.com',
            event=event,
            context_kwargs={'submission': None, 'user': None},
            commit=False,
        )
    assert queued.text == 'Value: '


@pytest.mark.django_db
@pytest.mark.parametrize(
    ('identifier', 'suffix'),
    [
        ('event_url', '/'),
        ('event_schedule_url', '/schedule/'),
        ('event_cfp_url', '/cfp'),
    ],
)
def test_public_mail_url_placeholder_samples_use_the_event_tenant(event, identifier, suffix):
    """Public URL samples use the selected organizer and event, never an orga route."""
    event.organizer.slug = 'other-organizer'
    event.slug = 'other-event'
    placeholder = get_available_placeholders(event, {'event': event})[identifier]

    assert placeholder.render_sample(event) == f'https://eventyay.com/other-organizer/other-event{suffix}'


@pytest.mark.django_db
@pytest.mark.parametrize(
    ('role', 'identifier', 'sample'),
    [
        (MailTemplateRoles.QUESTION_REMINDER, 'url', 'https://eventyay.example.com/org/democon/me/submissions/'),
        (
            MailTemplateRoles.NEW_SPEAKER_INVITE,
            'invitation_link',
            'https://eventyay.example.com/org/democon/invite/123abc/',
        ),
        (
            MailTemplateRoles.NEW_SUBMISSION_INTERNAL,
            'orga_url',
            'https://eventyay.example.com/orga/event/org/democon/submissions/124ABCD/',
        ),
        (
            MailTemplateRoles.SPEAKER_VOUCHER,
            'voucher_url',
            'https://eventyay.example.com/org/democon/redeem/?voucher=SPEAKER-EXAMPLE',
        ),
    ],
)
def test_role_placeholder_samples_use_multi_tenant_routes(event, role, identifier, sample):
    """Role-specific samples include the organizer slug and current route names."""
    placeholder = MailTemplate(event=event, role=role).valid_placeholders[identifier]

    assert placeholder.render_sample(event) == sample


@pytest.mark.django_db
@pytest.mark.parametrize(
    ('identifier', 'sample'),
    [
        ('all_submissions_url', 'https://eventyay.example.com/org/democon/me/submissions/'),
        ('talk_url', 'https://eventyay.example.com/org/democon/talk/F8VVL/'),
        ('proposal_url', 'https://eventyay.example.com/org/democon/me/submissions/F8VVL/'),
        ('edit_url', 'https://eventyay.example.com/org/democon/me/submissions/F8VVL/'),
        ('submission_url', 'https://eventyay.example.com/org/democon/me/submissions/F8VVL/'),
        ('confirmation_link', 'https://eventyay.example.com/org/democon/me/submissions/F8VVL/confirm'),
        ('withdraw_link', 'https://eventyay.example.com/org/democon/me/submissions/F8VVL/withdraw'),
    ],
)
def test_base_placeholder_samples_use_multi_tenant_routes(event, identifier, sample):
    kwargs = {'event': event, 'user': object(), 'submission': object(), 'slot': object()}
    placeholder = get_available_placeholders(event, kwargs)[identifier]

    assert placeholder.render_sample(event) == sample


@pytest.mark.django_db
def test_event_cfp_url_placeholder_renders_the_public_cfp_route(event):
    assert get_mail_context(event=event)['event_cfp_url'] == event.cfp.urls.public.full()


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
