import datetime as dt
import io
import json
from urllib.parse import unquote, urlencode, urljoin, urlparse

import vobject
from django.conf import settings
from django.contrib.auth.models import AnonymousUser
from django.core.exceptions import SuspiciousFileOperation
from django.core.files.storage import Storage
from django.db.models import F, Q, Value
from django.db.models.functions import Coalesce, NullIf
from django.http import FileResponse, Http404, HttpResponse, HttpResponseRedirect, JsonResponse
from django.shortcuts import redirect
from django.template.loader import get_template
from django.urls import reverse
from django.utils.functional import cached_property
from django.utils.translation import gettext_lazy as _
from django.views.decorators.cache import cache_page
from django.views.generic import DetailView, ListView, TemplateView, View
from django_context_decorator import context
from i18nfield.utils import I18nJSONEncoder

from eventyay.agenda.export_resources import public_resource_attachments, public_resource_links
from eventyay.agenda.views.utils import (
    WipAgendaPreviewPageMixin,
    build_enriched_schedule_json,
    build_google_calendar_url,
    build_speaker_cards,
    build_speaker_schedule_json,
    escape_json_for_script,
    get_cached_speakers_list_json_payload,
    get_or_build_speakers_list_meta,
    is_public_speakers_empty,
    is_public_speakers_list_empty,
    matching_content_locales,
    redirect_to_presale_with_warning,
    redirect_when_public_speakers_unavailable,
    speaker_profile_display_order,
    speaker_public_content_locale_enabled,
    speaker_public_field_flags,
    speakers_json_page_url,
    store_speakers_list_json_payload,
)
from eventyay.base.models import SpeakerProfile, TalkQuestionTarget, User
from eventyay.common.text.path import safe_filename
from eventyay.common.urls import get_base_url
from eventyay.common.utils.language import localize_event_text
from eventyay.common.views.mixins import (
    EventPermissionRequired,
    Filterable,
    PermissionRequired,
    SocialMediaCardMixin,
)
from eventyay.talk_rules.agenda import (
    agenda_speaker_talks,
    can_open_speakers_page,
    can_view_private_testmode_schedule,
    can_view_private_testmode_speaker_names,
    early_public_speaker_profiles,
    is_early_speakers_page_open,
    is_speaker_viewable,
    is_viewable_profile,
    public_speaker_profile_order,
    should_hide_public_speaker_sessions,
    speaker_may_show_pending_sessions,
)


def public_speaker_search_q(event, query: str) -> Q:
    """Search only public, this-event schedule data (name, public bio, visible titles)."""
    search_q = Q(display_name__icontains=query) | (
        (Q(display_name__isnull=True) | Q(display_name='')) & Q(user__fullname__icontains=query)
    )
    _, include_biography = speaker_public_field_flags(event)
    if include_biography:
        search_q |= Q(biography__icontains=query)
    schedule = event.current_schedule
    if schedule and not is_early_speakers_page_open(event):
        search_q |= Q(
            user__submissions__event=event,
            user__submissions__title__icontains=query,
            user__submissions__slots__schedule=schedule,
            user__submissions__slots__is_visible=True,
        )
    return search_q


