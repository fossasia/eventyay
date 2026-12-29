---
name: code-review
description: Canonical PR-review policy and checklist for AI reviewers and human reviewers in the Eventyay repository.
---

# Code Review Protocol

This skill is the canonical PR-review policy for AI reviewers (CodeRabbit, Sourcery, GitHub Copilot, Claude, Codex, etc.) and human reviewers on the Eventyay repository.

It complements (and does not replace) `agents.md` (authoring policy) and `.github/instructions/*.md` (file-scoped rules).

## 1. Initial Triage & Non-Negotiable Architecture Rules

Before reviewing business logic, enforce these rules from `agents.md`:

* **Location Verification**: New product code must reside under `app/eventyay/`. New CI-executed Django pytest tests must reside under `app/tests/stable/` (`tests/talk/` and `tests/tickets/` are only validated with `--collect-only` in CI). Workflow-helper tests belong in `.github/scripts/` matching the discovery patterns in `.github/workflows/github-scripts-tests.yml`. Legacy top-level directories (`talk/`, `video/`, `src/`) must not be modified unless explicitly requested.
* **Legacy Namespaces**: Reject any new imports or logic using `pretix.*`, `pretalx.*`, or `venueless.*`. All new code must use the `eventyay.*` namespace.
* **Multi-Tenancy (Crucial)**: Any ORM query accessing event-specific data MUST be wrapped with `django_scopes.scope(event=event)`. Flag missing scopes as blocking issues.
* **ORM Efficiency**: Check for N+1 query vulnerabilities. Ensure `select_related` and `prefetch_related` are used appropriately.
* **Error Handling**: Reject broad `except Exception` / `except BaseException` blocks. Code must catch specific exception types.
* **Imports Structure**: Keep imports at the top of the file. Local imports inside functions/methods are strictly for resolving circular dependencies.
* **Frontend Hard Rules**: No jQuery and no inline scripts in templates (CSP). JavaScript must use external ES modules.

## 2. Logging (Privacy-Safe & Correct Usage)

Flag any violation of these logging rules:

* **No PII or Secrets in Logs**: Flag logs that may expose emails, phone numbers, tokens, cookies, API keys, webhook secrets, payment instrument data, or raw request/response bodies.
* **Prefer Opaque IDs**: Require `user_id`, `order_id`, `event_id`, or job/request IDs instead of raw identity fields.
* **Lazy Interpolation**: Reject eager f-strings or `.format()` passed to loggers; require `%s` interpolation (`logger.info('Order %s updated', order_id)`).
* **Exception Logging**: Reject `str(exc)` inside logger calls and redundant exception formatting in `logger.exception()`.
* **Structured Context**: Flag failure paths that log vague messages without identifiers/context needed to diagnose the issue in production.

## 3. Migrations & Schema Safety (High Risk)

Treat migration and schema PRs as high risk. Cross-check against `.agents/skills/django-run-migrations/SKILL.md` and reject or strongly flag:

* **Broken Migrations**: Invalid operations, wrong `dependencies`, or un-runnable forward/reverse steps (where reverse is expected).
* **Ghost / Mismatched Migrations**: Files that do not match the app's migration history, duplicate leaf nodes, or missing merge migrations.
* **Unsafe Schema Changes**: Destructive alters, column/table renames, or large-table rewrites without an explicit expand/contract or zero-downtime plan.
* **Model vs. Migration Drift**: Schema-affecting model/field changes missing a migration, or migrations that do not match the model diff. (Conversely, flag unnecessary migrations for metadata-only changes like `choices`, `verbose_name`, or `help_text`.)
* **Unsafe Data Migrations**: Non-idempotent backfills, unbounded queries on large tables, or missing batching/transaction considerations.
* **Unrelated Concerns**: Migrations that bundle unrelated schema changes that should be split for safer deploy/rollback.
* **Rewriting Applied Migrations**: Reject edits to migrations already applied in shared/production environments; require a new migration instead.

## 4. i18n, gettext, and `.pot` / `.po` Hygiene

Enforce Eventyay's end-to-end multi-language conventions (see `doc/developer-guide/translation.rst` and `doc/reference/unmapped/development/implementation/i18n.rst`):

