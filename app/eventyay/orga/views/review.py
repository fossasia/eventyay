import json
import statistics
from collections import defaultdict
from contextlib import suppress
from urllib.parse import urlencode

from django.contrib import messages
from django.db import transaction
from django.db.models import Count, Max, OuterRef, Prefetch, Q, Subquery
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils.functional import cached_property
from django.utils.translation import gettext_lazy as _
from django.views import View
from django.views.generic import FormView, TemplateView
from django_context_decorator import context
from django_scopes import scope

from eventyay.base.models import Answer, Review, ReviewScore, Submission, SubmissionStates, TalkQuestionVariant
from eventyay.common.forms.renderers import InlineFormRenderer
from eventyay.common.permissions import is_admin_mode_active
from eventyay.common.text.phrases import phrases
from eventyay.common.views.generic import CreateOrUpdateView
from eventyay.common.views.mixins import (
    ActionConfirmMixin,
    EventPermissionRequired,
    PermissionRequired,
)
from eventyay.orga.forms.review import (
    DirectionForm,
    ProposalForReviewerForm,
    ReviewAssignImportForm,
    ReviewerForProposalForm,
    ReviewForm,
    TagsForm,
)
from eventyay.orga.forms.submission import SubmissionStateChangeForm
from eventyay.orga.speaker_names import prime_event_speaker_names
from eventyay.orga.utils.speakers import (
    get_submission_answers,
    get_submission_speakers,
    viewer_is_reviewer_only,
)
from eventyay.orga.views.submission import BaseSubmissionList
from eventyay.submission.forms import SubmissionFilterForm, TalkQuestionsForm
from eventyay.submission.permissions import can_view_reviews
from eventyay.talk_rules.submission import (
    annotate_reviewer_access,
    can_be_reviewed,
    get_missing_reviews,
    get_reviewable_submissions,
    has_reviewer_access,
    reviews_are_open,
)