class SpeakerList(EventPermissionRequired, Filterable, ListView):
    context_object_name = 'speakers'
    template_name = 'agenda/speakers.html'
    permission_required = 'base.list_schedule'
    default_filters = ()
    paginate_by = 48

    def get(self, request, *args, **kwargs):
        if request.GET.get('format') == 'json':
            cached = get_cached_speakers_list_json_payload(request)
            if cached is not None:
                next_page = cached.pop('next_page', None)
                previous_page = cached.pop('previous_page', None)
                cached['next'] = speakers_json_page_url(request, next_page)
                cached['previous'] = speakers_json_page_url(request, previous_page)
                return JsonResponse(cached, encoder=I18nJSONEncoder)
        return super().get(request, *args, **kwargs)

    def render_to_response(self, context, **response_kwargs):
        if self.request.GET.get('format') == 'json':
            speakers = build_speaker_cards(context['object_list'], self.request.event)
            page_obj = context.get('page_obj')
            paginator = page_obj.paginator if page_obj else None
            next_page = page_obj.next_page_number() if page_obj and page_obj.has_next() else None
            previous_page = page_obj.previous_page_number() if page_obj and page_obj.has_previous() else None
            payload = {
                'results': speakers,
                'count': paginator.count if paginator else len(speakers),
                'page': page_obj.number if page_obj else 1,
                'num_pages': paginator.num_pages if paginator else 1,
                'page_size': self.paginate_by,
                'next_page': next_page,
                'previous_page': previous_page,
            }
            store_speakers_list_json_payload(self.request, payload)
            return JsonResponse(
                {
                    'results': speakers,
                    'count': payload['count'],
                    'page': payload['page'],
                    'num_pages': payload['num_pages'],
                    'page_size': payload['page_size'],
                    'next': speakers_json_page_url(self.request, next_page),
                    'previous': speakers_json_page_url(self.request, previous_page),
                },
                encoder=I18nJSONEncoder,
            )
        return super().render_to_response(context, **response_kwargs)

    def has_permission(self):
        return can_open_speakers_page(
            self.request.user,
            self.request.event,
            request=self.request,
        )

    def dispatch(self, request, *args, **kwargs):
        if is_public_speakers_list_empty(request):
            return redirect_to_presale_with_warning(request, _('No published speakers.'))
        if not can_open_speakers_page(request.user, request.event, request=request):
            return redirect_when_public_speakers_unavailable(request)
        return super().dispatch(request, *args, **kwargs)

    def get_queryset(self):
        event = self.request.event
        if is_early_speakers_page_open(event):
            qs = early_public_speaker_profiles(event)
        else:
            # Removed profiles are not listed or searchable on public pages.
            qs = SpeakerProfile.objects.filter(user__in=event.speakers, event=event, removed_at__isnull=True)
        qs = qs.select_related('user', 'event', 'event__organizer').prefetch_related('social_links')
        sort = self.request.GET.get('sort')
        name = Coalesce(NullIf(F('display_name'), Value('')), F('user__fullname'))
        if sort == 'a-z':
            qs = qs.order_by(name.asc(), 'pk')
        elif sort == 'z-a':
            qs = qs.order_by(name.desc(), 'pk')
        else:
            qs = qs.order_by('-is_featured', *speaker_profile_display_order())
        featured = (self.request.GET.get('featured') or '').lower()
        if featured in {'1', 'true', 'yes'}:
            qs = qs.filter(is_featured=True)
        # Searching session titles joins the speakers M2M, which can duplicate rows.
        return self.filter_queryset(qs).distinct()

    def filter_queryset(self, qs):
        qs = super().filter_queryset(qs)
        event = self.request.event
        query = self.request.GET.get('q')
        if query:
            qs = qs.filter(public_speaker_search_q(event, unquote(query)))
        schedule = event.current_schedule
        if not schedule or is_early_speakers_page_open(event):
            return qs

        tracks = self.request.GET.getlist('track')
        if tracks:
            qs = qs.filter(
                user__submissions__event=event,
                user__submissions__track__in=tracks,
                user__submissions__slots__schedule=schedule,
                user__submissions__slots__is_visible=True,
            )

        languages = self.request.GET.getlist('language')
        if languages and speaker_public_content_locale_enabled(event):
            available = schedule.talks.filter(is_visible=True).exclude(
                submission__content_locale__isnull=True
            ).exclude(
                submission__content_locale=''
            ).values_list('submission__content_locale', flat=True).distinct()
            qs = qs.filter(
                user__submissions__event=event,
                user__submissions__content_locale__in=matching_content_locales(languages, available),
                user__submissions__slots__schedule=schedule,
                user__submissions__slots__is_visible=True,
            )
        return qs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        if self.request.GET.get('format') != 'json':
            meta = get_or_build_speakers_list_meta(self.request.event)
            context['speakers_meta_json'] = escape_json_for_script(json.dumps(meta, cls=I18nJSONEncoder))
        return context


