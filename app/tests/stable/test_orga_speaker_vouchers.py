import datetime as dt
import re
from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

import pytest
from bs4 import BeautifulSoup
from django.utils.timezone import now
from django_scopes import scope, scopes_disabled

from eventyay.base.models import (
    CartPosition,
    Event,
    Product,
    QueuedMail,
    SpeakerProfile,
    Submission,
    SubmissionType,
    Team,
    User,
    Voucher,
)
from eventyay.base.models import Organizer as Organiser
from eventyay.base.models.mail import MailTemplateRoles
from eventyay.base.models.settings import GlobalSettings
from eventyay.base.models.speaker_voucher import (
    SpeakerVoucher,
    SpeakerVoucherSettings,
    SpeakerVoucherStatus,
    usable_batch_vouchers,
)
from eventyay.base.models.submission import SubmissionStates
from eventyay.base.services.speaker_vouchers import (
    allocate_and_send_vouchers,
    assignment_needs_replacement,
    cancel_speaker_voucher,
    eligible_speaker_profiles,
    profiles_needing_voucher,
    send_speaker_vouchers_task,
    speaker_voucher_row_state,
    voucher_redeem_url,
)
from eventyay.common.exceptions import SendMailException


# Local fixtures override tests/stable/conftest.py so these Speakers-list tests
# get a CfP-capable event without a shared talk conftest under tests/stable.


@pytest.fixture
def instance_identifier():
    return GlobalSettings().get_instance_identifier()


@pytest.fixture
def organiser(instance_identifier):
    with scopes_disabled():
        o = Organiser.objects.create(name='Super Organiser', slug='superorganiser')
        Team.objects.create(
            name='Organisers',
            organizer=o,
            can_create_events=True,
            can_change_teams=True,
            can_change_organizer_settings=True,
            can_change_event_settings=True,
            can_change_submissions=True,
            can_change_vouchers=True,
        )
        Team.objects.create(
            name='Organisers and reviewers',
            organizer=o,
            can_create_events=True,
            can_change_teams=True,
            can_change_organizer_settings=True,
            can_change_event_settings=True,
            can_change_submissions=True,
            is_reviewer=True,
        )
        Team.objects.create(name='Reviewers', organizer=o, is_reviewer=True)
    return o


@pytest.fixture
def event(organiser):
    today = now()
    with scopes_disabled():
        event = Event.objects.create(
            name='Fancy testevent',
            is_public=True,
            slug='test',
            email='orga@orga.org',
            date_from=today,
            date_to=today + dt.timedelta(days=3),
            organizer=organiser,
        )
        event.feature_flags['export_html_on_release'] = False
        event.save()
        for team in organiser.teams.all():
            team.limit_events.add(event)
        event.cfp.fields['biography']['visibility'] = 'optional'
        event.cfp.save(update_fields=['fields'])
    return event


@pytest.fixture
def orga_user(event):
    with scopes_disabled():
        user = User.objects.create_user(
            password='orgapassw0rd',
            email='orgauser@orga.org',
            fullname='Orga User',
        )
        team = event.organiser.teams.filter(
            can_change_organizer_settings=True, is_reviewer=False
        ).first()
        team.members.add(user)
        team.save()
    return user


@pytest.fixture
def orga_client(orga_user, client):
    client.force_login(orga_user)
    return client


@pytest.fixture
def review_user(organiser, event):
    with scopes_disabled():
        user = User.objects.create_user(
            password='reviewpassw0rd',
            email='reviewuser@orga.org',
            fullname='Review User',
        )
        if not event.organiser:
            event.organiser = organiser
            event.save()
        team, _ = event.organiser.teams.get_or_create(
            can_change_organizer_settings=False, is_reviewer=True
        )
        team.members.add(user)
        team.save()
    return user


@pytest.fixture
def review_client(review_user, client):
    client.force_login(review_user)
    return client


@pytest.fixture
def submission_type(event):
    with scope(event=event):
        return SubmissionType.objects.create(
            name='Workshop', event=event, default_duration=60
        )


@pytest.fixture
def speaker(event):
    with scopes_disabled():
        user = User.objects.create_user(
            password='speakerpwd1!', fullname='Jane Speaker', email='jane@speaker.org'
        )
    with scope(event=event):
        SpeakerProfile.objects.create(
            user=user, event=event, biography='Best speaker in the world.'
        )
    return user


@pytest.fixture
def other_speaker(event):
    with scopes_disabled():
        user = User.objects.create_user(
            email='speaker2@example.com', password='speakerpwd1!', fullname='Krümelmonster'
        )
    with scope(event=event):
        SpeakerProfile.objects.create(user=user, event=event, biography='COOKIIIIES!!')
    return user


@pytest.fixture
def submission_data(event, submission_type):
    return {
        'title': 'Lametta im Wandel der Zeiten',
        'submission_type': submission_type,
        'description': 'Früher war es nämlich mehr. Und wir mussten es bügeln.',
        'abstract': 'Ich habe Quellen!',
        'notes': 'Und mein Enkel braucht auch noch ein Geschenk.',
        'internal_notes': 'Ich habe gestern mit dem Redner telefoniert. -- slubby',
        'content_locale': 'en',
        'event': event,
    }


@pytest.fixture
def submission(submission_data, speaker, event):
    with scope(event=event):
        sub = Submission.objects.create(**submission_data)
        sub.save()
        sub.speakers.add(speaker)
        return sub


@pytest.fixture
def other_submission(event, other_speaker):
    with scope(event=event):
        sub = Submission.objects.create(
            title='Albrecht Dürer. Sein Leben, seine Zeit',
            event=event,
            submission_type=event.cfp.default_type,
            description='1 guter Talk',
            abstract='Verstehste?',
            notes='I like cookies A LOT',
            content_locale='en',
        )
        sub.save()
        sub.speakers.add(other_speaker)
        return sub


@pytest.fixture
def confirmed_submission(submission_data, speaker, event):
    with scope(event=event):
        sub = Submission.objects.create(**submission_data)
        sub.save()
        sub.speakers.add(speaker)
        sub.accept()
        sub.confirm()
        return sub


@pytest.fixture
def speaker_voucher_batch(event):
    # Voucher is organizer-scoped; include organizer so filter/M2M queries work too.
    with scope(organizer=event.organizer, event=event):
        vouchers = [
            Voucher.objects.create(
                event=event,
                code=f'SPK{i:03d}',
                tag='speakers',
                max_usages=1,
                price_mode='set',
                value=Decimal('0.00'),
            )
            for i in range(3)
        ]
    return vouchers