class ReviewDashboard(EventPermissionRequired, BaseSubmissionList):
    template_name = 'orga/review/dashboard.html'
    permission_required = 'base.list_review'
    paginate_by = 100
    max_page_size = 100_000
    usable_states = (
        SubmissionStates.SUBMITTED,
        SubmissionStates.ACCEPTED,
        SubmissionStates.REJECTED,
        SubmissionStates.CONFIRMED,
    )

    def filter_range(self, queryset):
        review_count = self.request.GET.get('review-count') or ','
        if ',' not in review_count:
            return queryset
        min_reviews, max_reviews = review_count.split(',', maxsplit=1)
        if min_reviews:
            with suppress(Exception):
                min_reviews = int(min_reviews)
                if min_reviews > 0:
                    queryset = queryset.filter(review_count__gte=min_reviews)
        if max_reviews:
            with suppress(Exception):
                max_reviews = int(max_reviews)
                if max_reviews < self.max_review_count:
                    queryset = queryset.filter(review_count__lte=max_reviews)
        return queryset

    def get_queryset(self):
        event = self.request.event
        user = self.request.user
        aggregate_method = event.review_settings['aggregate_method']
        aggregate_scores = statistics.median if aggregate_method == 'median' else statistics.fmean
        with scope(event=event):
            queryset = (
                self._get_base_queryset(for_review=True)
                .filter(state__in=self.usable_states)
                .annotate(
                    review_count=Count('reviews', distinct=True),
                    review_nonnull_count=Count('reviews', distinct=True, filter=Q(reviews__score__isnull=False)),
                )
            )
            queryset = self.filter_range(queryset)
            user_reviews = Review.objects.filter(user=user, submission_id=OuterRef('pk')).values('score')
            queryset = (
                annotate_reviewer_access(queryset, event, user)
                .annotate(user_score=Subquery(user_reviews))
                .select_related(None)
                .select_related('track', 'submission_type')
                .prefetch_related('reviews__scores__category', 'tags')
            )
            if self.short_questions:
                answers = (
                    Answer.objects.filter(question__in=self.short_questions)
                    .select_related('question')
                    .prefetch_related('options', 'question__event')
                )
                queryset = queryset.prefetch_related(Prefetch('answers', queryset=answers))

            submissions = list(queryset)
            global_category_ids = set()
            category_ids_by_track = defaultdict(set)
            for category in self.active_score_categories:
                tracks = category.limit_tracks.all()
                if not tracks:
                    global_category_ids.add(category.pk)
                for track in tracks:
                    category_ids_by_track[track.pk].add(category.pk)

        independent_ids = {category.pk for category in self.independent_categories}
        for submission in submissions:
            # Reuse the review phase and organizer already loaded for this request.
            submission.event = event
            submission.score_category_ids = global_category_ids | category_ids_by_track[submission.track_id]
            submission.can_update_score = submission.reviewer_has_access and can_be_reviewed(user, submission)
            reviews = [review for review in submission.reviews.all() if review.user_id == user.pk]
            submission.shows_review_tick = bool(reviews) or any(
                speaker.pk == user.pk for speaker in submission.speakers.all()
            )
            if self.can_see_all_reviews:
                submission.current_score = (
                    submission.median_score if aggregate_method == 'median' else submission.mean_score
                )
                user_scores = {
                    score.category_id: score.pk
                    for review in reviews
                    for score in review.scores.all()
                    if not score.category.is_independent
                }
                submission.dashboard_scores = [
                    (category, user_scores.get(category.pk)) for category in self.dashboard_score_categories
                ]

                if self.independent_categories:  # Assemble medians/means on the fly. Yay.
                    mapping = defaultdict(list)
                    for review in submission.reviews.all():
                        for score in review.scores.all():
                            if score.category_id in independent_ids:
                                mapping[score.category_id].append(score.value)
                    mapping = {key: round(aggregate_scores(value), 1) for key, value in mapping.items()}
                    result = []
                    for category in self.independent_categories:
                        result.append(mapping.get(category.pk))
                    submission.independent_scores = result
            else:
                submission.current_score = None
                if reviews:
                    review = reviews[0]
                    submission.current_score = review.score
                    user_scores = {
                        score.category_id: score.pk
                        for score in review.scores.all()
                        if not score.category.is_independent
                    }
                    submission.dashboard_scores = [
                        (category, user_scores.get(category.pk)) for category in self.dashboard_score_categories
                    ]
                    if self.independent_categories:
                        mapping = {score.category_id: score.value for score in review.scores.all()}
                        result = []
                        for category in self.independent_categories:
                            result.append(mapping.get(category.pk))
                        submission.independent_scores = result
                else:
                    submission.dashboard_scores = [
                        (category, None) for category in self.dashboard_score_categories
                    ]
                    if self.independent_categories:
                        submission.independent_scores = [None for _ in range(len(self.independent_categories))]
            if self.short_questions:
                answers = {answer.question_id: answer for answer in submission.answers.all()}
                submission.short_answers = [
                    answers.get(
                        question.id,
                        {'question_id': question.id, 'answer_string': ''},
                    )
                    for question in self.short_questions
                ]

        return self.sort_queryset(submissions)

    @context
    def current_sort(self) -> str:
        sort_key = self.request.GET.get('sort') or ''
        allowed = {'count', '-count'}
        if self.can_see_all_reviews:
            allowed.update({'score', '-score'})
        return sort_key if sort_key in allowed else ''

    def sort_queryset(self, qs):
        order_prevalence = {
            'default': ('is_assigned', 'state', 'current_score', 'code'),
            'score': ('current_score', 'state', 'code'),
            'my_score': ('user_score', 'current_score', 'state', 'code'),
            'count': ('review_nonnull_count', 'shows_review_tick', 'code'),
        }
        ordering = self.request.GET.get('sort') or 'default'
        reverse = True
        if ordering.startswith('-'):
            reverse = False
            ordering = ordering[1:]

        order = order_prevalence.get(ordering, order_prevalence['default'])

        def get_order_tuple(obj):
            result = []
            for key in order:
                value = getattr(obj, key)
                if value is None:
                    value = 100 * -int(reverse or -1)
                result.append(value)
            return tuple(result)

        return sorted(
            qs,
            key=get_order_tuple,
            reverse=reverse,
        )

    @context
    @cached_property
    def can_change_submissions(self):
        return self.request.user.has_perm('base.orga_update_submission', self.request.event)

    @context
    @cached_property
    def can_accept_submissions(self):
        return self.request.event.submissions.filter(
            state=SubmissionStates.SUBMITTED
        ).exists() and self.request.user.has_perm('base.accept_or_reject_submission', self.request.event)

    @context
    @cached_property
    def can_see_all_reviews(self):
        return self.request.user.has_perm('base.list_all_review', self.request.event)

    @context
    @cached_property
    def max_review_count(self):
        return (
            self.request.event.submissions.all()
            .annotate(review_count=Count('reviews', distinct=True))
            .aggregate(Max('review_count'))
            .get('review_count__max')
        )

    @context
    @cached_property
    def submissions_reviewed(self):
        return Review.objects.filter(user=self.request.user, submission__event=self.request.event).values_list(
            'submission_id', flat=True
        )

    @context
    @cached_property
    def show_submission_types(self):
        return self.request.event.submission_types.all().count() > 1

    @context
    @cached_property
    def short_questions(self):
        queryset = self.request.event.talkquestions.filter(
            target='submission',
            variant__in=[
                TalkQuestionVariant.BOOLEAN,
                TalkQuestionVariant.CHOICES,
                TalkQuestionVariant.MULTIPLE,
                TalkQuestionVariant.SELECT,
                TalkQuestionVariant.COUNTRY,
                TalkQuestionVariant.DATE,
                TalkQuestionVariant.DATETIME,
                TalkQuestionVariant.NUMBER,
            ],
        )
        if not self.can_change_submissions:
            queryset = queryset.filter(is_visible_to_reviewers=True)
        return queryset

    @cached_property
    def active_score_categories(self):
        return list(
            self.request.event.score_categories.filter(active=True)
            .prefetch_related('limit_tracks', 'scores')
            .order_by('id')
        )

    @context
    @cached_property
    def independent_categories(self):
        return [category for category in self.active_score_categories if category.is_independent]

    @context
    @cached_property
    def dashboard_score_categories(self):
        return [category for category in self.active_score_categories if not category.is_independent]

    @context
    @cached_property
    def show_tracks(self):
        with scope(event=self.request.event):
            return self.request.event.tracks.count() > 1

    @context
    @cached_property
    def reviews_open(self):
        return reviews_are_open(None, self.request.event)

    def get_context_data(self, **kwargs):
        result = super().get_context_data(**kwargs)
        missing_reviews = get_missing_reviews(self.request.event, self.request.user)
        # Do NOT use len() here! It yields a different result.
        result['missing_reviews'] = missing_reviews.count()
        result['next_submission'] = missing_reviews[0] if missing_reviews else None
        result['pagination_sizes'] = [50, 100, 250, 100_000]
        return result

    def get_pending(self, request):
        form = SubmissionStateChangeForm(request.POST)
        if form.is_valid():
            return form.cleaned_data.get('pending')

    @transaction.atomic
    def post(self, request, *args, **kwargs):
        total = {'accept': 0, 'reject': 0, 'error': 0}
        pending = self.get_pending(request)
        for key, value in request.POST.items():
            if not key.startswith('s-') or value not in ('accept', 'reject'):
                continue
            code = key.strip('s-')
            try:
                submission = request.event.submissions.filter(state=SubmissionStates.SUBMITTED).get(code=code)
            except (Submission.DoesNotExist, ValueError):
                total['error'] += 1
                continue
            if not request.user.has_perm('base.' + value + '_submission', submission):
                total['error'] += 1
                continue
            if pending:
                submission.pending_state = SubmissionStates.ACCEPTED if value == 'accept' else SubmissionStates.REJECTED
                submission.save()
            else:
                getattr(submission, value)(person=request.user)
            total[value] += 1
        if total['accept'] or total['reject']:
            msg = str(_('Success! {accepted} proposals were accepted, {rejected} proposals were rejected.')).format(
                accepted=total['accept'], rejected=total['reject']
            )
            if total['error']:
                msg += ' ' + str(_('We were unable to change the state of {count} proposals.')).format(
                    count=total['error']
                )
            messages.success(request, msg)
        else:
            messages.error(
                request,
                str(_('We were unable to change the state of all {count} proposals.')).format(count=total['error']),
            )
        return super().get(request, *args, **kwargs)


