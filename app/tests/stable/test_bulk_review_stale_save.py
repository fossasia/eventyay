from html.parser import HTMLParser

import pytest
from django.urls import reverse
from django_scopes import scope

from eventyay.base.models import Review, SubmissionStates, Team
from eventyay.orga.forms.review import ReviewForm


pytestmark = pytest.mark.django_db


class PostFormData(HTMLParser):
    """Collect what a browser sends when the page's POST form is saved as shown."""

    def __init__(self):
        super().__init__()
        self.data = {}
        self.in_post_form = False
        self.textarea = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == 'form':
            self.in_post_form = (attrs.get('method') or '').lower() == 'post'
            return
        name = attrs.get('name')
        if not self.in_post_form or not name:
            return
        if tag == 'textarea':
            self.textarea = name
            self.data[name] = ''
        elif tag == 'input' and attrs.get('type') not in ('submit', 'button'):
            if attrs.get('type') in ('radio', 'checkbox') and 'checked' not in attrs:
                return
            self.data[name] = attrs.get('value') or ''

    def handle_endtag(self, tag):
        if tag == 'form':
            self.in_post_form = False
        elif tag == 'textarea' and self.textarea:
            # Browsers drop the newline that Django renders right after <textarea>,
            # and send line breaks as \r\n.
            text = self.data[self.textarea].removeprefix('\n')
            self.data[self.textarea] = text.replace('\r\n', '\n').replace('\n', '\r\n')
            self.textarea = None

    def handle_data(self, data):
        if self.textarea:
            self.data[self.textarea] += data


def page_form_data(response):
    assert response.status_code == 200
    parser = PostFormData()
    parser.feed(response.content.decode())
    return parser.data


def bulk_url(event):
    return reverse('orga:reviews.bulk', kwargs={'organizer': event.organizer.slug, 'event': event.slug})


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


def test_bulk_save_keeps_a_review_saved_in_another_tab(authenticated_client, review_setup, user):
    event, overall, _, (first, second) = review_setup
    url = bulk_url(event)
    data = page_form_data(authenticated_client.get(url))
    with scope(event=event):
        low, high = low_and_high(overall)
        # While the bulk page is open, the reviewer reviews FIRST in another tab.
        review = Review.objects.create(submission=first, user=user, text='Reviewed in another tab')
        review.scores.add(high)
        review.save()

    # Back on the bulk page, they only review SECOND and press Save.
    data[f'SECOND-score_{overall.id}'] = str(low.id)
    data['SECOND-text'] = 'Reviewed on the bulk page'
    response = authenticated_client.post(url, data)

    with scope(event=event):
        review.refresh_from_db()
        assert review.text == 'Reviewed in another tab'
        assert list(review.scores.all()) == [high]
        new_review = Review.objects.get(submission=second, user=user)
        assert new_review.text == 'Reviewed on the bulk page'
        assert list(new_review.scores.all()) == [low]
    assert response.status_code == 302
    assert response.url == url


def test_bulk_save_only_writes_the_fields_changed_on_the_page(authenticated_client, review_setup, user):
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
        # Another tab changes the text and the overall score.
        review.text = 'Second thoughts'
        review.scores.set([high])
        review.save()

    # The bulk page only adds a relevance score.
    data[f'FIRST-score_{relevance.id}'] = str(relevant.id)
    authenticated_client.post(url, data)

    with scope(event=event):
        review.refresh_from_db()
        assert review.text == 'Second thoughts'
        assert set(review.scores.all()) == {high, relevant}


def test_bulk_save_still_applies_changes_to_existing_reviews(authenticated_client, review_setup, user):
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
    authenticated_client.post(url, data)

    with scope(event=event):
        review.refresh_from_db()
        assert review.text == 'Changed my mind'
        assert list(review.scores.all()) == [high]


def test_bulk_save_keeps_scores_of_categories_that_are_not_on_the_page(authenticated_client, review_setup, user):
    event, overall, _, (first, _) = review_setup
    with scope(event=event):
        low, high = low_and_high(overall)
        retired = event.score_categories.create(name='Retired')
        old_score = retired.scores.create(label='Old', value=1)
        review = Review.objects.create(submission=first, user=user, text='First thoughts')
        review.scores.add(low, old_score)
        review.save()
        retired.active = False
        retired.save()
    url = bulk_url(event)
    data = page_form_data(authenticated_client.get(url))

    data[f'FIRST-score_{overall.id}'] = str(high.id)
    authenticated_client.post(url, data)

    with scope(event=event):
        review.refresh_from_db()
        assert set(review.scores.all()) == {high, old_score}


