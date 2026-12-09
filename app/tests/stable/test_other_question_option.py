import csv
import io
from datetime import timedelta
from types import SimpleNamespace

import pytest
from bs4 import BeautifulSoup
from django.contrib.sessions.backends.db import SessionStore
from django.utils.timezone import now
from django_scopes import scope
from rest_framework.request import Request

from eventyay.api.serializers.order import AnswerSerializer as TicketAnswerSerializer
from eventyay.api.serializers.question import AnswerCreateSerializer as TalkAnswerCreateSerializer
from eventyay.api.serializers.question import AnswerSerializer as TalkAnswerSerializer
from eventyay.api.views.question import AnswerViewSet
from eventyay.base.exporters.orderlist import OrderListExporter
from eventyay.base.forms.questions import BaseQuestionsForm
from eventyay.base.models import (
    CartPosition,
    Order,
    OrderPosition,
    Product,
    Question,
    Submission,
    TalkQuestion,
    TalkQuestionRequired,
    TalkQuestionVariant,
)
from eventyay.base.views.mixins import BaseQuestionsViewMixin
from eventyay.common.utils.language import get_current_event_language, set_current_event_language
from eventyay.submission.exporters import SpeakerQuestionData, SubmissionQuestionData
from eventyay.submission.forms.question import TalkQuestionsForm


@pytest.mark.django_db
def test_ticket_radio_other_saves_and_can_be_replaced(event):
    with scope(organizer=event.organizer, event=event):
        product = Product.objects.create(event=event, name='Workshop', default_price=10, admission=False)
        question = Question.objects.create(
            event=event, question='Meal', type=Question.TYPE_CHOICE, required=True, allow_other=True
        )
        question.products.add(product)
        option = question.options.create(identifier='__other__', answer='Vegetarian')
        position = CartPosition.objects.create(
            event=event, product=product, price=10, cart_id='workshop-cart', expires=now() + timedelta(hours=1)
        )
        product.questions_to_ask = [question]
        position.answerlist = []
        name = f'question_{question.pk}'
        kwargs = {'event': event, 'cartpos': position}
        initial = BaseQuestionsForm(**kwargs)
        field = initial.fields[name]
        assert field.marker != option.identifier
        widget = BeautifulSoup(str(initial[name]), 'html.parser')
        assert widget.find('input', attrs={'name': name, 'value': field.marker})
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
        assert BaseQuestionsForm(**kwargs)[name].value() == (field.marker, 'Jain')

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
def test_talk_checkbox_other_survives_wizard_storage(event, rf, user):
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
        request = rf.post('/')
        request.event = event
        request.user = user
        request.session = SessionStore()
        request.resolver_match = SimpleNamespace(kwargs={'tmpid': 'other-choice', 'step': 'info'})
        info_step = event.cfp_flow.steps_dict['info']
        info_step.request = request
        info_step.set_data({
            'title': 'Workshop', 'abstract': 'A practical workshop.',
            'submission_type': talk.submission_type_id, **form.cleaned_data,
        })
        restored = info_step.get_form(from_storage=True)
        assert restored.is_valid(), restored.errors
        restored.instance.event = event
        new_talk = restored.save()
        answer = new_talk.answers.get()
        assert list(answer.options.all()) == [option]
        assert answer.answer_string == 'Projector, HDMI adapter'
        assert TalkAnswerSerializer(answer).data['other_answer'] == 'HDMI adapter'
        assert TalkQuestionsForm(event=event, submission=new_talk)[name].value() == (
            [option.pk, marker], 'HDMI adapter',
        )
        assert SubmissionQuestionData(event).get_data()[1][0]['answer'] == 'Projector, HDMI adapter'


