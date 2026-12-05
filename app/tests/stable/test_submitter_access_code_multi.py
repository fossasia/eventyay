"""Access codes can restrict to multiple tracks and session types (#7808)."""

from types import SimpleNamespace

import pytest
from django.contrib.sessions.middleware import SessionMiddleware
from django.http import QueryDict
from django.test import RequestFactory
from django_scopes import scope, scopes_disabled

from eventyay.base.models import Submission, SubmissionStates, SubmitterAccessCode, Track
from eventyay.base.models.type import SubmissionType
from eventyay.cfp.flow import InfoStep
from eventyay.orga.forms.cfp import SubmitterAccessCodeForm
from eventyay.submission.forms import InfoForm


@pytest.fixture
def talk_event(event):
    """Ensure CfP / default session type exist and tracks are askable on InfoForm."""
    with scopes_disabled():
        event.build_initial_data()
        event.feature_flags = {**(event.feature_flags or {}), 'use_tracks': True}
        event.save(update_fields=['feature_flags'])
        fields = dict(event.cfp.fields or {})
        track_field = dict(fields.get('track') or {})
        track_field['visibility'] = 'optional'
        fields['track'] = track_field
        event.cfp.fields = fields
        event.cfp.save(update_fields=['fields'])
        event.refresh_from_db()
    return event


@pytest.mark.django_db
def test_access_code_form_accepts_multiple_tracks_and_types(talk_event):
    with scope(event=talk_event):
        track_a = Track.objects.create(event=talk_event, name='Open Model', color='#7B1FA2')
        track_b = Track.objects.create(event=talk_event, name='AI Observability', color='#F9A825')
        type_a = talk_event.submission_types.first()
        type_b = SubmissionType.objects.create(event=talk_event, name='Panel (45min)', default_duration=45)

        form = SubmitterAccessCodeForm(
            event=talk_event,
            data={
                'code': 'MULTIACCESS01',
                'maximum_uses': 2,
                'tracks': [track_a.pk, track_b.pk],
                'submission_types': [type_a.pk, type_b.pk],
            },
        )
        assert form.is_valid(), form.errors
        code = form.save()
        assert code.event_id == talk_event.pk
        assert set(code.tracks.values_list('pk', flat=True)) == {track_a.pk, track_b.pk}
        assert set(code.submission_types.values_list('pk', flat=True)) == {type_a.pk, type_b.pk}


@pytest.mark.django_db
def test_orga_access_code_create_page_get_and_post(organizer_client, talk_event):
    """Creating an access code via the orga UI must succeed when migration 0102 is applied."""
    with scope(event=talk_event):
        track = Track.objects.create(event=talk_event, name='Create Track', color='#112233')
        session_type = talk_event.submission_types.first()

    url = f'/orga/event/{talk_event.organizer.slug}/{talk_event.slug}/cfp/access-codes/new/'
    get_response = organizer_client.get(url)
    assert get_response.status_code == 200
    assert b'id_code' in get_response.content

    post_response = organizer_client.post(
        url,
        {
            'code': 'ORGAUICREATE01',
            'maximum_uses': 1,
            'tracks': [track.pk],
            'submission_types': [session_type.pk],
        },
    )
    assert post_response.status_code == 302
    with scope(event=talk_event):
        created = SubmitterAccessCode.objects.get(code='ORGAUICREATE01')
        assert set(created.tracks.values_list('pk', flat=True)) == {track.pk}
        assert set(created.submission_types.values_list('pk', flat=True)) == {session_type.pk}


@pytest.mark.django_db
def test_access_code_empty_means_all_tracks_and_types(talk_event):
    with scope(event=talk_event):
        Track.objects.create(event=talk_event, name='General', color='#333333')
        form = SubmitterAccessCodeForm(
            event=talk_event,
            data={
                'code': 'UNRESTRICTED01',
                'maximum_uses': 1,
                'tracks': [],
                'submission_types': [],
            },
        )
        assert form.is_valid(), form.errors
        code = form.save()
        assert not code.tracks.exists()
        assert not code.submission_types.exists()
        assert code.allows_track(talk_event.tracks.first())
        assert code.allows_submission_type(talk_event.submission_types.first())


