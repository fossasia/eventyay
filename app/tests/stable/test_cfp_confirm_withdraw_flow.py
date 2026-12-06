from pathlib import Path
from typing import NamedTuple

import pytest
from bs4 import BeautifulSoup
from django.urls import reverse
from django_scopes import scope

from eventyay.base.models import Submission, SubmissionStates, SubmissionType


class SubmissionFlowUrls(NamedTuple):
    list: str
    detail: str
    confirm: str
    withdraw: str


@pytest.fixture
def accepted_submission(db, event, user):
    with scope(event=event):
        submission_type = SubmissionType.objects.create(event=event, name='Talk')
        submission = Submission.objects.create(
            title='Accepted Proposal',
            event=event,
            submission_type=submission_type,
            state=SubmissionStates.ACCEPTED,
            abstract='Abstract',
            content_locale='en',
        )
        submission.speakers.add(user)
        return submission


@pytest.fixture
def submission_urls(event, accepted_submission) -> SubmissionFlowUrls:
    with scope(event=event):
        return SubmissionFlowUrls(
            list=reverse(
                'cfp:event.user.submissions',
                kwargs={'organizer': event.organizer.slug, 'event': event.slug},
            ),
            detail=accepted_submission.urls.user_base,
            confirm=accepted_submission.urls.confirm,
            withdraw=accepted_submission.urls.withdraw,
        )


@pytest.fixture
def speaker_client(client, user):
    client.force_login(user)
    return client


def _parse_html(response) -> BeautifulSoup:
    return BeautifulSoup(response.content.decode(), 'html.parser')


def _assert_confirm_page_has_no_withdraw_action(soup: BeautifulSoup, expected_back_href: str) -> None:
    submit_group = soup.select_one('form .submit-group')
    assert submit_group is not None

    back_link = submit_group.find('a')
    assert back_link is not None
    assert back_link.get('href') == expected_back_href
    assert back_link.get_text(strip=True) == 'Back'

    submit_button = submit_group.find('button', attrs={'type': 'submit'})
    assert submit_button is not None
    assert submit_button.get_text(strip=True) == 'Confirm attendance'

    for control in soup.select('main a, main button'):
        href = (control.get('href') or '').lower()
        text = control.get_text(strip=True).lower()
        assert 'withdraw' not in href
        assert 'withdraw' not in text


@pytest.mark.django_db
def test_submissions_list_and_detail_standardize_confirm_and_withdraw_labels(speaker_client, submission_urls):
    list_response = speaker_client.get(submission_urls.list)
    assert list_response.status_code == 200
    list_soup = _parse_html(list_response)
    list_confirm_link = list_soup.find('a', href=f'{submission_urls.confirm}?next={submission_urls.list}')
    assert list_confirm_link is not None
    assert list_confirm_link.get_text(strip=True) == 'Confirm attendance'

    detail_response = speaker_client.get(submission_urls.detail)
    assert detail_response.status_code == 200
    detail_soup = _parse_html(detail_response)

    detail_confirm_link = detail_soup.find('a', href=submission_urls.confirm)
    assert detail_confirm_link is not None
    assert detail_confirm_link.get_text(strip=True) == 'Confirm attendance'

    detail_withdraw_link = detail_soup.find('a', href=submission_urls.withdraw)
    assert detail_withdraw_link is not None
    assert detail_withdraw_link.get_text(strip=True) == 'Withdraw proposal'


@pytest.mark.django_db
def test_confirm_page_separates_withdraw_flow_and_honors_safe_back_url(
    speaker_client, event, accepted_submission, submission_urls
):
    # From proposals list, Back returns directly to proposals list.
    from_list_response = speaker_client.get(f'{submission_urls.confirm}?next={submission_urls.list}')
    assert from_list_response.status_code == 200
    _assert_confirm_page_has_no_withdraw_action(_parse_html(from_list_response), submission_urls.list)

    # Without next or with an unsafe external next, Back falls back to the proposal detail page.
    direct_response = speaker_client.get(f'{submission_urls.confirm}?next=https://evil.example/phish')
    assert direct_response.status_code == 200
    _assert_confirm_page_has_no_withdraw_action(_parse_html(direct_response), submission_urls.detail)

    # Preserves Back destination across form validation re-render when availabilities are required.
    with scope(event=event):
        event.cfp.fields['availabilities']['visibility'] = 'required'
        event.cfp.save()
    invalid_post = speaker_client.post(f'{submission_urls.confirm}?next={submission_urls.list}')
    assert invalid_post.status_code == 200
    _assert_confirm_page_has_no_withdraw_action(_parse_html(invalid_post), submission_urls.list)

    with scope(event=event):
        event.cfp.fields['availabilities']['visibility'] = 'optional'
        event.cfp.save()

    # Confirming still transitions accepted -> confirmed and redirects to the proposals list.
    post_response = speaker_client.post(submission_urls.confirm)
    assert post_response.status_code == 302
    assert post_response.url == submission_urls.list
    with scope(event=event):
        accepted_submission.refresh_from_db()
        assert accepted_submission.state == SubmissionStates.CONFIRMED


@pytest.mark.django_db
def test_withdraw_page_uses_consistent_submit_group_and_destructive_button(
    speaker_client, event, accepted_submission, submission_urls
):
    get_response = speaker_client.get(submission_urls.withdraw)
    assert get_response.status_code == 200
    soup = _parse_html(get_response)

    submit_group = soup.select_one('form .submit-group')
    assert submit_group is not None

    back_link = submit_group.find('a')
    assert back_link is not None
    assert back_link.get('href') == submission_urls.detail
    assert back_link.get_text(strip=True) == 'Back'

    withdraw_button = submit_group.find('button', attrs={'type': 'submit'})
    assert withdraw_button is not None
    assert set(['btn', 'btn-lg', 'btn-danger']).issubset(withdraw_button.get('class', []))
    assert withdraw_button.get_text(strip=True) == 'Withdraw proposal'

    post_response = speaker_client.post(submission_urls.withdraw)
    assert post_response.status_code == 302
    assert post_response.url == submission_urls.list
    with scope(event=event):
        accepted_submission.refresh_from_db()
        assert accepted_submission.state == SubmissionStates.WITHDRAWN


def test_base_css_preserves_highlight_color_for_danger_buttons():
    base_css_path = Path(__file__).resolve().parents[2] / 'eventyay' / 'static' / 'common' / 'css' / 'base.css'
    css = base_css_path.read_text()
    assert 'var(--highlight-color, var(--color-primary))' in css
    assert 'button, a.btn{' not in css
