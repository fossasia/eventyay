import pytest
from django.conf import settings
from django.contrib.auth import SESSION_KEY
from django.test import Client
from django.urls import reverse
from django_scopes import scope

from eventyay.base.models import Submission, SubmissionStates


PROFILE = {'fullname': 'Sam Speaker', 'biography': 'Bio'}


@pytest.fixture(autouse=True)
def talks_published(event):
    event.talks_published = True
    event.save(update_fields=['talks_published'])


def post_info_step(client, event, **kwargs):
    """Fill in the first CfP step and return the URL it redirects to."""
    url = client.get(event.cfp.urls.submit, follow=True).redirect_chain[-1][0]
    data = {
        'title': 'My talk',
        'content_locale': 'en',
        'abstract': 'Abstract',
        'description': 'Description',
        'slot_count': 1,
        'submission_type': event.cfp.default_type.pk,
        **kwargs,
    }
    return client.post(url, data=data).url


@pytest.mark.django_db
@pytest.mark.parametrize(
    ('action', 'state'),
    [('submit', SubmissionStates.SUBMITTED), ('draft', SubmissionStates.DRAFT)],
)
def test_proposal_by_signed_in_user_keeps_open_forms_valid(event, user, team, action, state):
    """A form opened in another tab before the proposal was sent can still be saved."""
    client = Client(enforce_csrf_checks=True)
    client.force_login(user)
    orga_url = reverse('orga:cfp.questions.view', kwargs={'organizer': event.organizer.slug, 'event': event.slug})
    form = client.get(orga_url).context['sform']
    token = client.cookies[settings.CSRF_COOKIE_NAME].value
    form_data = {field.html_name: field.value() for field in form if field.value()}
    form_data |= {form.add_prefix('cfp_title_max_length'): 90, 'csrfmiddlewaretoken': token}

    url = post_info_step(client, event, action=action, csrfmiddlewaretoken=token)
    if action == 'submit':
        client.post(url, data={**PROFILE, 'csrfmiddlewaretoken': token})

    with scope(event=event):
        assert Submission.all_objects.get(event=event, title='My talk').state == state
    assert client.post(orga_url, data=form_data).status_code == 302
    event.cfp.refresh_from_db()
    assert event.cfp.fields['title']['max_length'] == 90


@pytest.mark.django_db
def test_anonymous_proposal_signs_the_speaker_in(client, event, user):
    url = post_info_step(client, event)
    assert '/user/' in url
    url = client.post(url, data={'login_email': user.email, 'login_password': 'testpass123'}).url
    assert SESSION_KEY not in client.session

    client.post(url, data=PROFILE)

    assert client.session[SESSION_KEY] == str(user.pk)
