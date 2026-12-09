from datetime import timedelta

import pytest
from django.utils.timezone import now
from django_scopes import scope

from eventyay.api.serializers.order import AnswerSerializer as TicketAnswerSerializer
from eventyay.api.serializers.question import AnswerSerializer as TalkAnswerSerializer
from eventyay.base.forms.questions import BaseQuestionsForm
from eventyay.base.models import (
    CartPosition,
    Product,
    Question,
    Submission,
    TalkQuestion,
    TalkQuestionRequired,
    TalkQuestionVariant,
)
from eventyay.base.views.mixins import BaseQuestionsViewMixin
from eventyay.common.utils.language import get_current_event_language, set_current_event_language
from eventyay.submission.forms.question import TalkQuestionsForm


@pytest.mark.django_db
def test_ticket_radio_other_saves_and_can_be_replaced(event):
    with scope(organizer=event.organizer, event=event):
        product = Product.objects.create(event=event, name='Workshop', default_price=10, admission=False)
        question = Question.objects.create(
            event=event, question='Meal', type=Question.TYPE_CHOICE, required=True, allow_other=True
        )
        question.products.add(product)
        option = question.options.create(answer='Vegetarian')
        position = CartPosition.objects.create(
            event=event, product=product, price=10, cart_id='workshop-cart', expires=now() + timedelta(hours=1)
        )
        product.questions_to_ask = [question]
        position.answerlist = []
        name = f'question_{question.pk}'
        kwargs = {'event': event, 'cartpos': position}
        field = BaseQuestionsForm(**kwargs).fields[name]
        invalid_form = BaseQuestionsForm(data={name: field.marker, f'{name}_other': '   '}, **kwargs)
        assert name in invalid_form.errors

        form = BaseQuestionsForm(data={name: field.marker, f'{name}_other': '  Jain  '}, **kwargs)
        form.pos = position
        view = BaseQuestionsViewMixin()
        view.forms = [form]
        assert view.save(), form.errors
        answer = position.answers.get()
        assert answer.other_answer == 'Jain'
        assert answer.answer == 'Jain'
        assert not answer.options.exists()
        assert TicketAnswerSerializer(answer).data['other_answer'] == 'Jain'
        position.answerlist = [answer]
        assert BaseQuestionsForm(**kwargs)[name].value() == [field.marker, 'Jain']

        question.allow_other = False
        question.save()
        form = BaseQuestionsForm(data={name: option.identifier}, **kwargs)
        form.pos = position
        view.forms = [form]
        assert view.save(), form.errors
        answer.refresh_from_db()
        assert answer.other_answer == ''
        assert list(answer.options.all()) == [option]
        assert 'other_answer' not in TicketAnswerSerializer(answer).data


@pytest.mark.django_db
def test_talk_checkbox_other_saves_with_a_predefined_choice(event):
    with scope(event=event, organizer=event.organizer):
        talk = Submission.objects.create(event=event, title='Workshop', submission_type=event.submission_types.first())
        question = TalkQuestion.all_objects.create(
            event=event,
            question='Equipment',
            variant=TalkQuestionVariant.MULTIPLE,
            question_required=TalkQuestionRequired.REQUIRED,
            allow_other=True,
            other_label={'en': 'Other', 'de': 'Sonstiges'},
        )
        option = question.options.create(answer='Projector')
        name = f'question_{question.pk}'
        kwargs = {'event': event, 'submission': talk}
        previous_language = get_current_event_language()
        set_current_event_language('de')
        try:
            field = TalkQuestionsForm(**kwargs)[name]
            assert 'Sonstiges' in str(field)
        finally:
            set_current_event_language(previous_language)
        marker = field.field.marker
        form = TalkQuestionsForm(data={name: [str(option.pk), marker], f'{name}_other': 'HDMI adapter'}, **kwargs)
        assert form.is_valid(), form.errors
        form.save()
        answer = talk.answers.get()
        assert list(answer.options.all()) == [option]
        assert answer.answer_string == 'Projector, HDMI adapter'
        assert TalkAnswerSerializer(answer).data['other_answer'] == 'HDMI adapter'
        assert TalkQuestionsForm(**kwargs)[name].value() == [[option.pk, marker], 'HDMI adapter']