@pytest.mark.django_db
def test_talk_api_replaces_choices_and_custom_text(event, user, rf):
    with scope(event=event, organizer=event.organizer):
        talk = Submission.objects.create(event=event, title='Workshop', submission_type=event.submission_types.first())
        question = TalkQuestion.all_objects.create(
            event=event, question='Format', variant=TalkQuestionVariant.CHOICES, allow_other=True,
        )
        option = question.options.create(answer='Panel')
        name = f'question_{question.pk}'
        assert TalkQuestionsForm(event=event, initial={name: option.pk})[name].value() == (option.pk, '')
        request = Request(rf.post('/'))
        request.event = event
        request.session = SessionStore()
        request.user = user
        request.eventpermset = {'can_change_event_settings'}
        context = {'request': request}

        def post_answer(**selection):
            serializer = TalkAnswerCreateSerializer(
                data={'question': question.pk, 'submission': talk.code, **selection}, context=context,
            )
            assert serializer.is_valid(), serializer.errors
            return AnswerViewSet().perform_create(serializer)

        first = post_answer(options=[option.pk])
        answer = post_answer(other_answer='Hands-on workshop')
        assert answer.pk == first.pk
        assert answer.answer_string == 'Hands-on workshop'
        assert not answer.options.exists()

        question.variant = TalkQuestionVariant.MULTIPLE
        question.save()
        answer.question = question
        serializer = TalkAnswerSerializer(answer, data={}, partial=True, context=context)
        assert serializer.is_valid(), serializer.errors
        serializer.save()
        assert answer.other_answer == 'Hands-on workshop'

        serializer = TalkAnswerSerializer(answer, data={'options': [option.pk]}, partial=True, context=context)
        assert serializer.is_valid(), serializer.errors
        serializer.save()
        assert answer.other_answer == ''
        assert answer.answer_string == 'Panel'


@pytest.mark.django_db
@pytest.mark.parametrize('group_multiple_choice', [False, True])
def test_ticket_checkbox_export_includes_other_after_disabling(event, group_multiple_choice):
    with scope(organizer=event.organizer, event=event):
        product = Product.objects.create(event=event, name='Workshop', default_price=10)
        question = Question.objects.create(event=event, question='Materials', type=Question.TYPE_CHOICE_MULTIPLE)
        question.products.add(product)
        option = question.options.create(answer='Notebook')
        order = Order.objects.create(
            event=event, email='buyer@example.test', status=Order.STATUS_PAID,
            datetime=now(), expires=now() + timedelta(days=1), total=10,
        )
        position = OrderPosition.objects.create(order=order, product=product, price=10)
        answer = position.answers.create(question=question, answer='Notebook, Large print', other_answer='Large print')
        answer.options.add(option)
        headers, row = [
            line for line in OrderListExporter(event).iterate_positions({'group_multiple_choice': group_multiple_choice})
            if isinstance(line, list)
        ]
        assert len(headers) == len(row)
        if group_multiple_choice:
            assert row[headers.index('Materials')] == 'Notebook, Large print'
        else:
            assert row[headers.index('Materials – Other response')] == 'Large print'


@pytest.mark.django_db
def test_submission_exporters_neutralize_formulas_and_preserve_numbers(event, user):
    with scope(organizer=event.organizer, event=event):
        submission = Submission.objects.create(
            event=event,
            title='Talk',
            submission_type=event.submission_types.first(),
            state='submitted',
        )
        submission.speakers.add(user)

        for target, exporter_cls in (('submission', SubmissionQuestionData), ('speaker', SpeakerQuestionData)):
            text_q = TalkQuestion.objects.create(
                event=event,
                question=f'{target}-text',
                variant=TalkQuestionVariant.STRING,
                target=target,
            )
            ws_q = TalkQuestion.objects.create(
                event=event,
                question=f'{target}-ws',
                variant=TalkQuestionVariant.STRING,
                target=target,
            )
            num_q = TalkQuestion.objects.create(
                event=event,
                question=f'{target}-num',
                variant=TalkQuestionVariant.NUMBER,
                target=target,
            )
            owner = {'submission': submission} if target == 'submission' else {'person': user}
            text_q.answers.create(answer='=1+1', **owner)
            ws_q.answers.create(answer='  -2+3', **owner)
            num_q.answers.create(answer='-42', **owner)

            _, _, content = exporter_cls(event).render()
            rows = {row['question']: row['answer'] for row in csv.DictReader(io.StringIO(content))}
            assert rows[f'{target}-text'] == "'=1+1"
            assert rows[f'{target}-ws'] == "'  -2+3"
            assert rows[f'{target}-num'] == '-42'