@pytest.fixture
def speaker_voucher_settings(event, speaker_voucher_batch):
    with scope(event=event):
        return SpeakerVoucherSettings.objects.create(
            event=event,
            enabled=True,
            voucher_tag='speakers',
        )


@pytest.mark.django_db
def test_eligible_speakers_require_confirmed_session(
    event, speaker, submission, confirmed_submission, other_speaker, other_submission
):
    with scope(event=event):
        SpeakerProfile.objects.get_or_create(event=event, user=other_speaker)
        profiles = list(eligible_speaker_profiles(event))
        assert len(profiles) == 1
        assert profiles[0].user == speaker
        assert other_speaker not in {p.user for p in profiles}


@pytest.mark.django_db
def test_allocate_and_send_assigns_unique_vouchers(
    event, speaker, confirmed_submission, speaker_voucher_settings, speaker_voucher_batch
):
    with scope(event=event):
        profile = speaker.event_profile(event)
        profile.display_name = 'Jane at this event'
        profile.save(update_fields=['display_name'])
        result = allocate_and_send_vouchers(event, speaker_voucher_settings, [profile])
        assert result['sent'] == 1
        assert result['aborted_insufficient'] is False
        assignment = SpeakerVoucher.objects.get(speaker_profile=profile)
        assert assignment.status == SpeakerVoucherStatus.SENT
        assert assignment.voucher.tag == 'speakers'
        mail = QueuedMail.objects.get(
            event=event, template__role=MailTemplateRoles.SPEAKER_VOUCHER, sent__isnull=False
        )
        assert 'Hi Jane at this event,' in mail.text


@pytest.mark.django_db
def test_resend_reuses_same_voucher(
    event, speaker, confirmed_submission, speaker_voucher_settings, speaker_voucher_batch
):
    with scope(event=event):
        profile = speaker.event_profile(event)
        allocate_and_send_vouchers(event, speaker_voucher_settings, [profile])
        code = SpeakerVoucher.objects.get(speaker_profile=profile).voucher.code
        mails_before = QueuedMail.objects.filter(
            event=event, template__role=MailTemplateRoles.SPEAKER_VOUCHER, sent__isnull=False
        ).count()
        result = allocate_and_send_vouchers(event, speaker_voucher_settings, [profile])
        assert result['resent'] == 1
        assert result['sent'] == 0
        assert SpeakerVoucher.objects.get(speaker_profile=profile).voucher.code == code
        assert SpeakerVoucher.objects.filter(speaker_profile=profile).count() == 1
        assert (
            QueuedMail.objects.filter(
                event=event, template__role=MailTemplateRoles.SPEAKER_VOUCHER, sent__isnull=False
            ).count()
            == mails_before + 1
        )


@pytest.mark.django_db
def test_not_sent_assignment_is_retried_without_new_voucher(
    event, speaker, confirmed_submission, speaker_voucher_settings, speaker_voucher_batch
):
    with scope(event=event):
        profile = speaker.event_profile(event)
        voucher = speaker_voucher_batch[0]
        SpeakerVoucher.objects.create(
            event=event,
            speaker_profile=profile,
            voucher=voucher,
            status=SpeakerVoucherStatus.NOT_SENT,
        )
        assert profiles_needing_voucher(event).filter(pk=profile.pk).exists()
        remaining_before = speaker_voucher_settings.batch_remaining_count()
        result = allocate_and_send_vouchers(event, speaker_voucher_settings, [profile])
        assert result['sent'] == 1
        assert result['resent'] == 0
        assignment = SpeakerVoucher.objects.get(speaker_profile=profile)
        assert assignment.voucher_id == voucher.pk
        assert assignment.status == SpeakerVoucherStatus.SENT
        assert speaker_voucher_settings.batch_remaining_count() == remaining_before
        assert QueuedMail.objects.filter(
            event=event, template__role=MailTemplateRoles.SPEAKER_VOUCHER, sent__isnull=False
        ).exists()


@pytest.mark.django_db
def test_empty_batch_sends_nothing(
    event, speaker, confirmed_submission, speaker_voucher_settings
):
    """No voucher in the batch means there is nothing to copy settings from."""
    with scope(event=event):
        speaker_voucher_settings.voucher_tag = 'empty-batch'
        speaker_voucher_settings.save(update_fields=['voucher_tag'])
        profile = speaker.event_profile(event)
        result = allocate_and_send_vouchers(event, speaker_voucher_settings, [profile])
        assert result['aborted_insufficient'] is True
        assert result['created'] == 0
        assert result['sent'] == 0
        assert SpeakerVoucher.objects.filter(event=event).count() == 0
        assert not QueuedMail.objects.filter(
            event=event, template__role=MailTemplateRoles.SPEAKER_VOUCHER
        ).exists()


@pytest.mark.django_db
def test_expired_only_voucher_still_seeds_auto_created_codes(event, speaker, confirmed_submission):
    """An expired single-use code still seeds settings; new codes are not left expired."""
    with scope(event=event):
        settings_obj = SpeakerVoucherSettings.objects.create(
            event=event,
            enabled=True,
            voucher_tag='speakers',
        )
        Voucher.objects.create(
            event=event,
            code='speakersEXPIRED1',
            tag='speakers',
            max_usages=1,
            redeemed=0,
            valid_until=now() - timedelta(days=1),
            price_mode='set',
            value=Decimal('0.00'),
            block_quota=True,
            allow_ignore_quota=True,
            show_hidden_products=False,
        )
        assert settings_obj.batch_remaining_count() == 0
        profile = speaker.event_profile(event)
        result = allocate_and_send_vouchers(event, settings_obj, [profile])
        assert result['aborted_insufficient'] is False
        assert result['created'] == 1
        assert result['sent'] == 1
        assignment = SpeakerVoucher.objects.get(speaker_profile=profile)
        assert assignment.voucher.tag == 'speakers'
        assert assignment.voucher.price_mode == 'set'
        assert assignment.voucher.value == Decimal('0.00')
        assert assignment.voucher.block_quota is True
        assert assignment.voucher.allow_ignore_quota is True
        assert assignment.voucher.show_hidden_products is False
        assert assignment.voucher.max_usages == 1
        assert assignment.voucher.valid_until is None
        assert assignment.voucher.code.upper().startswith('SPEAKERS')
        assert assignment.voucher.code != 'speakersEXPIRED1'


