import datetime
from decimal import Decimal
from unittest.mock import patch

import jwt
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.exceptions import PermissionDenied
from django.db import DatabaseError
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils.timezone import now
from django_scopes import scopes_disabled

from eventyay.agenda.feedback_access import TicketCheckResult, user_has_event_ticket
from eventyay.base.email import get_email_context
from eventyay.base.meetup import EVENT_TYPE_SETTING, MEETUP_EVENT_TYPE
from eventyay.base.models import (
    Checkin,
    CheckinList,
    Event,
    Order,
    OrderPosition,
    Organizer,
    Team,
)
from eventyay.base.models import Product as Item
from eventyay.base.models.auth import User as VideoUser
from eventyay.base.services.user import apply_video_jwt_contact_to_profile, build_admin_ticket_rows_by_token, get_user
from eventyay.base.services.video_join import (
    authorize_ticket_video_join,
    record_video_join_checkin,
    resolve_email_video_uid,
    select_video_position_for_user,
)
from eventyay.eventyay_common.utils import encode_email, encode_normalized_email
from eventyay.eventyay_common.video.traits_sync import sync_video_traits_for_platform_users
from eventyay.multidomain.urlreverse import build_join_video_url


User = get_user_model()


def _decode_redirect_token(location: str) -> dict:
    token = location.split('#token=', 1)[1]
    return jwt.decode(token, options={'verify_signature': False})


