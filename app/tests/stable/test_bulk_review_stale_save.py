import pytest
from bs4 import BeautifulSoup
from django.test import override_settings
from django.urls import reverse
from django_scopes import scope

from eventyay.base.models import Review, ReviewScore, Submission, SubmissionStates, Team
from eventyay.orga.forms.review import ReviewForm


pytestmark = pytest.mark.django_db


def bulk_url(event):
    return reverse('orga:reviews.bulk', kwargs={'organizer': event.organizer.slug, 'event': event.slug})


def page_form_data(response):
    soup = BeautifulSoup(response.content, 'html.parser')
    form = soup.select_one('[data-ajax-results-region] form')
    assert form is not None
    data = {}
    for field in form.find_all('input'):
        name = field.get('name')
        if not name or field.get('disabled'):
            continue
        field_type = (field.get('type') or '').lower()
        if field_type in ('radio', 'checkbox') and not field.has_attr('checked'):
            continue
        data[name] = field.get('value', '')
    for textarea in form.find_all('textarea'):
        name = textarea.get('name')
        if name and not textarea.get('disabled'):
            data[name] = textarea.text
    assert '_initial_state' in data
    return data


@pytest.fixture
def review_setup(event, user):
    event.build_initial_data()
    team = Team.objects.create(organizer=event.organizer, name='Reviewers', all_events=True, is_reviewer=True)
    team.members.add(user)
    with scope(event=event):
        overall = event.score_categories.get()
        relevance = event.score_categories.create(name='Relevance')
        relevance.scores.create(label='Relevant', value=1)
        proposals = [
            event.submissions.create(
                code=code,
                title=code,
                submission_type=event.cfp.default_type,
                state=SubmissionStates.SUBMITTED,
            )
            for code in ('FIRST', 'SECOND')
        ]
    return event, overall, relevance, proposals


def low_and_high(category):
    scores = list(category.scores.order_by('value'))
    return scores[0], scores[-1]


def test_bulk_save_keeps_review_created_in_another_tab_and_preserves_filter(authenticated_client, review_setup, user):
    event, overall, _, (first, second) = review_setup
    with scope(event=event):
        track = event.tracks.create(name='Main')
        first.track = track
        second.track = track
        first.save(update_fields=['track'])
        second.save(update_fields=['track'])
    url = f'{bulk_url(event)}?filter-track={track.pk}'
    data = page_form_data(authenticated_client.get(url))
    with scope(event=event):
        low, high = low_and_high(overall)
        review = Review.objects.create(submission=first, user=user, text='Reviewed in another tab')
        review.scores.add(high)
        review.save()

    data[f'SECOND-score_{overall.id}'] = str(low.id)
    data['SECOND-text'] = 'Reviewed on the bulk page'
    response = authenticated_client.post(url, data)

    assert response.status_code == 302
    assert response.url == url
    with scope(event=event):
        review.refresh_from_db()
        assert review.text == 'Reviewed in another tab'
        assert list(review.scores.all()) == [high]
        assert review.score == high.value
        new_review = Review.objects.get(submission=second, user=user)
        assert new_review.text == 'Reviewed on the bulk page'
        assert list(new_review.scores.all()) == [low]
        assert new_review.score == low.value


def test_bulk_save_only_writes_changed_fields_and_recalculates_score(authenticated_client, review_setup, user):
    event, overall, relevance, (first, _) = review_setup
    with scope(event=event):
        low, high = low_and_high(overall)
        relevant = relevance.scores.get()
        review = Review.objects.create(submission=first, user=user, text='First thoughts')
        review.scores.add(low)
        review.save()
    url = bulk_url(event)
    data = page_form_data(authenticated_client.get(url))
    with scope(event=event):
        review.text = 'Second thoughts'
        review.scores.set([high])
        review.save()

    data[f'FIRST-score_{relevance.id}'] = str(relevant.id)
    response = authenticated_client.post(url, data)

    assert response.status_code == 302
    with scope(event=event):
        review.refresh_from_db()
        assert review.text == 'Second thoughts'
        assert set(review.scores.all()) == {high, relevant}
        assert review.score == high.value + relevant.value


def test_bulk_save_text_only_edit_preserves_newer_scores(authenticated_client, review_setup, user):
    event, overall, _, (first, _) = review_setup
    with scope(event=event):
        low, high = low_and_high(overall)
        review = Review.objects.create(submission=first, user=user, text='Initial note')
        review.scores.add(low)
        review.save()
    url = bulk_url(event)
    data = page_form_data(authenticated_client.get(url))
    with scope(event=event):
        review.scores.set([high])
        review.save()

    data['FIRST-text'] = 'Updated note'
    response = authenticated_client.post(url, data)

    assert response.status_code == 302
    with scope(event=event):
        review.refresh_from_db()
        assert review.text == 'Updated note'
        assert list(review.scores.all()) == [high]
        assert review.score == high.value


