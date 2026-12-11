import csv
import io
import shutil
import subprocess
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from bs4 import BeautifulSoup
from django.contrib.sessions.backends.db import SessionStore
from django.template.loader import render_to_string
from django.test import override_settings
from django.urls import reverse
from django.utils.timezone import now
from django_scopes import scope
from openpyxl import load_workbook
from rest_framework.request import Request

from eventyay.api.serializers.order import AnswerSerializer as TicketAnswerSerializer
from eventyay.api.serializers.product import QuestionSerializer as TicketQuestionSerializer
from eventyay.api.serializers.question import (
    AnswerCreateSerializer as TalkAnswerCreateSerializer,
    AnswerSerializer as TalkAnswerSerializer,
    QuestionOrgaSerializer as TalkQuestionOrgaSerializer,
    QuestionSerializer as TalkQuestionSerializer,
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
    TalkQuestionRequired,
    TalkQuestionVariant,
    TeamAPIToken,
)
from eventyay.base.views.mixins import BaseQuestionsViewMixin
from eventyay.common.utils.language import get_current_event_language, set_current_event_language
from eventyay.orga.forms.submission import is_unanswered_speaker_question_value
from eventyay.plugins.checkinlists.exporters import CSVCheckinList
from eventyay.submission.exporters import SubmissionQuestionData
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
        other = widget.select_one('.other-choice')
        assert other.find('input', attrs={'name': name, 'value': field.marker})
        assert len(widget.select('input[type="radio"][required]')) == 2
        assert not other.find('input', attrs={'name': f'{name}_other'}).has_attr('required')
        assert widget.select_one('[data-clear-other-choice]') is None
        question.required = False
        optional_widget = BeautifulSoup(str(BaseQuestionsForm(**kwargs)[name]), 'html.parser')
        assert optional_widget.select_one('input[required]') is None
        assert optional_widget.select_one('[data-clear-other-choice]')['type'] == 'button'
        question.required = True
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
            checkbox_widget = BeautifulSoup(str(field), 'html.parser')
            assert checkbox_widget.select_one('[data-clear-other-choice]') is None
        finally:
            set_current_event_language(previous_language)
        marker = field.field.marker
        text = '**HDMI adapter**'
        form = TalkQuestionsForm(data={name: [str(option.pk), marker], f'{name}_other': text}, **kwargs)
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
        assert answer.answer_string == f'Projector, {text}'
        assert TalkAnswerSerializer(answer).data['other_answer'] == text
        assert TalkQuestionsForm(event=event, submission=new_talk)[name].value() == (
            [option.pk, marker], text,
        )
        assert SubmissionQuestionData(event).get_data()[1][0]['answer'] == f'Projector, {text}'

        # Deleting a selected option must not remove it from rendered existing answers,
        # and predefined labels keep rich_text formatting while custom Other text stays escaped.
        slides = question.options.create(answer='[Slides](https://example.com)')
        answer.options.add(slides)
        answer.answer = f'Projector, [Slides](https://example.com), {text}'
        answer.save(update_fields=['answer'])
        option.delete()
        rendered = BeautifulSoup(render_to_string('common/question_answer.html', {'answer': answer}), 'html.parser')
        link = rendered.find('a')
        assert link is not None and link.get_text(strip=True) == 'Slides'
        assert rendered.find('strong') is None
        assert rendered.get_text().strip() == f'Projector, Slides, {text}'

        answer.other_answer = ''
        answer.answer = 'Projector, [Slides](https://example.com)'
        rendered_no_other = BeautifulSoup(
            render_to_string('common/question_answer.html', {'answer': answer}), 'html.parser',
        )
        link_no_other = rendered_no_other.find('a')
        assert link_no_other is not None and link_no_other.get_text(strip=True) == 'Slides'
        assert rendered_no_other.get_text().strip() == 'Projector, Slides'

        answer.other_answer = text
        answer.answer = text
        rendered_other_only = BeautifulSoup(
            render_to_string('common/question_answer.html', {'answer': answer}), 'html.parser',
        )
        assert rendered_other_only.find('strong') is None
        assert rendered_other_only.get_text().strip() == text

        answer.answer = f'- Bullet option, {text}'
        rendered_block = BeautifulSoup(
            render_to_string('common/question_answer.html', {'answer': answer}), 'html.parser',
        )
        assert rendered_block.find('ul') is not None
        assert rendered_block.find('p').get_text().strip() == text

        answer.answer = f'<!-- stripped -->, {text}'
        rendered_cleaned_empty = BeautifulSoup(
            render_to_string('common/question_answer.html', {'answer': answer}), 'html.parser',
        )
        assert rendered_cleaned_empty.get_text().strip() == text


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

        question_data = TalkQuestionSerializer(question, context=context).data
        assert question_data['allow_other'] is True
        assert 'other_label' in question_data

        # Talk organizer API must reject allow_other on unsupported variants on create and update.
        invalid_talk_create = TalkQuestionOrgaSerializer(
            data={'question': 'Note', 'variant': TalkQuestionVariant.STRING, 'allow_other': True},
            context=context,
        )
        assert not invalid_talk_create.is_valid()
        assert 'allow_other' in invalid_talk_create.errors
        invalid_talk_update = TalkQuestionOrgaSerializer(
            question, data={'variant': TalkQuestionVariant.STRING}, partial=True, context=context,
        )
        assert not invalid_talk_update.is_valid()
        assert 'allow_other' in invalid_talk_update.errors
        valid_talk_update = TalkQuestionOrgaSerializer(
            question,
            data={'variant': TalkQuestionVariant.STRING, 'allow_other': False},
            partial=True,
            context=context,
        )
        assert valid_talk_update.is_valid(), valid_talk_update.errors

        # PATCHing only `answer` without `options`/`other_answer` must be rejected.
        answer_only = TalkAnswerSerializer(answer, data={'answer': 'Ignored'}, partial=True, context=context)
        assert not answer_only.is_valid()
        assert 'options' in answer_only.errors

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

        serializer = TalkAnswerSerializer(
            answer, data={'options': [], 'other_answer': 'HDMI adapter'}, partial=True, context=context,
        )
        assert serializer.is_valid(), serializer.errors
        serializer.save()
        assert not answer.options.exists()
        assert answer.answer_string == 'HDMI adapter'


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

        answer.options.clear()
        for raw_value, expected in (('\x01=1+1', "'=1+1"), ('-5', '-5')):
            answer.answer = answer.other_answer = raw_value
            answer.save(update_fields=['answer', 'other_answer'])
            with io.BytesIO() as output:
                OrderListExporter(event).render(
                    {'_format': 'xlsx', 'group_multiple_choice': group_multiple_choice}, output_file=output,
                )
                output.seek(0)
                workbook = load_workbook(output, read_only=True)
                rows = list(workbook['Order positions'].rows)
                workbook.close()
            header = 'Materials' if group_multiple_choice else 'Materials – Other response'
            column = [cell.value for cell in rows[0]].index(header)
            assert rows[1][column].data_type == 's'
            assert rows[1][column].value == expected

            _, _, csv_content = OrderListExporter(event).render(
                {'_format': 'positions:default', 'group_multiple_choice': group_multiple_choice}
            )
            csv_rows = list(csv.DictReader(io.StringIO(csv_content.decode('utf-8-sig'))))
            assert csv_rows[0][header] == expected