class BulkReview(EventPermissionRequired, TemplateView):
    template_name = 'orga/review/bulk.html'
    permission_required = 'base.create_review'
    paginate_by = None

    @context
    @cached_property
    def filter_form(self):
        search_fields = {'code__icontains', 'title__icontains'}
        # Admin mode shows speaker names in the template. Use that same bypass here.
        if is_admin_mode_active(self.request) or self.request.user.has_perm(
            'base.reviewer_list_speakerprofile', self.request.event
        ):
            search_fields.add('speakers__fullname__icontains')
        return SubmissionFilterForm(
            data=self.request.GET,
            event=self.request.event,
            prefix='filter',
            search_fields=search_fields,
        )

    @context
    @cached_property
    def submissions(self):
        submissions = get_reviewable_submissions(event=self.request.event, user=self.request.user).prefetch_related(
            'speakers'
        )
        if self.filter_form.is_valid():
            submissions = self.filter_form.filter_queryset(submissions)
        return submissions

    @context
    @cached_property
    def show_tracks(self):
        with scope(event=self.request.event):
            return self.request.event.tracks.count() > 1

    def get_context_data(self, **kwargs):
        result = super().get_context_data(**kwargs)
        missing_reviews = get_missing_reviews(self.request.event, self.request.user)
        # Do NOT use len() here! It yields a different result.
        result['missing_reviews'] = missing_reviews.count()
        result['next_submission'] = missing_reviews[0] if missing_reviews else None
        prime_event_speaker_names(
            self.request,
            [speaker.pk for submission in self.submissions for speaker in submission.speakers.all()],
        )
        return result

    @context
    @cached_property
    def categories(self):
        return self.request.event.score_categories.all().filter(active=True).prefetch_related('limit_tracks', 'scores')

    # (forms, shown values) when the page is shown again after an error
    error_page = None

    @context
    @cached_property
    def forms(self):
        return self.build_forms(
            data=self.request.POST if self.request.method == 'POST' else None,
            shown_values=self.posted_shown_values,
        )

    def build_forms(self, data=None, shown_values=None):
        """Build one review form per proposal.

        ``shown_values`` maps proposal codes to what the page showed for them.
        """
        own_reviews = {
            review.submission_id: review
            for review in self.request.event.reviews.filter(user=self.request.user, submission__in=self.submissions)
            .select_related('submission')
            .prefetch_related('scores', 'scores__category')
        }
        categories = defaultdict(list)
        for category in self.categories:
            for track in category.limit_tracks.all():
                categories[track.pk].append(category)
            categories[None].append(category)
        return {
            submission.code: ReviewForm(
                event=self.request.event,
                user=self.request.user,
                submission=submission,
                read_only=False,
                allow_empty=True,
                shown_values=None if shown_values is None else shown_values.get(submission.code, {}),
                instance=own_reviews.get(submission.pk),
                prefix=f'{submission.code}',
                categories=(categories[submission.track_id] if submission.track_id else []) + categories[None],
                data=data,
                default_renderer=InlineFormRenderer,
            )
            for submission in self.submissions
        }

    @cached_property
    def posted_shown_values(self):
        """What the page showed for each proposal, as posted back with the form.

        ``None`` if the page did not send it or sent something unusable.
        """
        if self.request.method != 'POST':
            return None
        with suppress(ValueError):
            values = json.loads(self.request.POST.get('shown_values', ''))
            if isinstance(values, dict) and all(isinstance(value, dict) for value in values.values()):
                return values
        return None

    def build_error_page(self):
        """Return the forms and shown values for showing the page again after an error.

        The reviewer's changes stay as posted, so they can be corrected. All other
        fields show what is stored now, and their shown values are updated to match.
        Otherwise a field that cannot be shown as posted, such as a deleted score
        option, would count as changed when the page is saved again.
        """
        data = self.request.POST.copy()
        shown_values = {}
        for code, form in self.forms.items():
            if code not in self.posted_shown_values:
                continue
            stored = form.get_shown_values()
            shown = dict(self.posted_shown_values[code])
            for name in form.fields:
                if name not in form.changed_data:
                    value = form[name].initial
                    data[form.add_prefix(name)] = '' if value is None else str(value)
                    shown[name] = stored[name]
            shown_values[code] = shown
        forms = self.build_forms(data=data, shown_values=shown_values)
        for form in forms.values():
            form.is_valid()  # shows the errors of the changes that are still invalid
        return forms, shown_values

    @context
    @cached_property
    def shown_values_json(self):
        # One field for all rows, so the POST does not grow by a field per row
        # and score (the page has no pagination; see DATA_UPLOAD_MAX_NUMBER_FIELDS).
        if self.error_page:
            return json.dumps(self.error_page[1])
        return json.dumps({code: form.get_shown_values() for code, form in self.forms.items()})

    @context
    @cached_property
    def table(self):
        forms = self.forms
        submissions = self.submissions
        if self.error_page:
            forms, shown_values = self.error_page
            # List only the proposals the page had, because only those have shown
            # values to compare with when the page is saved again.
            submissions = [submission for submission in submissions if submission.code in shown_values]
        return [
            {
                'submission': submission,
                'form': forms[submission.code],
                'score_fields': [forms[submission.code].get_score_field(category) for category in self.categories],
            }
            for submission in submissions
        ]

    @transaction.atomic
    def post(self, request, *args, **kwargs):
        if self.posted_shown_values is None:
            # Without what the page showed, untouched fields cannot be told apart
            # from changes, so saving could overwrite reviews saved elsewhere.
            messages.error(
                request, _('This page was out of date, so your changes were not saved. Please enter them again.')
            )
            return redirect(request.get_full_path())
        if not all(form.is_valid() for form in self.forms.values()):
            self.error_page = self.build_error_page()
            messages.error(self.request, phrases.base.error_saving_changes)
            return super().get(request, *args, **kwargs)
        for code, form in self.forms.items():
            # A proposal that was not on the page cannot have been changed there.
            if code in self.posted_shown_values and form.has_changed():
                form.save_changes()
        messages.success(self.request, phrases.base.saved)
        # Reload the page so it shows the stored reviews, including changes made
        # elsewhere that this save kept.
        return redirect(request.get_full_path())


