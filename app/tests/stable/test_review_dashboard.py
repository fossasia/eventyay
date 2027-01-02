from pathlib import Path

import pytest
from bs4 import BeautifulSoup
from django.urls import reverse
from django_scopes import scope

from eventyay.base.models import (
    Answer,
    Review,
    Submission,
    SubmissionStates,
    TalkQuestionTarget,
    TalkQuestionVariant,
    Team,
    User,
)
from eventyay.talk_rules.submission import can_be_reviewed, has_reviewer_access


pytestmark = pytest.mark.django_db


@pytest.fixture
def dashboard_event(event):
    event.build_initial_data()
    return event


@pytest.fixture(params=['organizer', 'reviewer', 'track reviewer'])
def dashboard_role(request, dashboard_event, user):
    event = dashboard_event
    organizer = request.param == 'organizer'
    team = Team.objects.create(
        organizer=event.organizer,
        name=request.param,
        all_events=True,
        is_reviewer=not organizer,
        can_change_submissions=organizer,
    )
    team.members.add(user)
    with scope(event=event):
        track = event.tracks.create(name='Main track')
        if request.param == 'track reviewer':
            team.limit_tracks.add(track)
    return track


def add_reviewed_proposals(event, user, track, option, start, stop):
    with scope(event=event):
        submission_type = event.cfp.default_type
        proposals = Submission.objects.bulk_create(
            [
                Submission(
                    event=event,
                    code=f'Q{index:04}',
                    title=f'Proposal {index}',
                    submission_type=submission_type,
                    track=track,
                )
                for index in range(start, stop)
            ]
        )
        score = event.score_categories.first().scores.get(value=2)
        reviews = Review.objects.bulk_create(
            [Review(submission=proposal, user=user, score=2) for proposal in proposals]
        )
        Review.scores.through.objects.bulk_create(
            [Review.scores.through(review=review, reviewscore=score) for review in reviews]
        )
        answers = Answer.objects.bulk_create(
            [Answer(submission=proposal, question=option.question) for proposal in proposals]
        )
        Answer.options.through.objects.bulk_create(
            [Answer.options.through(answer=answer, answeroption=option) for answer in answers]
        )


def dashboard_url(event):
    return reverse('orga:reviews.dashboard', kwargs={'organizer': event.organizer.slug, 'event': event.slug})


def test_dashboard_query_count_does_not_scale(
    authenticated_client, dashboard_event, user, dashboard_role, django_assert_max_num_queries
):
    event = dashboard_event
    with scope(event=event):
        question = event.talkquestions.create(
            question='Experience level', variant=TalkQuestionVariant.SELECT, target=TalkQuestionTarget.SUBMISSION
        )
        option = question.options.create(answer='Intermediate')

    add_reviewed_proposals(event, user, dashboard_role, option, 0, 10)
    with django_assert_max_num_queries(94) as initial_queries:
        small = authenticated_client.get(dashboard_url(event), {'page_size': 100})
    assert small.status_code == 200
    assert len(small.context['submissions']) == 10

    add_reviewed_proposals(event, user, dashboard_role, option, 10, 100)
    with django_assert_max_num_queries(len(initial_queries) + 2):
        large = authenticated_client.get(dashboard_url(event), {'page_size': 100})
    assert large.status_code == 200
    assert len(large.context['submissions']) == 100
    assert large.content.count(b'Intermediate') >= 100