class SpeakerView(PermissionRequired, TemplateView):
    template_name = 'agenda/speaker.html'
    permission_required = 'base.view_speakerprofile'
    slug_field = 'code'
    wip_preview = False

    @context
    def schedule_json(self):
        return build_speaker_schedule_json(self.request, self.kwargs['code'])

    @context
    def hide_visibility_warning(self):
        profile = self.profile
        if not profile:
            return False
        return bool(is_speaker_viewable(AnonymousUser(), profile))

    def dispatch(self, request, *args, **kwargs):
        if not self.profile:
            raise Http404()
        if (
            not self.wip_preview
            and not speaker_may_show_pending_sessions(request.user, request.event, self.kwargs['code'])
            and is_public_speakers_empty(request)
        ):
            return redirect_to_presale_with_warning(request, _('No published speakers.'))
        return super().dispatch(request, *args, **kwargs)

    @context
    @cached_property
    def profile(self):
        return (
            SpeakerProfile.objects.filter(event=self.request.event, user__code__iexact=self.kwargs['code'])
            .select_related('user', 'event', 'event__organizer')
            .order_by(*public_speaker_profile_order())
            .first()
        )

    @context
    @cached_property
    def talks(self):
        if should_hide_public_speaker_sessions(
            self.request.user,
            self.request.event,
            wip_preview=self.wip_preview,
            request=self.request,
        ):
            from eventyay.base.models import TalkSlot

            return TalkSlot.objects.none()
        return (
            agenda_speaker_talks(
                self.request.event,
                self.request.user,
                speaker_code=self.kwargs['code'],
                wip_preview=self.wip_preview,
                request=self.request,
            )
            .select_related('submission', 'room', 'submission__event', 'submission__event__organizer')
            .prefetch_related('submission__speakers')
        )

    @context
    def schedule_version(self):
        return ''

    def get_permission_object(self):
        return self.profile

    def has_permission(self):
        if super().has_permission():
            return True
        event = self.request.event
        return bool(
            event.private_testmode_talks_enabled
            and (
                (getattr(self.request.user, 'is_authenticated', False) and self.request.user.pk == self.profile.user_id)
                or (
                    is_viewable_profile(self.request.user, self.profile)
                    and can_view_private_testmode_schedule(
                        self.request.user,
                        event,
                        request=self.request,
                    )
                    and can_view_private_testmode_speaker_names(
                        self.request.user,
                        event,
                        request=self.request,
                    )
                )
            )
        )

    @context
    def answers(self):
        return self.profile.user.answers.filter(
            question__is_public=True,
            question__event=self.request.event,
            question__target=TalkQuestionTarget.SPEAKER,
        ).select_related('question')

    def handle_no_permission(self):
        raise Http404()


class WipSpeakerView(WipAgendaPreviewPageMixin, SpeakerView):
    pass


class WipSpeakerList(WipAgendaPreviewPageMixin, TemplateView):
    template_name = 'agenda/speakers.html'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        # The public speakers API follows the released schedule. The preview
        # embeds the WIP schedule so organisers still see unpublished sessions.
        context['schedule_json'] = build_enriched_schedule_json(self.request, wip_preview=True)
        return context


class SpeakerRedirect(DetailView):
    model = User

    def dispatch(self, request, **kwargs):
        speaker = self.get_object()
        profile = speaker.profiles.filter(event=self.request.event).order_by(*public_speaker_profile_order()).first()
        if profile and self.request.user.has_perm('base.view_speakerprofile', profile):
            return redirect(profile.urls.public.full())
        raise Http404()


class SpeakerTalksIcalView(PermissionRequired, DetailView):
    context_object_name = 'profile'
    permission_required = 'base.view_speakerprofile'
    slug_field = 'code'

    def handle_no_permission(self):
        raise Http404()

    def get_object(self, queryset=None):
        return (
            SpeakerProfile.objects.filter(event=self.request.event, user__code__iexact=self.kwargs['code'])
            .order_by(*public_speaker_profile_order())
            .first()
        )

    def get(self, request, event, *args, **kwargs):
        speaker = self.get_object()
        if not speaker:
            raise Http404()
        slots = agenda_speaker_talks(
            request.event,
            request.user,
            speaker=speaker.user,
            wip_preview=getattr(self, 'wip_preview', False),
            request=request,
        ).select_related('room', 'submission', 'submission__event__cfp')
        if not slots.exists():
            raise Http404()
        netloc = urlparse(settings.SITE_URL).netloc

        cal = vobject.iCalendar()
        cal.add('prodid').value = f'-//eventyay//{netloc}//{request.event.slug}//{speaker.code}'

        show_abstract = getattr(request.event.cfp, 'public_abstract', True) if hasattr(request.event, 'cfp') else True
        for slot in slots:
            slot.build_ical(cal, show_abstract=show_abstract)

        try:
            speaker_name = Storage().get_valid_name(name=speaker.public_name or speaker.user.code)
        except SuspiciousFileOperation:
            speaker_name = Storage().get_valid_name(name=speaker.user.code)
        return HttpResponse(
            cal.serialize(),
            content_type='text/calendar',
            headers={
                'Content-Disposition': f'attachment; filename="{request.event.slug}-{safe_filename(speaker_name)}.ics"'
            },
        )


