:orphan:

Social Login Setup
--------------------------

To enable social login for providers, you first need to create an OAuth application on the provider's website.


I. Google OAuth Application
----------------------------
Create an OAuth application on https://console.developers.google.com/

Instructions:

- Follow the setup guide: https://medium.com/@tony.infisical/guide-to-using-oauth-2-0-to-access-google-apis-dead94d6866d

- Set the callback URL to: `{domain}/accounts/google/login/callback/`

- Add the client ID and client secret to admin settings


II. Github OAuth Application
-----------------------------
Create an OAuth application on https://github.com/settings/applications/new

Instructions:

- Set the callback URL to: `{domain}/accounts/github/login/callback/`

- Add the client ID and client secret to admin settings


III. MediaWiki OAuth Application
---------------------------------
To enable MediaWiki social login for your eventyay instance, you need to register an OAuth application with MediaWiki.

Important Notes
~~~~~~~~~~~~~~~~

- The OAuth application must be approved by a MediaWiki administrator

- Until approved, only the application owner can log in

Registration Steps
~~~~~~~~~~~~~~~~~~~

1. Register your OAuth application at: 
   https://meta.wikimedia.org/wiki/Special:OAuthConsumerRegistration/propose

2. Callback URL Configuration

   - Set the OAuth "callback" URL to: `{domain}/accounts/mediawiki/login/callback/`

   - Example: `http://localhost:8000/accounts/mediawiki/login/callback/`
   
3. Carefully read and follow the instructions on the registration page. Tick option: access private information.

4. The registered application will return:

   - One consumer key

   - One consumer secret

5. Add the consumer key and consumer secret to your eventyay admin settings

After Approval
~~~~~~~~~~~~~~~
Once approved, other users can log in to your eventyay instance using their MediaWiki account.


IV. Generic OpenID Connect (OIDC)
---------------------------------

Eventyay supports OIDC-compatible identity providers (such as Keycloak) through
Django Allauth's generic OpenID Connect provider.

1. Create an OIDC client at the identity provider. In Eventyay's admin
   **Social login settings**, enter its HTTPS issuer URL, client ID and secret
   while **OpenID Connect** is disabled. Save the settings.
2. Register the callback URL displayed in Eventyay with that client. Enable
   OpenID Connect after registering the callback.
3. The display name and client secret can be changed at any time. Disable
   OpenID Connect before editing the issuer or client ID, then enable it again.
   Users in the middle of signing in during a secret rotation may need to retry. Eventyay verifies discovery and endpoint security during sign-in.

Changing the issuer or client ID switches to a
different identity namespace. Existing links are retained. Entering the same
issuer and client ID again restores links created for that pair, assuming the
issuer and client still identify the same trusted users. If a replacement
identity provider reuses an issuer URL, register it with a new client ID to
isolate it from old accounts. A deployment running an earlier draft of this
feature may have links under legacy IDs. Those links stay in the database,
but deterministic IDs cannot recover historical associations to unknown pairs.

Disabling OIDC prevents new sign-ins and expires callbacks and pending signups
that have yet to pass their configuration check. Requests that have already
passed that check can finish. Existing Eventyay sessions remain valid. The
managed feature assumes the default Allauth setting with token storage disabled.
If an operator has enabled token storage separately, deleting a SocialApp
detaches its token references without deleting the token rows.

Only configure a trusted identity provider. Private HTTPS endpoints are
supported. Users can use native password login and existing providers alongside
OIDC. To automatically connect an existing Eventyay account, the identity
provider must send a verified email matching that account. Manual OIDC account
connection through Allauth's standalone connections workflow is outside this
feature.