@pytest.mark.django_db
def test_used_only_voucher_still_seeds_auto_created_codes(event, speaker, confirmed_submission):
    """A redeemed but still-valid single-use code seeds settings for new codes."""
    with scope(event=event):
        settings_obj = SpeakerVoucherSettings.objects.create(
            event=event,
            enabled=True,
            voucher_tag='speakers',
        )
        Voucher.objects.create(
            event=event,
            code='speakersUSED1',
            tag='speakers',
            max_usages=1,
            redeemed=1,
            valid_until=now() + timedelta(days=14),
            price_mode='set',
            value=Decimal('0.00'),
            block_quota=True,
            allow_ignore_quota=True,
            show_hidden_products=False,
        )
        assert settings_obj.batch_remaining_count() == 0
        profile = speaker.event_profile(event)
        result = allocate_and_send_vouchers(event, settings_obj, [profile])
        assert result['aborted_insufficient'] is False
        assert result['created'] == 1
        assert result['sent'] == 1
        assignment = SpeakerVoucher.objects.get(speaker_profile=profile)
        assert assignment.voucher.tag == 'speakers'
        assert assignment.voucher.valid_until is not None
        assert assignment.voucher.valid_until > now()
        assert assignment.voucher.code != 'speakersUSED1'


@pytest.mark.django_db
def test_multi_use_only_batch_seeds_single_use_codes(event, speaker, confirmed_submission):
    """A multi-use voucher can seed the batch; new speaker codes stay single-use."""
    with scope(event=event):
        settings_obj = SpeakerVoucherSettings.objects.create(
            event=event,
            enabled=True,
            voucher_tag='speakers',
        )
        Voucher.objects.create(
            event=event,
            code='speakersMULTI1',
            tag='speakers',
            max_usages=5,
            redeemed=0,
            price_mode='set',
            value=Decimal('0.00'),
            allow_ignore_quota=True,
        )
        # Multi-use codes are not claimable for speaker sends, so remaining is 0.
        assert settings_obj.batch_remaining_count() == 0
        profile = speaker.event_profile(event)
        result = allocate_and_send_vouchers(event, settings_obj, [profile])
        assert result['aborted_insufficient'] is False
        assert result['created'] == 1
        assert result['sent'] == 1
        assignment = SpeakerVoucher.objects.get(speaker_profile=profile)
        assert assignment.voucher.max_usages == 1
        assert assignment.voucher.redeemed == 0
        assert assignment.voucher.price_mode == 'set'
        assert assignment.voucher.value == Decimal('0.00')
        assert assignment.voucher.code != 'speakersMULTI1'


@pytest.mark.django_db
def test_allocate_does_not_create_codes_when_batch_has_enough(
    event, speaker, confirmed_submission, speaker_voucher_settings, speaker_voucher_batch
):
    with scope(organizer=event.organizer, event=event):
        profile = speaker.event_profile(event)
        total_before = Voucher.objects.filter(event=event, tag='speakers').count()
        result = allocate_and_send_vouchers(event, speaker_voucher_settings, [profile])
        assert result['sent'] == 1
        assert result['created'] == 0
        assert result['aborted_insufficient'] is False
        assert Voucher.objects.filter(event=event, tag='speakers').count() == total_before


@pytest.mark.django_db
def test_auto_created_codes_preserve_batch_prefix_casing(event, speaker, confirmed_submission):
    """Auto-created codes keep the same prefix casing as Tickets → Vouchers bulk codes."""
    with scope(organizer=event.organizer, event=event):
        # bulk_create skips Voucher.save()'s .upper(), matching the control bulk path.
        Voucher.objects.bulk_create(
            [
                Voucher(
                    event=event,
                    code='speakers_SEED01',
                    tag='speakers_',
                    max_usages=1,
                    redeemed=1,
                    price_mode='set',
                    value=Decimal('0.00'),
                )
            ]
        )
        settings_obj = SpeakerVoucherSettings.objects.create(
            event=event,
            enabled=True,
            voucher_tag='speakers_',
        )
        profile = speaker.event_profile(event)
        result = allocate_and_send_vouchers(event, settings_obj, [profile])
        assert result['created'] == 1
        assert result['sent'] == 1
        created = (
            Voucher.objects.filter(event=event, tag='speakers_')
            .exclude(code='speakers_SEED01')
            .get()
        )
        assert created.code.startswith('speakers_')
        assert not created.code.startswith('SPEAKERS_')


@pytest.mark.django_db
def test_allocate_creates_missing_codes_with_template_settings(
    event, speaker, confirmed_submission, speaker_voucher_settings, speaker_voucher_batch, other_speaker
):
    with scope(organizer=event.organizer, event=event):
        product = Product.objects.create(event=event, name='Speaker ticket', default_price=0, admission=True)
        template = speaker_voucher_batch[0]
        template.product = product
        template.price_mode = 'set'
        template.value = Decimal('0.00')
        template.block_quota = False
        template.allow_ignore_approval = True
        template.show_hidden_products = False
        template.valid_until = now() + timedelta(days=30)
        template.save()
        template.limit_products.set([product])
        # Leave only one unused code for two speakers who both need a new voucher.
        for voucher in speaker_voucher_batch[1:]:
            voucher.redeemed = 1
            voucher.save(update_fields=['redeemed'])
        SpeakerProfile.objects.get_or_create(event=event, user=other_speaker)
        confirmed_submission.speakers.add(other_speaker)
        profiles = list(eligible_speaker_profiles(event))
        assert len(profiles) == 2
        assert speaker_voucher_settings.batch_remaining_count() == 1

        result = allocate_and_send_vouchers(event, speaker_voucher_settings, profiles)
        assert result['aborted_insufficient'] is False
        assert result['created'] == 1
        assert result['sent'] == 2
        assert SpeakerVoucher.objects.filter(event=event).count() == 2
        created = (
            Voucher.objects.filter(event=event, tag='speakers')
            .exclude(pk__in=[v.pk for v in speaker_voucher_batch])
            .get()
        )
        assert created.product_id == product.pk
        assert created.price_mode == 'set'
        assert created.value == Decimal('0.00')
        assert created.allow_ignore_approval is True
        assert created.show_hidden_products is False
        assert created.valid_until == template.valid_until
        assert list(created.limit_products.all()) == [product]
        log = created.all_logentries().filter(action_type='eventyay.voucher.added').first()
        assert log is not None
        assert log.parsed_data.get('source') == 'speaker_voucher_auto_create'


