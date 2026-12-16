import csv
import io
from datetime import timedelta
from types import SimpleNamespace

import pytest
from bs4 import BeautifulSoup
from django.contrib.sessions.backends.db import SessionStore
from django.test import override_settings
from django.urls import reverse
from django.utils.timezone import now
from django_scopes import scope
from rest_framework.request import Request

from eventyay.api.serializers.order import AnswerSerializer as TicketAnswerSerializer
from eventyay.api.serializers.product import QuestionSerializer as TicketQuestionSerializer
from eventyay.api.serializers.question import (
    AnswerCreateSerializer as TalkAnswerCreateSerializer,
    AnswerSerializer as TalkAnswerSerializer,
    QuestionOrgaSerializer as TalkQuestionOrgaSerializer,
)
from eventyay.api.views.question import AnswerViewSet
from eventyay.base.exporters.orderlist import OrderListExporter
from eventyay.base.forms.questions import BaseQuestionsForm
from eventyay.base.models import (
    Answer,
    CartPosition,
    Order,
    OrderPosition,
    Product,
    Question,
    Submission,
    TalkQuestion,
    TalkQuestionVariant,
    TeamAPIToken,
)
from eventyay.base.views.mixins import BaseQuestionsViewMixin
from eventyay.submission.exporters import SpeakerQuestionData, SubmissionQuestionData
from eventyay.submission.forms.question import TalkQuestionsForm


def _save_ticket_form(form, position):
    form.pos = position
    view = BaseQuestionsViewMixin()
    view.forms = [form]
    assert view.save(), form.errors


@pytest.mark.django_db
def test_ticket_radio_other_saves_and_replaces(event):
    with scope(organizer=event.organizer, event=event):
        product = Product.objects.create(event=event, name='Workshop', default_price=10, admission=False)
        question = Question.objects.create(
            event=event, question='Meal', type=Question.TYPE_CHOICE, required=True, allow_other=True,
        )
        question.products.add(product)
        option = question.options.create(identifier='veg', answer='Vegetarian')
        position = CartPosition.objects.create(
            event=event, product=product, price=10, cart_id='cart-other', expires=now() + timedelta(hours=1),
        )
        product.questions_to_ask = [question]
        position.answerlist = []
        name = f'question_{question.pk}'
        kwargs = {'event': event, 'cartpos': position}
        field = BaseQuestionsForm(**kwargs).fields[name]

        form = BaseQuestionsForm(data={name: field.marker, f'{name}_other': 'Jain'}, **kwargs)
        _save_ticket_form(form, position)
        answer = position.answers.get()
        assert answer.other_answer == 'Jain'
        assert answer.answer == 'Jain'
        assert TicketAnswerSerializer(answer).data['other_answer'] == 'Jain'

        question.allow_other = False
        question.save()
        position.answerlist = [answer]
        form = BaseQuestionsForm(data={name: option.identifier}, **kwargs)
        _save_ticket_form(form, position)
        answer.refresh_from_db()
        assert answer.other_answer == ''
        assert list(answer.options.all()) == [option]


@pytest.mark.django_db
def test_ticket_checkbox_other_with_predefined(event):
    with scope(organizer=event.organizer, event=event):
        product = Product.objects.create(event=event, name='Workshop', default_price=10, admission=False)
        question = Question.objects.create(
            event=event, question='Materials', type=Question.TYPE_CHOICE_MULTIPLE, allow_other=True,
        )
        question.products.add(product)
        option = question.options.create(answer='Notebook')
        position = CartPosition.objects.create(
            event=event, product=product, price=10, cart_id='cart-m', expires=now() + timedelta(hours=1),
        )
        product.questions_to_ask = [question]
        position.answerlist = []
        name = f'question_{question.pk}'
        kwargs = {'event': event, 'cartpos': position}
        marker = BaseQuestionsForm(**kwargs).fields[name].marker
        form = BaseQuestionsForm(
            data={name: [option.identifier, marker], f'{name}_other': 'Large print'}, **kwargs,
        )
        _save_ticket_form(form, position)
        answer = position.answers.get()
        assert list(answer.options.all()) == [option]
        assert answer.other_answer == 'Large print'
        assert answer.answer == 'Notebook, Large print'


