Privacy & Cookie Consent Administration
========================================

Eventyay ships an opt-in privacy and cookie consent system managed under
**Admin → Global settings → Privacy & Compliance**.

Existing deployments stay on **Disabled** until an administrator explicitly
activates a consent provider.

Consent provider modes
----------------------

- **Disabled** (default): no consent banner is rendered and existing template
  behavior is unchanged.
- **Built-in Eventyay consent using Klaro**: renders a CSP-safe,
  Eventyay-themed consent banner and preference center powered by vendored
  Klaro, with optional categories disabled by default.
- **External CMP script**: loads a single external HTTP(S) script URL for
  deployments that use a third-party consent management provider. For CSP and
  XSS safety, inline scripts are intentionally not supported. Klaro and
  External CMP mode are mutually exclusive.

Admin tabs
----------

1. **Overview**: displays active provider, enabled categories, service counts,
   stored consent records, and configuration warnings.
2. **Legal pages**: tracks the five required legal roles (*Privacy Policy*,
   *Cookie Policy*, *Terms of Service*, *Subprocessor List*, and *Imprint /
   Legal Notice*). Status resolves in order: assigned ``Page`` record →
   existing default page content (``privacy`` / ``terms``) → fallback external
   URL setting.
3. **Cookie consent**: selects the consent provider, toggles optional
   categories (*Functional*, *Analytics*, *Marketing*, *Embedded content*), and
   manages consent/policy versions.
4. **Third-party services**: full CRUD registry with metadata (*script source*,
   *data processed*, *country/region*, *DPA status*), cookie name validation
   (including ``^``-prefixed regex patterns), and quick-add presets (added
   disabled until reviewed).
5. **External CMP**: configures the external provider name and script URL.
6. **Consent records**: read-only, filterable list of authenticated users'
   server-side consent decisions. Anonymous visitors remain in the
   ``eventyay_consent`` Klaro cookie.
7. **Audit log**: ``LogEntry`` records for all ``eventyay.privacy.*`` admin
   configuration changes.

Template helpers
----------------

- ``{% consent_embed 'service-name' src title='...' %}`` renders a contextual
  consent placeholder for external iframes until consent is granted.
- ``{% consent_script 'service-name' src %}`` emits ``type="text/plain"`` with
  ``data-name`` so optional external scripts do not execute before consent.
- ``has_consent(request_or_user, 'category-or-service')`` provides a reusable
  backend consent check for views and plugins.

User preference management
--------------------------

- Visitors can reopen the Klaro preference modal via the **Privacy settings**
  footer link across public, ticketing, account, and control layouts.
- Signed-in users can also manage preferences and review their consent history
  under **Account settings → Privacy & Cookies** (``/common/account/privacy``).