@pytest.mark.django_db
def test_speaker_vouchers_page_explains_auto_create_and_confirm_count(
    orga_client, event, speaker, confirmed_submission, speaker_voucher_settings, speaker_voucher_batch
):
    with scope(event=event):
        for voucher in speaker_voucher_batch[1:]:
            voucher.redeemed = 1
            voucher.save(update_fields=['redeemed'])
        # One remaining code, but two eligible speakers would need codes if a second appears.
        # With one speaker, remaining covers the send and no create row is shown.
    response = orga_client.get(event.orga_urls.speaker_vouchers, follow=True)
    assert response.status_code == 200
    assert 'Missing codes are created automatically with the same settings as this batch.' in response.text
    assert 'speaker-voucher-remaining-value text-danger' not in response.text
    assert 'New codes to create' not in response.text


@pytest.mark.django_db
def test_speaker_vouchers_page_shows_create_count_when_short(
    orga_client, event, speaker, confirmed_submission, speaker_voucher_settings, speaker_voucher_batch, other_speaker
):
    with scope(event=event):
        for voucher in speaker_voucher_batch:
            voucher.redeemed = 1
            voucher.save(update_fields=['redeemed'])
        SpeakerProfile.objects.get_or_create(event=event, user=other_speaker)
        confirmed_submission.speakers.add(other_speaker)
    response = orga_client.get(event.orga_urls.speaker_vouchers, follow=True)
    assert response.status_code == 200
    assert 'New codes to create' in response.text
    assert '2' in response.text
    assert 'new codes will be created when you send' in response.text
    assert 'new codes will be created in Tickets → Vouchers' in response.text


@pytest.mark.django_db
def test_voucher_never_reused_across_speakers(
    event, speaker, confirmed_submission, speaker_voucher_settings, speaker_voucher_batch, other_speaker
):
    with scope(event=event):
        SpeakerProfile.objects.get_or_create(event=event, user=other_speaker)
        confirmed_submission.speakers.add(other_speaker)
        profiles = list(eligible_speaker_profiles(event))
        assert len(profiles) == 2
        result = allocate_and_send_vouchers(event, speaker_voucher_settings, profiles)
        assert result['sent'] == 2
        assert result['created'] == 0
        codes = list(SpeakerVoucher.objects.filter(event=event).values_list('voucher__code', flat=True))
        assert len(codes) == len(set(codes))


@pytest.mark.django_db
def test_speaker_voucher_mail_template_placeholders(event):
    with scope(event=event):
        template = event.get_mail_template(MailTemplateRoles.SPEAKER_VOUCHER)
        assert 'voucher_code' in template.valid_placeholders
        assert 'voucher_url' in template.valid_placeholders
        assert '{voucher_code}' in str(template.text)
        assert '{voucher_url}' in str(template.text)


@pytest.mark.django_db
def test_orga_can_open_speaker_vouchers_page(orga_client, event, speaker_voucher_batch):
    response = orga_client.get(event.orga_urls.speaker_vouchers, follow=True)
    assert response.status_code == 200
    assert 'Speaker Vouchers' in response.text
    assert 'id="event-nav"' in response.text
    assert 'Enable speaker vouchers' not in response.text
    assert 'tag=speaker' in response.text


@pytest.mark.django_db
def test_speaker_voucher_email_labels(orga_client, event, speaker_voucher_batch):
    with scope(event=event):
        template = event.get_mail_template(MailTemplateRoles.SPEAKER_VOUCHER)

    response = orga_client.get(event.orga_urls.speaker_vouchers)
    assert response.status_code == 200
    page = BeautifulSoup(response.content, 'html.parser')
    email_card = page.find('section', attrs={'aria-labelledby': 'speaker-voucher-email-heading'})
    assert email_card is not None
    assert email_card.select_one('h3').get_text(' ', strip=True) == 'Speaker Voucher Email'
    assert email_card.select_one('.speaker-voucher-label').get_text(strip=True) == 'Subject'
    assert email_card.select_one('.speaker-voucher-email-subject').get_text(strip=True) == str(template.subject)

    edit_link = email_card.find('a', href=str(template.urls.base))
    assert edit_link is not None
    edit_response = orga_client.get(edit_link['href'])
    assert edit_response.status_code == 200
    assert edit_response.context['form']['subject'].label == 'Subject'
    assert edit_response.context['form']['text'].label == 'Message'


@pytest.mark.django_db
def test_voucher_bulk_create_prefills_tag_from_query(rf, event):
    from eventyay.control.views.vouchers import VoucherBulkCreate

    request = rf.get('/vouchers/bulk_add', {'tag': 'speaker'})
    request.event = event
    view = VoucherBulkCreate()
    view.request = request
    view.object = None
    kwargs = view.get_form_kwargs()
    assert kwargs.get('initial', {}).get('tag') == 'speaker'
    assert kwargs.get('initial', {}).get('use_tag_as_prefix') is True


@pytest.mark.django_db
def test_orga_can_save_speaker_voucher_settings(orga_client, event, speaker_voucher_batch):
    response = orga_client.post(
        event.orga_urls.speaker_vouchers,
        data={'voucher_tag': 'speakers'},
        follow=True,
    )
    assert response.status_code == 200
    with scope(event=event):
        settings_obj = SpeakerVoucherSettings.objects.get(event=event)
        assert settings_obj.voucher_tag == 'speakers'


@pytest.mark.django_db
def test_orga_bulk_send_vouchers(
    orga_client, event, speaker, confirmed_submission, speaker_voucher_settings, speaker_voucher_batch, orga_user
):
    """The bulk-send endpoint dispatches a background task and returns immediately.

    We patch ``apply_async`` to run the allocation service synchronously so the
    test can still assert on the resulting DB state and activity log requestor.
    """
    from eventyay.base.models import Event as _Event
    from eventyay.base.models import SpeakerProfile as _SP
    from eventyay.base.models import User as _User
    from eventyay.base.models.speaker_voucher import SpeakerVoucherSettings as _SVS
    from eventyay.base.services.speaker_vouchers import allocate_and_send_vouchers as _asv

    def _run_sync(args, **kw):
        ev = _Event.objects.get(pk=args[0])
        sv_settings = _SVS.objects.get(pk=args[1])
        profiles = list(_SP.objects.filter(pk__in=args[2]).select_related('user'))
        user_pk = args[3] if len(args) > 3 else None
        req = _User.objects.get(pk=user_pk) if user_pk else None
        with scope(event=ev):
            _asv(ev, sv_settings, profiles, requestor=req)

    with patch(
        'eventyay.base.services.speaker_vouchers.send_speaker_vouchers_task.apply_async',
        side_effect=_run_sync,
    ):
        response = orga_client.post(event.orga_urls.speaker_vouchers_send, follow=True)

    assert response.status_code == 200
    # Page should come back immediately with the async "Sending…" message.
    assert 'Sending' in response.text and 'voucher' in response.text
    with scope(event=event):
        profile = speaker.event_profile(event)
        assignment = SpeakerVoucher.objects.get(speaker_profile=profile)
        assert assignment.status == SpeakerVoucherStatus.SENT
        assert QueuedMail.objects.filter(event=event, sent__isnull=False).exists()
        assert not profiles_needing_voucher(event).exists()
        log = assignment.logged_actions().first()
        assert log is not None
        assert log.user == orga_user