* **Wrap User-Facing Strings**: New UI copy in Python, templates, JS, and Vue must go through gettext / i18n helpers (`gettext`, `gettext_lazy`, `ngettext`, `{% trans %}` / `{% blocktrans %}`, Vue `$t()` / `app/eventyay/webapp/i18n/`), not hard-coded English strings.
* **`django.pot` Only for Django/Shared UI**: Flag PRs that introduce new message domains or put Django-side extractable strings into parallel `.pot` files instead of `app/eventyay/locale/django.pot`.
* **Update Catalogs Properly**: When extractable strings are added/changed, run `make localegen` from `app/` and update the matching catalog: `app/eventyay/locale/django.pot` for Django/shared UI, `app/eventyay/locale/djangojs.pot` for legacy/non-webapp JS, and `app/eventyay/webapp/locales/en.json` for Vue webapp `$t()` strings. Flag stale catalogs.
* **Never Commit English `.po` Files**: Reject PRs committing `locale/en/LC_MESSAGES/*.po`. English is the source language in `.pot`; committing `en` `.po` duplicates the template and breaks Weblate.
* **Lazy & Recipient Locale**: Prefer `gettext_lazy` for module/import-time strings. Use `language(...)` (or equivalent) when rendering for a recipient locale (e.g., email) that differs from the acting user.
* **Multi-Language Fields**: Organizer/user-generated multilingual content should use `django-i18nfield` / Eventyay helpers rather than ad-hoc parallel columns or dict hacks.
* **No Hand-Edited Catalog Drift**: Flag manual edits to `.pot`/`.po` files that fight Weblate formatting or generator output.

## 5. AJAX / Async HTTP & Shared Frontend–Backend Contracts

* **Established Clients Only**: Prefer existing HTTP clients/patterns (e.g., `ky` and ES-module `fetch` wrappers in modern apps) over new ad-hoc stacks or jQuery AJAX.
* **Preserve Specific Error Types**: Do not swallow errors in empty `catch` blocks or replace library error types (e.g., `HTTPError`) with generic `Error`.
* **CSRF, Auth & Permissions**: Verify state-changing AJAX endpoints keep CSRF protection, auth/session checks, and permission enforcement intact.
* **Consistent Contracts**: Match nearby Eventyay JSON shapes, status codes, and validation error formats instead of inventing one-off contracts.
* **Graceful Degradation**: Partial-page/tab AJAX updates must not regress to full reloads without reason, and new async interactions must surface network failures visibly.
* **CSP Compliance**: No inline scripts to wire up AJAX; keep all behavior in external ES modules.

## 6. Frontend, CSS, and JavaScript Hard Rules

* **`.closest(selector)` Fragility**: Flag `Element.closest()` / `.closest(...)` unless the selector is clearly robust (e.g., semantic `data-*` attribute or dedicated class) and justified.
* **Inline CSS**: Flag inline `style="..."` attributes in templates/components where external stylesheets or CSS modules are the norm.
* **`!important`**: Flag `!important` in CSS/styles unless strongly justified; specificity hacks hide structural layout issues.
* **No Inline Scripts / jQuery**: Enforce external ES modules only (CSP).
* **Design System Consistency**: Flag fragile DOM coupling and one-off style overrides that fight shared styles/components.

## 7. File-Scoped Standards Enforcement

Apply the matching rule file for every modified file:

| File Type | Instruction File to Enforce | Key Review Focus |
| :--- | :--- | :--- |
| **Python** (`.py`) | `.github/instructions/python.instructions.md` | Python 3.12, typing, logging privacy & usage, Django 5.2+ APIs, Celery task definitions. |
| **JavaScript / Vue / TS** (`.js`, `.ts`, `.vue`) | `.github/instructions/js.instructions.md` | Vue 3 Composition API, ES modules, no jQuery, error handling, `.closest()`, CSS rules. |
| **Django Templates** (`.html`) | `.github/instructions/django-template.instructions.md` | Quotes, 2-space indent (new files), no inline JS/CSS, no complex logic, i18n tags. |
| **Jinja Templates** (`.html`, `.j2`) | `.github/instructions/jinja.instructions.md` | Syntax correctness, context safety, escaping. |
| **Dockerfile** | `.github/instructions/dockerfile.instructions.md` | Security, multi-stage builds, minimal layers. |
| **TOML** (`.toml`) | `.github/instructions/toml.instructions.md` | Syntax validity, `uv` alignment (`app/pyproject.toml`). |
| **Git Commits** | `.github/instructions/git-commit.instructions.md` | Concise summary line, focused atomic commits, PR targeting `dev`. |

## 8. Cross-Cutting Eventyay Platform Practices

