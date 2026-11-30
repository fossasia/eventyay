from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.db import transaction
from django.urls import reverse
from django.utils.translation import gettext_lazy as _
from django.views.generic import UpdateView

from eventyay.base.forms.user import PublicProfileForm
from eventyay.base.models import User
from eventyay.base.services.user import sync_platform_profile_to_video_users

from .basic import apply_profile_picture_to_profile, clear_user_profile_picture
from .common import AccountMenuMixIn


class PublicProfileView(LoginRequiredMixin, AccountMenuMixIn, UpdateView):
    """Manage the user's unified cross-event public profile and anonymous mode."""

    model = User
    form_class = PublicProfileForm
    template_name = 'eventyay_common/account/public-profile.html'

    def get_object(self, queryset=None):
        return self.request.user

    def get_success_url(self):
        return reverse('eventyay_common:account.public-profile')

    def form_invalid(self, form):
        messages.error(self.request, _('Your changes could not be saved. See below for details.'))
        return super().form_invalid(form)

    def form_valid(self, form):
        with transaction.atomic():
            locked_user = User.objects.select_for_update().get(pk=self.request.user.pk)
            self.object = locked_user
            form.instance = locked_user

            cleared = bool(form.cleaned_data.get('clear_profile_picture'))
            if cleared:
                clear_user_profile_picture(self.object)

            response = super().form_valid(form)
            profile = apply_profile_picture_to_profile(self.object, form)

            display_name = form.cleaned_data.get('display_name', '')
            if display_name:
                profile['display_name'] = display_name
            else:
                profile.pop('display_name', None)

            show_publicly = form.cleaned_data.get('visibility') == PublicProfileForm.VISIBILITY_PUBLIC
            self.object.profile = profile
            self.object.show_publicly = show_publicly
            self.object.save(update_fields=['profile', 'show_publicly'])

            sync_platform_profile_to_video_users(self.object, clear_missing_avatar=cleared)
        self.request.user.log_action(
            'eventyay.user.settings.changed',
            user=self.request.user,
            data={'display_name': display_name, 'show_publicly': show_publicly},
        )
        messages.success(self.request, _('Your public profile has been updated.'))
        return response