@pytest.mark.django_db
def test_orga_bulk_send_retries_not_sent_when_batch_empty(
    orga_client, event, speaker, confirmed_submission, speaker_voucher_settings, speaker_voucher_batch, orga_user
):
    """Speakers with status=not_sent already hold a voucher code.

    A bulk send retry should succeed and dispatch even when the batch has 0 spare codes.
    """
    from eventyay.base.models import Event as _Event
    from eventyay.base.models import SpeakerProfile as _SP
    from eventyay.base.models import User as _User
    from eventyay.base.models.speaker_voucher import SpeakerVoucherSettings as _SVS
    from eventyay.base.services.speaker_vouchers import allocate_and_send_vouchers as _asv

    with scope(event=event):
        profile = speaker.event_profile(event)
        voucher = speaker_voucher_batch[0]
        # Invalidate remaining batch vouchers so remaining unused count is 0
        for v in speaker_voucher_batch[1:]:
            v.redeemed = 1
            v.save(update_fields=['redeemed'])
        SpeakerVoucher.objects.create(
            event=event,
            speaker_profile=profile,
            voucher=voucher,
            status=SpeakerVoucherStatus.NOT_SENT,
        )
        assert speaker_voucher_settings.batch_remaining_count() == 0
        assert profiles_needing_voucher(event).count() == 1

    def _run_sync(args, **kw):
        ev = _Event.objects.get(pk=args[0])
        sv_settings = _SVS.objects.get(pk=args[1])
        profiles = list(_SP.objects.filter(pk__in=args[2]).select_related('user'))
        user_pk = args[3] if len(args) > 3 else None
        req = _User.objects.get(pk=user_pk) if user_pk else None
        with scope(event=ev):
            _asv(ev, sv_settings, profiles, requestor=req)

    with patch(
        'eventyay.base.services.speaker_vouchers.send_speaker_vouchers_task.apply_async',
        side_effect=_run_sync,
    ):
        response = orga_client.post(event.orga_urls.speaker_vouchers_send, follow=True)

    assert response.status_code == 200
    assert 'Sending' in response.text and 'voucher' in response.text
    with scope(event=event):
        assignment = SpeakerVoucher.objects.get(speaker_profile=profile)
        assert assignment.status == SpeakerVoucherStatus.SENT
        assert assignment.voucher_id == voucher.pk
        log = assignment.logged_actions().first()
        assert log is not None
        assert log.user == orga_user


@pytest.mark.django_db
def test_send_speaker_vouchers_task_records_requestor(
    event, speaker, confirmed_submission, speaker_voucher_settings, speaker_voucher_batch, orga_user
):
    with scope(event=event):
        profile = speaker.event_profile(event)
    send_speaker_vouchers_task(event.pk, speaker_voucher_settings.pk, [profile.pk], user_pk=orga_user.pk)
    with scope(event=event):
        assignment = SpeakerVoucher.objects.get(speaker_profile=profile)
        assert assignment.status == SpeakerVoucherStatus.SENT
        log = assignment.logged_actions().first()
        assert log is not None
        assert log.user == orga_user


@pytest.mark.django_db
def test_orga_bulk_send_aborts_when_batch_empty(
    orga_client, event, speaker, confirmed_submission, speaker_voucher_settings
):
    with scope(event=event):
        speaker_voucher_settings.voucher_tag = 'missing'
        speaker_voucher_settings.save(update_fields=['voucher_tag'])
    response = orga_client.post(event.orga_urls.speaker_vouchers_send, follow=True)
    assert response.status_code == 200
    assert 'This batch has no voucher yet' in response.text
    with scope(event=event):
        assert SpeakerVoucher.objects.filter(event=event).count() == 0


@pytest.mark.django_db
def test_voucher_redeem_url_encodes_special_characters(event):
    with scope(event=event):
        url = voucher_redeem_url(event, 'A&B+C#1')
    query = parse_qs(urlparse(url).query)
    assert query['voucher'] == ['A&B+C#1']


@pytest.mark.django_db
def test_usable_batch_excludes_vouchers_reserved_in_cart(event, speaker_voucher_batch):
    with scope(event=event):
        product = Product.objects.create(event=event, name='Ticket', default_price=0, admission=True)
        reserved = speaker_voucher_batch[0]
        CartPosition.objects.create(
            event=event,
            cart_id='speaker-voucher-cart',
            product=product,
            price=0,
            expires=now() + timedelta(minutes=30),
            voucher=reserved,
        )
        with scopes_disabled():
            usable_ids = set(usable_batch_vouchers(event, 'speakers').values_list('pk', flat=True))
        assert reserved.pk not in usable_ids
        assert usable_ids == {speaker_voucher_batch[1].pk, speaker_voucher_batch[2].pk}


@pytest.mark.django_db
def test_ineligible_speaker_with_assignment_is_not_resent(
    event, speaker, confirmed_submission, speaker_voucher_settings, speaker_voucher_batch
):
    with scope(event=event):
        profile = speaker.event_profile(event)
        allocate_and_send_vouchers(event, speaker_voucher_settings, [profile])
        confirmed_submission.state = SubmissionStates.CANCELED
        confirmed_submission.save(update_fields=['state'])
        mails_before = QueuedMail.objects.filter(
            event=event, template__role=MailTemplateRoles.SPEAKER_VOUCHER, sent__isnull=False
        ).count()
        result = allocate_and_send_vouchers(event, speaker_voucher_settings, [profile])
        assert result['skipped_ineligible'] == 1
        assert result['resent'] == 0
        assert result['sent'] == 0
        assert (
            QueuedMail.objects.filter(
                event=event, template__role=MailTemplateRoles.SPEAKER_VOUCHER, sent__isnull=False
            ).count()
            == mails_before
        )


