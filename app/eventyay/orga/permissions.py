import rules

from eventyay.talk_rules.orga import can_view_speaker_emails, enforces_hide_speaker_emails, enforces_hide_speaker_names
from eventyay.talk_rules.person import is_reviewer
from eventyay.talk_rules.submission import orga_can_change_submissions


rules.add_perm(
    'base.orga_view_speaker_emails',
    (
        ~enforces_hide_speaker_emails
        & ~enforces_hide_speaker_names
        & (orga_can_change_submissions | (is_reviewer & can_view_speaker_emails))
    ),
)
