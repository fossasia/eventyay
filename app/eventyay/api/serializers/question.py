from django.db import transaction
from django.utils.translation import gettext_lazy as _
from rest_flex_fields.serializers import FlexFieldsSerializerMixin
from rest_framework import exceptions
from rest_framework.serializers import PrimaryKeyRelatedField, SlugRelatedField

from eventyay.api.mixins import PretalxSerializer
from eventyay.api.serializers.fields import UploadedFileField
from eventyay.api.versions import CURRENT_VERSIONS, register_serializer
from eventyay.base.models import User
from eventyay.base.models.question import (
    Answer,
    AnswerOption,
    TalkQuestion,
    TalkQuestionTarget,
    TalkQuestionVariant,
)
from eventyay.base.models.review import Review
from eventyay.base.models.submission import Submission
from eventyay.base.models.track import Track
from eventyay.base.models.type import SubmissionType
from eventyay.common.forms.other_choice import join_choice_answer_labels, validate_allow_other_setting
from eventyay.talk_rules.submission import questions_for_user


@register_serializer(versions=CURRENT_VERSIONS)
class AnswerOptionSerializer(FlexFieldsSerializerMixin, PretalxSerializer):
    question = PrimaryKeyRelatedField(read_only=True)

    class Meta:
        model = AnswerOption
        fields = ("id", "question", "answer", "position")
        expandable_fields = {
            "question": (
                "eventyay.api.serializers.question.QuestionSerializer",
                {"read_only": True, "omit": ["options"]},
            )
        }


# This serializer exists mostly for documentation purposes, as otherwise
# drf_spectacular will not pick up that questions can be set on create,
# but not changed on update. And if we have a separate serializer already,
# we might as well use it to isolate the create action fully.
@register_serializer(versions=CURRENT_VERSIONS)
class AnswerOptionCreateSerializer(AnswerOptionSerializer):
    question = PrimaryKeyRelatedField(read_only=False, queryset=TalkQuestion.objects.none())

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        request = kwargs.get("context", {}).get("request")
        if request and hasattr(request, "event"):
            self.fields["question"].queryset = request.event.questions(
                manager="all_objects"
            ).filter(
                variant__in=[
                    TalkQuestionVariant.CHOICES,
                    TalkQuestionVariant.MULTIPLE,
                    TalkQuestionVariant.SELECT,
                ]
            )
        else:
            self.fields["question"].queryset = TalkQuestion.objects.none()

    class Meta(AnswerOptionSerializer.Meta):
        expandable_fields = None


@register_serializer(versions=CURRENT_VERSIONS)
class QuestionSerializer(FlexFieldsSerializerMixin, PretalxSerializer):
    class Meta:
        model = TalkQuestion
        fields = (
            "id",
            "question",
            "help_text",
            "default_answer",
            "variant",
            "target",
            "deadline",
            "freeze_after",
            "question_required",
            "position",
            "tracks",
            "submission_types",
            "options",
            "min_length",
            "max_length",
            "min_number",
            "max_number",
            "min_date",
            "max_date",
            "min_datetime",
            "max_datetime",
            "is_public",
            "allow_other",
            "other_label",
        )
        expandable_fields = {
            "options": (
                "eventyay.api.serializers.question.AnswerOptionSerializer",
                {
                    "many": True,
                    "read_only": True,
                    "fields": ("id", "answer", "position"),
                },
            ),
            "tracks": (
                "eventyay.api.serializers.submission.TrackSerializer",
                {"many": True, "read_only": True},
            ),
            "submission_types": (
                "eventyay.api.serializers.submission.SubmissionTypeSerializer",
                {"many": True, "read_only": True},
            ),
        }


# Just for documentation purposes, as the docs will otherwise pick up the reduced
# fields also for the primary AnswerOptionSerializer, for some unholy reason.
class NestedAnswerOptionSerializer(AnswerOptionSerializer):
    pass