@pytest.mark.django_db
def test_expired_assignment_is_replaced_before_retry(
    event, speaker, confirmed_submission, speaker_voucher_settings, speaker_voucher_batch
):
    with scope(event=event):
        profile = speaker.event_profile(event)
        expired = speaker_voucher_batch[0]
        expired.valid_until = now() - timedelta(days=1)
        expired.save(update_fields=['valid_until'])
        SpeakerVoucher.objects.create(
            event=event,
            speaker_profile=profile,
            voucher=expired,
            status=SpeakerVoucherStatus.NOT_SENT,
        )
        result = allocate_and_send_vouchers(event, speaker_voucher_settings, [profile])
        assert result['sent'] == 1
        assignment = SpeakerVoucher.objects.get(speaker_profile=profile)
        assert assignment.voucher_id != expired.pk
        assert assignment.status == SpeakerVoucherStatus.SENT
        assert assignment.voucher.valid_until is None or assignment.voucher.valid_until >= now()


@pytest.mark.django_db
def test_failed_synchronous_send_leaves_assignment_not_sent(
    event, speaker, confirmed_submission, speaker_voucher_settings, speaker_voucher_batch
):
    with scope(event=event):
        profile = speaker.event_profile(event)
        with patch(
            'eventyay.base.models.mail.QueuedMail.send',
            side_effect=SendMailException('smtp failed'),
        ):
            result = allocate_and_send_vouchers(event, speaker_voucher_settings, [profile])
        assert result['sent'] == 0
        assignment = SpeakerVoucher.objects.get(speaker_profile=profile)
        assert assignment.status == SpeakerVoucherStatus.NOT_SENT
        assert assignment.sent_at is None
        assert not QueuedMail.objects.filter(
            event=event, template__role=MailTemplateRoles.SPEAKER_VOUCHER
        ).exists()


@pytest.mark.django_db
def test_usable_batch_requires_single_use_unused_codes(event):
    with scope(event=event):
        multi = Voucher.objects.create(
            event=event,
            code='MULTI1',
            tag='speakers',
            max_usages=5,
            redeemed=0,
            price_mode='set',
            value=Decimal('0.00'),
        )
        used = Voucher.objects.create(
            event=event,
            code='USED2',
            tag='speakers',
            max_usages=1,
            redeemed=1,
            price_mode='set',
            value=Decimal('0.00'),
        )
        ok = Voucher.objects.create(
            event=event,
            code='OK0001',
            tag='speakers',
            max_usages=1,
            redeemed=0,
            price_mode='set',
            value=Decimal('0.00'),
        )
        with scopes_disabled():
            usable_ids = set(usable_batch_vouchers(event, 'speakers').values_list('pk', flat=True))
        assert usable_ids == {ok.pk}
        assert multi.pk not in usable_ids
        assert used.pk not in usable_ids


@pytest.mark.django_db
def test_row_state_shows_not_sent_after_failed_delivery(
    event, speaker, confirmed_submission, speaker_voucher_batch
):
    with scope(event=event):
        profile = speaker.event_profile(event)
        SpeakerVoucher.objects.create(
            event=event,
            speaker_profile=profile,
            voucher=speaker_voucher_batch[0],
            status=SpeakerVoucherStatus.NOT_SENT,
        )
        assert speaker_voucher_row_state(profile) == 'not_sent'


@pytest.mark.django_db
def test_pending_send_counts_include_expired_replacements(
    event, speaker, confirmed_submission, speaker_voucher_settings, speaker_voucher_batch, orga_user
):
    from eventyay.orga.views.speaker import SpeakerVoucherSettingsView

    with scope(event=event):
        profile = speaker.event_profile(event)
        expired = speaker_voucher_batch[0]
        expired.valid_until = now() - timedelta(days=1)
        expired.save(update_fields=['valid_until'])
        SpeakerVoucher.objects.create(
            event=event,
            speaker_profile=profile,
            voucher=expired,
            status=SpeakerVoucherStatus.NOT_SENT,
        )
        view = SpeakerVoucherSettingsView()
        view.request = type('R', (), {'event': event, 'user': orga_user})()
        recipient_count, new_needed, remaining, remaining_after, codes_to_create = (
            view._pending_send_counts(speaker_voucher_settings)
        )
        assert recipient_count == 1
        assert new_needed == 1
        assert remaining == 2
        assert remaining_after == 1
        assert codes_to_create == 0


@pytest.mark.django_db
def test_user_without_permission_cannot_access_or_send(review_client, event):
    response = review_client.get(event.orga_urls.speaker_vouchers, follow=True)
    assert response.status_code == 404

    response = review_client.post(event.orga_urls.speaker_vouchers_send, follow=True)
    assert response.status_code == 404


@pytest.mark.django_db
def test_speakers_list_hides_voucher_column_when_no_batch(
    orga_client, event, speaker, confirmed_submission
):
    response = orga_client.get(event.orga_urls.speakers, follow=True)
    assert response.status_code == 200
    assert 'speaker-voucher-cell' not in response.text


@pytest.mark.django_db
def test_speakers_list_hides_voucher_column_when_tag_cleared(
    orga_client, event, speaker, confirmed_submission, speaker_voucher_settings
):
    with scope(event=event):
        speaker_voucher_settings.enabled = True
        speaker_voucher_settings.voucher_tag = ''
        speaker_voucher_settings.save(update_fields=['enabled', 'voucher_tag'])

    response = orga_client.get(event.orga_urls.speakers, follow=True)
    assert response.status_code == 200
    assert 'speaker-voucher-cell' not in response.text


@pytest.mark.django_db
def test_speakers_list_shows_voucher_column_when_batch_selected(
    orga_client, event, speaker, confirmed_submission, speaker_voucher_settings
):
    # Legacy enabled=False must not hide the column once a batch tag is set.
    with scope(event=event):
        speaker_voucher_settings.enabled = False
        speaker_voucher_settings.save(update_fields=['enabled'])

    response = orga_client.get(event.orga_urls.speakers, follow=True)
    assert response.status_code == 200
    assert 'speaker-voucher-cell' in response.text
    assert 'Not sent' in response.text
    assert 'speaker-voucher-badge--default' in response.text
    doc = BeautifulSoup(response.content, 'html.parser')
    actions = doc.select_one('#event-nav + .talk-list-page-actions')
    assert actions is not None
    assert actions.find('a', href=str(event.orga_urls.new_speaker)) is not None
    title = doc.select_one('#event-nav .navigation-title h2')
    assert title is not None
    count = response.context['page_obj'].paginator.count
    title_text = title.get_text(' ', strip=True)
    assert title_text.startswith(f'{count} ')
    assert title_text[len(str(count)) :].strip()
    assert doc.select_one('#speaker-list-toolbar[hidden] #clear-speaker-selection') is not None
    assert doc.select_one('#speaker-list-toolbar[hidden] #speaker-bulk-send-btn') is not None
    assert 'data-action="send"' not in response.text
    assert 'speaker-checkbox' in response.text
    assert 'data-voucher-state=' in response.text
    assert 'select-all-speakers' in response.text
    assert 'id="speaker-bulk-send-btn"' in response.text
    assert 'id="speaker-voucher-bulk-confirm"' in response.text
    assert 'Emails will be sent immediately.' in response.text
    assert 'checkbox-column' in response.text
    assert 'form-check' in response.text