class SpeakerTalksExportView(EventPermissionRequired, View):
    """Export a speaker's talks in JSON, XML, or XCal format."""

    permission_required = 'base.list_schedule'

    def get_speaker_and_slots(self, request):
        speaker = (
            SpeakerProfile.objects.filter(event=request.event, user__code__iexact=self.kwargs['code'])
            .select_related('user')
            .order_by(*public_speaker_profile_order())
            .first()
        )
        if not speaker:
            raise Http404()
        slots = agenda_speaker_talks(
            request.event,
            request.user,
            speaker=speaker.user,
            wip_preview=getattr(self, 'wip_preview', False),
            request=request,
        ).select_related(
            'room', 'submission', 'submission__track', 'submission__submission_type'
        ).prefetch_related('submission__speakers', 'submission__resources')
        if not slots.exists():
            raise Http404()
        return speaker, slots

    def get(self, request, event, **kwargs):
        fmt = kwargs.get('format', '')
        handler = {
            'json': self.render_json,
            'xml': self.render_xml,
            'xcal': self.render_xcal,
        }.get(fmt)
        if not handler:
            raise Http404
        speaker, slots = self.get_speaker_and_slots(request)
        return handler(request, speaker, slots)

    def render_json(self, request, speaker, slots):
        event = request.event
        base_url = get_base_url(event)
        show_abstract = event.cfp.public_abstract
        show_description = event.cfp.public_description
        show_biography = event.cfp.public_biography
        talks_data = []
        for slot in slots:
            sub = slot.submission
            talks_data.append(
                {
                    'guid': slot.uuid,
                    'code': sub.code,
                    'id': sub.id,
                    'date': slot.local_start.isoformat(),
                    'start': f'{slot.local_start:%H:%M}',
                    'duration': slot.export_duration,
                    'room': localize_event_text(slot.room.name) if slot.room else None,
                    'slug': slot.frab_slug,
                    'url': sub.urls.public.full(),
                    'title': localize_event_text(sub.title),
                    'track': localize_event_text(sub.track.name) if sub.track else None,
                    'type': localize_event_text(sub.submission_type.name),
                    'language': sub.content_locale,
                    'abstract': localize_event_text(sub.abstract) if show_abstract else '',
                    'description': localize_event_text(sub.description) if show_description else '',
                    'do_not_record': sub.do_not_record,
                    'persons': [
                        {
                            'code': p.code,
                            'name': p.event_profile(event).get_display_name(),
                            'biography': localize_event_text(p.event_profile(event).biography)
                            if show_biography
                            else '',
                        }
                        for p in sub.speakers.all()
                    ],
                    'links': public_resource_links(sub, event),
                    'attachments': public_resource_attachments(sub, event),
                }
            )
        data = {
            'speaker': speaker.user.code,
            'base_url': base_url,
            'talks': talks_data,
        }
        return JsonResponse(data, encoder=I18nJSONEncoder)

    def render_xml(self, request, speaker, slots):
        base_url = get_base_url(request.event)
        context = {
            'talk_slots': slots,
            'event': request.event,
            'base_url': base_url,
        }
        content = get_template('agenda/single_talk.xml').render(context=context)
        return HttpResponse(content, content_type='text/xml')

    def render_xcal(self, request, speaker, slots):
        url = get_base_url(request.event)
        domain = urlparse(url).netloc
        context = {
            'talk_slots': slots,
            'url': url,
            'domain': domain,
        }
        content = get_template('agenda/single_talk.xcal').render(context=context)
        return HttpResponse(content, content_type='text/xml')


