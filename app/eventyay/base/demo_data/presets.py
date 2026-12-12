from dataclasses import dataclass


# Every demo account uses an e-mail address below this domain, which does not exist.
# This guarantees that no demo data can ever reach a real person.
DEMO_DOMAIN = 'demo.example.org'
DEMO_ORGANIZER_SLUG = 'demo'
DEMO_ORGANIZER_NAME = 'Demo Organizer'
DEMO_EVENT_PREFIX = 'demo-'
DEFAULT_PASSWORD = 'demo-eventyay'


@dataclass(frozen=True)
class DemoSize:
    """How much data a demo event gets."""

    name: str
    speakers: int
    proposals: int
    reviewers: int
    tracks: int
    rooms: int
    orders: int
    vouchers: int


SIZES = {
    'small': DemoSize('small', speakers=25, proposals=30, reviewers=3, tracks=4, rooms=4, orders=100, vouchers=10),
    'medium': DemoSize('medium', speakers=400, proposals=600, reviewers=5, tracks=6, rooms=6, orders=1500, vouchers=40),
    'large': DemoSize(
        'large', speakers=1200, proposals=2000, reviewers=8, tracks=8, rooms=8, orders=5000, vouchers=100
    ),
}


def organizer_user_email() -> str:
    return f'demo-organizer@{DEMO_DOMAIN}'


def event_domain(slug: str) -> str:
    """E-mail domain for all speakers and buyers of one demo event, so that a reset can find them again."""
    return f'{slug}.{DEMO_DOMAIN}'