@pytest.mark.django_db
def test_orga_bulk_send_selected_speakers_from_list(
    orga_client, event, speaker, confirmed_submission, speaker_voucher_settings, speaker_voucher_batch
):
    from eventyay.base.models import Event as _Event
    from eventyay.base.models import SpeakerProfile as _SP
    from eventyay.base.models import User as _User
    from eventyay.base.models.speaker_voucher import SpeakerVoucherSettings as _SVS
    from eventyay.base.services.speaker_vouchers import allocate_and_send_vouchers as _asv

    def _run_sync(args, **kw):
        ev = _Event.objects.get(pk=args[0])
        sv_settings = _SVS.objects.get(pk=args[1])
        profiles = list(_SP.objects.filter(pk__in=args[2]).select_related('user'))
        user_pk = args[3] if len(args) > 3 else None
        req = _User.objects.get(pk=user_pk) if user_pk else None
        with scope(event=ev):
            _asv(ev, sv_settings, profiles, requestor=req)

    with scope(event=event):
        profile = speaker.event_profile(event)

    with patch(
        'eventyay.base.services.speaker_vouchers.send_speaker_vouchers_task.apply_async',
        side_effect=_run_sync,
    ):
        response = orga_client.post(
            event.orga_urls.speaker_vouchers_send,
            {
                'profile_ids': [str(profile.pk)],
                'next': event.orga_urls.speakers,
            },
            follow=True,
        )

    assert response.status_code == 200
    assert any(event.orga_urls.speakers in url for url, _status in response.redirect_chain)
    with scope(event=event):
        assert SpeakerVoucher.objects.filter(
            speaker_profile=profile, status=SpeakerVoucherStatus.SENT
        ).exists()


@pytest.mark.django_db
def test_orga_bulk_send_selected_speakers_can_resend(
    orga_client, event, speaker, confirmed_submission, speaker_voucher_settings, speaker_voucher_batch
):
    from eventyay.base.models import Event as _Event
    from eventyay.base.models import SpeakerProfile as _SP
    from eventyay.base.models import User as _User
    from eventyay.base.models.speaker_voucher import SpeakerVoucherSettings as _SVS
    from eventyay.base.services.speaker_vouchers import allocate_and_send_vouchers as _asv

    def _run_sync(args, **kw):
        ev = _Event.objects.get(pk=args[0])
        sv_settings = _SVS.objects.get(pk=args[1])
        profiles = list(_SP.objects.filter(pk__in=args[2]).select_related('user'))
        user_pk = args[3] if len(args) > 3 else None
        req = _User.objects.get(pk=user_pk) if user_pk else None
        with scope(event=ev):
            return _asv(ev, sv_settings, profiles, requestor=req)

    with scope(event=event):
        profile = speaker.event_profile(event)
        allocate_and_send_vouchers(event, speaker_voucher_settings, [profile])
        assignment = SpeakerVoucher.objects.get(speaker_profile=profile)
        code = assignment.voucher.code
        mail_count = QueuedMail.objects.filter(event=event).count()

    with patch(
        'eventyay.base.services.speaker_vouchers.send_speaker_vouchers_task.apply_async',
        side_effect=_run_sync,
    ):
        response = orga_client.post(
            event.orga_urls.speaker_vouchers_send,
            {
                'profile_ids': [str(profile.pk)],
                'next': event.orga_urls.speakers,
            },
            follow=True,
        )

    assert response.status_code == 200
    with scope(event=event):
        assignment.refresh_from_db()
        assert assignment.voucher.code == code
        assert QueuedMail.objects.filter(event=event).count() > mail_count


@pytest.mark.django_db
def test_orga_can_cancel_speaker_voucher(
    orga_client, event, speaker, confirmed_submission, speaker_voucher_settings, speaker_voucher_batch
):
    with scope(event=event):
        profile = speaker.event_profile(event)
        allocate_and_send_vouchers(event, speaker_voucher_settings, [profile])
        assignment = SpeakerVoucher.objects.get(speaker_profile=profile)
        # Withdraw the confirmed session so Cancel is the UI action
        confirmed_submission.cancel(force=True)
        assignment.voucher.refresh_from_db()
        cancel_url = profile.orga_urls.voucher_cancel

    response = orga_client.post(cancel_url, follow=True)
    assert response.status_code == 200
    with scope(event=event):
        assignment = SpeakerVoucher.objects.select_related('voucher', 'speaker_profile').get(
            speaker_profile=profile
        )
        assert assignment.voucher.valid_until is not None
        assert assignment.logged_actions().filter(action_type='eventyay.speaker.voucher.cancelled').exists()
        assert speaker_voucher_row_state(assignment.speaker_profile) == 'cancelled'


@pytest.mark.django_db
def test_cancel_refuses_claimed_voucher(
    event, speaker, confirmed_submission, speaker_voucher_settings, speaker_voucher_batch
):
    with scope(event=event):
        profile = speaker.event_profile(event)
        allocate_and_send_vouchers(event, speaker_voucher_settings, [profile])
        assignment = SpeakerVoucher.objects.select_related('voucher').get(speaker_profile=profile)
        assignment.voucher.redeemed = 1
        assignment.voucher.save(update_fields=['redeemed'])
        with pytest.raises(ValueError, match='claimed'):
            cancel_speaker_voucher(assignment)
        assignment.refresh_from_db()
        assignment.voucher.refresh_from_db()
        assert assignment.voucher.valid_until is None
        assert assignment.status == SpeakerVoucherStatus.CLAIMED
        # Reload like the Speakers list (select_related) so row state sees committed claim data.
        profile = SpeakerProfile.objects.select_related(
            'user', 'voucher_assignment', 'voucher_assignment__voucher'
        ).get(pk=profile.pk)
        assert speaker_voucher_row_state(profile) == 'claimed'


@pytest.mark.django_db
def test_cancel_raises_when_already_expired(
    event, speaker, confirmed_submission, speaker_voucher_settings, speaker_voucher_batch
):
    with scope(event=event):
        profile = speaker.event_profile(event)
        allocate_and_send_vouchers(event, speaker_voucher_settings, [profile])
        assignment = SpeakerVoucher.objects.select_related('voucher').get(speaker_profile=profile)
        assignment.voucher.valid_until = now() - timedelta(seconds=1)
        assignment.voucher.save(update_fields=['valid_until'])
        with pytest.raises(ValueError, match='already_expired'):
            cancel_speaker_voucher(assignment)


