from django.http import Http404, JsonResponse
from django.urls import reverse
from django.utils.functional import cached_property
from django.utils.translation import gettext_lazy as _
from django.views.generic import TemplateView, View
from django_context_decorator import context
from django_scopes import scope

from eventyay.agenda.views.utils import build_public_starred_schedule_json, is_email_like
from eventyay.base.models import SubmissionFavourite, User
from eventyay.base.public_profile import account_public_name, is_anonymous, public_listing_q
from eventyay.talk_rules.agenda import can_view_schedule


def shareable_public_name(user) -> str | None:
    """Public name for a starred-sessions page, or None when it must stay hidden."""
    if is_anonymous(user.profile):
        return None
    name = account_public_name(user)
    if not name or is_email_like(name):
        return None
    return name


def starred_submission_codes(request, user) -> list[str]:
    schedule = request.event.current_schedule
    if not schedule:
        return []
    visible_submission_ids = schedule.talks.filter(is_visible=True).values_list('submission_id', flat=True)
    with scope(event=request.event):
        return list(
            SubmissionFavourite.objects.filter(
                user=user,
                submission__event=request.event,
                submission_id__in=visible_submission_ids,
            )
            .values_list('submission__code', flat=True)
            .order_by('submission__code')
        )


class PublicStarredScheduleView(TemplateView):
    template_name = 'agenda/public_starred.html'

    @context
    def schedule_json(self) -> str:
        return build_public_starred_schedule_json(
            self.request,
            starred_submission_codes(self.request, self.public_user),
        )

    @cached_property
    def public_user(self) -> User:
        user = (
            User.objects.filter(
                public_listing_q(include_anonymous=True),
                code__iexact=self.kwargs['code'],
                deleted=False,
            )
            .only('id', 'code', 'fullname', 'nick', 'avatar', 'profile', 'show_publicly', 'deleted')
            .first()
        )
        if not user:
            raise Http404()
        return user

    def dispatch(self, request, *args, **kwargs):
        if not request.event.current_schedule:
            raise Http404()
        return super().dispatch(request, *args, **kwargs)

    @context
    def profile_user(self) -> User:
        return self.public_user

    @context
    def public_favs_url(self) -> str:
        return reverse(
            'agenda:public-stars-json',
            kwargs={
                'organizer': self.request.event.organizer.slug,
                'event': self.request.event.slug,
                'code': self.public_user.code,
            },
        )

    @context
    def page_title(self) -> str:
        if not can_view_schedule(self.request.user, self.request.event):
            return _('Starred sessions')
        display_name = shareable_public_name(self.public_user) or _('Anonymous (name not shared)')
        return _('%(name)s’s starred sessions') % {'name': display_name}


class PublicStarredScheduleDataView(View):
    @cached_property
    def public_user(self) -> User:
        user = (
            User.objects.filter(
                public_listing_q(include_anonymous=True),
                code__iexact=self.kwargs['code'],
                deleted=False,
            )
            .only('id', 'code', 'fullname', 'profile', 'show_publicly', 'deleted')
            .first()
        )
        if not user:
            raise Http404()
        return user

    def get(self, request, event, code, **kwargs):
        schedule = request.event.current_schedule
        if not schedule:
            raise Http404()

        favs = starred_submission_codes(request, self.public_user)
        if not can_view_schedule(request.user, request.event):
            return JsonResponse({'name': None, 'favs': favs, 'show_starred_by': False})

        return JsonResponse({'name': shareable_public_name(self.public_user), 'favs': favs})
