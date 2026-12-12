import datetime as dt
from decimal import Decimal

from django_scopes import scope, scopes_disabled

from eventyay.base.models import Review, Room, SpeakerProfile, Submission, SubmissionType, TalkSlot, Track, User
from eventyay.base.models.submission import SubmissionStates

from .presets import event_domain


TRACK_NAMES = ['Open Source', 'AI and Data', 'Cloud and DevOps', 'Hardware', 'Community', 'Security', 'Web', 'Design']
TRACK_COLORS = ['#2f7fc1', '#c1432f', '#3fa34d', '#8e44ad', '#e0a100', '#16a0a0', '#d4527a', '#6b7280']
ROOM_NAMES = ['Main Hall', 'Room A', 'Room B', 'Workshop Lab', 'Studio', 'Terrace', 'Library', 'Roof Garden']

# (name, duration in minutes)
SUBMISSION_TYPES = [('Talk', 30), ('Workshop', 90), ('Keynote', 45), ('Lightning talk', 15)]
TYPE_WEIGHTS = [60, 20, 5, 15]

# The share of proposals in each state. Real events have all of these at once.
STATE_WEIGHTS = {
    SubmissionStates.SUBMITTED: 35,
    SubmissionStates.ACCEPTED: 15,
    SubmissionStates.CONFIRMED: 25,
    SubmissionStates.REJECTED: 15,
    SubmissionStates.WITHDRAWN: 5,
    SubmissionStates.CANCELED: 5,
}

# Odd but realistic titles: umlauts, other scripts, emoji.
SPECIAL_TITLES = [
    'Entwickler-Werkzeuge für Künstliche Intelligenz',
    'Zürich, München, Köln: Offene Daten in der Stadt',
    '开源社区的未来',
    'Cơ sở dữ liệu mở cho mọi người',
    'Building in public 🚀',
    "It's 100% free: licences, ‘quotes’ & ampersands",
]

SCHEDULE_DAY_MINUTES = 9 * 60


def make_title(fake, rng):
    roll = rng.random()
    if roll < 0.05:
        # Very long, but still within the 200 characters the title field allows.
        return fake.sentence(nb_words=24).rstrip('.')[:190]
    if roll < 0.10:
        return rng.choice(SPECIAL_TITLES)
    return fake.catch_phrase()


def create_speakers(event, size, fake_names, fake_en, rng):
    domain = event_domain(event.slug)
    speakers = []
    with scopes_disabled():
        for number in range(1, size.speakers + 1):
            email = f'speaker-{number}@{domain}'
            fullname = fake_names.name()
            # The account can survive a reset if it is also used in another event (see delete_demo_event).
            user = User.objects.filter(email=email).first() or User.objects.create_user(
                email=email, password=None, fullname=fullname, locale='en'
            )
            speakers.append(user)
    with scope(event=event):
        profiles = []
        for user in speakers:
            # Some speakers have not filled in their biography.
            biography = fake_en.paragraph(nb_sentences=4) if rng.random() < 0.8 else ''
            profiles.append(SpeakerProfile(user=user, event=event, biography=biography))
        SpeakerProfile.objects.bulk_create(profiles)
    return speakers


def apply_state(submission, state):
    if state == SubmissionStates.ACCEPTED:
        submission.accept()
    elif state == SubmissionStates.CONFIRMED:
        submission.accept()
        submission.confirm()
    elif state == SubmissionStates.REJECTED:
        submission.reject()
    elif state == SubmissionStates.WITHDRAWN:
        submission.withdraw(force=True)
    elif state == SubmissionStates.CANCELED:
        submission.accept()
        submission.cancel(force=True)