@pytest.mark.django_db
def test_checkin_list_exports_other_answer_as_text(event):
    with scope(organizer=event.organizer, event=event):
        product = Product.objects.create(event=event, name='Workshop', default_price=10)
        question = Question.objects.create(
            event=event, question='Materials', type=Question.TYPE_CHOICE_MULTIPLE, allow_other=True,
        )
        question.products.add(product)
        order = Order.objects.create(
            event=event, email='buyer@example.test', status=Order.STATUS_PAID,
            datetime=now(), expires=now() + timedelta(days=1), total=10,
        )
        position = OrderPosition.objects.create(order=order, product=product, price=10)
        answer = position.answers.create(question=question, answer='\x01=1+1', other_answer='\x01=1+1')
        checkin_list = event.checkin_lists.create(name='Main entrance', all_products=True)
        exporter = CSVCheckinList(event)
        options = {'list': checkin_list.pk, 'questions': [question.pk], 'columns': ['order_code'], 'sort': 'code'}

        for raw_value, expected in (('\x01=1+1', "'=1+1"), ('-5', '-5')):
            answer.answer = answer.other_answer = raw_value
            answer.save(update_fields=['answer', 'other_answer'])
            _, _, content = exporter.render({**options, '_format': 'default'})
            assert list(csv.DictReader(io.StringIO(content.decode('utf-8-sig'))))[0]['Materials'] == expected
            with io.BytesIO() as output:
                exporter.render({**options, '_format': 'xlsx'}, output_file=output)
                output.seek(0)
                workbook = load_workbook(output, read_only=True)
                _, row = list(workbook.active.rows)
                workbook.close()
            assert row[1].data_type == 's'
            assert row[1].value == expected