@pytest.mark.django_db
def test_assignment_needs_replacement_at_exact_expiry(
    event, speaker, confirmed_submission, speaker_voucher_settings, speaker_voucher_batch
):
    with scope(event=event):
        profile = speaker.event_profile(event)
        allocate_and_send_vouchers(event, speaker_voucher_settings, [profile])
        assignment = SpeakerVoucher.objects.select_related('voucher').get(speaker_profile=profile)
        assignment.voucher.valid_until = now()
        assignment.voucher.save(update_fields=['valid_until'])
        assert assignment_needs_replacement(assignment) is True


@pytest.mark.django_db
def test_orga_cancel_already_expired_reports_info(
    orga_client, event, speaker, confirmed_submission, speaker_voucher_settings, speaker_voucher_batch
):
    with scope(event=event):
        profile = speaker.event_profile(event)
        allocate_and_send_vouchers(event, speaker_voucher_settings, [profile])
        assignment = SpeakerVoucher.objects.select_related('voucher').get(speaker_profile=profile)
        assignment.voucher.valid_until = now() - timedelta(seconds=1)
        assignment.voucher.save(update_fields=['valid_until'])
        url = profile.orga_urls.voucher_cancel

    response = orga_client.post(url, follow=True)
    assert response.status_code == 200
    assert b'already expired' in response.content.lower()


@pytest.mark.django_db
def test_bulk_send_rejects_invalid_profile_ids(
    orga_client, event, speaker_voucher_settings, speaker_voucher_batch
):
    with patch(
        'eventyay.base.services.speaker_vouchers.send_speaker_vouchers_task.apply_async'
    ) as apply_async:
        response = orga_client.post(
            event.orga_urls.speaker_vouchers_send,
            {
                'profile_ids': ['invalid'],
                'next': event.orga_urls.speakers,
            },
            follow=True,
        )

    assert response.status_code == 200
    apply_async.assert_not_called()
    assert b'No valid speakers were selected' in response.content


@pytest.mark.django_db
def test_bulk_send_skips_speakers_without_email_in_preflight(
    orga_client, event, speaker, confirmed_submission, speaker_voucher_settings, speaker_voucher_batch
):
    with scope(event=event):
        profile = speaker.event_profile(event)
        speaker.email = ''
        speaker.save(update_fields=['email'])

    with patch(
        'eventyay.base.services.speaker_vouchers.send_speaker_vouchers_task.apply_async'
    ) as apply_async:
        response = orga_client.post(
            event.orga_urls.speaker_vouchers_send,
            {
                'profile_ids': [str(profile.pk)],
                'next': event.orga_urls.speakers,
            },
            follow=True,
        )

    assert response.status_code == 200
    apply_async.assert_not_called()
    assert b'None of the selected speakers can receive a voucher email' in response.content


@pytest.mark.django_db
def test_reviewer_cannot_cancel_speaker_voucher(
    review_client, event, speaker, confirmed_submission, speaker_voucher_settings, speaker_voucher_batch
):
    with scope(event=event):
        profile = speaker.event_profile(event)
        allocate_and_send_vouchers(event, speaker_voucher_settings, [profile])
        cancel_url = profile.orga_urls.voucher_cancel

    response = review_client.post(cancel_url, follow=True)
    assert response.status_code == 404


@pytest.mark.django_db
def test_voucher_sort_ignored_when_no_batch(
    orga_client, event, speaker, confirmed_submission
):
    response = orga_client.get(f'{event.orga_urls.speakers}?sort=voucher_sort', follow=True)
    assert response.status_code == 200
    assert 'speaker-voucher-cell' not in response.text


@pytest.mark.django_db
def test_voucher_sort_works_when_batch_selected(
    orga_client, event, speaker, confirmed_submission, speaker_voucher_settings, speaker_voucher_batch, other_speaker
):
    with scope(event=event):
        SpeakerProfile.objects.get_or_create(event=event, user=other_speaker)
        confirmed_submission.speakers.add(other_speaker)
        sent_profile = speaker.event_profile(event)
        not_sent_profile = other_speaker.event_profile(event)
        allocate_and_send_vouchers(event, speaker_voucher_settings, [sent_profile])
        assert SpeakerVoucher.objects.get(speaker_profile=sent_profile).status == SpeakerVoucherStatus.SENT

    response = orga_client.get(f'{event.orga_urls.speakers}?sort=voucher_sort', follow=True)
    assert response.status_code == 200
    assert 'speaker-voucher-cell' in response.text
    # Display order: Sent before Not sent (raw status strings would put not_sent first).
    profile_ids = re.findall(r'data-profile-id="(\d+)"', response.text)
    assert str(sent_profile.pk) in profile_ids
    assert str(not_sent_profile.pk) in profile_ids
    assert profile_ids.index(str(sent_profile.pk)) < profile_ids.index(str(not_sent_profile.pk))


@pytest.mark.django_db
def test_speakers_list_voucher_column_query_count_is_bounded(
    orga_client, event, speaker, confirmed_submission, speaker_voucher_settings, speaker_voucher_batch
):
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    with scope(event=event):
        profile = speaker.event_profile(event)
        allocate_and_send_vouchers(event, speaker_voucher_settings, [profile])

    with CaptureQueriesContext(connection) as ctx:
        response = orga_client.get(event.orga_urls.speakers, follow=True)

    assert response.status_code == 200
    assert 'speaker-voucher-cell' in response.text
    # Bound avoids per-row refresh_claimed_status / refresh_from_db on the Speakers list.
    assert len(ctx.captured_queries) < 80


@pytest.mark.django_db
def test_bulk_send_requires_voucher_permission(
    client, event, speaker, confirmed_submission, speaker_voucher_settings, speaker_voucher_batch
):
    with scopes_disabled():
        user = User.objects.create_user(email='talkonly@orga.org', password='orgapassw0rd')
        team = event.organiser.teams.create(
            name='Talk only', all_events=True, can_change_submissions=True, can_change_vouchers=False
        )
        team.members.add(user)
    client.force_login(user)

    assert client.get(event.orga_urls.speaker_vouchers).status_code == 404
    response = client.post(event.orga_urls.speaker_vouchers_send)

    assert response.status_code == 404
    with scope(organizer=event.organizer, event=event):
        assert Voucher.objects.filter(event=event, tag='speakers').count() == len(speaker_voucher_batch)
        assert not SpeakerVoucher.objects.filter(event=event).exists()
