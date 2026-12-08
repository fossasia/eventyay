import logging
import re
from functools import partial
from pathlib import Path

from django.core.files import File
from django.db import DatabaseError, models, transaction
from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver
from django.utils.functional import cached_property
from django.utils.translation import gettext_lazy as _
from django_scopes import scope

from eventyay.common.social_links import SOCIAL_LINK_CHOICES, get_social_link_spec
from eventyay.common.text.path import path_with_hash
from eventyay.common.text.phrases import phrases
from eventyay.common.urls import EventUrls
from eventyay.talk_rules.agenda import can_view_schedule, is_speaker_viewable
from eventyay.talk_rules.orga import (
    can_view_speaker_names,
    enforces_hide_speaker_names,
)
from eventyay.talk_rules.person import (
    can_mark_speakers_arrived,
    is_administrator,
    is_reviewer,
)
from eventyay.talk_rules.submission import orga_can_change_submissions
from eventyay.base.models.submission import SubmissionStates

from .mixins import PretalxModel


logger = logging.getLogger(__name__)

SPEAKER_PHOTO_FIELDS = ('photo', 'photo_thumbnail', 'photo_thumbnail_tiny')


def safe_path_part(value, fallback='speaker'):
    """Keep only characters that are safe in a single path segment."""
    return re.sub(r'[^A-Za-z0-9_-]', '', value or '') or fallback


def speaker_photo_path(instance, filename):
    """Store each event's speaker photo in its own file."""
    extension = Path(filename).suffix
    code = safe_path_part(instance.user.code if instance.user_id else None)
    event = safe_path_part(instance.event.slug, fallback='event')
    return path_with_hash(f'{event}/{code}{extension}', base_path='speaker_photos')