def create_talks(event, size, reviewers, fake_names, fake_en, rng):
    """Create tracks, rooms, speakers, proposals in all states, reviews and a released schedule.

    Returns a dict with counters for the summary.
    """
    speakers = create_speakers(event, size, fake_names, fake_en, rng)
    counts = {state: 0 for state in STATE_WEIGHTS}

    with scope(event=event):
        tracks = [
            Track.objects.create(event=event, name=TRACK_NAMES[i % len(TRACK_NAMES)], color=TRACK_COLORS[i % 8])
            for i in range(size.tracks)
        ]
        rooms = [
            Room.objects.create(event=event, name=ROOM_NAMES[i % len(ROOM_NAMES)], position=i, capacity=40 + 20 * i)
            for i in range(size.rooms)
        ]
        types = [
            SubmissionType.objects.create(event=event, name=name, default_duration=duration)
            for name, duration in SUBMISSION_TYPES
        ]

        states = list(STATE_WEIGHTS)
        weights = list(STATE_WEIGHTS.values())
        for number in range(size.proposals):
            submission_type = rng.choices(types, weights=TYPE_WEIGHTS)[0]
            submission = Submission.objects.create(
                event=event,
                title=make_title(fake_en, rng),
                submission_type=submission_type,
                track=rng.choice(tracks),
                # Some proposals have no abstract, as the field is optional.
                abstract=fake_en.paragraph(nb_sentences=3) if rng.random() < 0.9 else '',
                description='\n\n'.join(fake_en.paragraph(nb_sentences=5) for _ in range(rng.randint(1, 3))),
                notes=fake_en.sentence() if rng.random() < 0.3 else '',
                content_locale='en',
            )
            # Speakers get several talks as there are fewer speakers than proposals. 15% have a co-speaker.
            chosen = rng.sample(speakers, 2) if rng.random() < 0.15 and len(speakers) > 1 else [rng.choice(speakers)]
            submission.speakers.add(*chosen)

            # The first proposals get one of each state, so that every state is always present.
            state = states[number] if number < len(states) else rng.choices(states, weights=weights)[0]
            apply_state(submission, state)
            counts[state] += 1

            if state != SubmissionStates.WITHDRAWN:
                for reviewer in rng.sample(reviewers, rng.choice([0, 1, 2, 3]) if reviewers else 0):
                    Review.objects.create(
                        submission=submission,
                        user=reviewer,
                        score=Decimal(rng.randint(0, 10)),
                        text=fake_en.sentence() if rng.random() < 0.6 else '',
                    )

        counts['scheduled'] = build_schedule(event, rooms)
    return counts


def build_schedule(event, rooms):
    """Put confirmed sessions into rooms, one after another, then release the schedule."""
    wip = event.wip_schedule
    # Sessions start at the event's start time each day, not at midnight (which event.datetime_from would give).
    start = event.date_from
    days = max((event.date_to.date() - event.date_from.date()).days + 1, 1)
    next_free = {room.pk: 0 for room in rooms}  # minutes since the start of the first day
    scheduled = 0

    slots = TalkSlot.objects.filter(schedule=wip, submission__state=SubmissionStates.CONFIRMED).select_related(
        'submission', 'submission__submission_type'
    )
    for index, slot in enumerate(slots):
        room = rooms[index % len(rooms)]
        duration = slot.submission.submission_type.default_duration or 30
        offset = next_free[room.pk]
        # Move to the next day if the session does not fit into the rest of this one.
        day, minute_of_day = divmod(offset, SCHEDULE_DAY_MINUTES)
        if minute_of_day + duration > SCHEDULE_DAY_MINUTES:
            day += 1
            offset = day * SCHEDULE_DAY_MINUTES
        if day >= days:
            continue
        begin = start + dt.timedelta(days=day, minutes=offset - day * SCHEDULE_DAY_MINUTES)
        slot.room = room
        slot.start = begin
        slot.end = begin + dt.timedelta(minutes=duration)
        slot.is_visible = True
        slot.save()
        next_free[room.pk] = offset + duration + 10  # ten minutes between sessions
        scheduled += 1

    event.release_schedule('v1')
    return scheduled