def test_bulk_save_preserves_commit_made_after_form_construction(
    authenticated_client, review_setup, user, monkeypatch
):
    event, overall, relevance, (first, _) = review_setup
    with scope(event=event):
        low, high = low_and_high(overall)
        relevant = relevance.scores.get()
        review = Review.objects.create(submission=first, user=user, text='Before POST')
        review.scores.add(low)
        review.save()
    url = bulk_url(event)
    data = page_form_data(authenticated_client.get(url))
    original_save_changed_fields = ReviewForm.save_changed_fields

    def save_with_concurrent_edit(form_self):
        with scope(event=event):
            latest = Review.objects.get(pk=review.pk)
            latest.text = 'Saved during POST'
            latest.scores.set([high])
            latest.save()
        return original_save_changed_fields(form_self)

    monkeypatch.setattr(ReviewForm, 'save_changed_fields', save_with_concurrent_edit)

    data[f'FIRST-score_{relevance.id}'] = str(relevant.id)
    response = authenticated_client.post(url, data)

    assert response.status_code == 302
    with scope(event=event):
        review.refresh_from_db()
        assert review.text == 'Saved during POST'
        assert set(review.scores.all()) == {high, relevant}
        assert review.score == high.value + relevant.value


def test_bulk_save_preserves_scores_for_omitted_categories(authenticated_client, review_setup, user):
    event, overall, relevance, (first, _) = review_setup
    with scope(event=event):
        low, high = low_and_high(overall)
        relevant = relevance.scores.get()
        review = Review.objects.create(submission=first, user=user, text='Initial note')
        review.scores.add(low, relevant)
        review.save()
    url = bulk_url(event)
    data = page_form_data(authenticated_client.get(url))
    with scope(event=event):
        relevance.active = False
        relevance.save(update_fields=['active'])

    data[f'FIRST-score_{overall.id}'] = str(high.id)
    response = authenticated_client.post(url, data)

    assert response.status_code == 302
    with scope(event=event):
        review.refresh_from_db()
        assert set(review.scores.all()) == {high, relevant}


@pytest.mark.parametrize('empty_markup', ('<p></p>', '<p>&nbsp;</p>', '   \n  '))
def test_bulk_save_does_not_overwrite_when_initial_rich_text_is_empty_markup(
    authenticated_client, review_setup, user, empty_markup
):
    event, overall, _, (first, _) = review_setup
    with scope(event=event):
        _, high = low_and_high(overall)
        review = Review.objects.create(submission=first, user=user, text=empty_markup)
    url = bulk_url(event)
    data = page_form_data(authenticated_client.get(url))
    with scope(event=event):
        review.text = '<p>Saved in another tab</p>'
        review.save()

    data[f'FIRST-score_{overall.id}'] = str(high.id)
    data['FIRST-text'] = ''
    response = authenticated_client.post(url, data)

    assert response.status_code == 302
    with scope(event=event):
        review.refresh_from_db()
        assert review.text == '<p>Saved in another tab</p>'
        assert list(review.scores.all()) == [high]


def test_bulk_save_normalizes_textarea_line_endings(authenticated_client, review_setup, user):
    event, overall, _, (first, _) = review_setup
    with scope(event=event):
        _, high = low_and_high(overall)
        review = Review.objects.create(submission=first, user=user, text='Line 1\nLine 2')
    url = bulk_url(event)
    data = page_form_data(authenticated_client.get(url))
    with scope(event=event):
        review.text = 'Edited elsewhere'
        review.save()

    data[f'FIRST-score_{overall.id}'] = str(high.id)
    data['FIRST-text'] = 'Line 1\r\nLine 2'
    response = authenticated_client.post(url, data)

    assert response.status_code == 302
    with scope(event=event):
        review.refresh_from_db()
        assert review.text == 'Edited elsewhere'
        assert list(review.scores.all()) == [high]


def test_bulk_save_applies_explicit_updates_and_clears(authenticated_client, review_setup, user):
    event, overall, _, (first, _) = review_setup
    with scope(event=event):
        low, high = low_and_high(overall)
        review = Review.objects.create(submission=first, user=user, text='First thoughts')
        review.scores.add(low)
        review.save()
    url = bulk_url(event)

    data = page_form_data(authenticated_client.get(url))
    data[f'FIRST-score_{overall.id}'] = str(high.id)
    data['FIRST-text'] = 'Changed my mind'
    assert authenticated_client.post(url, data).status_code == 302
    with scope(event=event):
        review.refresh_from_db()
        assert review.text == 'Changed my mind'
        assert list(review.scores.all()) == [high]

    data = page_form_data(authenticated_client.get(url))
    data[f'FIRST-score_{overall.id}'] = ''
    data['FIRST-text'] = ''
    assert authenticated_client.post(url, data).status_code == 302
    with scope(event=event):
        review.refresh_from_db()
        assert review.text == ''
        assert list(review.scores.all()) == []
        assert review.score is None