class ReviewViewMixin:
    @context
    @cached_property
    def submission(self):
        # Deleted sessions stay readable; writing reviews is still blocked by can_be_reviewed.
        return get_object_or_404(
            self.request.event.submissions(manager='all_objects')
            .exclude(state=SubmissionStates.DRAFT)
            .prefetch_related('speakers', 'resources'),
            code__iexact=self.kwargs['code'],
        )

    @cached_property
    def object(self):
        # Use all_objects so saved reviews stay readable on deleted sessions; writes
        # remain blocked by can_be_reviewed.
        with scope(event=self.request.event):
            return (
                self.submission.reviews(manager='all_objects')
                .exclude(user__in=self.submission.speakers.all())
                .filter(user=self.request.user)
                .first()
            )

    def get_object(self):
        return self.object

    def get_permission_object(self):
        return self.submission

    @context
    @cached_property
    def read_only(self):
        if self.request.user in self.submission.speakers.all():
            return True
        if is_admin_mode_active(self.request):
            # Admin mode grants organizer-level access, so admins can review
            # without being on a reviewer team, but only while reviews are open.
            return not can_be_reviewed(self.request.user, self.submission)
        if self.object and self.object.pk:
            return not self.request.user.has_perm('base.update_review', self.get_object())
        return not self.request.user.has_perm('base.review_submission', self.get_object() or self.submission)