@pytest.mark.django_db
def test_talk_csv_exports_boolean_and_other_answers(event):
    with scope(organizer=event.organizer, event=event):
        submission = Submission.objects.create(
            event=event, title='Talk', submission_type=event.submission_types.first(), state='submitted',
        )
        boolean = TalkQuestion.objects.create(
            event=event, question='Consent', variant=TalkQuestionVariant.BOOLEAN, target='submission',
        )
        custom = TalkQuestion.objects.create(
            event=event, question='Equipment', variant=TalkQuestionVariant.CHOICES,
            target='submission', allow_other=True,
        )
        boolean.answers.create(answer='True', submission=submission)
        custom.answers.create(answer='  -2+3', other_answer='  -2+3', submission=submission)

        _, _, content = SubmissionQuestionData(event).render()
        rows = {row['question']: row['answer'] for row in csv.DictReader(io.StringIO(content))}
        assert rows == {'Consent': 'Yes', 'Equipment': "'  -2+3"}


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_order_edit_saves_and_logs_other_answer(authenticated_client, user, event):
    with scope(event=event, organizer=event.organizer):
        event.tickets_published = True
        event.save(update_fields=['tickets_published'])
        event.settings.allow_modifications = 'attendee'
        product = Product.objects.create(event=event, name='Workshop', default_price=10)
        question = Question.objects.create(
            event=event, question='Meal', type=Question.TYPE_CHOICE, allow_other=True, required=True,
        )
        question.products.add(product)
        order = Order.objects.create(
            event=event, email=user.email, status=Order.STATUS_PAID,
            datetime=now(), expires=now() + timedelta(days=1), total=10,
        )
        position = OrderPosition.objects.create(order=order, product=product, price=10)
        name = f'{position.pk}-question_{question.pk}'
        url = f'/{event.organizer.slug}/{event.slug}/order/{order.code}/{order.secret}/modify'
        response = authenticated_client.post(url, {name: '__other__', f'{name}_other': 'Jain'})
        assert response.status_code == 302, response.context
        assert position.answers.get().other_answer == 'Jain'
        log = order.all_logentries().get(action_type='eventyay.event.order.modified')
        assert log.parsed_data['data'][0][f'question_{question.pk}'] == {'options': [], 'other_answer': 'Jain'}


