# Last time (in seconds) a user was forced to log in again
KEY_LAST_FORCE_LOGIN = 'eventyay_auth_login_time'
KEY_LAST_LOGIN_CHECK = 'eventyay_auth_last_used'

# Whether current session should bypass short timeout checks
KEY_LONG_SESSION = 'eventyay_auth_long_session'
KEY_PINNED_USER_AGENT = 'pinned_user_agent'

# Session key set by OAuthLoginView when the preferred-provider OAuth flow starts,
# so that post_login() knows to activate a long session.
KEY_SOCIAL_KEEP_LOGGED_IN = 'socialauth_keep_logged_in'

# Session key set by SignupView when the user ticks "Keep me logged in" on the
# signup form, so the login after email confirmation can honour that choice.
KEY_SIGNUP_KEEP_LOGGED_IN = 'signup_keep_logged_in'

# Extra message tag for allauth's "Confirmation email sent" notice, so the verify
# email page can show that notice and leave other messages for their own pages.
EMAIL_CONFIRMATION_SENT_TAG = 'email-confirmation-sent'
