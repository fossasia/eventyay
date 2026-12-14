Configuration
=============

Eventyay loads configuration from TOML files, environment variables,
``.env``, and secret files. The shared
:doc:`configuration reference </reference/configuration>` lists the
settings and the order in which sources override one another.

Platform operators should also review the existing payment, email, telemetry,
and plugin documentation before enabling those services.

.. toctree::
   :maxdepth: 1

   turnstile
   ../admin/telemetry