class ReviewSubmission(ReviewViewMixin, PermissionRequired, CreateOrUpdateView):
    form_class = ReviewForm
    model = Review
    template_name = 'orga/submission/review.html'
    permission_required = 'base.view_reviews_submission'
    write_permission_required = 'base.review_submission'

    @context
    @cached_property
    def review_display(self):
        if self.object:
            review = self.object
            return {
                'score': review.display_score,
                'scores': self.get_scores_for_review(review),
                'text': review.text,
                'user': review.user,
                'answers': [review.answers.filter(question=question).first() for question in self.qform.queryset],
            }

    @context
    @cached_property
    def has_anonymised_review(self):
        return (
            self.request.event.review_phases.filter(can_see_speaker_names=False).exists()
            or self.request.event.teams.filter(force_hide_speaker_names=True).exists()
        )

    @context
    @cached_property
    def for_reviewers(self):
        return viewer_is_reviewer_only(self.request.user, self.request.event)

    @context
    @cached_property
    def speakers(self):
        return get_submission_speakers(
            self.submission,
            for_reviewers=self.for_reviewers,
            user=self.request.user,
        )

    @context
    @cached_property
    def submission_answers(self):
        return get_submission_answers(self.submission, for_reviewers=self.for_reviewers)

    @context
    @cached_property
    def score_categories(self):
        return self.submission.score_categories

    def get_scores_for_review(self, review):
        scores = []
        score_format = self.request.event.review_settings.get('score_format', 'words_numbers')
        review_scores = {score.category: score for score in review.scores.all()}
        for category in self.score_categories:
            score = review_scores.get(category)
            if score:
                scores.append(score.format(score_format))
            else:
                scores.append('×')
        return scores

    @context
    def reviews(self):
        return [
            {
                'score': review.display_score,
                'scores': self.get_scores_for_review(review),
                'text': review.text,
                'user': review.user,
                'answers': [review.answers.filter(question=question).first() for question in self.qform.queryset],
            }
            for review in self.submission.reviews(manager='all_objects')
            .exclude(pk=(self.object.pk if self.object else None))
            .prefetch_related('scores', 'scores__category')
        ]

    @context
    @cached_property
    def qform(self):
        return TalkQuestionsForm(
            target='reviewer',
            event=self.request.event,
            data=(self.request.POST if self.request.method == 'POST' else None),
            files=(self.request.FILES if self.request.method == 'POST' else None),
            speaker=self.request.user,
            review=self.object,
            readonly=self.read_only,
        )

    @context
    @cached_property
    def tags_form(self):
        if not self.request.event.tags.all().exists():
            return
        return TagsForm(
            event=self.request.event,
            instance=self.submission,
            data=(self.request.POST if self.request.method == 'POST' else None),
            read_only=self.read_only,
        )

    def get_context_data(self, **kwargs):
        result = super().get_context_data(**kwargs)
        prime_event_speaker_names(
            self.request,
            self.submission.reviews(manager='all_objects').values_list('user_id', flat=True),
        )
        result['done'] = self.request.user.reviews.filter(submission__event=self.request.event).count()
        result['total_reviews'] = get_missing_reviews(self.request.event, self.request.user).count() + result['done']
        if result['total_reviews']:
            result['percentage'] = int(result['done'] * 100 / result['total_reviews'])
        return result

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs['event'] = self.request.event
        kwargs['user'] = self.request.user
        kwargs['submission'] = self.submission
        kwargs['read_only'] = self.read_only
        kwargs['categories'] = self.score_categories
        return kwargs

    def form_valid(self, form):
        if not self.qform.is_valid():
            messages.error(self.request, phrases.base.error_saving_changes)
            return super().form_invalid(form)
        if self.tags_form and not self.tags_form.is_valid():
            messages.error(self.request, phrases.base.error_saving_changes)
            return super().form_invalid(form)
        action = '.create' if not form.instance else '.update'
        form.save()
        form.instance.log_action(action, person=self.request.user, orga=True)
        self.qform.review = form.instance
        self.qform.save()
        if self.tags_form:
            self.tags_form.save()
        return super().form_valid(form)

    def post(self, request, *args, **kwargs):
        action = self.request.POST.get('review_submit') or 'save'
        if action == 'abstain':
            if not can_be_reviewed(self.request.user, self.submission):
                raise Http404()
            Review.objects.get_or_create(user=self.request.user, submission=self.submission)
            return redirect(self.get_success_url())
        if action == 'skip_for_now':
            key = f'{self.request.event.slug}_ignored_reviews'
            ignored_submissions = self.request.session.get(key) or []
            ignored_submissions.append(self.submission.pk)
            self.request.session[key] = ignored_submissions
            return redirect(self.get_success_url())
        return super().post(request, *args, **kwargs)

    def get_success_url(self) -> str:
        action = self.request.POST.get('review_submit')
        if action == 'save':
            return self.submission.orga_urls.reviews
            # save, skip_for_now, save_and_next

        key = f'{self.request.event.slug}_ignored_reviews'
        ignored_submissions = self.request.session.get(key) or []
        next_submission = get_missing_reviews(
            self.request.event,
            self.request.user,
            ignore=ignored_submissions,
        ).first()
        if not next_submission:
            ignored_submissions = [self.submission.pk] if action == 'skip_for_now' else []
            next_submission = get_missing_reviews(
                self.request.event,
                self.request.user,
                ignore=ignored_submissions,
            ).first()
        self.request.session[key] = ignored_submissions
        if next_submission:
            return next_submission.orga_urls.reviews
        messages.success(self.request, _('Nice, you have no proposals left to review!'))
        return self.request.event.orga_urls.reviews


