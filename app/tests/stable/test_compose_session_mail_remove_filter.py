from urllib.parse import parse_qs, urljoin, urlparse


import bs4
import pytest
from django.test import Client
from django_scopes import scope

from eventyay.base.models import (
    Answer,
    Submission,
    SubmissionStates,
    SubmissionType,
    TalkQuestion,
    TalkQuestionTarget,
    TalkQuestionVariant,
    Team,
    User,
)


@pytest.fixture
def talk_team(organizer, user):
    team = Team.objects.create(
        organizer=organizer,
        name='Programme',
        all_events=True,
        can_change_submissions=True,
    )
    team.members.add(user)
    return team


@pytest.fixture
def orga_client(user, talk_team):
    client = Client()
    client.force_login(user)
    return client


@pytest.fixture
def mail_setup(event):
    alice = User.objects.create_user(email='alice@example.org', fullname='Alice Speaker', password='pwd')
    bob = User.objects.create_user(email='bob@example.org', fullname='Bob Speaker', password='pwd')
    with scope(event=event):
        sub_type = SubmissionType.objects.create(event=event, name='Talk')
        sub_a = Submission.objects.create(
            event=event,
            title='Quantum Routing',
            submission_type=sub_type,
            state=SubmissionStates.SUBMITTED,
            content_locale='en',
        )
        sub_a.speakers.add(alice)
        sub_b = Submission.objects.create(
            event=event,
            title='Rust Tooling',
            submission_type=sub_type,
            state=SubmissionStates.SUBMITTED,
            content_locale='en',
        )
        sub_b.speakers.add(bob)
        question = TalkQuestion.objects.create(
            event=event,
            question='T-shirt size',
            target=TalkQuestionTarget.SUBMISSION,
            variant=TalkQuestionVariant.STRING,
        )
        Answer.objects.create(question=question, submission=sub_a, answer='Large')
    return alice, bob, question


@pytest.mark.django_db
def test_compose_session_mail_search_remove_filter_attrs_and_href_fallback(orga_client, event, mail_setup):
    with scope(event=event):
        base_url = event.orga_urls.compose_mails_sessions

    response = orga_client.get(f'{base_url}?q=Quantum&state=submitted')
    assert response.status_code == 200

    doc = bs4.BeautifulSoup(response.content, 'html.parser')
    filter_list = doc.select_one('[data-url-filter-list]')
    assert filter_list is not None
    notice = filter_list.select_one('[data-url-filter]')
    assert notice is not None
    link = notice.select_one('a[data-remove-filter="q"]')
    assert link is not None

    parsed = urlparse(link['href'])
    query = parse_qs(parsed.query)
    assert 'q' not in query
    assert query.get('state') == ['submitted']

    # Fallback navigation without JS still removes the filter notice cleanly.
    fallback = orga_client.get(f'{base_url}{link["href"]}' if link['href'].startswith('?') else link['href'])
    assert fallback.status_code == 200
    assert bs4.BeautifulSoup(fallback.content, 'html.parser').select_one('[data-remove-filter="q"]') is None


@pytest.mark.django_db
def test_compose_session_mail_question_remove_filter_attrs_and_href_fallback(orga_client, event, mail_setup):
    alice, bob, question = mail_setup
    with scope(event=event):
        base_url = event.orga_urls.compose_mails_sessions
        recipients_url = event.orga_urls.compose_mails_sessions_recipients

    response = orga_client.get(
        f'{base_url}?question={question.pk}&answer=Large&answer__options=1&unanswered=false&q=Quantum'
    )
    assert response.status_code == 200

    doc = bs4.BeautifulSoup(response.content, 'html.parser')
    link = doc.select_one('a[data-remove-filter="question,answer,answer__options,unanswered"]')
    assert link is not None
    search_link = doc.select_one('a[data-remove-filter="q"]')
    assert search_link is not None

    query = parse_qs(urlparse(link['href']).query)
    for key in ('question', 'answer', 'answer__options', 'unanswered'):
        assert key not in query
    assert query.get('q') == ['Quantum']
    
    fallback_response = orga_client.get(urljoin(base_url, link['href']))
    assert fallback_response.status_code == 200
    fallback_doc = bs4.BeautifulSoup(fallback_response.content, 'html.parser')
    assert fallback_doc.select_one('a[data-remove-filter^="question"]') is None
    assert 'Quantum' in fallback_doc.get_text()



    filtered_json = orga_client.get(f'{recipients_url}?question={question.pk}&answer=Large').json()
    assert filtered_json['count'] == 1
    assert [r['email'] for r in filtered_json['recipients']] == [alice.email]

    # Once the URL filter is removed and state=submitted remains, both speakers become recipients.
    updated_json = orga_client.get(f'{recipients_url}?state=submitted').json()
    assert updated_json['count'] == 2
    assert {r['email'] for r in updated_json['recipients']} == {alice.email, bob.email}
