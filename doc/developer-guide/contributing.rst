Contributing
============

We welcome contributions to Eventyay. For the canonical, up-to-date guide, see
`CONTRIBUTING.md on GitHub <https://github.com/fossasia/eventyay/blob/dev/CONTRIBUTING.md>`_.

Getting started
---------------

1. Fork the `Eventyay repository <https://github.com/fossasia/eventyay>`_.
2. Clone your fork and switch to the ``dev`` branch.
3. Set up a local development environment (Docker is recommended): see
   :doc:`local-development` or
   `README.rst <https://github.com/fossasia/eventyay/blob/dev/README.rst>`_.
4. Create a new feature branch from ``dev`` for every change. Do not commit
   directly to ``dev`` or ``main``.

Branch naming
-------------

Use a lowercase prefix describing the kind of change followed by a short,
hyphenated slug (for example, ``fix/presale-checkout-login`` or
``docs/8385-developer-guide-contributing``):

* ``feat/`` or ``feature/`` — new functionality
* ``fix/`` or ``fix-`` — bug fix
* ``hotfix/`` — urgent production fix
* ``chore/`` or ``patch/`` — tooling, dependencies, or housekeeping
* ``docs/`` — documentation only
* ``test/`` — test-only changes
* ``refactor/`` — restructuring without behavior change
* ``ci/`` — GitHub Actions or CI changes
* ``i18n/`` — translations and locale updates
* ``migration/`` — database migrations
* ``perf/`` — performance improvements
* ``style/`` — formatting only

The branch prefix drives the automatic intent label applied to pull requests.

Commit messages
---------------

Use `Conventional Commits <https://www.conventionalcommits.org/>`_ style:

.. code-block:: text

   type(optional-scope): short summary

   Optional longer body explaining motivation, trade-offs, or migration notes.

Write the subject line in imperative mood (for example, ``fix(presale): show login modal when checkout requires auth``). Keep commits atomic and focused on one concern.

Development and testing
-----------------------

Run the following common commands from ``app/`` (for local Python development):

.. code-block:: bash

   uv sync --all-extras --all-groups
   . .venv/bin/activate
   python manage.py migrate
   python manage.py runserver
   pytest tests/stable

See :doc:`local-development` for Docker commands and static asset builds, and
`README.rst <https://github.com/fossasia/eventyay/blob/dev/README.rst>`_ for
frontend development (``EVY_NPM_DEV``) and local plugin development
(``EVY_PLUGIN_DEV_MODE``).

Architecture rules
~~~~~~~~~~~~~~~~~~

* Product code lives under ``app/eventyay/``, tests under ``app/tests/`` (new
  CI-executed tests under ``app/tests/stable/``), and documentation under
  ``doc/``.
* Wrap event-owned ORM queries with ``django_scopes.scope(event=event)``.
* Keep imports at the top of files unless a local import is required to break
  a circular import.
* Preserve specific exception types instead of catching generic ``Exception``.
* Do not introduce new jQuery usage or inline scripts; use external ES modules.
* Use ``select_related`` and ``prefetch_related`` where appropriate to avoid
  N+1 queries.

Pull request guidelines
-----------------------

1. Push your branch to your fork and open a pull request against ``dev``.
2. Link the pull request to a GitHub issue using closing keywords in the
   **PR description** (not the title), for example: ``Fixes #123``.
3. Keep PRs small and focused on one concern so they can be reviewed quickly.
4. Add or update tests when behavior changes, and ensure CI checks pass before
   requesting review.
5. Attach a short screencast video showing your change working when relevant,
   especially for UI changes.
6. For large or long-running work, open a **draft** pull request early.
7. Do not repeatedly tag reviewers; pull requests are reviewed in turn.

See `CONTRIBUTING.md <https://github.com/fossasia/eventyay/blob/dev/CONTRIBUTING.md>`_
for details on automatic PR labeling, screencast requirements, and new
contributor limits.

Translations
------------

Translations are managed through
`Hosted Weblate <https://hosted.weblate.org/projects/eventyay/eventyay/>`_.
Contributors can translate directly in the browser without cloning the
repository.

AI-assisted development
-----------------------

Contributors using AI tools should follow the repository guidance in:

* `agents.md <https://github.com/fossasia/eventyay/blob/dev/agents.md>`_
* `.github/instructions/ <https://github.com/fossasia/eventyay/tree/dev/.github/instructions>`_
* `.agents/skills/ <https://github.com/fossasia/eventyay/tree/dev/.agents/skills>`_

Licensing
---------

All contributions are accepted under the
`Apache License 2.0 <https://github.com/fossasia/eventyay/blob/dev/LICENSE>`_.
See `CLA.md <https://github.com/fossasia/eventyay/blob/dev/CLA.md>`_ for
Contributor License Agreement details.
