import rules
from django.db.models import Q
from django_scopes import scope


@rules.predicate
def is_event_visible(user, event):
    return event and event.talks_published


@rules.predicate
def is_event_speaker(user, event):
    """Speakers keep access to their own proposal pages when talk pages are unpublished."""
    if not user or not getattr(user, 'is_authenticated', False) or not event:
        return False

    from eventyay.base.models import SpeakerProfile, Submission, SubmissionStates

    with scope(event=event):
        return (
            SpeakerProfile.objects.filter(event=event, user=user).exists()
            or Submission.objects.filter(
                Q(speakers=user)
                | Q(speaker_invitations__user=user)
                | Q(speaker_invitations__email__iexact=getattr(user, 'email', '')),
                event=event,
            )
            .exclude(state=SubmissionStates.DELETED)
            .exists()
        )


def get_events_for_user(user, queryset=None):
    from eventyay.base.models import Event

    queryset = queryset or Event.objects.all()
    if user.is_anonymous:
        queryset = queryset.filter(talks_published=True)
    else:
        events = user.get_events_with_any_permission().values_list('pk', flat=True)
        queryset = queryset.filter(Q(talks_published=True) | Q(pk__in=events))
    return queryset.order_by('-date_from')


def check_team_permission(user, event, permission):
    # We could query for a matching team here, which would be more efficient
    # if we only ever wanted to know this. But realistically, there will be
    # more permission checks regarding the event permissions a user has,
    # and get_permissions_for_event is cached, so it is overall more efficient.
    if getattr(user, 'admin_mode_active', False):
        return True
    return permission in user.get_permissions_for_event(event)


@rules.predicate
def can_change_event_settings(user, obj):
    event = getattr(obj, 'event', None)
    if not event or not obj or not user or user.is_anonymous:
        return False
    return check_team_permission(user, event, 'can_change_event_settings')


@rules.predicate
def can_change_teams(user, obj):
    if not user or user.is_anonymous:
        return False
    if event := getattr(obj, 'event', None):
        return check_team_permission(user, event, 'can_change_teams')

    if user.is_administrator:
        return True
    organizer = getattr(obj, 'organizer', obj)
    return user.teams.filter(organizer=organizer, can_change_teams=True).exists()


@rules.predicate
def can_change_organizer_settings(user, obj):
    event = getattr(obj, 'event', None)
    if event:
        obj = event.organizer
    return user.is_administrator or user.teams.filter(organizer=obj, can_change_organizer_settings=True).exists()


@rules.predicate
def has_any_permission(user, obj):
    if not user or user.is_anonymous:
        return False
    event = getattr(obj, 'event', None) or obj
    if getattr(user, 'admin_mode_active', False):
        return True
    return bool(user.get_permissions_for_event(event))


@rules.predicate
def has_talk_permission(user, obj):
    if not user or user.is_anonymous:
        return False
    event = getattr(obj, 'event', None) or obj
    if getattr(user, 'admin_mode_active', False):
        return True
    perms = user.get_permissions_for_event(event)
    return 'can_change_submissions' in perms or 'is_reviewer' in perms


@rules.predicate
def has_any_organizer_permissions(user, obj):
    organizer = getattr(obj, 'organizer', None) or obj
    return user.is_administrator or user.teams.filter(organizer=organizer).exists()


@rules.predicate
def can_change_any_organizer_settings(user, obj):
    return user.is_administrator or user.teams.filter(can_change_organizer_settings=True).exists()


@rules.predicate
def can_create_events(user, obj):
    return user.is_administrator or user.teams.filter(can_create_events=True).exists()


@rules.predicate
def is_any_organizer(user, obj):
    return user.is_administrator or user.teams.all().exists()