@pytest.mark.django_db
def test_order_position_api_preserves_only_unchanged_disabled_other_answer(client, event, team, allow_all_entitlements):
    with scope(event=event, organizer=event.organizer):
        product = Product.objects.create(event=event, name='Workshop', default_price=10)
        question = Question.objects.create(
            event=event, question='Meal', type=Question.TYPE_CHOICE, allow_other=True,
        )
        option = question.options.create(answer='Vegetarian')
        order = Order.objects.create(
            event=event, email='buyer@example.test', status=Order.STATUS_PAID,
            datetime=now(), expires=now() + timedelta(days=1), total=10,
        )
        position = OrderPosition.objects.create(order=order, product=product, price=10)
        position.answers.create(question=question, answer='Jain', other_answer='Jain')
        question.allow_other = False
        question.save(update_fields=['allow_other'])
        token = TeamAPIToken.objects.create(team=team, name='Order API')

    url = reverse('api-v1:orderposition-detail', kwargs={
        'organizer': event.organizer.slug, 'event': event.slug, 'pk': position.pk,
    })

    def patch(answers, **fields):
        return client.patch(
            url, {'answers': answers, **fields}, content_type='application/json',
            HTTP_AUTHORIZATION=f'Token {token.token}',
        )

    custom = {'question': question.pk, 'other_answer': 'Jain', 'options': []}
    assert patch([{**custom, 'other_answer': 'Different meal'}]).status_code == 400

    response = patch([custom], attendee_email='attendee@example.test')
    assert response.status_code == 200, response.content
    assert response.json()['answers'][0]['other_answer'] == 'Jain'
    assert response.json()['attendee_email'] == 'attendee@example.test'

    response = patch([{'question': question.pk, 'options': [option.pk]}])
    assert response.status_code == 200, response.content
    assert 'other_answer' not in response.json()['answers'][0]
    assert response.json()['answers'][0]['options'] == [option.pk]
    assert patch([custom]).status_code == 400

    assert patch([]).status_code == 200
    with scope(event=event, organizer=event.organizer):
        assert not position.answers.exists()


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_organizer_order_edit_saves_logs_and_displays_other_as_text(organizer_client, user, event):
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

        for url in (
            reverse('control:event.order', kwargs=route),
            f'/{event.organizer.slug}/{event.slug}/order/{order.code}/{order.secret}/',
        ):
            response = organizer_client.get(url)
            assert response.status_code == 200
            page = BeautifulSoup(response.content, 'html.parser')
            label = next(label for label in page.find_all('dt') if label.get_text(strip=True) == 'Meal')
            assert label.find_next_sibling('dd').get_text(strip=True) == text


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_choice_statistics_keep_the_table_at_fifty_groups(organizer_client, team, event):
    with scope(event=event, organizer=event.organizer):
        team.can_change_submissions = True
        team.save(update_fields=['can_change_submissions'])
        event.talks_published = True
        event.save(update_fields=['talks_published'])
        question = TalkQuestion.objects.create(
            event=event, question='Equipment', variant=TalkQuestionVariant.MULTIPLE, allow_other=True,
        )
        option = question.options.create(answer='Projector')
        submission_type = event.submission_types.first()
        talks = Submission.objects.bulk_create([
            Submission(
                event=event, title=f'Workshop {index}', code=f'OTHER{index}',
                submission_type=submission_type, state='submitted',
            )
            for index in range(49)
        ])
        answers = Answer.objects.bulk_create([
            Answer(question=question, submission=talk, answer=f'Custom {index}', other_answer=f'Custom {index}')
            for index, talk in enumerate(talks)
        ])
        answers[0].options.add(option)
        answers[-1].delete()

    def statistics():
        response = organizer_client.get(question.urls.base)
        assert response.status_code == 200
        return BeautifulSoup(response.content, 'html.parser')

    assert statistics().select_one('#question-answers')
    with scope(event=event, organizer=event.organizer):
        Answer.objects.create(question=question, submission=talks[-1], answer='Custom 48', other_answer='Custom 48')
    page = statistics()
    assert page.select_one('#question-answers') is None
    rows = page.select('#question-stats tbody tr')
    assert len(rows) == 50
    assert any(row.td.get_text(strip=True) == 'Custom 48' and row.find('a') is None for row in rows)


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_talk_question_editor_renders_other_settings(organizer_client, event):
    with scope(event=event, organizer=event.organizer):
        question = TalkQuestion.objects.create(
            event=event, question='Session format', variant=TalkQuestionVariant.CHOICES,
            allow_other=True, other_label={'en': 'Something else'},
        )
    response = organizer_client.get(question.urls.edit)
    assert response.status_code == 200
    form = BeautifulSoup(response.content, 'html.parser')
    assert form.select_one('.other-choice-settings input[name="allow_other"][checked]')
    assert form.select_one('.other-choice-settings input[value="Something else"]')


