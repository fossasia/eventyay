import math

from django.core import validators
from django.db import models
from django.db.models import Count
from django.db.models.signals import post_delete, pre_delete
from django.dispatch import receiver
from django.utils.timezone import now
from django.utils.translation import get_language
from django.utils.translation import gettext_lazy as _

from eventyay.common.urls import EventUrls
from eventyay.talk_rules.event import can_change_event_settings

from .mixins import GenerateCode, PretalxModel


class SubmitterAccessCode(GenerateCode, PretalxModel):
    event = models.ForeignKey(
        to='Event',
        on_delete=models.CASCADE,
        related_name='submitter_access_codes',
    )
    code = models.CharField(
        verbose_name=_('Access code'),
        max_length=255,
        db_index=True,
        validators=[validators.RegexValidator('^[a-zA-Z0-9]+$')],
    )
    tracks = models.ManyToManyField(
        to='Track',
        verbose_name=_('Tracks'),
        help_text=_(
            'You can restrict the access code to one or more tracks, or leave it empty for all tracks.'
        ),
        related_name='submitter_access_codes',
        blank=True,
    )
    submission_types = models.ManyToManyField(
        to='SubmissionType',
        verbose_name=_('Session types'),
        help_text=_(
            'You can restrict the access code to one or more session types, or leave it empty for all session types.'
        ),
        related_name='submitter_access_codes',
        blank=True,
    )
    valid_until = models.DateTimeField(
        verbose_name=_('Valid until'),
        help_text=_('You can set or change this date later to invalidate the access code.'),
        null=True,
        blank=True,
    )
    maximum_uses = models.PositiveIntegerField(
        verbose_name=_('Maximum uses'),
        help_text=_('Numbers of times this access code can be used to submit a proposal. Leave empty for no limit.'),
        default=1,
        null=True,
        blank=True,
    )
    redeemed = models.PositiveIntegerField(default=0, editable=False)

    _code_length = 32

    log_prefix = 'eventyay.access_code'

    class Meta:
        unique_together = (('event', 'code'),)
        rules_permissions = {
            'list': can_change_event_settings,
            'view': can_change_event_settings,
            'create': can_change_event_settings,
            'update': can_change_event_settings,
            'delete': can_change_event_settings,
        }

    class urls(EventUrls):
        """URL patterns for SubmitterAccessCode model views."""

        base = edit = '{self.event.cfp.urls.access_codes}{self.code}/'
        send = '{base}send'
        delete = '{base}delete/'
        cfp_url = '{self.event.cfp.urls.public}?access_code={self.code}'

    @property
    def log_parent(self):
        return self.event

    @property
    def is_valid(self):
        time_valid = now() < self.valid_until if self.valid_until else True
        redemptions_valid = self.maximum_uses - self.redeemed > 0 if self.maximum_uses else True
        return time_valid and redemptions_valid

    @property
    def redemptions_left(self):
        if not self.maximum_uses:
            return math.inf
        return self.maximum_uses - self.redeemed

    def allows_track(self, track) -> bool:
        """Return True if this code allows the given track (or any track when unrestricted)."""
        if track is None:
            return not self.tracks.exists()
        if not self.tracks.exists():
            return True
        return self.tracks.filter(pk=track.pk).exists()

    def allows_submission_type(self, submission_type) -> bool:
        """Return True if this code allows the given session type (or any when unrestricted)."""
        if submission_type is None:
            return not self.submission_types.exists()
        if not self.submission_types.exists():
            return True
        return self.submission_types.filter(pk=submission_type.pk).exists()

    def send_invite(self, to, subject, text):
        from eventyay.base.models import QueuedMail

        to = to.split(',') if isinstance(to, str) else to
        for invite in to:
            QueuedMail(
                event=self.event,
                to=invite,
                subject=subject,
                text=text,
                locale=get_language(),
            ).send()

    send_invite.alters_data = True


_ACCESS_CODE_CLEANUP_ATTR = '_submitter_access_codes_to_recheck'


def _mark_access_codes_for_restriction_cleanup(*, relation_name, instance):
    """
    Remember codes linked to a track/session type before it is deleted.

    Used with post_delete so bulk deletes (all pre_delete signals fire before any
    M2M rows are cleared) still remove codes that end up with zero restrictions.
    """
    linked_ids = list(
        SubmitterAccessCode.objects.filter(**{relation_name: instance}).values_list(
            'pk', flat=True
        )
    )
    setattr(instance, _ACCESS_CODE_CLEANUP_ATTR, linked_ids)


def _delete_access_codes_left_unrestricted_after_removal(*, relation_name, instance):
    linked_ids = getattr(instance, _ACCESS_CODE_CLEANUP_ATTR, None) or []
    if not linked_ids:
        return
    (
        SubmitterAccessCode.objects.filter(pk__in=linked_ids)
        .annotate(_restriction_count=Count(relation_name))
        .filter(_restriction_count=0)
        .delete()
    )


@receiver(pre_delete, sender='base.Track')
def mark_access_codes_when_track_removed(sender, instance, **kwargs):
    _mark_access_codes_for_restriction_cleanup(relation_name='tracks', instance=instance)


@receiver(post_delete, sender='base.Track')
def delete_access_codes_left_unrestricted_by_track_removal(sender, instance, **kwargs):
    _delete_access_codes_left_unrestricted_after_removal(
        relation_name='tracks', instance=instance
    )


@receiver(pre_delete, sender='base.SubmissionType')
def mark_access_codes_when_submission_type_removed(sender, instance, **kwargs):
    _mark_access_codes_for_restriction_cleanup(
        relation_name='submission_types', instance=instance
    )


@receiver(post_delete, sender='base.SubmissionType')
def delete_access_codes_left_unrestricted_by_submission_type_removal(
    sender, instance, **kwargs
):
    _delete_access_codes_left_unrestricted_after_removal(
        relation_name='submission_types', instance=instance
    )