@pytest.mark.parametrize(
    ('visibility', 'can_review', 'editable'),
    [
        ('all', True, {'assigned', 'unassigned'}),
        ('assigned', True, {'assigned'}),
        ('all', False, set()),
    ],
)
def test_dashboard_preserves_scores_and_review_access(
    organizer_client, dashboard_event, user, visibility, can_review, editable
):
    event = dashboard_event
    organizer_team = user.teams.get(organizer=event.organizer)
    organizer_team.can_change_submissions = True
    organizer_team.save(update_fields=['can_change_submissions'])
    reviewers = Team.objects.create(organizer=event.organizer, name='Reviewers', all_events=True, is_reviewer=True)
    reviewers.members.add(user)

    with scope(event=event):
        phase = event.active_review_phase
        phase.proposal_visibility = visibility
        phase.can_review = can_review
        phase.save(update_fields=['proposal_visibility', 'can_review'])

        track = event.tracks.create(name='Allowed track')
        other_track = event.tracks.create(name='Other track')
        reviewers.limit_tracks.add(track)
        category = event.score_categories.create(name='Track score')
        category.limit_tracks.add(track)
        track_score = category.scores.create(label='Strong', value=3)
        global_category = event.score_categories.first()
        global_score = global_category.scores.get(value=2)

        def proposal(code, track, state=SubmissionStates.SUBMITTED):
            return event.submissions.create(
                code=code, title=code, submission_type=event.cfp.default_type, track=track, state=state
            )

        assigned = proposal('assigned', track)
        assigned.assigned_reviewers.add(user)
        unassigned = proposal('unassigned', track)
        outside = proposal('outside', other_track)
        outside.assigned_reviewers.add(user)
        untracked = proposal('untracked', None)
        accepted = proposal('accepted', track, SubmissionStates.ACCEPTED)

        review = Review.objects.create(submission=assigned, user=user)
        review.scores.add(global_score, track_score)
        review.save()
        expected_access = {
            submission.code: bool(has_reviewer_access(user, submission) and can_be_reviewed(user, submission))
            for submission in (assigned, unassigned, outside, untracked, accepted)
        }

    url = dashboard_url(event)
    response = organizer_client.get(url, {'sort': 'score'})
    assert response.status_code == 200
    rows = response.context['submissions']
    assert {row.code: row.can_update_score for row in rows} == expected_access
    assert {row.code for row in rows if row.can_update_score} == editable
    assert rows[0] == assigned
    assert rows[0].current_score == 5
    assert [(category.pk, score) for category, score in rows[0].dashboard_scores] == [
        (global_category.pk, global_score.pk),
        (category.pk, track_score.pk),
    ]
    assert {row.code: row.score_category_ids for row in rows} == {
        'assigned': {global_category.pk, category.pk},
        'unassigned': {global_category.pk, category.pk},
        'outside': {global_category.pk},
        'untracked': {global_category.pk},
        'accepted': {global_category.pk, category.pk},
    }

    filtered = organizer_client.get(url, {'track': other_track.pk})
    assert filtered.status_code == 200
    assert list(filtered.context['submissions']) == [outside]


@pytest.fixture
def dashboard_scores(dashboard_event, user, team):
    event = dashboard_event
    team.is_reviewer = True
    team.save(update_fields=['is_reviewer'])
    with scope(event=event):
        track = event.tracks.create(name='Main track')
        category = event.score_categories.get()
        required = event.score_categories.create(name='Relevance', required=True)
        zero = (category.scores.get(value=0), required.scores.create(value=0, label='No'))
        high = (category.scores.get(value=2), required.scores.create(value=3, label='Yes'))
        expected = {}
        for code, scores in [('AAA', zero), ('BBB', high), ('NEW', ())]:
            proposal = event.submissions.create(
                code=code, title=code, submission_type=event.cfp.default_type, track=track
            )
            if scores:
                review = Review.objects.create(submission=proposal, user=user)
                review.scores.set(scores)
                review.save()
            expected[proposal.orga_urls.reviews] = [str(score.pk) for score in scores] or ['', '']
    return track, category, required, expected


def test_dashboard_keeps_scores_after_sorting(authenticated_client, dashboard_event, dashboard_scores):
    track, optional, required, expected = dashboard_scores
    for sort in ('-count', 'count'):
        response = authenticated_client.get(
            dashboard_url(dashboard_event), {'track': track.pk, 'review-count': '0,2', 'sort': sort}
        )
        assert response.status_code == 200
        table = BeautifulSoup(response.content, 'html.parser').select_one('.review-table')
        # Browsers can restore unnamed selects by position on reload or Back.
        assert table.find_parent('form').get('autocomplete') == 'off'
        assert {
            row.select_one('a')['href']: [
                option['value'] for option in row.select('.review-score-select option[selected]')
            ]
            for row in table.select('tbody tr')
        } == expected
        optional_blank = table.select_one(f'select[data-category="{optional.pk}"] option[value=""][selected]')
        required_blank = table.select_one(f'select[data-category="{required.pk}"] option[value=""][selected]')
        assert not optional_blank.has_attr('disabled')
        assert required_blank.has_attr('disabled')