@register_serializer(versions=CURRENT_VERSIONS)
class QuestionOrgaSerializer(QuestionSerializer):
    options = NestedAnswerOptionSerializer(
        many=True, required=False, fields=("id", "answer", "position")
    )

    class Meta(QuestionSerializer.Meta):
        fields = QuestionSerializer.Meta.fields + (
            "active",
            "contains_personal_data",
            "is_visible_to_reviewers",
        )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        request = kwargs.get("context", {}).get("request")
        if request and hasattr(request, "event"):
            self.fields["tracks"].queryset = request.event.tracks.all()
            self.fields["submission_types"].queryset = (
                request.event.submission_types.all()
            )
        else:
            self.fields["tracks"].queryset = Track.objects.none()
            self.fields["submission_types"].queryset = SubmissionType.objects.none()

    def create(self, validated_data):
        options_data = validated_data.pop("options", None)
        validated_data["event"] = getattr(self.context.get("request"), "event", None)
        question = super().create(validated_data)
        if options_data:
            self._handle_options(question, options_data)
        return question

    def update(self, instance, validated_data):
        options_data = validated_data.pop("options", None)
        question = super().update(instance, validated_data)
        if options_data is not None:
            self._handle_options(question, options_data)
        return question

    def validate(self, data):
        data = super().validate(data)
        allow_other = data.get("allow_other", getattr(self.instance, "allow_other", False))
        variant = data.get("variant", getattr(self.instance, "variant", None))
        allow_other_error = validate_allow_other_setting(
            allow_other=allow_other,
            choice_kind=variant,
            supported_kinds=TalkQuestion.OTHER_OPTION_TYPES,
        )
        if allow_other_error:
            raise exceptions.ValidationError({"allow_other": allow_other_error})
        return data

    def _handle_options(self, question, options_data):
        # Replace existing options
        with transaction.atomic():
            question.options.all().delete()
            for option_data in options_data:
                AnswerOption.objects.create(question=question, **option_data)