def test_bulk_save_skips_proposals_and_categories_added_after_load(authenticated_client, review_setup, user):
    event, overall, _, (first, _) = review_setup
    url = bulk_url(event)
    data = page_form_data(authenticated_client.get(url))
    with scope(event=event):
        _, high = low_and_high(overall)
        late_proposal = event.submissions.create(
            code='LATE01',
            title='Late proposal',
            submission_type=event.cfp.default_type,
            state=SubmissionStates.SUBMITTED,
        )
        late_review = Review.objects.create(submission=late_proposal, user=user, text='Late review')
        late_review.scores.add(high)
        late_review.save()

        new_category = event.score_categories.create(name='Novelty')
        novel = new_category.scores.create(label='Novel', value=3)
        first_review = Review.objects.create(submission=first, user=user, text='Initial note')
        first_review.scores.add(novel)
        first_review.save()

    data[f'FIRST-score_{overall.id}'] = str(high.id)
    response = authenticated_client.post(url, data)

    assert response.status_code == 302
    with scope(event=event):
        late_review.refresh_from_db()
        assert late_review.text == 'Late review'
        assert list(late_review.scores.all()) == [high]
        first_review.refresh_from_db()
        assert first_review.text == 'Initial note'
        assert set(first_review.scores.all()) == {high, novel}
        assert first_review.score == high.value + novel.value


@override_settings(DATA_UPLOAD_MAX_NUMBER_FIELDS=1000)
def test_bulk_save_stays_under_field_limit_for_250_proposals(authenticated_client, review_setup, user):
    event, overall, _, _ = review_setup
    with scope(event=event):
        Submission.objects.bulk_create(
            [
                Submission(
                    event=event,
                    code=f'P{index:04d}',
                    title=f'Proposal {index}',
                    submission_type=event.cfp.default_type,
                    state=SubmissionStates.SUBMITTED,
                )
                for index in range(248)
            ]
        )
        low, high = low_and_high(overall)
        first = event.submissions.get(code='FIRST')
        target = event.submissions.get(code='P0000')
    url = bulk_url(event)
    data = page_form_data(authenticated_client.get(url))
    for index in range(248):
        data[f'P{index:04d}-score_{overall.id}'] = str(low.id)
    with scope(event=event):
        other_tab = Review.objects.create(submission=first, user=user, text='Saved elsewhere')
        other_tab.scores.add(high)
        other_tab.save()

    data[f'P0000-score_{overall.id}'] = str(high.id)
    data['P0000-text'] = 'Bulk edit'
    assert len(data) < 1000
    response = authenticated_client.post(url, data)

    assert response.status_code == 302
    with scope(event=event):
        other_tab.refresh_from_db()
        assert other_tab.text == 'Saved elsewhere'
        assert list(other_tab.scores.all()) == [high]
        saved = Review.objects.get(submission=target, user=user)
        assert saved.text == 'Bulk edit'
        assert list(saved.scores.all()) == [high]


@override_settings(DATA_UPLOAD_MAX_NUMBER_FIELDS=1000)
def test_bulk_save_stays_under_field_limit_for_178_proposals_with_two_categories(
    authenticated_client, review_setup, user
):
    event, overall, relevance, _ = review_setup
    with scope(event=event):
        Submission.objects.bulk_create(
            [
                Submission(
                    event=event,
                    code=f'T{index:04d}',
                    title=f'Talk {index}',
                    submission_type=event.cfp.default_type,
                    state=SubmissionStates.SUBMITTED,
                )
                for index in range(176)
            ]
        )
        low, high = low_and_high(overall)
        relevant = relevance.scores.get()
        first = event.submissions.get(code='FIRST')
        target = event.submissions.get(code='T0000')
    url = bulk_url(event)
    data = page_form_data(authenticated_client.get(url))
    for index in range(176):
        data[f'T{index:04d}-score_{overall.id}'] = str(low.id)
        data[f'T{index:04d}-score_{relevance.id}'] = str(relevant.id)
    with scope(event=event):
        other_tab = Review.objects.create(submission=first, user=user, text='Saved elsewhere')
        other_tab.scores.add(high)
        other_tab.save()

    data[f'T0000-score_{overall.id}'] = str(high.id)
    data['T0000-text'] = 'Bulk edit'
    assert len(data) < 1000
    response = authenticated_client.post(url, data)

    assert response.status_code == 302
    with scope(event=event):
        other_tab.refresh_from_db()
        assert other_tab.text == 'Saved elsewhere'
        assert list(other_tab.scores.all()) == [high]
        saved = Review.objects.get(submission=target, user=user)
        assert saved.text == 'Bulk edit'
        assert set(saved.scores.all()) == {high, relevant}


