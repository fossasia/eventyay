from html.parser import HTMLParser

import pytest
from django.urls import reverse
from django_scopes import scope

from eventyay.base.models import Review, SubmissionStates, Team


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
            # Browsers drop the newline that Django renders right after <textarea>.
            self.data[self.textarea] = self.data[self.textarea].removeprefix('\n')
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
