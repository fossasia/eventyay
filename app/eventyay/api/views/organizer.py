from decimal import Decimal

import django_filters
from django.db import transaction
from django.db.models import Count, Exists, OuterRef
from django.shortcuts import get_object_or_404
from django.utils.functional import cached_property
from django.utils.translation import gettext as _
from django_filters.rest_framework import DjangoFilterBackend, FilterSet
from django_scopes import scopes_disabled
from drf_spectacular.utils import extend_schema, extend_schema_view
from rest_framework import (
    filters,
    mixins,
    serializers,
    status,
    views,
    viewsets,
)
from rest_framework.decorators import action
from rest_framework.exceptions import MethodNotAllowed, PermissionDenied
from rest_framework.mixins import CreateModelMixin, DestroyModelMixin
from rest_framework.permissions import SAFE_METHODS
from rest_framework.response import Response
from rest_framework.viewsets import GenericViewSet

from eventyay.api.auth.permission import _TOKEN_AUTH_TYPES
from eventyay.api.auth.team_members import (
    ensure_can_delete_team,
    ensure_can_invite_to_team,
    ensure_can_manage_team,
    ensure_can_manage_team_members,
    ensure_can_mint_team_token,
    ensure_can_remove_team_member,
    ensure_core_team_keeps_a_member,
)
from eventyay.api.models import OAuthAccessToken
from eventyay.api.serializers.organizer import (
    DeviceSerializer,
    GiftCardSerializer,
    GiftCardTransactionSerializer,
    OrganizerErrorResponseSerializer,
    OrganizerFollowersResponseSerializer,
    OrganizerFollowResponseSerializer,
    OrganizerSerializer,
    OrganizerSetDefaultResponseSerializer,
    OrganizerSettingsSerializer,
    OrganizerUnfollowResponseSerializer,
    SeatingPlanSerializer,
    TeamAPITokenSerializer,
    TeamInviteSerializer,
    TeamMemberSerializer,
    TeamSerializer,
)
from eventyay.base.entitlements import check_entitlement
from eventyay.base.models import (
    Device,
    GiftCard,
    GiftCardTransaction,
    Organizer,
    OrganizerFollower,
    SeatingPlan,
    Team,
    TeamAPIToken,
    TeamInvite,
    User,
)
from eventyay.base.services.organizer_creation import lock_core_team_memberships
from eventyay.base.settings import SETTINGS_AFFECTING_CSS
from eventyay.helpers.dicts import merge_dicts
from eventyay.presale.style import regenerate_organizer_css


