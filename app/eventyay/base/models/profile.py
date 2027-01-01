import logging
import re
from functools import partial
from pathlib import Path

from django.core.exceptions import SuspiciousFileOperation, ValidationError
from django.core.files import File
from django.core.validators import validate_email
from django.db import DatabaseError, models, transaction
from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver
from django.utils.functional import cached_property
from django.utils.timezone import now
from django.utils.translation import gettext_lazy as _
from django_scopes import scope, scopes_disabled

from eventyay.base.models.submission import SubmissionStates
from eventyay.common.image import get_thumbnail, get_thumbnail_field_name, is_svg_filename
from eventyay.common.social_links import SOCIAL_LINK_CHOICES, get_social_link_spec
from eventyay.common.text.path import path_with_hash
from eventyay.common.text.phrases import phrases
from eventyay.common.urls import EventUrls
from eventyay.person.photos import prepare_speaker_photo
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

from .auth import User, public_image_url, public_url_for_path
from .mixins import PretalxModel


logger = logging.getLogger(__name__)

SPEAKER_PHOTO_FIELDS = ('photo', 'photo_thumbnail', 'photo_thumbnail_tiny')
REMOVED_SPEAKER_NAME = _('Removed speaker')
SPEAKER_NAME_NOT_PROVIDED = _('Speaker name not provided')