class SpeakerProfile(PretalxModel):
    """All :class:`~pretalx.event.models.event.Event` related data concerning
    a.

    :class:`~pretalx.person.models.user.User` is stored here.

    :param has_arrived: Can be set to track speaker arrival. Will be used in
        warnings about missing speakers.
    """

    user = models.ForeignKey(
        to='User',
        related_name='profiles',
        on_delete=models.CASCADE,
        null=True,
        blank=True,
    )
    event = models.ForeignKey(to='Event', related_name='+', on_delete=models.CASCADE)
    biography = models.TextField(
        verbose_name=_('Biography'),
        help_text=phrases.base.use_markdown,
        null=True,
        blank=True,
    )
    job_title = models.CharField(
        max_length=255,
        verbose_name=_('Job title/role'),
        help_text=_('What is your official job title?'),
        null=True,
        blank=True,
    )
    organization = models.CharField(
        max_length=255,
        verbose_name=_('Organization'),
        help_text=_('What organization or company do you represent?'),
        null=True,
        blank=True,
    )
    is_featured = models.BooleanField(
        default=False,
        verbose_name=_('Show this speaker in public list of featured speakers.'),
    )
    position = models.PositiveIntegerField(null=True, blank=True)
    has_arrived = models.BooleanField(default=False, verbose_name=_('The speaker has arrived'))
    # Per-event speaker name and photo. They start as a copy of the account
    # values and are independent afterwards.
    display_name = models.CharField(max_length=255, null=True, blank=True, verbose_name=_('Name'))
    photo = models.ImageField(null=True, blank=True, upload_to=speaker_photo_path, verbose_name=_('Speaker photo'))
    photo_thumbnail = models.ImageField(null=True, blank=True, upload_to='speaker_photos/')
    photo_thumbnail_tiny = models.ImageField(null=True, blank=True, upload_to='speaker_photos/')
    photo_source = models.TextField(null=True, blank=True, verbose_name=_('Speaker photo source'))
    photo_license = models.TextField(null=True, blank=True, verbose_name=_('Speaker photo license'))
    # Set when an organizer removed this speaker's details for the event.
    removed_at = models.DateTimeField(null=True, blank=True)

    log_prefix = 'eventyay.user.profile'

    class Meta:
        # These permissions largely apply to event-scoped user actions
        rules_permissions = {
            'list': can_view_schedule | (is_reviewer & can_view_speaker_names),
            'reviewer_list': is_reviewer & can_view_speaker_names,
            'orga_list': ~enforces_hide_speaker_names & (orga_can_change_submissions | (is_reviewer & can_view_speaker_names)),
            'view': is_speaker_viewable | (~enforces_hide_speaker_names & (orga_can_change_submissions | (is_reviewer & can_view_speaker_names))),
            'orga_view': ~enforces_hide_speaker_names & (orga_can_change_submissions | (is_reviewer & can_view_speaker_names)),
            'create': is_administrator,
            'update': orga_can_change_submissions,
            'mark_arrived': orga_can_change_submissions & can_mark_speakers_arrived,
            'delete': is_administrator,
        }

    class urls(EventUrls):
        """URL patterns for public speaker profile views."""
        public = '{self.event.urls.base}speakers/{self.user.code}/'
        social_image = '{public}og-image'
        talks_ical = '{self.urls.public}talks.ics'
        export_google_calendar = '{self.urls.public}talks/export/google-calendar'
        export_webcal = '{self.urls.public}talks/export/webcal'

    class orga_urls(EventUrls):
        """URL patterns for organizer panel views of this speaker profile."""
        base = '{self.event.orga_urls.speakers}{self.user.code}/'
        password_reset = '{self.event.orga_urls.speakers}{self.user.code}/reset'
        toggle_arrived = '{self.event.orga_urls.speakers}{self.user.code}/toggle-arrived'
        toggle_featured = '{self.event.orga_urls.speakers}{self.user.code}/toggle-featured'
        voucher_cancel = '{base}voucher/cancel'

    def save(self, *args, **kwargs):
        copy_photo = self._state.adding and self.user_id and not self.removed_at
        if copy_photo:
            self.copy_from_user()
        super().save(*args, **kwargs)
        if copy_photo and not self.photo:
            # Copy the file only once the new row is committed. A rolled-back
            # creation then leaves no unreferenced file behind. The source is
            # fixed now, so a later account photo change does not reach it.
            source = self.user.avatar
            source_name = source.name if source and source.name and source.name != 'False' else None
            if source_name:
                transaction.on_commit(partial(self.copy_photo_from_user, source_name), robust=True)

    def copy_from_user(self):
        """Copy the account name onto this profile once, on creation.

        The photo follows in copy_photo_from_user() after the row commits.
        Later changes to the account never reach an existing profile.
        """
        user = self.user
        if not self.display_name:
            self.display_name = user.fullname
        if not self.photo_source:
            self.photo_source = user.avatar_source
        if not self.photo_license:
            self.photo_license = user.avatar_license

    def copy_photo_from_user(self, source_name):
        """Give this profile its own copy of the account photo file ``source_name``.

        Does nothing when the profile already has a photo.
        """
        if self.photo or not source_name:
            return
        source = self.user.avatar.field.attr_class(self.user, self.user.avatar.field, source_name)
        if not copy_image_file(source, self.photo):
            return
        try:
            with scope(event=self.event):
                updated = SpeakerProfile.objects.filter(pk=self.pk, removed_at__isnull=True).filter(
                    models.Q(photo='') | models.Q(photo__isnull=True)
                ).update(photo=self.photo.name)
        except DatabaseError:
            # Nothing refers to the new copy, so remove it before failing.
            self.photo.storage.delete(self.photo.name)
            self.photo = None
            raise
        if not updated:
            # The row changed meanwhile; keep its photo and drop this copy.
            self.photo.storage.delete(self.photo.name)
            self.photo = None

    def _delete_files(self):
        # Photo files are removed by delete_speaker_photo_files after the
        # delete commits, so a rolled-back delete keeps its files.
        pass

    def __str__(self):
        """Help when debugging."""
        user = self.user.get_display_name() if self.user else None
        return f'SpeakerProfile(event={self.event.slug}, user={user})'

    @cached_property
    def code(self):
        return self.user.code

    @cached_property
    def submissions(self):
        """
        All non-deleted and non-draft.

        :class:`~pretalx.submission.models.submission.Submission` objects by
        this user on this event.
        """
        with scope(event=self.event):
            return self.user.submissions.filter(event=self.event).exclude(
                state__in=(SubmissionStates.DELETED, SubmissionStates.DRAFT)
            )

    @cached_property
    def talks(self):
        """A queryset of.

        :class:`~pretalx.submission.models.submission.Submission` objects.

        Contains all visible talks by this user on this event.
        """
        return self.event.talks.filter(speakers__in=[self.user])

    @cached_property
    def answers(self):
        """A queryset of :class:`~pretalx.submission.models.question.Answer`
        objects.

        Includes all answers the user has given either for themselves or
        for their talks for this event.
        """
        from eventyay.base.models import Answer, Submission

        submissions = Submission.objects.filter(event=self.event, speakers__in=[self.user])
        return Answer.objects.filter(models.Q(submission__in=submissions) | models.Q(person=self.user)).order_by(
            'question__position'
        )

    @property
    def reviewer_answers(self):
        return self.answers.filter(question__is_visible_to_reviewers=True).order_by('question__position')

    @cached_property
    def avatar(self):
        if self.event.cfp.request_avatar:
            return self.user.avatar

    @cached_property
    def avatar_url(self):
        if self.event.cfp.request_avatar:
            return self.user.get_avatar_url(event=self.event)