* **Permissions & Multi-Tenancy**: New views/APIs enforce authz and stay strictly inside the organizer/event scope.
* **Boundary Validation**: Validate all incoming data at boundaries using Django forms or DRF serializers rather than trusting raw request/payload data deeper in the stack.
* **Background Work**: Celery/Channels tasks are intentional, idempotent on retries, and never block request threads with long work.
* **Mail / Outbox**: Notifications respect recipient locale (`language(...)`) and do not leak cross-tenant data.
* **Plugins & Integrations**: Follow existing plugin hooks instead of hard-coding core forks for plugin concerns; keep secrets out of logs and client bundles.
* **Settings & Feature Flags**: Use established settings helpers rather than scattered magic constants.
* **CI & Catalog Checks**: Do not bypass translation/validation/test CI checks without explicit justification.
* **Backward Compatibility**: Flag breaking changes to public APIs or plugin contracts that lack documentation or migration notes.

## 9. Tests — User Flows First, Backend Second

Treat tests as executable documentation of real user journeys:

* **User Flows First**: Prioritize organiser, attendee, speaker, and admin journeys that matter in production. Backend unit tests of helpers/models/internals come second, in support of those flows.
* **Read Like a Flow**: Arrange realistic state, act through the user-facing boundary (UI, API, or service entry point), and assert user-visible outcomes (success, permission denial, validation, mail/order/state side effects).
* **Flow-Based Naming**: Directory, module, class, and test-function names should make the user journey obvious from the filesystem alone. Flag vague names (`test_helpers.py`, `test_utils.py`, `test_models_voucher`) when a journey name is clearer (e.g., `test_organiser_creates_voucher_and_attendee_redeems_it.py`), prefer fewer meaningful flow tests over shallow call-and-assert cases, and ensure flow-level tests fail for broken product behavior even if a low-level unit test still passes.
* **Flag Trivia-Only Tests**: Call out tests that only poke private helpers without mapping to real product behavior.
* **Behavior Changes Require a Flow Test**: Pure backend unit tests alone are insufficient for new features or bug fixes unless the change is genuinely inaccessible from any user/API flow (call that out explicitly).
* **Realistic Multi-Tenant Setup**: Keep fixtures aligned with Eventyay organizer/event scoping.
* **CI Location**: New CI-executed Django pytest tests must live under `app/tests/stable/`. Tests for `.github/scripts/` helpers must live in `.github/scripts/` and match the discovery patterns in `.github/workflows/github-scripts-tests.yml`.

## 10. Software Engineering Quality (Including DRY)

* **DRY Violations**: Flag copy-pasted logic that belongs in a shared helper/service, duplicated validation, and repeated magic strings/config.
* **Complexity & Dead Code**: Flag unnecessary complexity, dead code, and speculative abstractions.
* **Unnecessary New Files**: For small additive changes, do not create new files unless genuinely necessary for the functionality itself or clear separation of concerns; prefer extending the existing appropriate module.
* **Weak Assertions**: Flag missing tests for changed behavior or tests that do not assert the specific risk being fixed.
* **Structure & Scope**: Flag unclear naming, God modules/functions, and PRs that mix unrelated concerns.
* **Security Basics**: Enforce authz/permissions on new endpoints, safe defaults, and zero secret leakage.

## 11. Bad vs. Good Examples (Highest-Churn Rules)

### Logging (privacy + lazy interpolation)

```python
# Bad: exposes PII, eager f-string, redundant str(e)
logger.error(f'Failed to send ticket to {user.email}: {str(e)}')

# Good: opaque IDs, lazy %s, and no raw PII in message (note: exception messages
# and tracebacks can still contain PII, so log an error class/code unless sanitized)
logger.error(
    'Failed to send ticket for order_id=%s user_id=%s error_type=%s',
    order.id,
    user.id,
    type(e).__name__,
)

# When a traceback is needed and the exception cannot contain PII/secrets:
# do not pass `e` or `str(e)` redundantly to logger.exception()
logger.exception('Failed to send ticket for order_id=%s user_id=%s', order.id, user.id)
```

### Migrations (safe vs. risky)