@pytest.mark.django_db
def test_unrestricted_access_code_includes_protected_tracks(talk_event):
    with scope(event=talk_event):
        public = Track.objects.create(
            event=talk_event, name='Public', requires_access_code=False, color='#00aa00'
        )
        protected = Track.objects.create(
            event=talk_event, name='Protected', requires_access_code=True, color='#123456'
        )
        code = SubmitterAccessCode.objects.create(event=talk_event, code='ALLTRACKS01')
        form = InfoForm(event=talk_event, access_code=code)
        assert 'track' in form.fields
        pks = set(form.fields['track'].queryset.values_list('pk', flat=True))
        assert public.pk in pks
        assert protected.pk in pks


@pytest.mark.django_db
def test_proposal_form_offers_only_allowed_tracks_and_types(talk_event):
    with scope(event=talk_event):
        track_a = Track.objects.create(event=talk_event, name='Allowed A', color='#aaaaaa')
        track_b = Track.objects.create(event=talk_event, name='Allowed B', color='#bbbbbb')
        Track.objects.create(event=talk_event, name='Hidden Other', color='#cccccc')
        type_a = talk_event.submission_types.first()
        type_b = SubmissionType.objects.create(event=talk_event, name='Workshop', default_duration=60)
        SubmissionType.objects.create(event=talk_event, name='Lightning', default_duration=10)

        code = SubmitterAccessCode.objects.create(event=talk_event, code='RESTRICTED01', maximum_uses=5)
        code.tracks.set([track_a, track_b])
        code.submission_types.set([type_a, type_b])

        form = InfoForm(event=talk_event, access_code=code)
        assert 'track' in form.fields
        assert set(form.fields['track'].queryset.values_list('pk', flat=True)) == {track_a.pk, track_b.pk}
        assert set(form.fields['submission_type'].queryset.values_list('pk', flat=True)) == {
            type_a.pk,
            type_b.pk,
        }
        # Public form: track colour swatches + session-type duration labels (Saksham / #7808).
        assert getattr(form.fields['track'].widget, 'color_field', None) == 'color'
        type_labels = {
            form.fields['submission_type'].label_from_instance(obj)
            for obj in form.fields['submission_type'].queryset
        }
        assert any('minutes' in label for label in type_labels)
        assert any('Workshop' in label and '60' in label for label in type_labels)


@pytest.mark.django_db
def test_proposal_form_refuses_disallowed_track_and_type(talk_event):
    with scope(event=talk_event):
        track_ok = Track.objects.create(event=talk_event, name='OK', color='#101010')
        track_ok2 = Track.objects.create(event=talk_event, name='OK2', color='#202020')
        track_bad = Track.objects.create(event=talk_event, name='Bad', color='#303030')
        type_ok = talk_event.submission_types.first()
        type_ok2 = SubmissionType.objects.create(event=talk_event, name='OK type 2', default_duration=20)
        type_bad = SubmissionType.objects.create(event=talk_event, name='Bad type', default_duration=30)

        code = SubmitterAccessCode.objects.create(event=talk_event, code='SERVERSIDE01', maximum_uses=5)
        # Two allowed options so the form field stays enabled (singleton would disable it).
        code.tracks.set([track_ok, track_ok2])
        code.submission_types.set([type_ok, type_ok2])

        form = InfoForm(
            event=talk_event,
            access_code=code,
            data={
                'title': 'Sneaky proposal',
                'submission_type': type_bad.pk,
                'track': track_bad.pk,
                'content_locale': talk_event.locale,
            },
        )
        # Force fields present even if queryset would hide options
        form.fields['track'].queryset = talk_event.tracks.all()
        form.fields['submission_type'].queryset = talk_event.submission_types.all()
        form.fields['submission_type'].disabled = False
        assert not form.is_valid()
        assert 'track' in form.errors
        assert 'submission_type' in form.errors


@pytest.mark.django_db
def test_proposal_form_presets_single_track_and_type(talk_event):
    with scope(event=talk_event):
        track = Track.objects.create(event=talk_event, name='Only Track', color='#404040')
        stype = talk_event.submission_types.first()
        code = SubmitterAccessCode.objects.create(event=talk_event, code='SINGLE01', maximum_uses=1)
        code.tracks.set([track])
        code.submission_types.set([stype])

        form = InfoForm(event=talk_event, access_code=code)
        # Single track is preselected via default_values / field removal
        assert form.default_values.get('track') == track or form.initial.get('track') == track
        assert form.initial.get('submission_type') == stype or form.default_values.get('submission_type') == stype


