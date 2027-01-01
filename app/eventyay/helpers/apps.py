from django.apps import AppConfig


class EventyayHelpersConfig(AppConfig):
    name = 'eventyay.helpers'
    label = 'helpers'

    def ready(self):
        from django.contrib.auth.signals import user_logged_out

        from eventyay.helpers.security import revoke_checkout_task_owner

        def revoke_owner_on_logout(sender, request, **kwargs):
            if request is not None:
                revoke_checkout_task_owner(request)

        user_logged_out.connect(
            revoke_owner_on_logout,
            dispatch_uid='eventyay.helpers.revoke_checkout_task_owner',
        )


default_app_config = 'eventyay.helpers.EventyayHelpersConfig'