def clean_speaker_name(name, email) -> str:
    """``name`` without extra spaces, or an empty string when it is only an email address.

    Any address counts, because the account's email may have changed since the name was saved.
    """
    name = (name or '').strip()
    # The validator rejects some account emails, such as user@intranet.
    if email and name.casefold() == email.casefold():
        return ''
    try:
        validate_email(name)
    except ValidationError:
        return name
    return ''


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
        edit = '{base}edit'
        password_reset = '{self.event.orga_urls.speakers}{self.user.code}/reset'
        toggle_arrived = '{self.event.orga_urls.speakers}{self.user.code}/toggle-arrived'
        toggle_featured = '{self.event.orga_urls.speakers}{self.user.code}/toggle-featured'
        voucher_cancel = '{base}voucher/cancel'
        remove_details = '{base}remove-details'

    def save(self, *args, **kwargs):
        copy_photo = self._state.adding and self.user_id and not self.removed_at
        if copy_photo:
            self.copy_from_user()
        super().save(*args, **kwargs)
        if copy_photo and not self.photo:
            # Copy the file only once the new row is committed. A rolled-back
            # creation then leaves no unreferenced file behind. The source is
            # fixed now, so a later account photo change does not reach it.
            source_field_name, source_name = self.default_photo_source()
            if source_name:
                def copy_initial_photo():
                    self.copy_photo_from_user(source_name, source_field_name)

                transaction.on_commit(copy_initial_photo, robust=True)

    def remove_event_details(self, *, actor) -> bool:
        """Clear this event's profiles; leave the account and session links intact."""
        from eventyay.base.models import Answer, Availability, TalkQuestionTarget, User

        with transaction.atomic(), scope(event=self.event):
            if self.user_id is not None:
                User.objects.select_for_update().filter(pk=self.user_id).first()
            profiles = list(
                SpeakerProfile.objects.select_for_update()
                .filter(event=self.event, user_id=self.user_id)
                .order_by('pk')
            )
            if self.user_id is None or not any(profile.removed_at is None for profile in profiles):
                return False

            removed_at = now()
            for profile in profiles:
                _delete_files_after_commit(getattr(profile, name) for name in SPEAKER_PHOTO_FIELDS)
                fields = (
                    'display_name', 'biography', 'job_title', 'organization',
                    'photo_source', 'photo_license', *SPEAKER_PHOTO_FIELDS,
                )
                for name in fields:
                    setattr(profile, name, None)
                profile.is_featured = False
                profile.removed_at = profile.removed_at or removed_at
                profile.social_links.all().delete()
                profile.save(update_fields=[*fields, 'is_featured', 'removed_at'])

            Availability.objects.filter(event=self.event, person__in=profiles).delete()
            answers = Answer.objects.filter(
                question__event=self.event, question__target=TalkQuestionTarget.SPEAKER, person_id=self.user_id,
            )
            _delete_files_after_commit(answer.answer_file for answer in answers.only('answer_file'))
            answers.delete()
            profiles[-1].log_action('.remove_details', person=actor, orga=True)
        return True

    def delete_event_profile(self, *, actor) -> bool:
        """Delete this speaker's event profile when they have no sessions at this event."""
        from eventyay.base.models import Answer, Submission, TalkQuestionTarget, User

        if self.user_id is None:
            return False
        with transaction.atomic(), scope(event=self.event):
            # Lock User before SpeakerProfile (same order as Submission.add_speaker)
            # so concurrent speaker additions cannot link a session without a profile.
            User.objects.select_for_update().filter(pk=self.user_id).first()
            profiles = list(
                SpeakerProfile.objects.select_for_update()
                .filter(event=self.event, user_id=self.user_id)
                .order_by('pk')
            )
            if not profiles or Submission.all_objects.filter(event=self.event, speakers=self.user_id).exists():
                return False

            answers = Answer.objects.filter(
                question__event=self.event,
                question__target=TalkQuestionTarget.SPEAKER,
                person_id=self.user_id,
            )
            _delete_files_after_commit(answer.answer_file for answer in answers.only('answer_file'))
            answers.delete()

            speaker_name = profiles[-1].get_display_name()
            for profile in profiles:
                profile.delete()
            self.event.log_action(
                'eventyay.speaker.delete',
                data={'name': speaker_name, 'user_id': self.user_id},
                person=actor,
                orga=True,
            )
        return True

    def default_photo_source(self) -> tuple[str | None, str | None]:
        """Return ``(field_name, stored_name)`` for the user's default speaker photo."""
        if self.user.has_profile_picture:
            return 'profile_picture', self.user.profile_picture.name
        if self.user.default_photo_cleared:
            return None, None
        source = self.user.avatar
        if source and source.name and source.name != 'False':
            return 'avatar', source.name
        return None, None

    def copy_from_user(self):
        """Copy the account defaults onto this profile once, on creation.

        The photo follows in copy_photo_from_user() after the row commits.
        Later changes to the account never reach an existing profile.
        """
        if self.removed_at:
            return
        user = self.user
        if not self.display_name:
            self.display_name = user.fullname
        if self.biography is None and user.default_biography:
            self.biography = user.default_biography
        if self.job_title is None and user.default_job_title:
            self.job_title = user.default_job_title
        if self.organization is None and user.default_organization:
            self.organization = user.default_organization
        source_field_name, _ = self.default_photo_source()
        if source_field_name == 'avatar':
            if not self.photo_source:
                self.photo_source = user.avatar_source
            if not self.photo_license:
                self.photo_license = user.avatar_license

    def copy_photo_from_user(self, source_name, source_field_name='avatar'):
        """Give this profile a processed copy of the account photo file ``source_name``.

        Does nothing when the profile already has a photo or was removed. Account
        photos that do not meet the speaker photo rules are skipped.
        """
        if self.removed_at or getattr(self, '_skip_photo_copy', False) or self.photo or not source_name:
            return
        source_field = User._meta.get_field(source_field_name)
        source = source_field.attr_class(self.user, source_field, source_name)
        try:
            with source.storage.open(source.name, 'rb') as handle:
                photo = prepare_speaker_photo(handle)
        except ValidationError:
            logger.info('Not copying account photo %s: it does not meet the speaker photo rules', source.name)
            return
        except (OSError, SuspiciousFileOperation):
            logger.warning('Could not copy speaker photo %s: file is missing', source.name)
            return
        self.photo.save(photo.name, photo, save=False)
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

    def queue_photo_processing(self, *, processed: bool = False):
        """Build thumbnails after commit. Account copies still need the compression pass."""
        # Celery task module imports this model.
        from eventyay.person.tasks import ensure_speaker_photo_thumbnails, process_speaker_photo

        if processed:
            task = ensure_speaker_photo_thumbnails
            args = [self.event_id, [self.pk]]
        else:
            task = process_speaker_photo
            args = [self.event_id, self.pk]
        transaction.on_commit(lambda: task.apply_async(args=args), robust=True)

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

    def get_display_name(self) -> str:
        """The speaker's name for this event.

        Falls back to the account name for rows that have no event name yet.
        A profile whose details were removed shows a placeholder instead.
        """
        if self.removed_at:
            return str(REMOVED_SPEAKER_NAME)
        if self.display_name:
            return self.display_name
        return self.user.get_display_name() if self.user_id else ''

    @property
    def public_name(self):
        """The public event name, with a placeholder for removed speakers."""
        if self.removed_at:
            return str(REMOVED_SPEAKER_NAME)
        name = (self.display_name or '').strip()
        # Only load the account when it is needed, so lists do not run one query per speaker.
        if self.user_id and (not name or '@' in name):
            email = self.user.email
            name = clean_speaker_name(name, email) or clean_speaker_name(self.user.fullname, email)
        return name or None

    @property
    def has_own_photo(self) -> bool:
        return bool(self.photo) and bool(self.photo.name) and self.photo.name != 'False'

    @property
    def has_photo(self) -> bool:
        """Whether this event shows a photo for the speaker. Never for a removed profile."""
        if self.removed_at:
            return False
        return self.has_own_photo or bool(self.external_photo_url)

    @property
    def external_photo_url(self) -> str:
        """Photo URL from the account's single sign-on profile.

        Used only when this event has no photo of its own and its details
        were not removed.
        """
        if self.removed_at or self.has_own_photo or not self.user_id:
            return ''
        return self.user.external_avatar_url

    def get_photo_url(self, thumbnail=None, *, generate_missing=True) -> str:
        """URL of this event's speaker photo, optionally as a thumbnail.

        With ``generate_missing=False`` no thumbnail is created and no file
        is touched, which list views rely on. A removed profile has no photo.
        """
        if self.removed_at:
            return ''
        if not self.has_own_photo:
            external = self.external_photo_url
            if not external or external.startswith(('http://', 'https://')):
                return external
            return public_url_for_path(external, self.event)
        image = self.photo
        if thumbnail and not is_svg_filename(self.photo.name):
            stored = getattr(self, get_thumbnail_field_name(self.photo, thumbnail), None)
            if stored and stored.name and Path(stored.name).suffix.lower() == '.webp':
                image = stored
            elif generate_missing:
                image = get_thumbnail(self.photo, thumbnail)
            else:
                return ''
        if not image:
            return ''
        return public_image_url(image, self.event)

    def preview_photo_url(self, size) -> str:
        """Thumbnail URL for a page, or the full photo while the thumbnail is missing.

        Rendering never writes the profile row, which would undo a concurrent
        edit. A missing thumbnail is queued for the background task instead.
        """
        url = self.get_photo_url(size, generate_missing=False)
        if url:
            return url
        if self.needs_photo_thumbnails():
            # Celery task module; imported here because it imports this module.
            from eventyay.person.tasks import enqueue_photo_thumbnails

            transaction.on_commit(partial(enqueue_photo_thumbnails, self.event_id, self.pk), robust=True)
        return self.get_photo_url()

    @property
    def tiny_photo_url(self) -> str:
        return self.preview_photo_url('tiny')

    def list_photo_urls(self, *, include=True) -> dict:
        """Photo URLs for public payloads, keyed like the account avatar URLs."""
        if not include or not self.has_photo:
            return {
                'avatar': None,
                'avatar_thumbnail_default': None,
                'avatar_thumbnail_tiny': None,
            }
        return {
            'avatar': self.get_photo_url(generate_missing=False) or None,
            'avatar_thumbnail_default': self.get_photo_url('default', generate_missing=False) or None,
            'avatar_thumbnail_tiny': self.get_photo_url('tiny', generate_missing=False) or None,
        }

    def needs_photo_thumbnails(self, payload=None) -> bool:
        if self.removed_at or not self.has_own_photo or is_svg_filename(self.photo.name):
            return False
        if payload and payload.get('avatar_thumbnail_tiny') and payload.get('avatar_thumbnail_default'):
            return False
        return True

    @cached_property
    def avatar(self):
        if self.event.cfp.request_avatar and self.has_own_photo and not self.removed_at:
            return self.photo

    @cached_property
    def avatar_url(self):
        if self.event.cfp.request_avatar:
            return self.get_photo_url()


