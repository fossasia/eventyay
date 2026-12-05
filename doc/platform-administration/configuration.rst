Configuration
=============

Eventyay uses an INI configuration file. The complete list of currently
documented settings is maintained in the shared
:doc:`configuration reference </reference/configuration>`.

Platform operators should also review the existing payment, email, telemetry,
and plugin documentation before enabling those services.

OpenID Connect sign-in
----------------------

In the platform administrator's social login settings, register a confidential
OIDC client using the authorization code flow with PKCE (S256) and the
``openid``, ``profile``, and ``email`` scopes. Save the exact issuer, client ID,
and client secret, then register the redirect URI displayed by Eventyay.
Enable OIDC after saving the credentials. Private HTTPS providers are supported
when their endpoints are reachable and their TLS certificates are trusted.
Discovery and backchannel endpoints must respond directly over HTTPS.

Eventyay's lockfile pins django-allauth 65.23.0, the version tested for this
integration. Choose a provider configuration with the following profile:

* Advertise the token endpoint authentication methods explicitly. Allauth
  prefers ``client_secret_post`` when it is advertised and uses
  ``client_secret_basic`` when Basic is advertised without Post. When metadata
  omits the methods, Allauth sends credentials in the POST body, even though
  OIDC Discovery specifies Basic as the default.
* Publish a working ``userinfo_endpoint`` that returns JSON with the same
  subject as the ID token. Although Discovery only recommends this endpoint,
  this Allauth configuration requests it even when an ID token is available.
* Publish an authorization endpoint URL without a query string. Allauth
  appends a new query string and does not correctly merge existing parameters.

The authentication default, optional UserInfo handling, and authorization URL
query handling are candidates for improvements in django-allauth.

Eventyay enables Allauth email authentication and automatic linking. Use a
trusted IdP because a provider-verified email can match an existing Eventyay
user. If the matching local email is unverified and the user has a usable
password, Allauth invalidates that password before inserting the social account
link. If the link insert fails, for example after a concurrent link wins,
the password change can persist even though the sign-in fails.
Allauth also treats an email without an ``EmailAddress`` record as
unverified. This applies to accounts created before Allauth was integrated
unless the ``backfill_emailaddress`` management command has created their
records. Such an account is linked and any usable password is invalidated,
but the sign-in then waits for email verification.

.. toctree::
   :maxdepth: 1

   turnstile
   ../admin/telemetry
