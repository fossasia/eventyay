from django_scopes import scopes_disabled

from eventyay.base.models import Organizer, Team, User

from .presets import DEMO_DOMAIN, DEMO_ORGANIZER_NAME, DEMO_ORGANIZER_SLUG, organizer_user_email


def _get_or_create_user(email: str, fullname: str, password: str) -> User:
    user = User.objects.filter(email=email).first()
    if user is None:
        user = User.objects.create_user(email=email, password=password, fullname=fullname, locale='en')
    else:
        user.set_password(password)
        user.save(update_fields=['password'])
    return user


def create_organizer_and_team(password: str, reviewers: int):
    """Create (or reuse) the demo organizer with three teams: full organizers, reviewers and read-only support.

    The organizer and its teams are shared by all demo events and are kept when a demo event is reset.
    Returns the organizer, the organizer user and the list of reviewer users.
    """
    with scopes_disabled():
        organizer, _ = Organizer.objects.get_or_create(slug=DEMO_ORGANIZER_SLUG, defaults={'name': DEMO_ORGANIZER_NAME})

        admin = _get_or_create_user(organizer_user_email(), 'Demo Organizer', password)
        admin_team, _ = Team.objects.get_or_create(
            organizer=organizer,
            name='Demo organizers',
            defaults={
                'all_events': True,
                'can_create_events': True,
                'can_change_teams': True,
                'can_change_organizer_settings': True,
                'can_manage_gift_cards': True,
                'can_change_event_settings': True,
                'can_change_items': True,
                'can_view_orders': True,
                'can_change_orders': True,
                'can_view_vouchers': True,
                'can_change_vouchers': True,
                'can_checkin_orders': True,
                'can_change_submissions': True,
                'is_reviewer': True,
            },
        )
        admin_team.members.add(admin)

        review_team, _ = Team.objects.get_or_create(
            organizer=organizer,
            name='Demo reviewers',
            defaults={'all_events': True, 'is_reviewer': True},
        )
        reviewer_users = []
        for number in range(1, reviewers + 1):
            reviewer = _get_or_create_user(f'demo-reviewer-{number}@{DEMO_DOMAIN}', f'Demo Reviewer {number}', password)
            review_team.members.add(reviewer)
            reviewer_users.append(reviewer)

        # A member who can only look at orders: useful to demo permission-related changes.
        support_team, _ = Team.objects.get_or_create(
            organizer=organizer,
            name='Demo support (read only)',
            defaults={'all_events': True, 'can_view_orders': True, 'can_view_vouchers': True},
        )
        support = _get_or_create_user(f'demo-support@{DEMO_DOMAIN}', 'Demo Support', password)
        support_team.members.add(support)

    return organizer, admin, reviewer_users