@pytest.mark.django_db
def test_other_only_wizard_draft_can_be_saved_twice(event, rf, user):
    with scope(event=event, organizer=event.organizer):
        question = TalkQuestion.objects.create(
            event=event, question='Equipment', variant=TalkQuestionVariant.CHOICES, allow_other=True,
        )
        name = f'question_{question.pk}'
        step = event.cfp_flow.steps_dict['info']
        session = SessionStore()
        for _ in range(2):
            request = rf.post('/', {'action': 'draft', name: '__other__', f'{name}_other': 'HDMI adapter'})
            request.event = event
            request.user = user
            request.session = session
            request.resolver_match = SimpleNamespace(kwargs={'tmpid': 'other-draft', 'step': 'info'})
            step.request = request
            form = step.get_form()
            assert form.is_valid(), form.errors
            step.set_data(form.cleaned_data)

            restored = step.get_form(from_storage=True)
            assert restored.is_valid(), restored.errors
            assert restored.cleaned_data[name].text == 'HDMI adapter'


def test_cfp_autosave_preserves_cleared_and_selected_radios():
    node = shutil.which('node')
    assert node is not None, 'Node.js is required to test formAutoSave.js'
    js_path = Path(__file__).resolve().parents[2] / 'eventyay' / 'static' / 'cfp' / 'js' / 'formAutoSave.js'
    node_script = r"""
const assert = require('assert');
const fs = require('fs');
const vm = require('vm');

const source = fs.readFileSync(process.argv[1], 'utf8');
const store = new Map();

function runPage(initialCheckedValue, afterLoad) {
    const radios = [
        { type: 'radio', name: 'question_1', value: '', checked: initialCheckedValue === '' },
        { type: 'radio', name: 'question_1', value: 'a', checked: initialCheckedValue === 'a' },
        { type: 'radio', name: 'question_1', value: 'b', checked: initialCheckedValue === 'b' },
    ];
    const listeners = {};
    const form = {
        elements: { question_1: radios },
        querySelectorAll(selector) {
            if (selector === 'input[type="radio"][name]') return radios;
            return [];
        },
        addEventListener(type, cb) {
            listeners[type] = cb;
        },
    };
    const windowListeners = {};
    class FakeFormData {
        entries() {
            const out = [];
            for (const radio of radios) {
                if (radio.checked) out.push([radio.name, radio.value]);
            }
            return out[Symbol.iterator]();
        }
    }
    const context = {
        FormData: FakeFormData,
        console,
        setTimeout,
        clearTimeout,
        sessionStorage: {
            getItem: (k) => (store.has(k) ? store.get(k) : null),
            setItem: (k, v) => store.set(k, String(v)),
            removeItem: (k) => store.delete(k),
        },
        window: {
            location: { pathname: '/orga/event/submit/tmp1/questions/' },
            addEventListener: (type, cb) => { windowListeners[type] = cb; },
        },
        document: {
            readyState: 'complete',
            getElementById: (id) => (id === 'cfp-submission-form' ? form : null),
            querySelector: () => null,
            addEventListener: () => {},
        },
    };
    vm.runInNewContext(source, context);
    if (afterLoad) afterLoad(radios, windowListeners);
    return radios;
}

// 1. Clearing a server-selected radio saves null and leaves every option (including empty value "") unchecked.
store.clear();
runPage('a', (radios, win) => {
    radios[1].checked = false;
    win.beforeunload();
});
const afterClear = runPage('a');
assert.strictEqual(afterClear[0].checked, false);
assert.strictEqual(afterClear[1].checked, false);
assert.strictEqual(afterClear[2].checked, false);

// 2. Explicitly selecting the empty-value "— No selection —" radio restores only that option.
store.clear();
runPage('a', (radios, win) => {
    radios[0].checked = true;
    radios[1].checked = false;
    win.beforeunload();
});
const afterEmptySelect = runPage('a');
assert.strictEqual(afterEmptySelect[0].checked, true);
assert.strictEqual(afterEmptySelect[1].checked, false);
assert.strictEqual(afterEmptySelect[2].checked, false);

// 3. Selecting another radio saves its value and restores it over server-selected 'a'.
store.clear();
runPage('a', (radios, win) => {
    radios[1].checked = false;
    radios[2].checked = true;
    win.beforeunload();
});
const afterSelect = runPage('a');
assert.strictEqual(afterSelect[0].checked, false);
assert.strictEqual(afterSelect[1].checked, false);
assert.strictEqual(afterSelect[2].checked, true);
"""
    subprocess.run([node, '-e', node_script, str(js_path)], check=True, capture_output=True, text=True)