class MultiAttendeeVideoJoinTest(TestCase):
    @scopes_disabled()
    def setUp(self):
        super().setUp()
        self.orga = Organizer.objects.create(name='FOSSASIA', slug='fossasia')
        self.event = Event.objects.create(
            organizer=self.orga,
            name='Summit',
            slug='summit',
            date_from=datetime.datetime(2026, 12, 1, tzinfo=datetime.UTC),
            live=True,
            tickets_published=True,
            talks_published=True,
            private_testmode=False,
        )
        self.event.feature_flags['show_schedule'] = True
        self.event.save(update_fields=['feature_flags'])
        self.event.release_schedule('v1')

        self.event.settings.set('venueless_url', 'https://video.example.com/')
        self.event.settings.set('venueless_issuer', 'issuer')
        self.event.settings.set('venueless_audience', 'audience')
        self.event.settings.set('venueless_secret', 'a-test-secret-that-is-at-least-32-bytes')
        self.event.settings.set('venueless_all_products', True)

        self.standard = Item.objects.create(event=self.event, name='Standard', default_price=10, admission=True)
        self.vip = Item.objects.create(event=self.event, name='VIP', default_price=50, admission=True)
        self.merch = Item.objects.create(event=self.event, name='T-Shirt', default_price=15, admission=False)

        self.buyer = User.objects.create_user(email='buyer@example.com', password='pw')
        self.colleague = User.objects.create_user(email='colleague@example.com', password='pw')
        self.outsider = User.objects.create_user(email='outsider@example.com', password='pw')

        self.order = Order.objects.create(
            status=Order.STATUS_PAID,
            event=self.event,
            email='buyer@example.com',
            datetime=now(),
            expires=now() + datetime.timedelta(days=11),
            total=Decimal('60'),
            locale='en',
        )
        self.pos_colleague = OrderPosition.objects.create(
            order=self.order,
            positionid=1,
            product=self.vip,
            price=Decimal('50'),
            attendee_name_parts={'full_name': 'Colleague VIP'},
            attendee_email='Colleague@Example.com',
        )
        self.pos_buyer = OrderPosition.objects.create(
            order=self.order,
            positionid=2,
            product=self.standard,
            price=Decimal('10'),
            attendee_name_parts={'full_name': 'Buyer Standard'},
            attendee_email='buyer@example.com',
        )

    def _position_join_url(self, pos: OrderPosition) -> str:
        return (
            f'/{self.orga.slug}/{self.event.slug}/ticket/{self.order.code}/{pos.positionid}/'
            f'{pos.web_secret}/False/venueless/'
        )

    def test_multi_attendee_positions_get_distinct_uids_and_video_users(self):
        self.client.force_login(self.buyer)
        resp_buyer = self.client.post(self._position_join_url(self.pos_buyer))
        self.assertEqual(resp_buyer.status_code, 302)
        buyer_claims = _decode_redirect_token(resp_buyer['Location'])

        self.client.force_login(self.colleague)
        resp_colleague = self.client.post(self._position_join_url(self.pos_colleague))
        self.assertEqual(resp_colleague.status_code, 302)
        colleague_claims = _decode_redirect_token(resp_colleague['Location'])

        self.assertEqual(buyer_claims['uid'], encode_normalized_email('buyer@example.com'))
        self.assertEqual(colleague_claims['uid'], encode_normalized_email('colleague@example.com'))
        self.assertNotEqual(buyer_claims['uid'], colleague_claims['uid'])

        with scopes_disabled():
            v_buyer = get_user(event=self.event, with_token=buyer_claims)
            v_colleague = get_user(event=self.event, with_token=colleague_claims)
            self.assertNotEqual(v_buyer.pk, v_colleague.pk)

    def test_buyer_cannot_join_as_third_party_assigned_position(self):
        self.client.force_login(self.buyer)
        resp = self.client.post(self._position_join_url(self.pos_colleague))
        self.assertEqual(resp.status_code, 403)

    def test_only_assigned_attendee_can_open_position_details(self):
        url = reverse(
            'presale:event.order.position',
            kwargs={
                'organizer': self.orga.slug,
                'event': self.event.slug,
                'order': self.order.code,
                'position': self.pos_colleague.positionid,
                'secret': self.pos_colleague.web_secret,
            },
        )
        self.client.force_login(self.buyer)
        self.assertEqual(self.client.get(url).status_code, 403)
        self.client.force_login(self.colleague)
        self.assertEqual(self.client.get(url).status_code, 200)

    def test_presale_join_selects_buyers_own_position_not_colleague_vip(self):
        self.client.force_login(self.buyer)
        resp = self.client.get(f'/{self.orga.slug}/{self.event.slug}/online-video/join')
        self.assertEqual(resp.status_code, 302)
        claims = _decode_redirect_token(resp['Location'])

        self.assertEqual(claims['uid'], encode_normalized_email('buyer@example.com'))
        self.assertEqual(claims['profile'].get('display_name'), 'Buyer Standard')
        self.assertIn(f'eventyay-video-product-{self.standard.pk}', claims['traits'])
        self.assertNotIn(f'eventyay-video-product-{self.vip.pk}', claims['traits'])
        retry = self.client.get(f'/{self.orga.slug}/{self.event.slug}/online-video/join')
        self.assertEqual(retry.status_code, 302)
        with scopes_disabled():
            self.assertEqual(Checkin.objects.filter(position=self.pos_buyer, type=Checkin.TYPE_ENTRY).count(), 1)

    def test_meetup_guest_can_only_join_with_eligible_rsvp_position(self):
        self.event.settings.set(EVENT_TYPE_SETTING, MEETUP_EVENT_TYPE)
        position, _ = select_video_position_for_user(self.event, None, session_order_code=self.order.code)
        self.assertEqual(position, self.pos_buyer)

        with scopes_disabled():
            OrderPosition.objects.filter(pk=self.pos_buyer.pk).update(canceled=True)
        position, order = select_video_position_for_user(self.event, None, session_order_code=self.order.code)
        self.assertIsNone(position)
        self.assertIsNone(order)

    def test_ticket_join_rechecks_order_status_after_position_selection(self):
        with scopes_disabled():
            Order.objects.filter(pk=self.order.pk).update(status=Order.STATUS_CANCELED)

        with self.assertRaises(PermissionDenied):
            authorize_ticket_video_join(self.event, self.pos_buyer, user=self.buyer)

    def test_failed_video_checkin_allows_join_and_rolls_back_list_creation(self):
        self.client.force_login(self.buyer)
        with patch('eventyay.base.services.video_join.perform_checkin', side_effect=DatabaseError):
            response = self.client.post(self._position_join_url(self.pos_buyer))
        self.assertEqual(response.status_code, 302)
        with scopes_disabled():
            self.assertFalse(CheckinList.objects.filter(event=self.event).exists())

    def test_presale_join_denies_non_admission_and_future_venueless_start(self):
        with scopes_disabled():
            merch_order = Order.objects.create(
                status=Order.STATUS_PAID,
                event=self.event,
                email='outsider@example.com',
                datetime=now(),
                expires=now() + datetime.timedelta(days=11),
                total=Decimal('15'),
                locale='en',
            )
            OrderPosition.objects.create(order=merch_order, product=self.merch, price=Decimal('15'))

        self.client.force_login(self.outsider)
        resp = self.client.get(f'/{self.orga.slug}/{self.event.slug}/online-video/join')
        self.assertEqual(resp.status_code, 403)

        self.event.settings.set(
            'venueless_start',
            (now() + datetime.timedelta(hours=2)).isoformat(),
        )
        self.client.force_login(self.buyer)
        resp_early = self.client.get(f'/{self.orga.slug}/{self.event.slug}/online-video/join')
        self.assertEqual(resp_early.status_code, 403)

    def test_agenda_online_video_join_requires_ticket_on_public_schedule(self):
        join_url = reverse(
            'agenda:event.onlinevideo.join',
            kwargs={'organizer': self.orga.slug, 'event': self.event.slug},
        )
        self.client.force_login(self.outsider)
        resp_outsider = self.client.get(join_url)
        self.assertEqual(resp_outsider.status_code, 403)

        self.client.force_login(self.colleague)
        resp_colleague = self.client.get(join_url)
        self.assertEqual(resp_colleague.status_code, 302)
        claims = _decode_redirect_token(resp_colleague['Location'])
        self.assertIn(f'eventyay-video-product-{self.vip.pk}', claims['traits'])

        with scopes_disabled():
            team = Team.objects.create(organizer=self.orga, name='Orga', can_change_submissions=True, all_events=True)
            team.members.add(self.outsider)
        self.client.force_login(self.outsider)
        resp_orga = self.client.get(join_url)
        self.assertEqual(resp_orga.status_code, 302)

    def test_user_has_event_ticket_and_admin_lookup_support_attendee_email(self):
        self.assertEqual(user_has_event_ticket(self.colleague, self.event), TicketCheckResult.HAS_TICKET)
        self.assertEqual(user_has_event_ticket(self.outsider, self.event), TicketCheckResult.NO_TICKET)

        colleague_hash = encode_normalized_email('colleague@example.com')
        rows = build_admin_ticket_rows_by_token(self.event.pk, [colleague_hash])
        self.assertIn(colleague_hash, rows)
        self.assertEqual(rows[colleague_hash]['contact_email'].lower(), 'colleague@example.com')
        self.assertEqual(rows[colleague_hash]['order_code'], self.order.code)

    def test_agenda_join_with_hidden_schedule_and_token_placeholder(self):
        self.event.feature_flags['show_schedule'] = False
        self.event.save(update_fields=['feature_flags'])
        self.event.settings.set('venueless_url', 'https://video.example.com/custom/#token={token}')
        join_url = reverse(
            'agenda:event.onlinevideo.join',
            kwargs={'organizer': self.orga.slug, 'event': self.event.slug},
        )
        self.client.force_login(self.colleague)
        response = self.client.get(join_url)
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response['Location'].startswith('https://video.example.com/custom/#token='))
        claims = _decode_redirect_token(response['Location'])
        self.assertEqual(claims['uid'], encode_normalized_email(self.colleague.email))

    @override_settings(CACHES={'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache'}})
    def test_legacy_cached_ticket_miss_does_not_hide_attendee(self):
        token = encode_normalized_email(self.colleague.email)
        cache_key = f'video:email_hash:{self.event.pk}:{token.upper()}'
        cache.set(cache_key, '-')
        self.addCleanup(cache.delete, cache_key)
        self.assertIn(token, build_admin_ticket_rows_by_token(self.event.pk, [token]))

    @override_settings(CACHES={'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache'}})
    def test_repeated_profile_lookup_reuses_ticket_hash_miss(self):
        token = encode_normalized_email('no-ticket@example.com')
        video_user = VideoUser(event=self.event, token_id=token)
        with patch('eventyay.base.services.user.resolve_account_fields_by_token_ids', return_value={}):
            apply_video_jwt_contact_to_profile(video_user, self.event.pk, token)
            with patch('eventyay.base.services.user._order_email_hash_keys') as hash_email:
                apply_video_jwt_contact_to_profile(video_user, self.event.pk, token)
        hash_email.assert_not_called()

    def test_legacy_mixed_case_token_id_preserved(self):
        with scopes_disabled():
            mixed_user = User.objects.create_user(email='MixedCase@Example.com', password='pw')
            User.objects.filter(pk=mixed_user.pk).update(email='MixedCase@Example.com')
            mixed_user.refresh_from_db()
            legacy_uid = encode_email(mixed_user.email)
            self.assertNotEqual(legacy_uid, encode_normalized_email(mixed_user.email))
            existing_video = VideoUser.objects.create(
                event=self.event,
                token_id=legacy_uid,
                profile={'display_name': 'Legacy'},
            )
            resolved = get_user(event=self.event, with_platform_user=mixed_user)
            self.assertEqual(resolved.pk, existing_video.pk)
            self.assertEqual(resolve_email_video_uid(self.event, mixed_user.email), legacy_uid)

    def test_order_position_join_preserves_legacy_mixed_case_buyer_uid(self):
        mixed_case_order_email = 'Buyer@Example.com'
        legacy_uid = encode_email(mixed_case_order_email)
        with scopes_disabled():
            Order.objects.filter(pk=self.order.pk).update(email=mixed_case_order_email)
            VideoUser.objects.create(event=self.event, token_id=legacy_uid, profile={'display_name': 'Legacy'})

        self.client.force_login(self.buyer)
        response = self.client.post(self._position_join_url(self.pos_buyer))
        self.assertEqual(response.status_code, 302)
        self.assertEqual(_decode_redirect_token(response['Location'])['uid'], legacy_uid)

        with scopes_disabled():
            VideoUser.objects.create(
                event=self.event,
                token_id=encode_normalized_email(self.buyer.email),
                profile={'display_name': 'Current'},
            )
        response = self.client.post(self._position_join_url(self.pos_buyer))
        self.assertEqual(response.status_code, 302)
        self.assertEqual(_decode_redirect_token(response['Location'])['uid'], encode_normalized_email(self.buyer.email))

    @scopes_disabled()
    def test_attendee_email_video_link_uses_recipient_position(self):
        context = get_email_context(event=self.event, order=self.order, position=self.pos_colleague)
        link = context['join_online_event'].split('"')[1]
        claims = _decode_redirect_token(link)
        self.assertEqual(claims['uid'], encode_normalized_email(self.colleague.email))
        self.assertIn(f'eventyay-video-product-{self.vip.pk}', claims['traits'])
        self.assertNotIn(f'eventyay-video-product-{self.standard.pk}', claims['traits'])

    @scopes_disabled()
    def test_video_link_honors_supplied_position_with_buyer_email(self):
        earlier_position = self.pos_colleague
        earlier_position.attendee_email = self.order.email
        earlier_position.save(update_fields=['attendee_email'])

        link = build_join_video_url(self.event, self.order, position=self.pos_buyer)
        claims = _decode_redirect_token(link)
        self.assertIn(f'eventyay-video-product-{self.standard.pk}', claims['traits'])
        self.assertNotIn(f'eventyay-video-product-{self.vip.pk}', claims['traits'])

        OrderPosition.objects.filter(pk=self.pos_buyer.pk).update(canceled=True)
        self.assertEqual(build_join_video_url(self.event, self.order, position=self.pos_buyer), '')

    def test_email_link_selects_buyers_own_position_and_pending_checkin_recorded(self):
        with scopes_disabled():
            url = build_join_video_url(self.event, self.order)
            claims = _decode_redirect_token(url)
            self.assertEqual(claims['uid'], encode_normalized_email('buyer@example.com'))
            self.assertIn(f'eventyay-video-product-{self.standard.pk}', claims['traits'])
            self.assertNotIn(f'eventyay-video-product-{self.vip.pk}', claims['traits'])

            pending_order = Order.objects.create(
                status=Order.STATUS_PENDING,
                event=self.event,
                email='pending@example.com',
                datetime=now(),
                expires=now() + datetime.timedelta(days=11),
                total=Decimal('10'),
                locale='en',
            )
            pending_pos = OrderPosition.objects.create(
                order=pending_order,
                positionid=1,
                product=self.standard,
                price=Decimal('10'),
                attendee_email='pending@example.com',
            )
            record_video_join_checkin(self.event, pending_pos, include_pending=True)
            self.assertTrue(Checkin.objects.filter(position=pending_pos, type=Checkin.TYPE_ENTRY).exists())

    def test_team_trait_sync_resolves_normalized_video_users(self):
        with scopes_disabled():
            staff_user = User.objects.create_user(email='MixedStaff@Example.com', password='pw')
            User.objects.filter(pk=staff_user.pk).update(email='MixedStaff@Example.com')
            staff_user.refresh_from_db()
            team = Team.objects.create(organizer=self.orga, name='VideoMods', can_video_moderate=True, all_events=True)
            team.members.add(staff_user)
            video_user = VideoUser.objects.create(
                event=self.event,
                token_id=f'{encode_normalized_email(staff_user.email)}:orga',
                traits=['attendee', f'eventyay-video-event-{self.event.slug}-organizer'],
                profile={'display_name': 'Staff'},
            )
            sync_video_traits_for_platform_users(self.orga, [staff_user], force_reload=False)
            video_user.refresh_from_db()
            self.assertIn(f'eventyay-video-event-{self.event.slug}-video-moderator', video_user.traits)

    def test_position_detail_video_panel_and_future_start_email_link(self):
        self.event.tickets_published = True
        self.event.save(update_fields=['tickets_published'])
        self.event.settings.set('venueless_show_public_link', True)
        self.client.force_login(self.buyer)
        pos_url = (
            f'/{self.orga.slug}/{self.event.slug}/ticket/{self.order.code}/'
            f'{self.pos_buyer.positionid}/{self.pos_buyer.web_secret}/'
        )
        resp = self.client.get(pos_url)
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, '/venueless/')

        self.event.settings.set(
            'venueless_start',
            (now() + datetime.timedelta(hours=2)).isoformat(),
        )
        with scopes_disabled():
            future_url = build_join_video_url(self.event, self.order)
            claims = _decode_redirect_token(future_url)
            self.assertEqual(claims['uid'], encode_normalized_email('buyer@example.com'))

    def test_meetup_online_video_join_requires_eligible_owned_position(self):
        with scopes_disabled():
            self.event.settings.set('event_type', 'meetup')
            meetup_user = User.objects.create_user(email='meetup@example.com', password='pw')
            meetup_order = Order.objects.create(
                status=Order.STATUS_PAID,
                event=self.event,
                email='meetup@example.com',
                datetime=now(),
                expires=now() + datetime.timedelta(days=11),
                total=Decimal('0'),
                locale='en',
            )
            merch_pos = OrderPosition.objects.create(
                order=meetup_order,
                positionid=1,
                product=self.merch,
                price=Decimal('0'),
                attendee_email='meetup@example.com',
            )

        self.client.force_login(meetup_user)
        join_url = reverse(
            'agenda:event.onlinevideo.join',
            kwargs={'organizer': self.orga.slug, 'event': self.event.slug},
        )
        self.assertEqual(self.client.get(join_url).status_code, 403)

        with scopes_disabled():
            merch_pos.delete()
            OrderPosition.objects.create(
                order=meetup_order,
                positionid=1,
                product=self.standard,
                price=Decimal('0'),
                attendee_email='meetup@example.com',
            )
        resp_ok = self.client.get(join_url)
        self.assertEqual(resp_ok.status_code, 302)
