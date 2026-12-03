"""
Tests for the custom mail template name feature (#7906).
Organizers can give custom email templates a Name that is shown
in the template list instead of the generic "Custom Mail" label.
"""

import pytest
from django_scopes import scope

from eventyay.base.models import MailTemplate, MailTemplateRoles
from eventyay.orga.forms.mails import MailTemplateForm


@pytest.mark.django_db
class TestMailTemplateNameField:
    """The MailTemplate model accepts an optional name."""

    def test_custom_template_with_name(self, event):
        with scope(event=event):
            tpl = MailTemplate.objects.create(
                event=event,
                name='Visa letter follow-up',
                subject='Your visa letter',
                text='Dear speaker, …',
            )
        assert tpl.name == 'Visa letter follow-up'

    def test_custom_template_without_name(self, event):
        with scope(event=event):
            tpl = MailTemplate.objects.create(
                event=event,
                subject='Your visa letter',
                text='Dear speaker, …',
            )
        assert tpl.name == ''

    def test_name_blank_by_default(self, event):
        with scope(event=event):
            tpl = MailTemplate.objects.create(
                event=event,
                subject='Subject',
                text='Text',
            )
        assert tpl.name == ''

    def test_name_max_length(self, event):
        long_name = 'A' * 200
        with scope(event=event):
            tpl = MailTemplate.objects.create(
                event=event,
                name=long_name,
                subject='Subject',
                text='Text',
            )
        assert len(tpl.name) == 200


@pytest.mark.django_db
class TestMailTemplateFormName:
    """The name field appears only on custom templates, not role-based ones."""

    def test_custom_template_form_has_name_field(self, event):
        with scope(event=event):
            tpl = MailTemplate(event=event)
            form = MailTemplateForm(event=event, instance=tpl)
        assert 'name' in form.fields

    def test_role_template_form_hides_name_field(self, event):
        with scope(event=event):
            tpl = MailTemplate(event=event, role=MailTemplateRoles.SUBMISSION_ACCEPT)
            form = MailTemplateForm(event=event, instance=tpl)
        assert 'name' not in form.fields

    def test_new_custom_template_form_has_name_field(self, event):
        with scope(event=event):
            form = MailTemplateForm(event=event, instance=MailTemplate(event=event))
        assert 'name' in form.fields


@pytest.mark.django_db
class TestMailTemplateListDisplay:
    """The template list shows the name when present, 'Custom Mail' otherwise."""

    def test_named_template_uses_name_in_title(self, event):
        """The view title for a named custom template shows the name."""
        from eventyay.orga.views.mails import MailTemplateView

        with scope(event=event):
            tpl = MailTemplate.objects.create(
                event=event,
                name='Visa letter follow-up',
                subject='Your visa letter',
                text='Dear speaker, …',
            )
            view = MailTemplateView()
            title = view.get_generic_title(instance=tpl)
        assert 'Visa letter follow-up' in title

    def test_unnamed_template_uses_subject_in_title(self, event):
        """The view title for an unnamed custom template falls back to subject."""
        from eventyay.orga.views.mails import MailTemplateView

        with scope(event=event):
            tpl = MailTemplate.objects.create(
                event=event,
                subject='Your visa letter',
                text='Dear speaker, …',
            )
            view = MailTemplateView()
            title = view.get_generic_title(instance=tpl)
        assert 'Your visa letter' in title

    def test_role_template_uses_role_display(self, event):
        """Role-based templates still show their role display name."""
        from eventyay.orga.views.mails import MailTemplateView

        with scope(event=event):
            tpl = MailTemplate(
                event=event,
                role=MailTemplateRoles.SUBMISSION_ACCEPT,
                subject='Accepted!',
                text='Congrats!',
            )
            view = MailTemplateView()
            title = view.get_generic_title(instance=tpl)
        assert str(MailTemplateRoles.SUBMISSION_ACCEPT.label) in title


@pytest.mark.django_db
class TestMailTemplateAPIName:
    """The API serializer exposes the name field."""

    def test_serializer_includes_name(self, event):
        from eventyay.api.serializers.mail import MailTemplateSerializer

        with scope(event=event):
            tpl = MailTemplate.objects.create(
                event=event,
                name='Visa letter follow-up',
                subject='Your visa letter',
                text='Dear speaker, …',
            )
            serializer = MailTemplateSerializer(instance=tpl)
        assert 'name' in serializer.data
        assert serializer.data['name'] == 'Visa letter follow-up'

    def test_serializer_name_empty_when_unset(self, event):
        from eventyay.api.serializers.mail import MailTemplateSerializer

        with scope(event=event):
            tpl = MailTemplate.objects.create(
                event=event,
                subject='Your visa letter',
                text='Dear speaker, …',
            )
            serializer = MailTemplateSerializer(instance=tpl)
        assert serializer.data['name'] == ''