@pytest.mark.django_db
def test_migrated_single_restriction_still_works(talk_event):
    """Simulate post-migration state: one M2M entry from an old FK."""
    with scope(event=talk_event):
        track = Track.objects.create(event=talk_event, name='Legacy Track', color='#505050')
        stype = talk_event.submission_types.first()
        code = SubmitterAccessCode.objects.create(event=talk_event, code='LEGACY01')
        code.tracks.add(track)
        code.submission_types.add(stype)

        assert code.allows_track(track)
        assert not code.allows_track(
            Track.objects.create(event=talk_event, name='Other', color='#606060')
        )
        assert code.allows_submission_type(stype)
        form = InfoForm(event=talk_event, access_code=code)
        assert list(form.fields['track'].queryset) == [track] or form.default_values.get('track') == track


@pytest.mark.django_db
def test_deleting_last_allowed_track_removes_access_code(talk_event):
    with scope(event=talk_event):
        track_a = Track.objects.create(event=talk_event, name='Only', color='#111111')
        track_b = Track.objects.create(event=talk_event, name='Also', color='#222222')
        code_single = SubmitterAccessCode.objects.create(event=talk_event, code='LASTTRACK')
        code_single.tracks.add(track_a)
        code_multi = SubmitterAccessCode.objects.create(event=talk_event, code='KEPTTRACK')
        code_multi.tracks.set([track_a, track_b])

        track_a.delete()
        assert not SubmitterAccessCode.objects.filter(pk=code_single.pk).exists()
        code_multi.refresh_from_db()
        assert list(code_multi.tracks.values_list('pk', flat=True)) == [track_b.pk]


@pytest.mark.django_db
def test_bulk_deleting_all_allowed_tracks_removes_access_code(talk_event):
    with scope(event=talk_event):
        track_a = Track.objects.create(event=talk_event, name='Bulk A', color='#111111')
        track_b = Track.objects.create(event=talk_event, name='Bulk B', color='#222222')
        code = SubmitterAccessCode.objects.create(event=talk_event, code='BULKTRACK')
        code.tracks.set([track_a, track_b])
        unrestricted = SubmitterAccessCode.objects.create(event=talk_event, code='KEEPALL')

        Track.objects.filter(pk__in=[track_a.pk, track_b.pk]).delete()
        assert not SubmitterAccessCode.objects.filter(pk=code.pk).exists()
        assert SubmitterAccessCode.objects.filter(pk=unrestricted.pk).exists()


@pytest.mark.django_db
def test_bulk_deleting_all_allowed_types_removes_access_code(talk_event):
    with scope(event=talk_event):
        # Avoid CfP.default_type (PROTECT); use non-default session types only.
        type_a = SubmissionType.objects.create(
            event=talk_event, name='Bulk type A', default_duration=20
        )
        type_b = SubmissionType.objects.create(
            event=talk_event, name='Bulk type B', default_duration=30
        )
        code = SubmitterAccessCode.objects.create(event=talk_event, code='BULKTYPE')
        code.submission_types.set([type_a, type_b])

        SubmissionType.objects.filter(pk__in=[type_a.pk, type_b.pk]).delete()
        assert not SubmitterAccessCode.objects.filter(pk=code.pk).exists()


def _serializer_request(event):
    # FlexFieldsSerializerMixin reads request.query_params during init.
    return SimpleNamespace(event=event, query_params=QueryDict())


@pytest.mark.django_db
def test_api_serializer_accepts_legacy_singular_track(talk_event):
    from eventyay.api.serializers.access_code import SubmitterAccessCodeSerializer

    with scope(event=talk_event):
        track = Track.objects.create(event=talk_event, name='API Track', color='#abcdef')
        request = _serializer_request(talk_event)
        serializer = SubmitterAccessCodeSerializer(
            data={'code': 'LEGACYTRACK01', 'track': track.pk, 'maximum_uses': 1},
            context={'request': request},
        )
        assert serializer.is_valid(), serializer.errors
        code = serializer.save()
        assert list(code.tracks.values_list('pk', flat=True)) == [track.pk]
        data = SubmitterAccessCodeSerializer(code, context={'request': request}).data
        assert data['tracks'] == [track.pk]
        assert data['track'] == track.pk