@pytest.mark.django_db
def test_other_dependencies_unwrapped_replacement_and_speaker_blank_check(event, user):
    with scope(organizer=event.organizer, event=event):
        # Ticket dependency: Other-only answer must not trigger 'False' dependency;
        # a hidden dependent child with blank Other text must not fail validation.
        product = Product.objects.create(event=event, name='Ticket', default_price=10, admission=False)
        parent = Question.objects.create(event=event, question='Diet', type=Question.TYPE_CHOICE, allow_other=True)
        parent.products.add(product)
        parent_opt = parent.options.create(identifier='std', answer='Standard')
        ticket_data = TicketQuestionSerializer(parent, context={'event': event}).data
        assert ticket_data['allow_other'] is True
        assert 'other_label' in ticket_data

        # Ticket API must reject combining allow_other with ask_during_checkin in both update directions.
        enable_checkin = TicketQuestionSerializer(
            parent, data={'ask_during_checkin': True}, partial=True, context={'event': event},
        )
        assert not enable_checkin.is_valid()
        assert 'allow_other' in enable_checkin.errors
        checkin_q = Question.objects.create(
            event=event, question='Check-in', type=Question.TYPE_CHOICE, ask_during_checkin=True,
        )
        enable_other = TicketQuestionSerializer(
            checkin_q, data={'allow_other': True}, partial=True, context={'event': event},
        )
        assert not enable_other.is_valid()
        assert 'allow_other' in enable_other.errors

        # Ticket API must also reject allow_other on unsupported question types on create and update.
        invalid_ticket_create = TicketQuestionSerializer(
            data={
                'question': 'Note',
                'type': Question.TYPE_STRING,
                'identifier': 'note-other',
                'allow_other': True,
            },
            context={'event': event},
        )
        assert not invalid_ticket_create.is_valid()
        assert 'allow_other' in invalid_ticket_create.errors
        invalid_ticket_update = TicketQuestionSerializer(
            parent, data={'type': Question.TYPE_STRING}, partial=True, context={'event': event},
        )
        assert not invalid_ticket_update.is_valid()
        assert 'allow_other' in invalid_ticket_update.errors
        valid_ticket_update = TicketQuestionSerializer(
            parent,
            data={'type': Question.TYPE_STRING, 'allow_other': False},
            partial=True,
            context={'event': event},
        )
        assert valid_ticket_update.is_valid(), valid_ticket_update.errors

        child_false = Question.objects.create(
            event=event, question='Why none', type=Question.TYPE_STRING,
            required=True, dependency_question=parent, dependency_values=['False'],
        )
        child_false.products.add(product)
        child_other = Question.objects.create(
            event=event, question='Follow-up', type=Question.TYPE_CHOICE_MULTIPLE, allow_other=True,
            required=True, dependency_question=parent, dependency_values=[parent_opt.identifier],
        )
        child_other.products.add(product)
        product.questions_to_ask = [parent, child_false, child_other]
        cartpos = CartPosition.objects.create(
            event=event, cart_id='dep-cart', product=product, price=10, expires=now() + timedelta(hours=1),
        )
        existing_child_answer = cartpos.answers.create(
            question=child_other, answer='Old custom', other_answer='Old custom',
        )
        cartpos.answerlist = [existing_child_answer]
        form = BaseQuestionsForm(
            event=event,
            cartpos=cartpos,
            data={
                f'question_{parent.pk}': '__other__',
                f'question_{parent.pk}_other': 'Jain',
                f'question_{child_other.pk}': ['__other__'],
                f'question_{child_other.pk}_other': '',
            },
        )
        assert form.is_valid(), form.errors
        assert form.cleaned_data[f'question_{child_other.pk}'] is None
        form.pos = cartpos
        saver = BaseQuestionsViewMixin()
        saver.forms = [form]
        assert saver.save()
        assert not cartpos.answers.filter(question=child_other).exists()

        # Talk: changing a radio question to SELECT clears obsolete other_answer on save;
        # wrapped speaker multiple-choice left empty counts as unanswered.
        submission = Submission.objects.create(
            event=event, title='Talk', submission_type=event.submission_types.first(), state='submitted',
        )
        talk_q = TalkQuestion.all_objects.create(
            event=event, question='Meal', variant=TalkQuestionVariant.CHOICES, allow_other=True,
        )
        opt = talk_q.options.create(answer='Vegetarian')
        ans = talk_q.answers.create(submission=submission, answer='Jain', other_answer='Jain')
        talk_q.variant = TalkQuestionVariant.SELECT
        talk_q.save(update_fields=['variant'])
        talk_form = TalkQuestionsForm(
            event=event, target='submission', submission=submission,
            data={f'question_{talk_q.pk}': str(opt.pk)},
        )
        assert talk_form.is_valid(), talk_form.errors
        talk_form.save()
        ans.refresh_from_db()
        assert ans.other_answer == ''
        assert ans.answer_string == 'Vegetarian'

        speaker_q = TalkQuestion.all_objects.create(
            event=event, question='Tags', variant=TalkQuestionVariant.MULTIPLE,
            target='speaker', allow_other=True,
        )
        speaker_q.options.create(answer='Keynote')
        speaker_form = TalkQuestionsForm(event=event, target='speaker', speaker=user, data={})
        assert speaker_form.is_valid(), speaker_form.errors
        field_name = f'question_{speaker_q.pk}'
        assert is_unanswered_speaker_question_value(
            speaker_form.fields[field_name], speaker_form.cleaned_data[field_name]
        )