@pytest.mark.django_db
def test_talk_other_saves_via_questions_form(event):
    with scope(event=event, organizer=event.organizer):
        submission = Submission.objects.create(
            event=event, title='Talk', submission_type=event.submission_types.first(),
        )
        question = TalkQuestion.objects.create(
            event=event, question='Equipment', variant=TalkQuestionVariant.MULTIPLE, allow_other=True,
        )
        option = question.options.create(answer='Projector')
        name = f'question_{question.pk}'
        marker = TalkQuestionsForm(event=event, submission=submission)[name].field.marker
        form = TalkQuestionsForm(
            event=event, submission=submission,
            data={name: [str(option.pk), marker], f'{name}_other': 'HDMI adapter'},
        )
        assert form.is_valid(), form.errors
        form.save()
        answer = submission.answers.get()
        assert list(answer.options.all()) == [option]
        assert answer.other_answer == 'HDMI adapter'


@pytest.mark.django_db
def test_other_text_required_when_selected(event):
    with scope(organizer=event.organizer, event=event):
        product = Product.objects.create(event=event, name='Workshop', default_price=10, admission=False)
        question = Question.objects.create(
            event=event, question='Meal', type=Question.TYPE_CHOICE, required=True, allow_other=True,
        )
        question.products.add(product)
        position = CartPosition.objects.create(
            event=event, product=product, price=10, cart_id='cart-req', expires=now() + timedelta(hours=1),
        )
        product.questions_to_ask = [question]
        position.answerlist = []
        name = f'question_{question.pk}'
        field = BaseQuestionsForm(event=event, cartpos=position).fields[name]
        form = BaseQuestionsForm(event=event, cartpos=position, data={name: field.marker, f'{name}_other': '  '})
        assert not form.is_valid()
        assert name in form.errors


@pytest.mark.django_db
def test_api_other_answer_ticket_and_talk(event, client, team, rf, user, allow_all_entitlements):
    with scope(event=event, organizer=event.organizer):
        ticket_q = Question.objects.create(
            event=event, question='Meal', type=Question.TYPE_CHOICE, allow_other=True,
        )
        checkin_conflict = TicketQuestionSerializer(
            ticket_q, data={'ask_during_checkin': True}, partial=True, context={'event': event},
        )
        assert not checkin_conflict.is_valid()
        assert 'allow_other' in checkin_conflict.errors

        invalid_talk = TalkQuestionOrgaSerializer(
            data={'question': 'Note', 'variant': TalkQuestionVariant.STRING, 'allow_other': True},
            context={'request': _talk_request(rf, event, user)},
        )
        assert not invalid_talk.is_valid()
        assert 'allow_other' in invalid_talk.errors

        talk = Submission.objects.create(event=event, title='Talk', submission_type=event.submission_types.first())
        talk_q = TalkQuestion.objects.create(
            event=event, question='Format', variant=TalkQuestionVariant.CHOICES, allow_other=True,
        )
        request = _talk_request(rf, event, user)
        talk_serializer = TalkAnswerCreateSerializer(
            data={'question': talk_q.pk, 'submission': talk.code, 'other_answer': 'Workshop'},
            context={'request': request},
        )
        assert talk_serializer.is_valid(), talk_serializer.errors
        talk_answer = AnswerViewSet().perform_create(talk_serializer)
        assert talk_answer.other_answer == 'Workshop'

        # Changing the Talk question to STRING: unrelated PATCH keeps other_answer, replacing answer clears it.
        talk_q.variant = TalkQuestionVariant.STRING
        talk_q.allow_other = False
        talk_q.save(update_fields=['variant', 'allow_other'])
        talk_answer.question = talk_q
        noop_patch = TalkAnswerSerializer(talk_answer, data={}, partial=True, context={'request': request})
        assert noop_patch.is_valid(), noop_patch.errors
        noop_patch.save()
        assert talk_answer.other_answer == 'Workshop'
        replace_patch = TalkAnswerSerializer(
            talk_answer, data={'answer': 'Plain text'}, partial=True, context={'request': request},
        )
        assert replace_patch.is_valid(), replace_patch.errors
        replace_patch.save()
        assert talk_answer.answer == 'Plain text'
        assert talk_answer.other_answer == ''
        assert 'other_answer' not in TalkAnswerSerializer(talk_answer, context={'request': request}).data

        product = Product.objects.create(event=event, name='Ticket', default_price=10)
        ticket_q.products.add(product)
        order = Order.objects.create(
            event=event, email='buyer@example.test', status=Order.STATUS_PAID,
            datetime=now(), expires=now() + timedelta(days=1), total=10,
        )
        position = OrderPosition.objects.create(order=order, product=product, price=10)
        position.answers.create(question=ticket_q, answer='Jain', other_answer='Jain')
        ticket_q.allow_other = False
        ticket_q.save(update_fields=['allow_other'])
        token = TeamAPIToken.objects.create(team=team, name='Order API')

    url = reverse('api-v1:orderposition-detail', kwargs={
        'organizer': event.organizer.slug, 'event': event.slug, 'pk': position.pk,
    })
    custom = {'question': ticket_q.pk, 'other_answer': 'Jain', 'options': []}
    response = client.patch(
        url, {'answers': [custom], 'attendee_email': 'buyer@example.test'},
        content_type='application/json', HTTP_AUTHORIZATION=f'Token {token.token}',
    )
    assert response.status_code == 200
    assert response.json()['answers'][0]['other_answer'] == 'Jain'
    assert client.patch(
        url, {'answers': [{**custom, 'other_answer': 'Different'}]},
        content_type='application/json', HTTP_AUTHORIZATION=f'Token {token.token}',
    ).status_code == 400

    # Replacing an answer after switching the ticket question to TYPE_STRING clears obsolete other_answer.
    with scope(event=event, organizer=event.organizer):
        ticket_q.type = Question.TYPE_STRING
        ticket_q.save(update_fields=['type'])
    replace_response = client.patch(
        url, {'answers': [{'question': ticket_q.pk, 'answer': 'New text'}]},
        content_type='application/json', HTTP_AUTHORIZATION=f'Token {token.token}',
    )
    assert replace_response.status_code == 200, replace_response.content
    assert replace_response.json()['answers'][0]['answer'] == 'New text'
    assert 'other_answer' not in replace_response.json()['answers'][0]