@pytest.mark.django_db
def test_api_serializer_accepts_plural_tracks(talk_event):
    from eventyay.api.serializers.access_code import SubmitterAccessCodeSerializer

    with scope(event=talk_event):
        track_a = Track.objects.create(event=talk_event, name='A', color='#111111')
        track_b = Track.objects.create(event=talk_event, name='B', color='#222222')
        request = _serializer_request(talk_event)
        serializer = SubmitterAccessCodeSerializer(
            data={
                'code': 'PLURALTRACKS01',
                'tracks': [track_a.pk, track_b.pk],
                'maximum_uses': 1,
            },
            context={'request': request},
        )
        assert serializer.is_valid(), serializer.errors
        code = serializer.save()
        assert set(code.tracks.values_list('pk', flat=True)) == {track_a.pk, track_b.pk}
        data = SubmitterAccessCodeSerializer(code, context={'request': request}).data
        assert set(data['tracks']) == {track_a.pk, track_b.pk}
        assert data['track'] is None  # singular only when exactly one


@pytest.mark.django_db
def test_api_serializer_accepts_form_encoded_legacy_singular_fields(talk_event):
    from eventyay.api.serializers.access_code import SubmitterAccessCodeSerializer

    with scope(event=talk_event):
        track = Track.objects.create(event=talk_event, name='Form Track', color='#abcdef')
        stype = talk_event.submission_types.first()
        request = _serializer_request(talk_event)
        form_data = QueryDict(mutable=True)
        form_data.update(
            {
                'code': 'FORMLEGACY01',
                'track': str(track.pk),
                'submission_type': str(stype.pk),
                'maximum_uses': '1',
            }
        )
        serializer = SubmitterAccessCodeSerializer(
            data=form_data,
            context={'request': request},
        )
        assert serializer.is_valid(), serializer.errors
        code = serializer.save()
        assert list(code.tracks.values_list('pk', flat=True)) == [track.pk]
        assert list(code.submission_types.values_list('pk', flat=True)) == [stype.pk]


@pytest.mark.django_db
def test_api_update_omits_form_fields_keeps_restrictions(talk_event):
    from eventyay.api.serializers.access_code import SubmitterAccessCodeSerializer

    with scope(event=talk_event):
        track = Track.objects.create(event=talk_event, name='Kept', color='#112233')
        stype = talk_event.submission_types.first()
        code = SubmitterAccessCode.objects.create(event=talk_event, code='KEEPFIELDS01', maximum_uses=1)
        code.tracks.set([track])
        code.submission_types.set([stype])
        request = _serializer_request(talk_event)
        form_data = QueryDict(mutable=True)
        form_data.update({'code': code.code, 'maximum_uses': '4'})
        serializer = SubmitterAccessCodeSerializer(
            code,
            data=form_data,
            context={'request': request},
        )
        assert serializer.is_valid(), serializer.errors
        updated = serializer.save()
        assert list(updated.tracks.values_list('pk', flat=True)) == [track.pk]
        assert list(updated.submission_types.values_list('pk', flat=True)) == [stype.pk]
        assert updated.maximum_uses == 4


@pytest.mark.django_db
def test_api_update_empty_tracks_clears_restriction(talk_event):
    from eventyay.api.serializers.access_code import SubmitterAccessCodeSerializer

    with scope(event=talk_event):
        track = Track.objects.create(event=talk_event, name='Cleared', color='#445566')
        code = SubmitterAccessCode.objects.create(event=talk_event, code='CLEARTRACK01', maximum_uses=1)
        code.tracks.set([track])
        request = _serializer_request(talk_event)
        form_data = QueryDict(mutable=True)
        form_data.update({'code': code.code, 'maximum_uses': '1', 'tracks': ''})
        serializer = SubmitterAccessCodeSerializer(code, data=form_data, context={'request': request})
        assert serializer.is_valid(), serializer.errors
        updated = serializer.save()
        assert list(updated.tracks.values_list('pk', flat=True)) == []


