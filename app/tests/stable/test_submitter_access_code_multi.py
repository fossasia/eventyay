"""Access codes can restrict to multiple tracks and session types (#7808)."""

import pytest
from django_scopes import scope, scopes_disabled

from eventyay.base.models import SubmitterAccessCode, Track
from eventyay.base.models.type import SubmissionType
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
        assert set(code.tracks.values_list('pk', flat=True)) == {track_a.pk, track_b.pk}
        assert set(code.submission_types.values_list('pk', flat=True)) == {type_a.pk, type_b.pk}


@pytest.mark.django_db
def test_access_code_empty_means_all_tracks_and_types(talk_event):
    with scope(event=talk_event):
        Track.objects.create(event=talk_event, name='General')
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
def test_proposal_form_offers_only_allowed_tracks_and_types(talk_event):
    with scope(event=talk_event):
        track_a = Track.objects.create(event=talk_event, name='Allowed A')
        track_b = Track.objects.create(event=talk_event, name='Allowed B')
        Track.objects.create(event=talk_event, name='Hidden Other')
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


@pytest.mark.django_db
def test_proposal_form_refuses_disallowed_track_and_type(talk_event):
    with scope(event=talk_event):
        track_ok = Track.objects.create(event=talk_event, name='OK')
        track_bad = Track.objects.create(event=talk_event, name='Bad')
        type_ok = talk_event.submission_types.first()
        type_bad = SubmissionType.objects.create(event=talk_event, name='Bad type', default_duration=30)

        code = SubmitterAccessCode.objects.create(event=talk_event, code='SERVERSIDE01', maximum_uses=5)
        code.tracks.set([track_ok])
        code.submission_types.set([type_ok])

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
        assert not form.is_valid()
        assert 'track' in form.errors
        assert 'submission_type' in form.errors


@pytest.mark.django_db
def test_proposal_form_presets_single_track_and_type(talk_event):
    with scope(event=talk_event):
        track = Track.objects.create(event=talk_event, name='Only Track')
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
        track = Track.objects.create(event=talk_event, name='Legacy Track')
        stype = talk_event.submission_types.first()
        code = SubmitterAccessCode.objects.create(event=talk_event, code='LEGACY01')
        code.tracks.add(track)
        code.submission_types.add(stype)

        assert code.allows_track(track)
        assert not code.allows_track(Track.objects.create(event=talk_event, name='Other'))
        assert code.allows_submission_type(stype)
        form = InfoForm(event=talk_event, access_code=code)
        assert list(form.fields['track'].queryset) == [track] or form.default_values.get('track') == track