def copy_image_file(source, target) -> bool:
    """Copy the file behind ``source`` into a new file for ``target``.

    ``target`` gets its own file, so deleting one never deletes the other.
    Returns False when the source file cannot be read.
    """
    try:
        handle = source.storage.open(source.name, 'rb')
    except OSError:
        logger.warning('Could not copy speaker photo %s: file is missing', source.name)
        return False
    # Storage reads the file in chunks, so a large photo is never held in memory.
    with handle:
        target.save(Path(source.name).name, File(handle), save=False)
    return True


def speaker_profile_has_released_slot(event, user_id) -> bool:
    from eventyay.base.models.slot import TalkSlot

    if not event or not user_id:
        return False
    with scope(event=event):
        return TalkSlot.objects.filter(
            submission__speakers=user_id,
            schedule__event_id=event.pk,
            schedule__version__isnull=False,
        ).exists()


def should_bump_schedule_cache_for_speaker_profile(instance, **kwargs) -> bool:
    event = instance.event
    user_id = instance.user_id
    if not event or not user_id:
        return False
    if speaker_profile_has_released_slot(event, user_id) or instance.is_featured:
        return True
    if kwargs.get('created'):
        return False
    update_fields = kwargs.get('update_fields')
    return update_fields is None or 'is_featured' in update_fields


@receiver(post_save, sender=SpeakerProfile)
@receiver(post_delete, sender=SpeakerProfile)
def invalidate_schedule_cache_on_speaker_profile_change(sender, instance, **kwargs):
    from eventyay.base.services.stale_cache import bump_schedule_cache_version_on_commit

    if not should_bump_schedule_cache_for_speaker_profile(instance, **kwargs):
        return
    bump_schedule_cache_version_on_commit(instance.event.pk)


class SpeakerSocialLink(models.Model):
    """A social media or website link on a speaker profile."""

    profile = models.ForeignKey(
        to=SpeakerProfile,
        on_delete=models.CASCADE,
        related_name='social_links',
    )
    network = models.CharField(max_length=32, choices=SOCIAL_LINK_CHOICES)
    url = models.URLField(verbose_name=_('URL'))

    class Meta:
        ordering = ('network', 'url')

    @property
    def spec(self):
        return get_social_link_spec(self.network)

    def __str__(self):
        return f'{self.get_network_display()}: {self.url}'


@receiver(post_save, sender=SpeakerSocialLink)
@receiver(post_delete, sender=SpeakerSocialLink)
def invalidate_schedule_cache_on_speaker_social_link_change(sender, instance, **kwargs):
    try:
        profile = instance.profile
    except SpeakerProfile.DoesNotExist:
        return
    if profile is None:
        return
    invalidate_schedule_cache_on_speaker_profile_change(SpeakerProfile, profile)


@receiver(post_delete, sender=SpeakerProfile)
def delete_speaker_photo_files(sender, instance, **kwargs):
    """Delete the profile's own photo files once the delete commits.

    Every photo name is created by ``speaker_photo_path`` or
    ``copy_image_file`` through ``Storage.save``, which never reuses an
    existing name, so no other row points at these files.
    """
    files = [getattr(instance, name) for name in SPEAKER_PHOTO_FIELDS]
    names = [(f.storage, f.name) for f in files if f and f.name]
    if not names:
        return

    def _delete():
        for storage, name in names:
            try:
                storage.delete(name)
            except OSError:
                logger.warning('Could not delete speaker photo %s', name)

    transaction.on_commit(_delete, robust=True)