class SpeakerTalksCalendarRedirectView(EventPermissionRequired, View):
    """Redirect to Google Calendar or Webcal for a speaker's talks."""

    permission_required = 'base.list_schedule'

    def get(self, request, event, **kwargs):
        provider = kwargs.get('provider', '')
        speaker = (
            SpeakerProfile.objects.filter(event=request.event, user__code__iexact=self.kwargs['code'])
            .select_related('user')
            .order_by(*public_speaker_profile_order())
            .first()
        )
        if not speaker:
            raise Http404()
        slots = agenda_speaker_talks(
            request.event,
            request.user,
            speaker=speaker.user,
            wip_preview=getattr(self, 'wip_preview', False),
            request=request,
        ).select_related('room', 'submission')
        if not slots.exists():
            raise Http404()

        parsed_base = urlparse(get_base_url(request.event))
        scheme = parsed_base.scheme or 'http'
        base_url = f'{scheme}://{parsed_base.netloc}'
        ical_url = urljoin(
            base_url,
            reverse(
                'agenda:speaker.talks.ical',
                kwargs={
                    'organizer': request.event.organizer.slug,
                    'event': event,
                    'code': self.kwargs['code'],
                },
            ),
        )

        if provider == 'google-calendar':
            valid_slots = [s for s in slots if s.start and s.real_end]
            if not valid_slots:
                raise Http404()

            talk_code = request.GET.get('talk') or request.GET.get('session')
            if talk_code:
                talk_slot = next(
                    (s for s in valid_slots if s.submission.code.lower() == talk_code.lower()),
                    None,
                )
                if not talk_slot:
                    raise Http404()
                return self.google_calendar_redirect(talk_slot, request)

            if len(valid_slots) == 1:
                return self.google_calendar_redirect(valid_slots[0], request)

            google_url = f'https://calendar.google.com/calendar/r?{urlencode({"cid": ical_url.replace("https://", "http://")})}'
            return HttpResponseRedirect(google_url)

        if provider == 'webcal':
            webcal_url = ical_url.replace('https://', 'webcal://').replace('http://', 'webcal://')
            response = HttpResponse(status=302)
            response['Location'] = webcal_url
            return response
        raise Http404()

    def google_calendar_redirect(self, slot, request):
        sub = slot.submission
        start = slot.start
        end = slot.real_end
        if not start or not end:
            raise Http404()
        start_utc = start.astimezone(dt.UTC)
        end_utc = end.astimezone(dt.UTC)
        dates = f'{start_utc:%Y%m%dT%H%M%SZ}/{end_utc:%Y%m%dT%H%M%SZ}'
        title = localize_event_text(sub.title)
        location = localize_event_text(slot.room.name) if slot.room else ''
        details = localize_event_text(sub.abstract) if request.event.cfp.public_abstract else ''
        url = build_google_calendar_url(title, dates, location, details)
        return HttpResponseRedirect(url)


class SpeakerSocialMediaCard(SocialMediaCardMixin, SpeakerView):
    def get_image(self):
        return self.profile.avatar if self.request.event.cfp.public_avatar else None


@cache_page(60 * 60)
def empty_avatar_view(request, organizer=None, event=None):
    # cached for an hour
    color = request.event.visible_primary_color or settings.DEFAULT_EVENT_PRIMARY_COLOR
    body_style = (
        f'fill:none;stroke:{color};stroke-width:1.6;stroke-linecap:butt;'
        'stroke-linejoin:round;stroke-miterlimit:4;stroke-dasharray:2.1, 2.1;'
        'stroke-dashoffset:0;stroke-opacity:0.87'
    )
    head_style = (
        f'fill:#ffffff;stroke:{color};stroke-width:1.3;stroke-linecap:butt;'
        'stroke-linejoin:round;stroke-miterlimit:4;stroke-dasharray:6.5, 8;'
        'stroke-dashoffset:4;stroke-opacity:0.87'
    )
    avatar_template = f"""<svg
   xmlns="http://www.w3.org/2000/svg"
   viewBox="0 0 100 100">
  <g>
    <path
       id="body"
       d="m 2,98 h 96 0 c 0,0 6,-65 -48,-52 c 0,0 -54,-10 -48,52"
       style="{body_style}" />
    <ellipse
       ry="27"
       rx="27"
       cy="28"
       cx="50"
       id="heady"
       style="{head_style}" />
  </g>
</svg>"""
    return FileResponse(
        io.BytesIO(avatar_template.encode()),
        as_attachment=True,
        content_type='image/svg+xml',
    )