```python
# Bad: unbounded, non-idempotent backfill in a single transaction
def backfill(apps, schema_editor):
    Order = apps.get_model('base', 'Order')
    for order in Order.objects.all():
        order.code_upper = order.code.upper()
        order.save()

# Good: idempotent, batched, targets only rows needing update.
# Note: Django migrations default to `atomic = True`, so SQL batching alone
# still runs in one transaction on PostgreSQL unless `atomic = False` is set.
from django.db import migrations, transaction

def backfill(apps, schema_editor):
    Order = apps.get_model('base', 'Order')
    batch = []
    for order in Order.objects.filter(code_upper='').iterator(chunk_size=1000):
        order.code_upper = order.code.upper()
        batch.append(order)
        if len(batch) >= 1000:
            with transaction.atomic():
                Order.objects.bulk_update(batch, ['code_upper'])
            batch.clear()
    if batch:
        with transaction.atomic():
            Order.objects.bulk_update(batch, ['code_upper'])

class Migration(migrations.Migration):
    atomic = False
    ...
```

### i18n / `django.pot`

```python
# Bad: hard-coded English string, or committing app/eventyay/locale/en/LC_MESSAGES/django.po
messages.success(request, 'Voucher created successfully.')

# Good: wrapped with gettext and django.pot updated via `make localegen` from app/
messages.success(request, _('Voucher created successfully.'))
```

### AJAX Error Handling

```js
// Bad: swallows HTTPError and replaces it with generic Error
try {
  await ky.post(url, {json: payload})
} catch (err) {
  throw new Error('Request failed')
}

// Good: preserves specific error type and contextualizes failure
try {
  return await ky.post(url, {json: payload}).json()
} catch (err) {
  if (err instanceof HTTPError) {
    throw err
  }
  console.error('Unexpected failure submitting form', {url, err})
  throw err
}
```

### DOM `.closest()`

```js
// Bad: fragile layout-tag selector that breaks when wrapper markup changes
event.target.closest('div.panel > div')

// Good: semantic, intentional hook attribute
event.target.closest('[data-voucher-row]')
```

### CSS `!important`

```css
/* Bad: specificity hack hiding a cascade issue */
.btn-save {
  margin-top: 12px !important;
}

/* Good: fix the selector scope or component style directly */
.voucher-form__actions .btn-save {
  margin-top: 12px;
}
```

### Tests: User Flow vs. Code-Only

```python
# Bad: tests private helper trivia with vague filename (test_utils.py)
def test_format_voucher_code():
    assert _format_voucher_code('abc') == 'ABC'

# Good: tells the real user story in a flow-named test file under app/tests/stable/
def test_organiser_creates_voucher_and_attendee_redeems_it(client, organiser, event):
    ...
```

## 12. Sourcery Dashboard Review Rules

Eventyay does not commit a Sourcery config file. When configuring Sourcery in its dashboard, mirror these rules:

1. Require `django_scopes.scope(event=event)` for event-owned ORM queries and flag N+1 queries.
2. Flag logs that expose PII/secrets, use eager f-strings, wrap exceptions in `str()`, or format exceptions inside `logger.exception()`.
3. Treat Django migrations strictly: flag broken/ghost migrations, un-migrated model diffs, metadata-only migrations, and non-idempotent/unbatched data migrations.
4. Enforce i18n hygiene: gettext/`{% trans %}`/`$t()` for user-facing strings; update `django.pot` (Django/shared UI), `djangojs.pot` (non-webapp JS), and `app/eventyay/webapp/locales/en.json` (Vue webapp `$t()` strings) via `make localegen`; never commit `locale/en/LC_MESSAGES/*.po`.
5. Flag jQuery, inline scripts, inline CSS, `!important`, fragile `.closest(...)` selectors, and generic `Error` replacement in `ky`/fetch handlers.
6. Require `eventyay.*` imports only, top-level imports, and specific exception types.
7. Require user-flow-first Django pytest tests under `app/tests/stable/` (and workflow-helper tests under `.github/scripts/`) with flow-based naming; flag DRY violations, unnecessary new files for small additive changes, missing authz checks, and unrelated PR changes.

## 13. Providing Actionable Feedback

When leaving review comments:

1. **Be Explicit**: Do not just say "fix imports". Say "Use `eventyay.*` for this import instead of `pretalx.*`."
2. **Provide Code Snippets**: If an ORM query is missing a scope or a log exposes PII, provide the corrected snippet.
3. **Cite Sources**: Reference `agents.md`, `.github/skills/code-review/SKILL.md`, or the matching file in `.github/instructions/`.
4. **Prioritize Severity**: Treat missing Django scopes, PII/secret leakage, broken/unsafe migrations, authz gaps, N+1 queries, and generic exceptions as blocking issues.
5. **AI Attribution**: End AI-authored review comments/summaries with `Reviewed with <Model> in <Harness/IDE>, run from <Environment>.` (include only details you know), per `agents.md`.
