from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from contextlib import suppress

from django import forms
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils.functional import cached_property
from django.utils.translation import gettext_lazy as _
from django.utils.translation import ngettext as _n
from django_scopes import scope
from django_scopes.forms import SafeModelMultipleChoiceField

from eventyay.base.models import Review, Submission, SubmissionStates, TalkQuestion, User
from eventyay.common.forms.mixins import ReadOnlyFlag
from eventyay.common.forms.renderers import InlineFormRenderer, TabularFormRenderer
from eventyay.common.forms.widgets import EnhancedSelectMultiple, RichTextWidget, normalize_rich_text
from eventyay.common.text.phrases import phrases
from eventyay.orga.forms.export import ExportForm


def normalize_review_text(value: str | None) -> str:
    normalized = normalize_rich_text(value)
    if not normalized or not isinstance(normalized, str):
        return ''
    return normalized.replace('\r\n', '\n').replace('\r', '\n').strip()


def review_text_digest(value: str | None) -> str:
    return hashlib.sha256(normalize_review_text(value).encode('utf-8')).hexdigest()


def normalize_score_value(value: object) -> str:
    if value in (None, ''):
        return ''
    return str(value)


def parse_bulk_review_initial_state(raw: str) -> dict[str, dict[str, str]]:
    parsed = json.loads(raw)
    if not isinstance(parsed, dict):
        raise ValueError('Bulk review initial state must be an object.')
    validated: dict[str, dict[str, str]] = {}
    for code, fields in parsed.items():
        if not isinstance(code, str) or not isinstance(fields, dict):
            raise ValueError('Bulk review initial state row must be an object.')
        row: dict[str, str] = {}
        for field_name, value in fields.items():
            if not isinstance(field_name, str) or not isinstance(value, str):
                raise ValueError('Bulk review initial state field must be a string.')
            row[field_name] = value
        validated[code] = row
    return validated


class TagsForm(ReadOnlyFlag, forms.ModelForm):
    def __init__(self, event, **kwargs):
        self.event = event
        super().__init__(**kwargs)
        if not self.event.tags.all().exists():
            self.fields.pop('tags')
        else:
            self.fields['tags'].queryset = self.event.tags.all()
            self.fields['tags'].required = False

    class Meta:
        model = Submission
        fields = [
            'tags',
        ]
        widgets = {
            'tags': EnhancedSelectMultiple(color_field='color'),
        }
        field_classes = {
            'tags': SafeModelMultipleChoiceField,
        }