def _talk_request(rf, event, user):
    request = Request(rf.post('/'))
    request.event = event
    request.session = SessionStore()
    request.user = user
    request.eventpermset = {'can_change_event_settings'}
    return request


@pytest.mark.django_db
@pytest.mark.parametrize('group_multiple_choice', [False, True])
def test_order_list_export_includes_other(event, group_multiple_choice):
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
        if group_multiple_choice:
            assert row[headers.index('Materials')] == 'Notebook, Large print'
        else:
            assert row[headers.index('Materials – Other response')] == 'Large print'

        answer.options.clear()
        answer.answer = answer.other_answer = '\x01=1+1'
        answer.save(update_fields=['answer', 'other_answer'])
        _, _, csv_content = OrderListExporter(event).render({
            '_format': 'positions:default', 'group_multiple_choice': group_multiple_choice,
        })
        header = 'Materials' if group_multiple_choice else 'Materials – Other response'
        csv_rows = list(csv.DictReader(io.StringIO(csv_content.decode('utf-8-sig'))))
        assert csv_rows[0][header] == "'=1+1"


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_organizer_order_modify_other_logs_and_displays_plain_text(organizer_client, user, event):
    with scope(event=event, organizer=event.organizer):
        event.tickets_published = True
        event.save(update_fields=['tickets_published'])
        product = Product.objects.create(event=event, name='Workshop', default_price=10)
        question = Question.objects.create(
            event=event, question='Meal', type=Question.TYPE_CHOICE_MULTIPLE, allow_other=True, required=True,
        )
        question.products.add(product)
        order = Order.objects.create(
            event=event, email=user.email, status=Order.STATUS_PAID,
            datetime=now(), expires=now() + timedelta(days=1), total=10,
        )
        position = OrderPosition.objects.create(order=order, product=product, price=10)
        route = {'organizer': event.organizer.slug, 'event': event.slug, 'code': order.code}
        name = f'{position.pk}-question_{question.pk}'
        text = '**Jain**'
        response = organizer_client.post(reverse('control:event.order.info', kwargs=route), {
            name: '__other__', f'{name}_other': text,
        })
        assert response.status_code == 302, response.context
        assert position.answers.get().other_answer == text
        log = order.all_logentries().get(action_type='eventyay.event.order.modified')
        assert log.parsed_data['data'][0][f'question_{question.pk}'] == {'options': [], 'other_answer': text}

        response = organizer_client.get(reverse('control:event.order', kwargs=route))
        page = BeautifulSoup(response.content, 'html.parser')
        label = next(label for label in page.find_all('dt') if label.get_text(strip=True) == 'Meal')
        assert label.find_next_sibling('dd').get_text(strip=True) == text