@register_serializer(versions=CURRENT_VERSIONS)
class AnswerSerializer(FlexFieldsSerializerMixin, PretalxSerializer):
    question = PrimaryKeyRelatedField(read_only=True)
    submission = SlugRelatedField(
        slug_field="code",
        read_only=True,
        required=False,
    )
    person = SlugRelatedField(
        slug_field="code",
        read_only=True,
        required=False,
    )
    review = PrimaryKeyRelatedField(read_only=True, required=False)
    answer_file = UploadedFileField(required=False)

    def to_representation(self, instance):
        data = super().to_representation(instance)
        if not data.get("other_answer"):
            data.pop("other_answer", None)
        return data

    def validate(self, data):
        question = self.get_with_fallback(data, "question")
        replaces_options = "options" in data
        other_answer = (
            data.get("other_answer", "") if replaces_options else self.get_with_fallback(data, "other_answer") or ""
        )

        if data.get("other_answer") and (
            not question or not question.allow_other or question.variant not in TalkQuestion.OTHER_OPTION_TYPES
        ):
            raise exceptions.ValidationError({"other_answer": _("This question does not accept a custom answer.")})

        if question and question.variant in (
            TalkQuestionVariant.CHOICES,
            TalkQuestionVariant.MULTIPLE,
            TalkQuestionVariant.SELECT,
        ):
            # For write requests that explicitly set `answer`, `options` must also
            # be present — otherwise the text field and M2M relation would diverge.
            # For partial PATCH requests that touch neither field (e.g. updating
            # only `person` or `submission`), fall back to the existing instance
            # options so no DB inconsistency is introduced.
            if not replaces_options and "answer" in data and "other_answer" not in data:
                raise exceptions.ValidationError(
                    {
                        "options": "This field is required for choice, select, or multiple-choice questions."
                    }
                )
            replaces_radio_with_other = bool(data.get("other_answer")) and question.variant == TalkQuestionVariant.CHOICES
            if replaces_options:
                options = data["options"]
            elif replaces_radio_with_other:
                options = []
            else:
                options = list(self.instance.options.all()) if self.instance else []
            if not options and not other_answer:
                raise exceptions.ValidationError(
                    {
                        "options": "This field is required for choice, select, or multiple-choice questions."
                    }
                )
            for option in options:
                if option.question != question:
                    raise exceptions.ValidationError(
                        {
                            "options": f"Option {option.pk} does not belong to question {question.pk}."
                        }
                    )
            if (
                question.variant in (TalkQuestionVariant.SELECT, TalkQuestionVariant.CHOICES)
                and len(options) + bool(other_answer) > 1
            ):
                raise exceptions.ValidationError(
                    {"options": "Only one option may be selected for this question type."}
                )
            # Synchronize answer text to match options for consistency.
            # The Answer model stores both a human-readable text field and a
            # structured M2M relation; keeping them in sync is intentional.
            data["answer"] = join_choice_answer_labels(
                [str(option.answer) for option in options],
                other_answer,
            )
            data["other_answer"] = other_answer
            if not self.instance or replaces_options or replaces_radio_with_other:
                data["options"] = options
        elif question:
            if not self.instance and "answer" not in data:
                raise exceptions.ValidationError({"answer": _("This field is required.")})
            if "options" in data:
                raise exceptions.ValidationError(
                    {"options": "This question type does not accept answer options."}
                )
            if "answer" in data or "answer_file" in data:
                data["other_answer"] = ""

        target = question.target if question else None
        if target:
            submission = self.get_with_fallback(data, "submission")
            review = self.get_with_fallback(data, "review")
            person = self.get_with_fallback(data, "person")
            if target == TalkQuestionTarget.SUBMISSION and not submission:
                raise exceptions.ValidationError(
                    {"submission": "This field is required for submission questions."}
                )
            if target == TalkQuestionTarget.REVIEWER and not review:
                raise exceptions.ValidationError(
                    {"review": "This field is required for reviewer questions."}
                )
            if target == TalkQuestionTarget.SPEAKER and not person:
                raise exceptions.ValidationError(
                    {"person": "This field is required for speaker questions."}
                )

            # Only allow the field matching the question target
            if target == TalkQuestionTarget.SUBMISSION and review:
                raise exceptions.ValidationError(
                    {"review": "Cannot set review for submission question."}
                )
            if target == TalkQuestionTarget.REVIEWER and submission:
                raise exceptions.ValidationError(
                    {"submission": "Cannot set submission for reviewer question."}
                )
            if target == TalkQuestionTarget.SPEAKER and submission:
                raise exceptions.ValidationError(
                    {"submission": "Cannot set submission for speaker question."}
                )

        return data

    class Meta:
        model = Answer
        fields = (
            "id",
            "question",
            "answer",
            "other_answer",
            "answer_file",
            "submission",
            "review",
            "person",
            "options",
        )
        extra_kwargs = {"options": {"allow_empty": True}}
        expandable_fields = {
            "question": (
                "eventyay.api.serializers.question.QuestionSerializer",
                {"read_only": True, "omit": ("options",)},
            ),
            "options": (
                "eventyay.api.serializers.question.AnswerOptionSerializer",
                {"many": True, "read_only": True, "omit": ("question",)},
            ),
            "person": (
                "eventyay.api.serializers.speaker.SpeakerSerializer",
                {"read_only": True, "omit": ("answers",), "source": "speaker_profile"},
            ),
            # submissions and reviews are currently not expandable due to permissions
            # concerns: We’d have to make sure that users with access to e.g. some
            # submission answers and some review answers would only see the ones from
            # their assigned tracks or submissions.
        }


@register_serializer(versions=CURRENT_VERSIONS)
class AnswerCreateSerializer(AnswerSerializer):
    question = PrimaryKeyRelatedField(queryset=TalkQuestion.objects.none())
    submission = SlugRelatedField(
        queryset=Submission.objects.none(),
        slug_field="code",
        required=False,
        allow_null=True,
    )
    person = SlugRelatedField(
        queryset=User.objects.none(),
        slug_field="code",
        required=False,
        allow_null=True,
    )
    review = PrimaryKeyRelatedField(
        queryset=Review.objects.none(),
        required=False,
        allow_null=True,
    )
    options = PrimaryKeyRelatedField(
        queryset=AnswerOption.objects.none(),
        required=False,
        many=True,
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        request = self.context.get("request")
        if not request or not getattr(request, "event", None):
            return
        event_questions = questions_for_user(request, request.event, request.user)
        self.fields["question"].queryset = event_questions
        self.fields["submission"].queryset = request.event.submissions.all()
        self.fields["person"].queryset = User.objects.filter(
            submissions__event=request.event
        )
        self.fields["review"].queryset = request.event.reviews.all()
        self.fields["options"].child_relation.queryset = AnswerOption.objects.filter(
            question__in=event_questions
        )

    class Meta(AnswerSerializer.Meta):
        expandable_fields = None
        extra_kwargs = {"answer": {"required": False}}