@pytest.mark.parametrize('change', ['edit', 'reorder'])
def test_firefox_reload_shows_saved_scores(authenticated_client, dashboard_event, dashboard_scores, staff_user, change):
    playwright = pytest.importorskip('playwright.sync_api')
    track, category, required, expected = dashboard_scores
    url = f'{dashboard_url(dashboard_event)}?track={track.pk}&review-count=0%2C2&sort=-count'

    def results_form():
        response = authenticated_client.get(url)
        assert response.status_code == 200
        return str(BeautifulSoup(response.content, 'html.parser').select_one('.review-table').find_parent('form'))

    initial = results_form()
    with scope(event=dashboard_event):
        if change == 'edit':
            # Save zeros on the proposal page while the dashboard is open in a separate tab.
            url_to_edit = dashboard_event.submissions.get(code='BBB').orga_urls.reviews
            zero = [str(cat.scores.get(value=0).pk) for cat in (category, required)]
            response = authenticated_client.post(
                url_to_edit,
                {f'score_{category.pk}': zero[0], f'score_{required.pk}': zero[1], 'review_submit': 'save'},
            )
            assert response.status_code == 302
            expected[url_to_edit] = zero
        else:
            proposal = dashboard_event.submissions.get(code='AAA')
            review = Review.objects.create(submission=proposal, user=staff_user)
            review.scores.add(category.scores.get(value=1))
            review.save()
    updated = results_form()

    # Replay the two rendered forms at the same URL, without scripts or Back navigation.
    with playwright.sync_playwright() as runner:
        if not Path(runner.firefox.executable_path).is_file():
            pytest.skip('Playwright Firefox is not installed')
        with runner.firefox.launch() as browser:
            page = browser.new_page()
            responses = iter([initial, updated])
            target = f'https://example.test{url}'
            page.route(target, lambda route: route.fulfill(content_type='text/html', body=next(responses)))
            page.goto(target)
            rows = page.locator('.review-table tbody tr')
            original_order = rows.locator('a').all_text_contents()
            page.reload()
            assert (rows.locator('a').all_text_contents() != original_order) == (change == 'reorder')
            assert {
                row.locator('a').first.get_attribute('href'): [
                    select.input_value() for select in row.locator('.review-score-select').all()
                ]
                for row in rows.all()
            } == expected


def test_review_count_sort_groups_checkmark_rows(organizer_client, dashboard_event, user):
    event = dashboard_event
    organizer_team = user.teams.get(organizer=event.organizer)
    organizer_team.can_change_submissions = True
    organizer_team.save(update_fields=['can_change_submissions'])
    other = User.objects.create_user(
        email='other-reviewer@example.com',
        password='testpass123',
        fullname='Other Reviewer',
    )

    with scope(event=event):
        submission_type = event.cfp.default_type

        def proposal(code):
            return event.submissions.create(
                code=code,
                title=code,
                submission_type=submission_type,
                state=SubmissionStates.SUBMITTED,
            )

        proposal('NONE')
        reviewed = proposal('REVIEW')
        speaker_row = proposal('SPEAK')
        proposal('HIGH')
        speaker_row.speakers.add(user)
        Review.objects.create(submission=reviewed, user=user)
        Review.objects.create(submission=event.submissions.get(code='HIGH'), user=other, score=2)

    url = dashboard_url(event)
    high_to_low = organizer_client.get(url, {'sort': 'count'})
    assert high_to_low.status_code == 200
    assert [row.code for row in high_to_low.context['submissions']] == ['HIGH', 'SPEAK', 'REVIEW', 'NONE']

    low_to_high = organizer_client.get(url, {'sort': '-count'})
    assert low_to_high.status_code == 200
    assert [row.code for row in low_to_high.context['submissions']] == ['NONE', 'REVIEW', 'SPEAK', 'HIGH']