def test_bulk_save_ignores_how_browsers_send_line_breaks(authenticated_client, review_setup, user):
    event, _, _, (first, _) = review_setup
    with scope(event=event):
        review = Review.objects.create(submission=first, user=user, text='Line one\nLine two')
    url = bulk_url(event)
    data = page_form_data(authenticated_client.get(url))
    assert data['FIRST-text'] == 'Line one\r\nLine two'
    with scope(event=event):
        # Another tab changes the text after the page was loaded.
        Review.objects.filter(pk=review.pk).update(text='Changed in another tab')

    authenticated_client.post(url, data)

    with scope(event=event):
        review.refresh_from_db()
        assert review.text == 'Changed in another tab'


def test_bulk_save_treats_untouched_empty_markup_as_unchanged(authenticated_client, review_setup, user):
    event, _, _, (first, _) = review_setup
    with scope(event=event):
        # The rich-text widget reads markup without visible text as an empty text.
        review = Review.objects.create(submission=first, user=user, text='<p></p>')
    url = bulk_url(event)
    data = page_form_data(authenticated_client.get(url))
    with scope(event=event):
        Review.objects.filter(pk=review.pk).update(text='<p>Written in another tab</p>')

    authenticated_client.post(url, data)

    with scope(event=event):
        review.refresh_from_db()
        assert review.text == '<p>Written in another tab</p>'


def test_bulk_save_keeps_changes_saved_after_the_forms_were_built(review_setup, user):
    event, overall, relevance, (first, _) = review_setup
    with scope(event=event):
        low, high = low_and_high(overall)
        relevant = relevance.scores.get()
        review = Review.objects.create(submission=first, user=user, text='First thoughts')
        review.scores.add(low)
        review.save()
        categories = list(event.score_categories.filter(active=True))

        def build_form(data=None, shown_values=None):
            return ReviewForm(
                event=event,
                user=user,
                submission=first,
                instance=Review.objects.get(pk=review.pk),
                categories=categories,
                allow_empty=True,
                prefix=first.code,
                data=data,
                shown_values=shown_values,
            )

        form = build_form(
            data={
                f'{first.code}-text': 'First thoughts',
                f'{first.code}-score_{overall.id}': str(low.id),
                f'{first.code}-score_{relevance.id}': str(relevant.id),
            },
            shown_values=build_form().get_shown_values(),
        )
        assert form.is_valid()
        # Another tab saves the review after this request has read it.
        Review.objects.filter(pk=review.pk).update(text='Saved meanwhile')
        review.scores.set([high])

        form.save_changes()

        review.refresh_from_db()
        assert review.text == 'Saved meanwhile'
        assert set(review.scores.all()) == {high, relevant}


def test_bulk_save_leaves_proposals_that_were_not_on_the_page_alone(authenticated_client, review_setup, user):
    event, overall, _, (_, second) = review_setup
    url = bulk_url(event)
    data = page_form_data(authenticated_client.get(url))
    with scope(event=event):
        low, high = low_and_high(overall)
        # A proposal shows up after the page was loaded and is reviewed in another tab.
        late = event.submissions.create(
            code='LATE',
            title='LATE',
            submission_type=event.cfp.default_type,
            state=SubmissionStates.SUBMITTED,
        )
        review = Review.objects.create(submission=late, user=user, text='Reviewed in another tab')
        review.scores.add(high)
        review.save()

    # The same save changes a proposal that was on the page.
    data[f'SECOND-score_{overall.id}'] = str(low.id)
    authenticated_client.post(url, data)

    with scope(event=event):
        review.refresh_from_db()
        assert review.text == 'Reviewed in another tab'
        assert list(review.scores.all()) == [high]
        assert list(Review.objects.get(submission=second, user=user).scores.all()) == [low]


def test_bulk_page_shown_after_an_error_lists_only_the_proposals_it_had(authenticated_client, review_setup):
    event, overall, _, _ = review_setup
    url = bulk_url(event)
    data = page_form_data(authenticated_client.get(url))
    with scope(event=event):
        # A proposal becomes reviewable after the page was loaded.
        event.submissions.create(
            code='LATE',
            title='LATE',
            submission_type=event.cfp.default_type,
            state=SubmissionStates.SUBMITTED,
        )
    data[f'FIRST-score_{overall.id}'] = 'not a score'

    response = authenticated_client.post(url, data)

    # The page is shown again with the error and the first shown values, so it
    # lists only the proposals it had: a row without shown values could not be saved.
    assert {row['submission'].code for row in response.context['table']} == {'FIRST', 'SECOND'}
    assert not [name for name in page_form_data(response) if name.startswith('LATE-')]


