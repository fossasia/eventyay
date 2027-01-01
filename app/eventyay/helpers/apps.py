from django.apps import AppConfig


class EventyayHelpersConfig(AppConfig):
    name = 'eventyay.helpers'
    label = 'helpers'

    def ready(self):
        from django.contrib.auth.signals import user_logged_in, user_logged_out

        from eventyay.helpers.security import (
            limit_checkout_task_owner_cookie_recovery,
            revoke_checkout_task_owner,
        )

        def limit_owner_recovery_on_login(sender, request, **kwargs):
            if request is not None:
                limit_checkout_task_owner_cookie_recovery(request)

        def revoke_owner_on_logout(sender, request, **kwargs):
            if request is not None:
                revoke_checkout_task_owner(request)

        user_logged_in.connect(
            limit_owner_recovery_on_login,
            dispatch_uid='eventyay.helpers.limit_checkout_task_owner_cookie_recovery',
        )
        user_logged_out.connect(
            revoke_owner_on_logout,
            dispatch_uid='eventyay.helpers.revoke_checkout_task_owner',
        )


default_app_config = 'eventyay.helpers.EventyayHelpersConfig'
