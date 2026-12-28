import pytest
from django.test import override_settings
from django.urls import reverse
from django_scopes import scope

from eventyay.base.models import Event, MailTemplate

def clone_payload(slug, **options):
    payload = {
        'name_0': 'Cloned Event',
        'slug': slug,
        'date_from_0': '2028-12-26',
        'date_from_1': '09:00',
        'date_to_0': '2028-12-30',
        'date_to_1': '17:00',
        'timezone': 'Europe/Berlin',
        'locale': 'en',
        'locales': ['en'],
        'clone_common_data': 'on',
        'clone_settings': 'on',
        'clone_talk_data': 'on',
    }
    payload.update(options)
    return payload

def prepare_clone_source(event):
    with scope(event=event):
        event.review_settings = {
            **event.review_settings,
            'score_mandatory': True,
            'aggregate_method': 'mean',
        }
        event.save(update_fields=['review_settings'])
        accept = event.mail_templates.get(role='submission.state.accepted')
        accept.subject = 'Welcome, your talk is in!'
        accept.save()
        MailTemplate.objects.create(
            event=event,
            subject='Hotel and travel information',
            text='Book early.',
        )

def post_clone(client, event, payload):
    url = reverse(
        'eventyay_common:event.clone',
        kwargs={'organizer': event.organizer.slug, 'event': event.slug},
    )
    return client.post(url, payload)

def cloned_subjects(event):
    with scope(event=event):
        return [str(template.subject) for template in event.mail_templates.all()]

@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_clone_copies_mail_templates_and_review_settings(organizer_client, event):
    prepare_clone_source(event)
    response = post_clone(
        organizer_client,
        event,
        clone_payload(
            'cloned-with-settings',
            clone_email_settings='on',
            clone_review_settings='on',
        ),
    )
    assert response.status_code == 302, response.content

    cloned = Event.objects.get(slug='cloned-with-settings')
    assert cloned.review_settings['score_mandatory'] is True
    assert cloned.review_settings['aggregate_method'] == 'mean'
    subjects = cloned_subjects(cloned)
    assert 'Welcome, your talk is in!' in subjects
    assert 'Hotel and travel information' in subjects
    with scope(event=cloned):
        accepted = cloned.mail_templates.get(
            role='submission.state.accepted'
        )
    assert accepted.is_auto_created is False

@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_clone_without_email_and_review_settings_uses_defaults(
    organizer_client, event
):
    prepare_clone_source(event)
    response = post_clone(
        organizer_client, event, clone_payload('cloned-without-settings')
    )
    assert response.status_code == 302, response.content

    cloned = Event.objects.get(slug='cloned-without-settings')
    assert cloned.review_settings['score_mandatory'] is False
    assert cloned.review_settings['aggregate_method'] == 'median'
    subjects = cloned_subjects(cloned)
    assert 'Welcome, your talk is in!' not in subjects
    assert 'Hotel and travel information' not in subjects