class ReviewScoreUpdate(ReviewViewMixin, PermissionRequired, View):
    permission_required = 'base.review_submission'

    @transaction.atomic
    def post(self, request, *args, **kwargs):
        score_id = request.POST.get('score')
        category_id = request.POST.get('category')

        if not has_reviewer_access(request.user, self.submission) or not can_be_reviewed(request.user, self.submission):
            return JsonResponse({'ok': False, 'error': _('You cannot review this proposal.')}, status=403)

        if score_id:
            with scope(event=request.event):
                score = get_object_or_404(
                    ReviewScore,
                    pk=score_id,
                    category__in=self.submission.score_categories,
                    category__is_independent=False,
                )
        else:
            score = None
            if category_id:
                get_object_or_404(
                    self.submission.score_categories,
                    pk=category_id,
                    is_independent=False,
                )

        review = self.submission.reviews.filter(user=request.user).first()

        if score and not review:
            review = Review(submission=self.submission, user=request.user)
            review.save()

        if score:
            review.scores.remove(*review.scores.filter(category=score.category))
            review.scores.add(score)

        elif review:
            review.scores.remove(*review.scores.filter(category_id=category_id))

        if review:
            review.update_score()
            review.save(update_score=False)

        self.submission.__dict__.pop('median_score', None)
        self.submission.__dict__.pop('mean_score', None)

        aggregate_method = request.event.review_settings['aggregate_method']
        aggregate = self.submission.median_score if aggregate_method == 'median' else self.submission.mean_score
        missing_reviews = get_missing_reviews(request.event, request.user).count()
        return JsonResponse(
            {
                'ok': True,
                'score': review.display_score if review else None,
                **({'aggregate': aggregate} if can_view_reviews(request.user, self.submission) else {}),
                'reviews': self.submission.reviews.filter(scores__isnull=False).distinct().count(),
                'review_count': self.submission.reviews.count(),
                'missing_reviews': missing_reviews,
            }
        )


