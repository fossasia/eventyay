.. _dockersmallscale:

Small-scale deployment with Docker
==================================

Use the `production deployment guide`_ to run Eventyay on a single host.
It covers Docker Compose, persistent storage, nginx, HTTPS, and backups.

Configuration
-------------

Follow the guide to place the production Compose file in your deployment
directory. Copy ``deployment/env.sample`` from the repository to ``.env``
beside that Compose file. Set the public URL, allowed host, PostgreSQL
credentials, and email settings for your instance. The application uses the
``EVY_POSTGRES_*`` variables and the database container uses the
``POSTGRES_*`` variables. Use the same database name, username, and password
for both.

The sample sets ``EVY_RUNNING_ENVIRONMENT=production``. Compose passes the
application variables from ``.env`` to the Eventyay services, where they
override the production TOML defaults. See the :ref:`configuration reference
<config>` for settings and secret-file options.

.. _docker_plugininstall:

Install a plugin
----------------

Use the plugin's deployment instructions to make it available in the
Eventyay image, then deploy that image to the web and background services.
See `plugins and extensions`_ for available plugins.

.. _production deployment guide: https://github.com/fossasia/eventyay/blob/main/DEPLOYMENT.md
.. _plugins and extensions: https://github.com/fossasia/eventyay#plugins-and-extensions