def give_account_first_name(user, name) -> bool:
    """Name an account that has no name yet.

    The write is conditional on the stored name still being empty, so a name
    saved meanwhile by another request is kept. Returns whether it was set.
    """
    if not name or not user or not user.pk:
        return False
    updated = (
        User.objects.filter(pk=user.pk)
        .filter(models.Q(fullname__isnull=True) | models.Q(fullname=''))
        .update(fullname=name)
    )
    if updated:
        user.fullname = name
    return bool(updated)


def preserve_profile_display_names(user, previous_fullname, *, exclude_profile_id=None) -> int:
    """Pin existing profiles without an explicit display_name to ``previous_fullname``.

    Profiles with an empty ``display_name`` fall back to ``user.fullname``;
    writing the prior name before ``user.fullname`` changes prevents existing
    events from changing when account defaults are updated.
    """
    if not previous_fullname or not user or not user.pk:
        return 0
    with scopes_disabled():
        qs = SpeakerProfile.objects.filter(
            user_id=user.pk,
            removed_at__isnull=True,
        ).filter(models.Q(display_name__isnull=True) | models.Q(display_name=''))
        if exclude_profile_id:
            qs = qs.exclude(pk=exclude_profile_id)
        return qs.update(display_name=previous_fullname)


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


def speaker_profile_has_confirmed_session(event, user_id) -> bool:
    from eventyay.base.models.submission import Submission

    with scope(event=event):
        return Submission.objects.filter(
            event=event, speakers=user_id, state=SubmissionStates.CONFIRMED
        ).exists()


def should_bump_schedule_cache_for_speaker_profile(instance, **kwargs) -> bool:
    event = instance.event
    user_id = instance.user_id
    if not event or not user_id:
        return False
    if speaker_profile_has_released_slot(event, user_id) or instance.is_featured:
        return True
    if event.get_feature_flag('show_speakers_before_release') and speaker_profile_has_confirmed_session(event, user_id):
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
    _delete_files_after_commit(getattr(instance, name) for name in SPEAKER_PHOTO_FIELDS)


def _delete_files_after_commit(files):
    names = [(f.storage, f.name) for f in files if f and f.name]
    if not names:
        return

    def _delete():
        for storage, name in names:
            try:
                storage.delete(name)
            except OSError:
                logger.warning('Could not delete speaker file %s', name)

    transaction.on_commit(_delete, robust=True)