def test_question_stats_legend_escapes_html():
    node = shutil.which('node')
    assert node is not None, 'Node.js is required to test question_stats.js'
    js_path = Path(__file__).resolve().parents[2] / 'eventyay' / 'static' / 'orga' / 'js' / 'question_stats.js'
    node_script = r"""
const assert = require('assert');
const fs = require('fs');
const vm = require('vm');

const source = fs.readFileSync(process.argv[1], 'utf8');
let capturedOptions = null;

class FakeApexCharts {
    constructor(el, options) { capturedOptions = options; }
    render() {}
}

const context = {
    ApexCharts: FakeApexCharts,
    onReady: (cb) => cb(),
    document: {
        getElementById: (id) => {
            if (id === 'question-data') {
                return {
                    dataset: {
                        states: JSON.stringify([{ answer: '<b>VIP</b>', count: 2, other_answer: true }]),
                        url: '',
                    },
                };
            }
            return { style: {} };
        },
        querySelector: () => ({}),
    },
};

vm.runInNewContext(source, context);
const formatted = capturedOptions.legend.formatter('<b>VIP</b>', {
    seriesIndex: 0,
    w: { globals: { series: [2] } },
});
assert.strictEqual(formatted, '&lt;b&gt;VIP&lt;/b&gt; - 2');
"""
    subprocess.run([node, '-e', node_script, str(js_path)], check=True, capture_output=True, text=True)