class ReviewForm(ReadOnlyFlag, forms.ModelForm):
    def __init__(
        self,
        event,
        user,
        *args,
        instance=None,
        categories=None,
        submission=None,
        allow_empty=False,
        default_renderer=None,
        initial_snapshot: dict[str, str] | None = None,
        **kwargs,
    ):
        self.event = event
        self.user = user
        self.categories = categories
        self.submission = submission
        self.allow_empty = allow_empty
        self.default_renderer = default_renderer or self.default_renderer
        self.initial_snapshot = initial_snapshot

        super().__init__(*args, instance=instance, **kwargs)

        # We validate existing score/text server-side to allow form-submit to skip/abstain
        self.fields['text'].required = False
        if self.event.review_settings['text_mandatory']:
            self.fields['text'].widget.attrs['class'] = 'hide-optional'

        self.scores = (
            {score.category: score.id for score in self.instance.scores.all().select_related('category')}
            if self.instance.id
            else {}
        )
        for category in categories:
            self.fields[f'score_{category.id}'] = self.build_score_field(
                category,
                read_only=kwargs.get('read_only', False),
                initial=self.scores.get(category),
                hide_optional=self.event.review_settings['score_mandatory'],
            )
        self.fields['text'].widget.attrs['rows'] = 2

    def build_score_field(self, category, read_only=False, initial=None, hide_optional=False):
        choices = [(None, _('No score'))] if (not category.required or self.allow_empty) else []
        for score in category.scores.all():
            choices.append(
                (
                    score.id,
                    score.format(self.event.review_settings.get('score_format', 'words_numbers')),
                )
            )

        field = forms.ChoiceField(
            choices=choices,
            required=False,
            widget=forms.RadioSelect,
            disabled=read_only,
            initial=initial,
            label=category.name,
        )
        field.widget.attrs['autocomplete'] = 'off'
        if hide_optional:
            field.widget.attrs['class'] = 'hide-optional'
        return field

    def get_score_fields(self):
        for category in self.categories:
            yield self[f'score_{category.id}']

    def get_score_field(self, category):
        with suppress(KeyError):
            return self[f'score_{category.id}']

    def clean(self):
        # We have to run all validation in the clean method rather than in the
        # clean_* methods, because we want to allow completely empty forms if
        # allow_empty is True, but we still need to validate **all** fields if
        # the form is not empty.

        cleaned_data = super().clean()

        # Early exit if the form is completely empty
        missing_data = [key for key, value in cleaned_data.items() if not value]
        if len(missing_data) == len(self.fields) and self.allow_empty:
            return cleaned_data

        # This validation would normally run in the clean_text method
        if not cleaned_data.get('text') and self.event.review_settings['text_mandatory'] and not self.allow_empty:
            self.add_error('text', _('Please provide a review text!'))

        # This validation would normally run in the clean_score_category_{pk} method
        for category in self.categories:
            score = cleaned_data.get(f'score_{category.id}')
            if score in ('', None) and category.required and not self.allow_empty:
                self.add_error(f'score_{category.id}', _('Please provide a review score!'))
        return cleaned_data

    def snapshot_initial_state(self) -> dict[str, str]:
        snapshot = {'text': review_text_digest(self.initial.get('text'))}
        for category in self.categories:
            snapshot[f'score_{category.id}'] = normalize_score_value(self.scores.get(category))
        return snapshot

    @cached_property
    def changed_data(self):
        if self.initial_snapshot is None:
            return super().changed_data
        if not self.is_bound:
            return []
        changed = []
        if 'text' in self.initial_snapshot and 'text' in self.fields:
            raw_text = self.fields['text'].widget.value_from_datadict(
                self.data, self.files, self.add_prefix('text')
            )
            if review_text_digest(raw_text) != self.initial_snapshot['text']:
                changed.append('text')
        for category in self.categories:
            field_name = f'score_{category.id}'
            if field_name not in self.initial_snapshot or field_name not in self.fields:
                continue
            raw_score = self.fields[field_name].widget.value_from_datadict(
                self.data, self.files, self.add_prefix(field_name)
            )
            if normalize_score_value(raw_score) != self.initial_snapshot[field_name]:
                changed.append(field_name)
        return changed

    def save_changed_fields(self) -> Review | None:
        changed = set(self.changed_data)
        changed_categories = [
            category for category in self.categories if f'score_{category.id}' in changed
        ]
        text_changed = 'text' in changed
        if not text_changed and not changed_categories:
            return None

        has_new_score = any(self.cleaned_data.get(f'score_{category.id}') for category in changed_categories)
        with scope(event=self.event), transaction.atomic():
            instance = (
                Review.objects.select_for_update()
                .filter(submission=self.submission, user=self.user)
                .first()
            )
            created = False
            if instance is None:
                if not text_changed and not has_new_score:
                    return None
                instance = Review(
                    submission=self.submission,
                    user=self.user,
                    text=self.cleaned_data.get('text') if text_changed else '',
                )
                try:
                    with transaction.atomic():
                        instance.save(update_score=False)
                        created = True
                except IntegrityError:
                    instance = Review.objects.select_for_update().get(
                        submission=self.submission,
                        user=self.user,
                    )
                    if text_changed:
                        instance.text = self.cleaned_data.get('text')
            elif text_changed:
                instance.text = self.cleaned_data.get('text')

            if changed_categories:
                for category in changed_categories:
                    score_id = self.cleaned_data.get(f'score_{category.id}')
                    existing = instance.scores.filter(category=category)
                    if score_id:
                        score_pk = int(score_id)
                        instance.scores.remove(*existing.exclude(pk=score_pk))
                        instance.scores.add(score_pk)
                    else:
                        instance.scores.remove(*existing)
                instance.update_score()

            update_fields = []
            if text_changed and not created:
                update_fields.append('text')
            if changed_categories:
                update_fields.append('score')
            if update_fields:
                update_fields.append('updated')
                instance.save(update_score=False, update_fields=update_fields)
            self.instance = instance
            return instance

    def save(self, *args, **kwargs):
        commit = kwargs.get('commit', True)
        if commit and self.initial_snapshot is not None:
            return self.save_changed_fields()

        self.instance.submission = self.submission
        self.instance.user = self.user
        instance = super().save(*args, **kwargs)
        current_scores = []
        for category in self.categories:
            score_id = self.cleaned_data.get(f'score_{category.id}')
            if score_id:
                current_scores.append(score_id)
        instance.scores.set(current_scores)
        instance.save()
        return instance

    class Meta:
        model = Review
        fields = ('text',)
        widgets = {
            'text': RichTextWidget,
        }