class ReviewSubmissionDelete(EventPermissionRequired, ReviewViewMixin, ActionConfirmMixin, TemplateView):
    template_name = 'orga/submission/review_delete.html'
    permission_required = 'base.delete_review'

    def get_permission_object(self):
        return self.object

    def action_object_name(self):
        return _('Your review')

    @property
    def action_back_url(self):
        return self.submission.orga_urls.reviews

    def post(self, request, *args, **kwargs):
        self.object.answers.all().delete()
        self.object.delete(log_kwargs={'person': self.request.user, 'orga': True})
        messages.success(request, _('The review has been deleted.'))
        return redirect(self.submission.orga_urls.reviews)


class RegenerateDecisionMails(EventPermissionRequired, ActionConfirmMixin, TemplateView):
    permission_required = 'base.accept_or_reject_submission'
    action_title = _('Regenerate decision emails')
    action_confirm_label = _('Regenerate decision emails')
    action_confirm_color = 'success'
    action_confirm_icon = 'envelope'
    action_object_name = ''

    def get_queryset(self):
        return (
            self.request.event.submissions.filter(
                state__in=[SubmissionStates.ACCEPTED, SubmissionStates.REJECTED],
                speakers__isnull=False,
            )
            .prefetch_related('speakers')
            .distinct()
        )

    @context
    @cached_property
    def count(self):
        return sum(len(proposal.speakers.all()) for proposal in self.get_queryset())

    def action_text(self):
        return _(
            'Do you really want to regenerate %(count)s acceptance and rejection emails? '
            'They will be placed in the outbox and not sent out directly.'
        ) % {'count': self.count}

    @property
    def action_back_url(self):
        return self.request.event.orga_urls.reviews

    def post(self, request, **kwargs):
        for submission in self.get_queryset():
            submission.send_state_mail()
        messages.success(
            request,
            _('{count} emails were generated and placed in the outbox.').format(count=self.count),
        )
        return redirect(self.request.event.orga_urls.reviews)