def test_bulk_save_keeps_original_snapshot_across_validation_error(authenticated_client, review_setup, user):
    event, overall, _, (first, second) = review_setup
    url = bulk_url(event)
    data = page_form_data(authenticated_client.get(url))
    with scope(event=event):
        _, high = low_and_high(overall)
        other_tab = Review.objects.create(submission=first, user=user, text='Saved elsewhere')
        other_tab.scores.add(high)
        other_tab.save()

    data[f'SECOND-score_{overall.id}'] = '999999'
    error_response = authenticated_client.post(url, data)
    assert error_response.status_code == 200

    retry_data = page_form_data(error_response)
    retry_data[f'SECOND-score_{overall.id}'] = str(high.id)
    retry_data['SECOND-text'] = 'Fixed on retry'
    response = authenticated_client.post(url, retry_data)

    assert response.status_code == 302
    with scope(event=event):
        other_tab.refresh_from_db()
        assert other_tab.text == 'Saved elsewhere'
        assert list(other_tab.scores.all()) == [high]
        second_review = Review.objects.get(submission=second, user=user)
        assert second_review.text == 'Fixed on retry'
        assert list(second_review.scores.all()) == [high]


def test_bulk_save_rejects_malformed_initial_state_without_overwriting(authenticated_client, review_setup, user):
    event, overall, _, (first, _) = review_setup
    with scope(event=event):
        _, high = low_and_high(overall)
        review = Review.objects.create(submission=first, user=user, text='Keep me')
        review.scores.add(high)
        review.save()
    url = bulk_url(event)

    response = authenticated_client.post(url, {'_initial_state': '{not-json', 'FIRST-text': 'Overwrite'})

    assert response.status_code == 302
    with scope(event=event):
        review.refresh_from_db()
        assert review.text == 'Keep me'
        assert list(review.scores.all()) == [high]


def test_bulk_save_clearing_score_on_deleted_review_creates_no_ghost_review(authenticated_client, review_setup, user):
    event, overall, _, (first, _) = review_setup
    with scope(event=event):
        low, _ = low_and_high(overall)
        review = Review.objects.create(submission=first, user=user, text='')
        review.scores.add(low)
        review.save()
    url = bulk_url(event)
    data = page_form_data(authenticated_client.get(url))
    with scope(event=event):
        review.delete()

    data[f'FIRST-score_{overall.id}'] = ''
    response = authenticated_client.post(url, data)

    assert response.status_code == 302
    with scope(event=event):
        assert not Review.objects.filter(submission=first, user=user).exists()


def test_bulk_save_ignores_untouched_row_with_deleted_score_choice(authenticated_client, review_setup, user):
    event, overall, _, (first, second) = review_setup
    with scope(event=event):
        _, high = low_and_high(overall)
        extra = ReviewScore.objects.create(category=overall, value=9, label='Temporary')
        review = Review.objects.create(submission=first, user=user, text='Existing')
        review.scores.add(extra)
        review.save()
    url = bulk_url(event)
    data = page_form_data(authenticated_client.get(url))
    with scope(event=event):
        extra.delete()

    data[f'SECOND-score_{overall.id}'] = str(high.id)
    data['SECOND-text'] = 'Still saves'
    response = authenticated_client.post(url, data)

    assert response.status_code == 302
    with scope(event=event):
        review.refresh_from_db()
        assert review.text == 'Existing'
        second_review = Review.objects.get(submission=second, user=user)
        assert second_review.text == 'Still saves'
        assert list(second_review.scores.all()) == [high]


def test_review_page_still_saves_text_and_scores(authenticated_client, review_setup, user):
    event, overall, _, (first, _) = review_setup
    with scope(event=event):
        low, high = low_and_high(overall)
        review = Review.objects.create(submission=first, user=user, text='First thoughts')
        review.scores.add(low)
        review.save()
        url = first.orga_urls.reviews

    response = authenticated_client.post(
        url,
        {f'score_{overall.id}': high.id, 'text': 'Changed on the review page', 'review_submit': 'save'},
    )

    assert response.status_code == 302
    with scope(event=event):
        review.refresh_from_db()
        assert review.text == 'Changed on the review page'
        assert list(review.scores.all()) == [high]
