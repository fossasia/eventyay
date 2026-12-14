Small-scale manual deployment
=============================

A manual deployment runs Eventyay from a source checkout on one host. Set
up Python 3.12, `uv`_, PostgreSQL, Redis, Node.js with npm, GNU Make,
and the system dependencies listed in the repository's
``deb-packages.txt``. If you prefer to use
containers, see :ref:`dockersmallscale`.

Prepare PostgreSQL
------------------

Create a login role and a database for the example below. On a host that
provides a ``postgres`` operating-system account, run::

    sudo -u postgres createuser --pwprompt eventyay
    sudo -u postgres createdb --owner=eventyay eventyay

Enter a unique password at the prompt. Supply the same password in the
Eventyay configuration as described below.

Configuration
-------------

Use ``app/``, the directory that contains ``manage.py``, as the working
directory for management commands and application services. Create a
``.env`` file in that directory and restrict access to the account that
runs Eventyay. Here is a starting point for local PostgreSQL and Redis::

    EVY_SITE_URL=https://events.example.org
    EVY_SHORT_URL=https://events.example.org
    EVY_ALLOWED_HOSTS='["events.example.org"]'
    EVY_POSTGRES_DB=eventyay
    EVY_POSTGRES_USER=eventyay
    EVY_POSTGRES_HOST=localhost
    EVY_POSTGRES_PORT=5432
    EVY_REDIS_URL=redis://localhost/0

Set ``EVY_RUNNING_ENVIRONMENT=production`` in the process environment
before starting management commands, the web application, and Celery.
Eventyay selects its environment-specific TOML file before reading
``.env``. Values from ``.env`` override TOML defaults. You can also put
non-secret overrides in ``app/eventyay.local.toml`` using names such as
``postgres_host`` and ``redis_url``.

Set the database password and a generated Django secret key using the
secret files ``app/.secrets/EVY_POSTGRES_PASSWORD`` and
``app/.secrets/EVY_SECRET_KEY``, or supply them through your deployment
environment. Set the email backend, SMTP server, and sender address for
your installation. See the :ref:`configuration reference <config>` for
the supported settings and their precedence.

Install and run Eventyay
------------------------

From ``app/``, install the Python dependencies and activate the virtual
environment. With PostgreSQL and Redis running and the configuration in
place, run migrations and build the production assets::

    uv sync --all-extras
    . .venv/bin/activate
    export EVY_RUNNING_ENVIRONMENT=production
    python manage.py migrate
    make production
    python manage.py create_admin_user

Use the :doc:`platform runtime guide <platform-runtime>` to run the web
application, Celery workers, and Celery beat under a process supervisor.
Use the same configuration for each process. See the :doc:`deployment
and reverse-proxy guide <deployment>` for HTTPS and routing.

.. _manual_plugininstall:

Install a plugin
----------------

Follow the plugin's installation instructions using the same Python
environment as Eventyay. Apply any required migrations, rebuild assets if
the plugin supplies them, and restart the processes that load the plugin.
See `plugins and extensions`_ for available plugins.

.. _uv: https://docs.astral.sh/uv/getting-started/installation/
.. _plugins and extensions: https://github.com/fossasia/eventyay#plugins-and-extensions