@pytest.mark.django_db
def test_api_null_legacy_fields_do_not_clear_restrictions(talk_event):
    from eventyay.api.serializers.access_code import SubmitterAccessCodeSerializer

    with scope(event=talk_event):
        track_a = Track.objects.create(event=talk_event, name='Kept A', color='#111111')
        track_b = Track.objects.create(event=talk_event, name='Kept B', color='#222222')
        type_a = talk_event.submission_types.first()
        type_b = SubmissionType.objects.create(event=talk_event, name='Workshop', default_duration=60)
        code = SubmitterAccessCode.objects.create(event=talk_event, code='NULLLEGACY01', maximum_uses=1)
        code.tracks.set([track_a, track_b])
        code.submission_types.set([type_a, type_b])
        request = _serializer_request(talk_event)
        payload = SubmitterAccessCodeSerializer(code, context={'request': request}).data
        assert payload['track'] is None
        assert payload['submission_type'] is None
        serializer = SubmitterAccessCodeSerializer(
            code,
            data={
                'code': code.code,
                'maximum_uses': 5,
                'track': None,
                'submission_type': None,
            },
            context={'request': request},
        )
        assert serializer.is_valid(), serializer.errors
        updated = serializer.save()
        assert set(updated.tracks.values_list('pk', flat=True)) == {track_a.pk, track_b.pk}
        assert set(updated.submission_types.values_list('pk', flat=True)) == {type_a.pk, type_b.pk}
        assert updated.maximum_uses == 5


@pytest.mark.django_db
def test_api_sparse_fields_track_uses_instance(talk_event):
    from eventyay.api.serializers.access_code import SubmitterAccessCodeSerializer

    with scope(event=talk_event):
        track = Track.objects.create(event=talk_event, name='Sparse', color='#778899')
        code = SubmitterAccessCode.objects.create(event=talk_event, code='SPARSETRACK1', maximum_uses=1)
        code.tracks.set([track])
        request = SimpleNamespace(event=talk_event, query_params=QueryDict('fields=track'))
        data = SubmitterAccessCodeSerializer(code, context={'request': request}).data
        assert data['track'] == track.pk
        assert 'tracks' not in data


@pytest.mark.django_db
def test_proposal_questions_ignore_tracks_the_code_does_not_allow(talk_event):
    from eventyay.base.models.question import TalkQuestion, TalkQuestionTarget, TalkQuestionVariant

    with scope(event=talk_event):
        allowed = Track.objects.create(event=talk_event, name='Allowed', color='#101010')
        blocked = Track.objects.create(event=talk_event, name='Blocked', color='#202020')
        code = SubmitterAccessCode.objects.create(event=talk_event, code='QUESTIONFLT1', maximum_uses=1)
        code.tracks.set([allowed])
        blocked_question = TalkQuestion.objects.create(
            event=talk_event,
            question='Blocked track only',
            variant=TalkQuestionVariant.STRING,
            target=TalkQuestionTarget.SUBMISSION,
            question_required='required',
            active=True,
        )
        blocked_question.tracks.add(blocked)
        open_question = TalkQuestion.objects.create(
            event=talk_event,
            question='Every track',
            variant=TalkQuestionVariant.STRING,
            target=TalkQuestionTarget.SUBMISSION,
            active=True,
        )
        form = InfoForm(event=talk_event, access_code=code)
        assert f'question_{blocked_question.pk}' not in form.fields
        assert f'question_{open_question.pk}' in form.fields