class ReviewAssignment(EventPermissionRequired, FormView):
    template_name = 'orga/review/assignment.html'
    permission_required = 'base.update_event'

    @cached_property
    def form_type(self):
        direction = self.request.GET.get('direction')
        if not direction or direction not in ('reviewer', 'submission'):
            return 'reviewer'
        return direction

    @context
    @cached_property
    def direction_form(self):
        return DirectionForm(self.request.GET)

    @context
    @cached_property
    def review_teams(self):
        """Teams that may review (dedicated reviewers or submission managers)."""
        return (
            self.request.event.teams.filter(Q(is_reviewer=True) | Q(can_change_submissions=True))
            .distinct()
            .order_by('name')
            .prefetch_related('members', 'limit_tracks')
        )

    @context
    @cached_property
    def review_team_rows(self):
        """Per-team rows for the assignment table (URLs, delete eligibility)."""
        org = self.request.event.organizer
        can_manage_teams = self.request.user.has_organizer_permission(
            org,
            'can_change_teams',
            request=self.request,
        )
        return_path = self.request.get_full_path()

        admin_team_ids = set(
            org.teams.filter(can_change_teams=True, members__isnull=False).values_list('pk', flat=True).distinct()
        )

        rows = []
        for team in self.review_teams:
            delete_confirm_url = None
            if can_manage_teams and not team.is_core_team and bool(admin_team_ids - {team.pk}):
                delete_confirm_url = (
                    reverse(
                        'eventyay_common:organizer.team.delete',
                        kwargs={'organizer': org.slug, 'team': team.pk},
                    )
                    + '?'
                    + urlencode({'next': return_path})
                )
            rows.append(
                {
                    'team': team,
                    'teams_tab_url': team.get_orga_teams_tab_url(next_url=return_path),
                    'can_manage_teams': can_manage_teams,
                    'delete_confirm_url': delete_confirm_url,
                }
            )
        return rows

    @context
    def tablist(self):
        return {
            'group': _('Assign reviewer teams'),
            'individual': _('Assign reviewers individually'),
        }

    def get_form(self):
        if self.form_type == 'submission':
            form_class = ReviewerForProposalForm
        else:
            form_class = ProposalForReviewerForm
        return form_class(
            self.request.POST if self.request.method == 'POST' else None,
            files=self.request.FILES if self.request.method == 'POST' else None,
            event=self.request.event,
            prefix=self.form_type,
        )

    def form_valid(self, form):
        form.save()
        messages.success(self.request, phrases.base.saved)
        return redirect(self.request.event.orga_urls.review_assignments)


class ReviewAssignmentImport(EventPermissionRequired, FormView):
    template_name = 'orga/review/assignment-import.html'
    permission_required = 'base.update_event'
    form_class = ReviewAssignImportForm

    def get_form_kwargs(self):
        result = super().get_form_kwargs()
        result['event'] = self.request.event
        return result

    @transaction.atomic
    def form_valid(self, form):
        form.save()
        messages.success(self.request, _('The reviewers were assigned successfully.'))
        return redirect(self.request.event.orga_urls.review_assignments)
