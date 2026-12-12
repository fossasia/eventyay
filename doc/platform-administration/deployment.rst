Deployment and reverse proxy
============================

Production deployments need HTTPS, PostgreSQL, Redis, and a reverse proxy.

The `production deployment guide`_ explains how to configure nginx and
obtain TLS certificates with Certbot. The `nginx template`_ forwards web
requests to port 8000 and WebSocket requests to port 8001. It also serves
the collected static files and uploaded media.

For a manual deployment, adapt the server name and file paths in the
template to your installation. Point the web and WebSocket locations at
the ports used by the corresponding processes. Use the collected
``STATIC_ROOT`` directory and the configured ``MEDIA_ROOT`` for static files
and uploaded media.

.. _production deployment guide: https://github.com/fossasia/eventyay/blob/main/DEPLOYMENT.md
.. _nginx template: https://github.com/fossasia/eventyay/blob/main/deployment/nginx/enext-direct