@pytest.mark.django_db
def test_hidden_dependent_question_skips_other_validation(event):
    with scope(organizer=event.organizer, event=event):
        product = Product.objects.create(event=event, name='Ticket', default_price=10, admission=False)
        parent = Question.objects.create(event=event, question='Diet', type=Question.TYPE_CHOICE, allow_other=True)
        parent.products.add(product)
        parent_opt = parent.options.create(identifier='std', answer='Standard')
        child = Question.objects.create(
            event=event, question='Follow-up', type=Question.TYPE_CHOICE_MULTIPLE, allow_other=True,
            required=True, dependency_question=parent, dependency_values=[parent_opt.identifier],
        )
        child.products.add(product)
        product.questions_to_ask = [parent, child]
        cartpos = CartPosition.objects.create(
            event=event, cart_id='dep-cart', product=product, price=10, expires=now() + timedelta(hours=1),
        )
        cartpos.answerlist = [cartpos.answers.create(question=child, answer='Old', other_answer='Old')]
        form = BaseQuestionsForm(
            event=event,
            cartpos=cartpos,
            data={
                f'question_{parent.pk}': '__other__',
                f'question_{parent.pk}_other': 'Jain',
                f'question_{child.pk}': ['__other__'],
                f'question_{child.pk}_other': '',
            },
        )
        assert form.is_valid(), form.errors
        form.pos = cartpos
        saver = BaseQuestionsViewMixin()
        saver.forms = [form]
        assert saver.save()
        assert not cartpos.answers.filter(question=child).exists()


@pytest.mark.django_db
def test_talk_csv_exporters_sanitize_other_answers(event, user, monkeypatch):
    with scope(organizer=event.organizer, event=event):
        submission = Submission.objects.create(
            event=event, title='Talk', submission_type=event.submission_types.first(), state='submitted',
        )
        sub_formula_q = TalkQuestion.objects.create(
            event=event, question='Formula', variant=TalkQuestionVariant.CHOICES,
            target='submission', allow_other=True,
        )
        sub_combo_q = TalkQuestion.objects.create(
            event=event, question='Equipment', variant=TalkQuestionVariant.MULTIPLE,
            target='submission', allow_other=True,
        )
        sub_opt = sub_combo_q.options.create(answer='Projector')
        sub_plain_q = TalkQuestion.objects.create(
            event=event, question='Consent', variant=TalkQuestionVariant.BOOLEAN, target='submission',
        )
        sub_formula_q.answers.create(submission=submission, answer='\x01=1+1', other_answer='\x01=1+1')
        sub_combo_ans = sub_combo_q.answers.create(
            submission=submission, answer='Projector, HDMI adapter', other_answer='HDMI adapter',
        )
        sub_combo_ans.options.add(sub_opt)
        sub_plain_q.answers.create(submission=submission, answer='True')

        _, _, submission_csv = SubmissionQuestionData(event).render()
        submission_rows = {row['question']: row['answer'] for row in csv.DictReader(io.StringIO(submission_csv))}
        assert submission_rows == {
            'Formula': "'=1+1",
            'Equipment': 'Projector, HDMI adapter',
            'Consent': 'Yes',
        }

        spk_formula_q = TalkQuestion.objects.create(
            event=event, question='Speaker formula', variant=TalkQuestionVariant.CHOICES,
            target='speaker', allow_other=True,
        )
        spk_combo_q = TalkQuestion.objects.create(
            event=event, question='Speaker gear', variant=TalkQuestionVariant.MULTIPLE,
            target='speaker', allow_other=True,
        )
        spk_opt = spk_combo_q.options.create(answer='Adapter')
        spk_plain_q = TalkQuestion.objects.create(
            event=event, question='Speaker note', variant=TalkQuestionVariant.STRING, target='speaker',
        )
        spk_formula_ans = spk_formula_q.answers.create(person=user, answer='\x01=1+1', other_answer='\x01=1+1')
        spk_combo_ans = spk_combo_q.answers.create(
            person=user, answer='Adapter, USB-C hub', other_answer='USB-C hub',
        )
        spk_combo_ans.options.add(spk_opt)
        spk_plain_ans = spk_plain_q.answers.create(person=user, answer='Regular note')

        speaker_stub = SimpleNamespace(code=user.code, name='Speaker', email=user.email)
        speaker_answers = [
            SimpleNamespace(
                person=speaker_stub,
                question=ans.question,
                answer_string=ans.answer_string,
                other_answer=ans.other_answer,
            )
            for ans in (spk_formula_ans, spk_combo_ans, spk_plain_ans)
        ]

        class SpeakerAnswerQuerySet:
            def select_related(self, *args):
                return self

            def order_by(self, *args):
                return speaker_answers

        with monkeypatch.context() as mp:
            mp.setattr(Answer.objects, 'filter', lambda **kwargs: SpeakerAnswerQuerySet())
            _, _, speaker_csv = SpeakerQuestionData(event).render()
        speaker_rows = {row['question']: row['answer'] for row in csv.DictReader(io.StringIO(speaker_csv))}
        assert speaker_rows == {
            'Speaker formula': "'=1+1",
            'Speaker gear': 'Adapter, USB-C hub',
            'Speaker note': 'Regular note',
        }