class DirectionForm(forms.Form):
    default_renderer = InlineFormRenderer

    direction = forms.ChoiceField(
        choices=(
            ('reviewer', _('Assign proposals to reviewers')),
            ('submission', _('Assign reviewers to proposals')),
        ),
        required=False,
    )


class ReviewAssignmentForm(forms.Form):
    def __init__(self, *args, event=None, **kwargs):
        self.event = event
        review_teams = self.event.teams.filter(Q(is_reviewer=True) | Q(can_change_submissions=True)).distinct()
        self.reviewers = (
            User.objects.filter(teams__in=review_teams).order_by('fullname').distinct()
        ).prefetch_related('assigned_reviews', 'teams', 'teams__limit_tracks')
        self.submissions = (
            self.event.submissions.order_by('title').select_related('track').prefetch_related('assigned_reviewers')
        )
        self.reviewers_by_track = defaultdict(set)
        for team in review_teams.prefetch_related('members', 'limit_tracks'):
            if team.limit_tracks.exists():
                for track in team.limit_tracks.all():
                    self.reviewers_by_track[track].update(team.members.all())
            else:
                self.reviewers_by_track[None].update(team.members.all())
        super().__init__(*args, **kwargs)


class ReviewerForProposalForm(ReviewAssignmentForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._review_choices_by_track = {}
        for submission in self.submissions:
            self.fields[submission.code] = forms.MultipleChoiceField(
                choices=self.get_review_choices_by_track(submission.track),
                widget=EnhancedSelectMultiple,
                initial=list(submission.assigned_reviewers.values_list('id', flat=True)),
                label=submission.title,
                required=False,
            )

    def get_review_choices_by_track(self, track):
        """cache() may leak memory, so we use a manual cache here"""
        if track in self._review_choices_by_track:
            return self._review_choices_by_track[track]
        reviewers = list(self.reviewers_by_track[track] | self.reviewers_by_track[None])
        result = [
            (reviewer.id, reviewer.fullname) for reviewer in sorted(reviewers, key=lambda x: (x.fullname or '').lower())
        ]
        self._review_choices_by_track[track] = result
        return result

    def save(self, *args, **kwargs):
        for submission in self.submissions:
            submission.assigned_reviewers.set(self.cleaned_data[submission.code])


class ProposalForReviewerForm(ReviewAssignmentForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.submissions_by_track = defaultdict(set)
        for submission in self.submissions:
            self.submissions_by_track[submission.track_id].add((submission.id, submission.title))
        self._submission_choices_by_track = {}
        self.all_submission_choices = sorted(
            [(submission.id, submission.title) for submission in self.submissions],
            key=lambda s: (s[1] or '').lower(),
        )
        for reviewer in self.reviewers:
            track_limit = []
            if reviewer not in self.reviewers_by_track[None]:
                for track, reviewers in self.reviewers_by_track.items():
                    if reviewer in reviewers:
                        track_limit.append(track.id)
            self.fields[reviewer.code] = forms.MultipleChoiceField(
                choices=self.get_submission_choices_by_tracks(track_limit),
                widget=EnhancedSelectMultiple,
                initial=list(reviewer.assigned_reviews.values_list('id', flat=True)),
                label=reviewer.fullname,
                required=False,
            )

    def get_submission_choices_by_tracks(self, track_limit):
        if not track_limit:
            return self.all_submission_choices
        cache_key = ','.join(str(t) for t in sorted(track_limit))
        if result := self._submission_choices_by_track.get(cache_key):
            return result
        submissions = set()
        for track in track_limit:
            submissions.update(self.submissions_by_track[track])
        return sorted(list(submissions), key=lambda submission: (submission[1] or '').lower())

    def save(self, *args, **kwargs):
        for reviewer in self.reviewers:
            reviewer.assigned_reviews.set(self.cleaned_data[reviewer.code])


class ReviewExportForm(ExportForm):
    rich_text_fields = ('text',)
    data_delimiter = None
    target = forms.ChoiceField(
        required=True,
        label=_n('Proposal', 'Proposals', 1),
        choices=(
            ('all', phrases.base.all_choices),
            ('accepted', SubmissionStates.display_values[SubmissionStates.ACCEPTED]),
            ('confirmed', SubmissionStates.display_values[SubmissionStates.CONFIRMED]),
            ('rejected', SubmissionStates.display_values[SubmissionStates.REJECTED]),
        ),
        widget=forms.RadioSelect,
        initial='all',
    )
    submission_id = forms.BooleanField(
        required=False,
        label=_('Proposal ID'),
        help_text=phrases.orga.proposal_id_help_text,
    )
    submission_title = forms.BooleanField(
        required=False,
        label=Submission._meta.get_field('title').verbose_name,
    )
    user_name = forms.BooleanField(
        required=False,
        label=_('Reviewer name'),
    )
    user_email = forms.BooleanField(
        required=False,
        label=_('Reviewer email'),
    )

    class Meta:
        model = Review
        model_fields = ['score', 'text', 'created', 'updated']

    def __init__(self, *args, user: User | None = None, **kwargs):
        self.user = user
        super().__init__(*args, **kwargs)
        self.fields['text'].label = phrases.base.text_body
        self._build_score_fields()

    @cached_property
    def questions(self):
        return TalkQuestion.all_objects.filter(
            target='reviewer',
            active=True,
            event=self.event,
        ).prefetch_related('answers', 'answers__review', 'options')

    @cached_property
    def score_categories(self):
        sc = self.event.score_categories.filter(active=True)
        if len(sc) == 1:
            return []
        return sc

    @cached_property
    def score_field_names(self):
        return [f'score_{sc.pk}' for sc in self.score_categories]

    @cached_property
    def filename(self):
        return f'{self.event.slug}_reviews'

    @cached_property
    def export_field_names(self):
        return (
            [
                'score',
                'text',
            ]
            + self.score_field_names
            + [
                'submission_id',
                'submission_title',
                'created',
                'updated',
                'user_name',
                'user_email',
            ]
        )

    def _build_score_fields(self):
        for score_category in self.score_categories:
            self.fields[f'score_{score_category.pk}'] = forms.BooleanField(
                required=False,
                label=str(_('Score in “{score_category}”')).format(score_category=score_category.name),
            )

    def get_object_attribute(self, obj, attribute: str):
        if attribute in self.score_field_names:
            category_id = int(attribute.removeprefix('score_'))
            # Uses the prefetched scores, so this costs no extra query per review
            return next((score.value for score in obj.scores.all() if score.category_id == category_id), None)
        return super().get_object_attribute(obj, attribute)

    def get_queryset(self):
        target = self.cleaned_data.get('target')
        queryset = Review.objects.filter(submission__event=self.event)
        if target != 'all':
            queryset = queryset.filter(submission__in=self.event.submissions.filter(state=target)).distinct()
        from eventyay.talk_rules.submission import submissions_for_user

        queryset = queryset.filter(submission__in=submissions_for_user(self.event, self.user))
        queryset = queryset.exclude(submission__speakers__in=[self.user]).distinct()
        return queryset.select_related('submission', 'user').prefetch_related('answers', 'answers__question', 'scores')

    def _get_submission_id_value(self, obj):
        return obj.submission.code

    def _get_submission_title_value(self, obj):
        return obj.submission.title

    def _get_user_name_value(self, obj):
        return obj.user.fullname

    def _get_user_email_value(self, obj):
        return obj.user.email

    def get_answer(self, question, obj):
        return question.answers.filter(review=obj).first()


class ReviewAssignImportForm(DirectionForm):
    default_renderer = TabularFormRenderer

    import_file = forms.FileField(label=_('File'))
    replace_assignments = forms.ChoiceField(
        label=_('Replace current assignments'),
        choices=(
            (0, _('Keep current assignments')),
            (1, _('Replace current assignments')),
        ),
        help_text=_(
            'Select to remove all current assignments and replace them with the import. Otherwise, the import will be an addition to the current assignments.'
        ),
        widget=forms.RadioSelect,
        initial=False,
    )

    JSON_ERROR_MESSAGE = _('Cannot parse JSON file.')

    def __init__(self, event, **kwargs):
        self.event = event
        self._user_cache = {}
        self._submissions_cache = {}
        super().__init__(**kwargs)
        self.fields['direction'].required = True

    def _get_user(self, text):
        if text in self._user_cache:
            return self._user_cache[text]
        try:
            user = self.event.reviewers.get(Q(email__iexact=text) | Q(code=text))
            self._user_cache[text] = user
            return user
        except Exception:
            raise forms.ValidationError(str(_('Unknown user: {}')).format(text))

    def _get_submission(self, text):
        if not self._submissions_cache:
            self._submissions_cache = {sub.code: sub for sub in self.event.submissions.all()}
        try:
            return self._submissions_cache[text.strip().upper()]
        except Exception:
            raise forms.ValidationError(str(_('Unknown proposal: {}')).format(text))

    def clean_import_file(self):
        uploaded_file = self.cleaned_data['import_file']
        try:
            data = json.load(uploaded_file)
        except Exception:
            raise forms.ValidationError(self.JSON_ERROR_MESSAGE)
        return data

    def clean(self):
        super().clean()
        uploaded_data = self.cleaned_data.get('import_file')
        direction = self.cleaned_data.get('direction')
        if not uploaded_data:
            raise forms.ValidationError(self.JSON_ERROR_MESSAGE)
        if direction == 'reviewer':
            # keys should be users, values should be lists of proposals
            new_uploaded_data = {
                self._get_user(key): [self._get_submission(val) for val in value]
                for key, value in uploaded_data.items()
            }
        else:
            # keys should be proposals, values should be lists of users
            new_uploaded_data = {
                self._get_submission(key): [self._get_user(val) for val in value]
                for key, value in uploaded_data.items()
            }

        self.cleaned_data['import_file'] = new_uploaded_data
        return self.cleaned_data

    def save(self):
        direction = self.cleaned_data.get('direction')
        replace_assignments = self.cleaned_data.get('replace_assignments')
        uploaded_data = self.cleaned_data.get('import_file')

        if replace_assignments in (1, '1'):
            # There's no .update() for m2m fields
            # We'll just assume that there are less reviewers than proposals, typically,
            # so this should result in less queries
            for user in self.event.reviewers:
                user.assigned_reviews.set([])

        if direction == 'reviewer':
            # keys should be users, values should be lists of proposals
            for user, proposals in uploaded_data.items():
                user.assigned_reviews.add(*proposals)
        else:
            for proposal, users in uploaded_data.items():
                proposal.assigned_reviewers.add(*users)