def test_bulk_save_ignores_an_untouched_score_option_that_was_deleted(authenticated_client, review_setup, user):
    event, overall, _, (first, second) = review_setup
    with scope(event=event):
        low, high = low_and_high(overall)
        review = Review.objects.create(submission=first, user=user, text='First thoughts')
        review.scores.add(low)
        review.save()
    url = bulk_url(event)
    data = page_form_data(authenticated_client.get(url))
    with scope(event=event):
        # The option the page shows for FIRST is deleted, and FIRST gets a new score in another tab.
        low.delete()
        review.scores.set([high])
        review.save()

    # The bulk page only reviews SECOND; it still posts the deleted option for FIRST.
    data[f'SECOND-score_{overall.id}'] = str(high.id)
    response = authenticated_client.post(url, data)

    assert response.status_code == 302
    with scope(event=event):
        assert list(review.scores.all()) == [high]
        assert list(Review.objects.get(submission=second, user=user).scores.all()) == [high]


def test_bulk_retry_after_an_error_keeps_a_score_saved_elsewhere(authenticated_client, review_setup, user):
    event, overall, _, (first, second) = review_setup
    with scope(event=event):
        deleted, valid, replacement = list(overall.scores.order_by('value'))[:3]
        review = Review.objects.create(submission=first, user=user, text='First thoughts')
        review.scores.add(deleted)
        review.save()
    url = bulk_url(event)
    data = page_form_data(authenticated_client.get(url))
    with scope(event=event):
        # The option the page shows for FIRST is deleted, and FIRST gets a replacement in another tab.
        deleted_id = deleted.id
        deleted.delete()
        review.scores.set([replacement])
        review.save()

    # The reviewer picks the deleted option for SECOND, so the save fails.
    data[f'SECOND-score_{overall.id}'] = str(deleted_id)
    response = authenticated_client.post(url, data)

    assert response.status_code == 200
    retry = page_form_data(response)
    # The page shown again has FIRST's stored score, and nothing was saved yet.
    assert retry[f'FIRST-score_{overall.id}'] == str(replacement.id)
    with scope(event=event):
        assert list(review.scores.all()) == [replacement]
        assert not Review.objects.filter(submission=second, user=user).exists()

    # The reviewer picks a valid option for SECOND and saves again.
    retry[f'SECOND-score_{overall.id}'] = str(valid.id)
    response = authenticated_client.post(url, retry)

    assert response.status_code == 302
    with scope(event=event):
        assert list(review.scores.all()) == [replacement]
        assert list(Review.objects.get(submission=second, user=user).scores.all()) == [valid]


@pytest.mark.parametrize('shown_values', [None, 'not json', '{"FIRST": "not a dict"}'])
def test_bulk_save_without_usable_shown_values_saves_nothing(authenticated_client, review_setup, user, shown_values):
    event, overall, _, (first, second) = review_setup
    url = bulk_url(event)
    data = page_form_data(authenticated_client.get(url))
    with scope(event=event):
        low, high = low_and_high(overall)
        review = Review.objects.create(submission=first, user=user, text='Reviewed in another tab')
        review.scores.add(high)
        review.save()
    # For example a page that was loaded before this field existed.
    if shown_values is None:
        data.pop('shown_values', None)
    else:
        data['shown_values'] = shown_values
    data[f'SECOND-score_{overall.id}'] = str(low.id)

    response = authenticated_client.post(url, data)

    assert response.status_code == 302
    assert response.url == url
    with scope(event=event):
        review.refresh_from_db()
        assert review.text == 'Reviewed in another tab'
        assert list(review.scores.all()) == [high]
        assert not Review.objects.filter(submission=second, user=user).exists()


def test_bulk_page_adds_a_single_small_field_to_the_post(authenticated_client, review_setup, user):
    event, _, _, proposals = review_setup
    with scope(event=event):
        Review.objects.create(submission=proposals[0], user=user, text='Long review text')
        categories = event.score_categories.filter(active=True).count()
    data = page_form_data(authenticated_client.get(bulk_url(event)))
    codes = {proposal.code for proposal in proposals}

    # Each row posts its text and one choice per score category, as before. What the
    # page showed travels in one field for the whole page, so the POST does not grow
    # by a field per row and score (see DATA_UPLOAD_MAX_NUMBER_FIELDS).
    row_fields = [name for name in data if name.split('-')[0] in codes]
    assert len(row_fields) == len(codes) * (1 + categories)
    assert 'shown_values' in data
    assert not [name for name in data if name.startswith('initial-')]
    # Texts are recorded as digests, so the page does not post every text twice.
    assert 'Long review text' not in data['shown_values']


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