@extend_schema_view(
    list=extend_schema(
        summary='List Organizers',
        description='Returns organizers available to the authenticated user or API credential.',
        tags=['organizers'],
        responses={
            200: OrganizerSerializer(many=True),
            401: OrganizerErrorResponseSerializer,
            403: OrganizerErrorResponseSerializer,
        },
    ),
    retrieve=extend_schema(
        summary='Show Organizer',
        description='Returns an organizer identified by its slug.',
        tags=['organizers'],
        responses={
            200: OrganizerSerializer,
            401: OrganizerErrorResponseSerializer,
            403: OrganizerErrorResponseSerializer,
        },
    ),
)
class OrganizerViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = OrganizerSerializer
    queryset = Organizer.objects.none()
    lookup_field = 'slug'
    lookup_url_kwarg = 'organizer'
    lookup_value_regex = '[^/]+'
    filter_backends = (filters.OrderingFilter,)
    ordering = ('slug',)
    ordering_fields = ('name', 'slug')

    def get_queryset(self):
        """Return organizers accessible to the caller, filtered by the method's API entitlement."""
        follower_subquery = Exists(
            OrganizerFollower.objects.filter(organizer=OuterRef('pk'), user=self.request.user)
        ) if self.request.user.is_authenticated else None

        if self.request.user.is_authenticated:
            if self.request.user.has_active_staff_session(self.request.session.session_key):
                qs = Organizer.objects.all()
            elif isinstance(self.request.auth, OAuthAccessToken):
                qs = Organizer.objects.filter(
                    pk__in=self.request.user.teams.values_list('organizer', flat=True)
                ).filter(pk__in=self.request.auth.organizers.values_list('pk', flat=True))
            else:
                qs = Organizer.objects.filter(pk__in=self.request.user.teams.values_list('organizer', flat=True))
        elif hasattr(self.request.auth, 'organizer_id'):
            qs = Organizer.objects.filter(pk=self.request.auth.organizer_id)
        else:
            qs = Organizer.objects.filter(pk=self.request.auth.team.organizer_id)

        if isinstance(self.request.auth, (*_TOKEN_AUTH_TYPES, OAuthAccessToken)):
            capability = 'api.read' if self.request.method in SAFE_METHODS else 'api.write'
            allowed_ids = [
                org.pk for org in qs
                if check_entitlement(org, capability).allowed
            ]
            qs = qs.filter(pk__in=allowed_ids)

        qs = qs.annotate(_follower_count=Count('followers', distinct=True))
        if follower_subquery is not None:
            qs = qs.annotate(_is_following=follower_subquery)
        return qs

    @extend_schema(
        summary='Follow Organizer',
        description='Follows an organizer for an authenticated user with access to it.',
        tags=['organizers'],
        auth=[{'cookieAuth': []}, {'oauth2': ['write']}],
        request=None,
        responses={
            200: OrganizerFollowResponseSerializer,
            401: OrganizerErrorResponseSerializer,
            403: OrganizerErrorResponseSerializer,
        },
    )
    @action(detail=True, methods=['post'], url_path='follow')
    def follow(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return Response({'detail': _('Authentication required.')}, status=status.HTTP_401_UNAUTHORIZED)
        if not request.user.is_active:
            return Response({'detail': _('Your account is not active.')}, status=status.HTTP_403_FORBIDDEN)
        organizer = self.get_object()
        if not organizer.settings.get('community_follow_enabled', as_type=bool, default=True):
            return Response(
                {'detail': _('Following is not enabled for this organizer.')},
                status=status.HTTP_403_FORBIDDEN,
            )
        created = OrganizerFollower.objects.get_or_create(user=request.user, organizer=organizer)[1]
        return Response({'following': True, 'created': created}, status=status.HTTP_200_OK)

    @extend_schema(
        summary='Unfollow Organizer',
        description='Stops following an organizer for an authenticated user with access to it.',
        tags=['organizers'],
        auth=[{'cookieAuth': []}, {'oauth2': ['write']}],
        request=None,
        responses={
            200: OrganizerUnfollowResponseSerializer,
            401: OrganizerErrorResponseSerializer,
            403: OrganizerErrorResponseSerializer,
        },
    )
    @action(detail=True, methods=['post'], url_path='unfollow')
    def unfollow(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return Response({'detail': _('Authentication required.')}, status=status.HTTP_401_UNAUTHORIZED)
        organizer = self.get_object()
        deleted = OrganizerFollower.objects.filter(user=request.user, organizer=organizer).delete()[0]
        return Response({'following': False, 'deleted': deleted > 0}, status=status.HTTP_200_OK)

    @extend_schema(
        summary='Set Default Organizer',
        description='Sets this organizer as the default organizer for the currently authenticated user.',
        tags=['organizers'],
        auth=[{'cookieAuth': []}, {'oauth2': ['write']}],
        request=None,
        responses={
            200: OrganizerSetDefaultResponseSerializer,
            401: OrganizerErrorResponseSerializer,
            403: OrganizerErrorResponseSerializer,
        },
    )
    @action(detail=True, methods=['post'], url_path='set-default')
    def set_default(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return Response({'detail': _('Authentication required.')}, status=status.HTTP_401_UNAUTHORIZED)
        organizer = self.get_object()
        if not request.user.teams.filter(organizer=organizer).exists():
            return Response(
                {'detail': _('You cannot set an organizer as default if you are not a member.')},
                status=status.HTTP_403_FORBIDDEN,
            )
        request.user.default_organizer = organizer
        request.user.save(update_fields=['default_organizer'])
        return Response({'status': 'ok', 'default_organizer': organizer.slug}, status=status.HTTP_200_OK)

    @extend_schema(
        summary='Show Organizer Follower Status',
        description=(
            'Returns the organizer follower count when it is visible and whether '
            'the authenticated user follows the organizer.'
        ),
        tags=['organizers'],
        responses={
            200: OrganizerFollowersResponseSerializer,
            401: OrganizerErrorResponseSerializer,
            403: OrganizerErrorResponseSerializer,
        },
    )
    @action(detail=True, methods=['get'], url_path='followers')
    def followers(self, request, *args, **kwargs):
        organizer = self.get_object()
        show_count = organizer.settings.get('community_show_follower_count', as_type=bool, default=True)
        count = OrganizerFollower.objects.filter(organizer=organizer).count() if show_count else None
        is_following = False
        if request.user.is_authenticated:
            is_following = OrganizerFollower.objects.filter(organizer=organizer, user=request.user).exists()
        return Response({
            'follower_count': count,
            'is_following': is_following,
        })


class SeatingPlanViewSet(viewsets.ModelViewSet):
    serializer_class = SeatingPlanSerializer
    queryset = SeatingPlan.objects.none()
    permission = 'can_change_organizer_settings'
    write_permission = 'can_change_organizer_settings'

    def get_queryset(self):
        return self.request.organizer.seating_plans.order_by('name')

    def get_serializer_context(self):
        ctx = super().get_serializer_context()
        ctx['organizer'] = self.request.organizer
        return ctx

    @transaction.atomic()
    def perform_create(self, serializer):
        inst = serializer.save(organizer=self.request.organizer)
        self.request.organizer.log_action(
            'eventyay.seatingplan.added',
            user=self.request.user,
            auth=self.request.auth,
            data=merge_dicts(self.request.data, {'id': inst.pk}),
        )

    @transaction.atomic()
    def perform_update(self, serializer):
        if serializer.instance.events.exists() or serializer.instance.subevents.exists():
            raise PermissionDenied('This plan can not be changed while it is in use for an event.')
        inst = serializer.save(organizer=self.request.organizer)
        self.request.organizer.log_action(
            'eventyay.seatingplan.changed',
            user=self.request.user,
            auth=self.request.auth,
            data=merge_dicts(self.request.data, {'id': serializer.instance.pk}),
        )
        return inst

    @transaction.atomic()
    def perform_destroy(self, instance):
        if instance.events.exists() or instance.subevents.exists():
            raise PermissionDenied('This plan can not be deleted while it is in use for an event.')
        instance.log_action(
            'eventyay.seatingplan.deleted',
            user=self.request.user,
            auth=self.request.auth,
            data={'id': instance.pk},
        )
        instance.delete()


with scopes_disabled():

    class GiftCardFilter(FilterSet):
        secret = django_filters.CharFilter(field_name='secret', lookup_expr='iexact')

        class Meta:
            model = GiftCard
            fields = ['secret', 'testmode']


class GiftCardViewSet(viewsets.ModelViewSet):
    serializer_class = GiftCardSerializer
    queryset = GiftCard.objects.none()
    permission = 'can_manage_gift_cards'
    write_permission = 'can_manage_gift_cards'
    filter_backends = (DjangoFilterBackend,)
    filterset_class = GiftCardFilter

    def get_queryset(self):
        return self.request.organizer.issued_gift_cards.all()

    def get_serializer_context(self):
        ctx = super().get_serializer_context()
        ctx['organizer'] = self.request.organizer
        return ctx

    @transaction.atomic()
    def perform_create(self, serializer):
        value = serializer.validated_data.pop('value')
        inst = serializer.save(issuer=self.request.organizer)
        inst.transactions.create(value=value)
        inst.log_action(
            'eventyay.giftcards.transaction.manual',
            user=self.request.user,
            auth=self.request.auth,
            data=merge_dicts(self.request.data, {'id': inst.pk}),
        )

    @transaction.atomic()
    def perform_update(self, serializer):
        GiftCard.objects.select_for_update().get(pk=self.get_object().pk)
        old_value = serializer.instance.value
        value = serializer.validated_data.pop('value')
        inst = serializer.save(
            secret=serializer.instance.secret,
            currency=serializer.instance.currency,
            testmode=serializer.instance.testmode,
        )
        diff = value - old_value
        inst.transactions.create(value=diff)
        inst.log_action(
            'eventyay.giftcards.transaction.manual',
            user=self.request.user,
            auth=self.request.auth,
            data={'value': diff},
        )
        return inst

    @action(detail=True, methods=['POST'])
    @transaction.atomic()
    def transact(self, request, **kwargs):
        gc = GiftCard.objects.select_for_update().get(pk=self.get_object().pk)
        value = serializers.DecimalField(max_digits=10, decimal_places=2).to_internal_value(request.data.get('value'))
        text = serializers.CharField(allow_blank=True, allow_null=True).to_internal_value(request.data.get('text', ''))
        if gc.value + value < Decimal('0.00'):
            return Response(
                {'value': ['The gift card does not have sufficient credit for this operation.']},
                status=status.HTTP_409_CONFLICT,
            )
        gc.transactions.create(value=value, text=text)
        gc.log_action(
            'eventyay.giftcards.transaction.manual',
            user=self.request.user,
            auth=self.request.auth,
            data={'value': value, 'text': text},
        )
        return Response(GiftCardSerializer(gc).data, status=status.HTTP_200_OK)

    def perform_destroy(self, instance):
        raise MethodNotAllowed('Gift cards cannot be deleted.')


class GiftCardTransactionViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = GiftCardTransactionSerializer
    queryset = GiftCardTransaction.objects.none()
    permission = 'can_manage_gift_cards'
    write_permission = 'can_manage_gift_cards'

    @cached_property
    def giftcard(self):
        return get_object_or_404(self.request.organizer.issued_gift_cards.all(), pk=self.kwargs.get('giftcard'))

    def get_queryset(self):
        return self.giftcard.transactions.select_related('order', 'order__event')


class TeamViewSet(viewsets.ModelViewSet):
    serializer_class = TeamSerializer
    queryset = Team.objects.none()
    permission = 'can_change_teams'
    write_permission = 'can_change_teams'

    def get_queryset(self):
        return self.request.organizer.teams.order_by('pk')

    def get_serializer_context(self):
        ctx = super().get_serializer_context()
        ctx['organizer'] = self.request.organizer
        return ctx

    def check_object_permissions(self, request, obj):
        super().check_object_permissions(request, obj)
        if request.method not in SAFE_METHODS:
            ensure_can_manage_team(request, obj, organizer=self.request.organizer)

    @transaction.atomic()
    def perform_create(self, serializer):
        inst = serializer.save(organizer=self.request.organizer)
        inst.log_action(
            'eventyay.team.created',
            user=self.request.user,
            auth=self.request.auth,
            data=merge_dicts(self.request.data, {'id': inst.pk}),
        )

    @transaction.atomic()
    def update(self, request, *args, **kwargs):
        partial = kwargs.pop('partial', False)
        lookup_url_kwarg = self.lookup_url_kwarg or self.lookup_field
        instance = get_object_or_404(
            self.get_queryset().select_for_update(),
            **{self.lookup_field: self.kwargs[lookup_url_kwarg]},
        )
        self.check_object_permissions(request, instance)
        serializer = self.get_serializer(instance, data=request.data, partial=partial)
        serializer.is_valid(raise_exception=True)
        self.perform_update(serializer)
        if getattr(instance, '_prefetched_objects_cache', None):
            instance._prefetched_objects_cache = {}
        return Response(serializer.data)

    @transaction.atomic()
    def perform_update(self, serializer):
        locked_team = get_object_or_404(
            Team.objects.select_for_update(),
            organizer=self.request.organizer,
            pk=serializer.instance.pk,
        )
        ensure_can_manage_team(self.request, locked_team, organizer=self.request.organizer)
        serializer.instance = locked_team
        inst = serializer.save()
        inst.log_action(
            'eventyay.team.changed',
            user=self.request.user,
            auth=self.request.auth,
            data=self.request.data,
        )
        return inst

    @transaction.atomic()
    def perform_destroy(self, instance):
        locked_team = get_object_or_404(
            Team.objects.select_for_update(),
            organizer=self.request.organizer,
            pk=instance.pk,
        )
        ensure_can_manage_team(self.request, locked_team, organizer=self.request.organizer)
        if locked_team.is_core_team:
            raise PermissionDenied(_('The Core Organizing Team cannot be deleted.'))
        ensure_can_delete_team(self.request, locked_team)
        locked_team.log_action('eventyay.team.deleted', user=self.request.user, auth=self.request.auth)
        locked_team.delete()


class TeamMemberViewSet(DestroyModelMixin, viewsets.ReadOnlyModelViewSet):
    serializer_class = TeamMemberSerializer
    queryset = User.objects.none()
    permission = 'can_change_teams'
    write_permission = 'can_change_teams'

    @cached_property
    def team(self):
        return get_object_or_404(self.request.organizer.teams, pk=self.kwargs.get('team'))

    def get_queryset(self):
        return self.team.members.all()

    def get_serializer_context(self):
        ctx = super().get_serializer_context()
        ctx['organizer'] = self.request.organizer
        return ctx

    @transaction.atomic()
    def perform_destroy(self, instance):
        locked_team = get_object_or_404(
            Team.objects.select_for_update(),
            organizer=self.request.organizer,
            pk=self.team.pk,
        )
        ensure_can_manage_team_members(self.request, locked_team)
        ensure_can_remove_team_member(self.request, locked_team, instance)
        if locked_team.is_core_team:
            lock_core_team_memberships(Team.objects.filter(pk=locked_team.pk))
            instance.refresh_from_db(fields=['email'])
        ensure_core_team_keeps_a_member(locked_team, instance)
        locked_team.members.remove(instance)
        locked_team.log_action(
            'eventyay.team.member.removed',
            user=self.request.user,
            auth=self.request.auth,
            data={'email': instance.email, 'user': instance.pk},
        )


class TeamInviteViewSet(CreateModelMixin, DestroyModelMixin, viewsets.ReadOnlyModelViewSet):
    serializer_class = TeamInviteSerializer
    queryset = TeamInvite.objects.none()
    permission = 'can_change_teams'
    write_permission = 'can_change_teams'

    @cached_property
    def team(self):
        return get_object_or_404(self.request.organizer.teams, pk=self.kwargs.get('team'))

    def get_queryset(self):
        return self.team.invites.order_by('email')

    def get_serializer_context(self):
        ctx = super().get_serializer_context()
        ctx['organizer'] = self.request.organizer
        ctx['team'] = self.team
        ctx['log_kwargs'] = {
            'user': self.request.user,
            'auth': self.request.auth,
        }
        return ctx

    @transaction.atomic()
    def perform_destroy(self, instance):
        locked_team = get_object_or_404(
            Team.objects.select_for_update(),
            organizer=self.request.organizer,
            pk=self.team.pk,
        )
        ensure_can_manage_team_members(self.request, locked_team)
        locked_team.log_action(
            'eventyay.team.invite.deleted',
            user=self.request.user,
            auth=self.request.auth,
            data={
                'email': instance.email,
            },
        )
        instance.delete()

    @transaction.atomic()
    def perform_create(self, serializer):
        locked_team = get_object_or_404(
            Team.objects.select_for_update(),
            organizer=self.request.organizer,
            pk=self.team.pk,
        )
        ensure_can_manage_team_members(self.request, locked_team)
        ensure_can_invite_to_team(self.request, locked_team, serializer.validated_data.get('email', ''))
        serializer.save(team=locked_team)


class TeamAPITokenViewSet(CreateModelMixin, DestroyModelMixin, viewsets.ReadOnlyModelViewSet):
    serializer_class = TeamAPITokenSerializer
    queryset = TeamAPIToken.objects.none()
    permission = 'can_change_teams'
    write_permission = 'can_change_teams'

    @cached_property
    def team(self):
        return get_object_or_404(self.request.organizer.teams, pk=self.kwargs.get('team'))

    def get_queryset(self):
        return self.team.tokens.order_by('name')

    def get_serializer_context(self):
        ctx = super().get_serializer_context()
        ctx['organizer'] = self.request.organizer
        ctx['team'] = self.team
        ctx['log_kwargs'] = {
            'user': self.request.user,
            'auth': self.request.auth,
        }
        return ctx

    @transaction.atomic()
    def perform_destroy(self, instance):
        locked_team = get_object_or_404(
            Team.objects.select_for_update(),
            organizer=self.request.organizer,
            pk=self.team.pk,
        )
        ensure_can_manage_team_members(self.request, locked_team)
        instance.active = False
        instance.save()
        locked_team.log_action(
            'eventyay.team.token.deleted',
            user=self.request.user,
            auth=self.request.auth,
            data={
                'name': instance.name,
            },
        )

    @transaction.atomic()
    def perform_create(self, serializer):
        locked_team = get_object_or_404(
            Team.objects.select_for_update(),
            organizer=self.request.organizer,
            pk=self.team.pk,
        )
        ensure_can_manage_team_members(self.request, locked_team)
        ensure_can_mint_team_token(self.request, locked_team)
        instance = serializer.save(team=locked_team)
        locked_team.log_action(
            'eventyay.team.token.created',
            auth=self.request.auth,
            user=self.request.user,
            data={'name': instance.name, 'id': instance.pk},
        )

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        self.perform_create(serializer)
        headers = self.get_success_headers(serializer.data)
        d = serializer.data
        d['token'] = serializer.instance.token
        return Response(d, status=status.HTTP_201_CREATED, headers=headers)

    def destroy(self, request, *args, **kwargs):
        instance = self.get_object()
        self.perform_destroy(instance)
        serializer = self.get_serializer_class()(instance)
        headers = self.get_success_headers(serializer.data)
        return Response(serializer.data, status=status.HTTP_200_OK, headers=headers)


class DeviceViewSet(
    mixins.CreateModelMixin,
    mixins.RetrieveModelMixin,
    mixins.UpdateModelMixin,
    mixins.ListModelMixin,
    GenericViewSet,
):
    serializer_class = DeviceSerializer
    queryset = Device.objects.none()
    permission = 'can_change_organizer_settings'
    write_permission = 'can_change_organizer_settings'
    lookup_field = 'device_id'

    def get_queryset(self):
        return self.request.organizer.devices.order_by('pk')

    def get_serializer_context(self):
        ctx = super().get_serializer_context()
        ctx['organizer'] = self.request.organizer
        return ctx

    @transaction.atomic()
    def perform_create(self, serializer):
        inst = serializer.save(organizer=self.request.organizer)
        inst.log_action(
            'eventyay.device.created',
            user=self.request.user,
            auth=self.request.auth,
            data=merge_dicts(self.request.data, {'id': inst.pk}),
        )

    @transaction.atomic()
    def perform_update(self, serializer):
        inst = serializer.save()
        inst.log_action(
            'eventyay.device.changed',
            user=self.request.user,
            auth=self.request.auth,
            data=self.request.data,
        )
        return inst


class OrganizerSettingsView(views.APIView):
    permission = 'can_change_organizer_settings'

    def get(self, request, *args, **kwargs):
        s = OrganizerSettingsSerializer(
            instance=request.organizer.settings,
            organizer=request.organizer,
            context={'request': request},
        )
        if 'explain' in request.GET:
            return Response(
                {
                    fname: {
                        'value': s.data[fname],
                        'label': getattr(field, '_label', fname),
                        'help_text': getattr(field, '_help_text', None),
                    }
                    for fname, field in s.fields.items()
                }
            )
        return Response(s.data)

    def patch(self, request, *wargs, **kwargs):
        s = OrganizerSettingsSerializer(
            instance=request.organizer.settings,
            data=request.data,
            partial=True,
            organizer=request.organizer,
            context={'request': request},
        )
        s.is_valid(raise_exception=True)
        with transaction.atomic():
            s.save()
            self.request.organizer.log_action(
                'eventyay.organizer.settings',
                user=self.request.user,
                auth=self.request.auth,
                data={k: v for k, v in s.validated_data.items()},
            )
        if any(p in s.changed_data for p in SETTINGS_AFFECTING_CSS):
            regenerate_organizer_css.apply_async(args=(request.organizer.pk,))
        s = OrganizerSettingsSerializer(
            instance=request.organizer.settings,
            organizer=request.organizer,
            context={'request': request},
        )
        return Response(s.data)