@pytest.mark.django_db
def test_proposal_questions_ignore_session_types_the_code_does_not_allow(talk_event):
    from eventyay.base.models.question import TalkQuestion, TalkQuestionTarget, TalkQuestionVariant

    with scope(event=talk_event):
        allowed = talk_event.submission_types.first()
        blocked = SubmissionType.objects.create(event=talk_event, name='Workshop', default_duration=60)
        default_type = talk_event.cfp.default_type
        if default_type and default_type.pk == allowed.pk and talk_event.submission_types.count() == 1:
            allowed = SubmissionType.objects.create(event=talk_event, name='Lightning', default_duration=10)
        code = SubmitterAccessCode.objects.create(event=talk_event, code='TYPEQUEST01', maximum_uses=1)
        code.submission_types.set([allowed])
        blocked_question = TalkQuestion.objects.create(
            event=talk_event,
            question='Blocked type only',
            variant=TalkQuestionVariant.STRING,
            target=TalkQuestionTarget.SUBMISSION,
            question_required='required',
            active=True,
        )
        blocked_question.submission_types.add(blocked)
        if default_type and default_type.pk not in (allowed.pk, blocked.pk):
            blocked_question.submission_types.add(default_type)
        form = InfoForm(event=talk_event, access_code=code)
        assert f'question_{blocked_question.pk}' not in form.fields


def _draft_request(event, access_code):
    request = RequestFactory().post(
        '/unused/',
        data={
            'action': 'draft',
            'title': 'Draft from the wizard',
            'content_locale': event.locale,
            'slot_count': '1',
        },
    )
    request.event = event
    request.access_code = access_code
    request.resolver_match = SimpleNamespace(kwargs={'tmpid': 'draft-tmp', 'step': 'info'})
    SessionMiddleware(lambda req: None).process_request(request)
    request.session.save()
    return request


@pytest.mark.django_db
def test_draft_save_does_not_inject_a_disallowed_default_type(talk_event):
    """A multi-restriction code must not be filled with cfp.default_type on draft save."""
    with scope(event=talk_event):
        default_type = talk_event.cfp.default_type
        type_a = SubmissionType.objects.create(event=talk_event, name='Workshop', default_duration=60)
        type_b = SubmissionType.objects.create(event=talk_event, name='Poster', default_duration=15)
        code = SubmitterAccessCode.objects.create(event=talk_event, code='DRAFTTYPE01', maximum_uses=2)
        code.submission_types.set([type_a, type_b])

        step = InfoStep(event=talk_event)
        step.request = _draft_request(talk_event, code)
        form = step.get_form()

        chosen = str(form.data.get('submission_type'))
        assert chosen in {str(type_a.pk), str(type_b.pk)}
        assert chosen != str(default_type.pk)
        assert form.is_valid(), form.errors


@pytest.mark.django_db
def test_draft_save_without_track_is_allowed(talk_event):
    with scope(event=talk_event):
        track_a = Track.objects.create(event=talk_event, name='Track A', color='#111111')
        track_b = Track.objects.create(event=talk_event, name='Track B', color='#222222')
        stype = talk_event.submission_types.first()
        code = SubmitterAccessCode.objects.create(event=talk_event, code='DRAFTTRACK1', maximum_uses=2)
        code.tracks.set([track_a, track_b])
        code.submission_types.set([stype])

        form = InfoForm(
            event=talk_event,
            access_code=code,
            data={
                'title': 'Draft without a track',
                'submission_type': stype.pk,
                'content_locale': talk_event.locale,
                'slot_count': 1,
            },
            not_strict=True,
            draft_save=True,
        )

        assert 'track' in form.fields
        assert form.is_valid(), form.errors
        assert 'track' not in form.errors


@pytest.mark.django_db
def test_edit_keeps_saved_session_type_the_code_no_longer_allows(talk_event):
    with scope(event=talk_event):
        saved_type = talk_event.cfp.default_type
        allowed = SubmissionType.objects.create(event=talk_event, name='Workshop', default_duration=60)
        code = SubmitterAccessCode.objects.create(event=talk_event, code='KEEPTYPE01', maximum_uses=2)
        code.submission_types.set([allowed])
        submission = Submission.objects.create(
            event=talk_event,
            title='Already submitted',
            submission_type=saved_type,
            content_locale=talk_event.locale,
            state=SubmissionStates.SUBMITTED,
            access_code=code,
        )

        form = InfoForm(
            event=talk_event,
            instance=submission,
            access_code=code,
            data={
                'title': 'Already submitted',
                'abstract': 'The saved proposal already has an abstract.',
                'submission_type': saved_type.pk,
                'content_locale': talk_event.locale,
                'slot_count': 1,
            },
        )

        assert form.is_valid(), form.errors
        assert form.cleaned_data['submission_type'] == saved_type
