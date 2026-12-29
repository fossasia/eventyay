Announcements module
====================

The announcements module pushes announcements to all connected users.

Managing announcements
----------------------

Organisers create, activate, archive and clone announcements on the
**Announcements** page in the event's Home area. There are no websocket commands
for this.

Announcements can have an expiry timestamp (``show_until``), or can be
deactivated manually by the organisers by changing their state from ``active``
to ``archived``. Only two state transitions (``draft`` to ``active``,
``active`` to ``archived``) are permitted.

Receiving announcements
-----------------------

Announcements are always sent out with a ``created_or_updated`` message::

    <= ["announcement.created_or_updated", {"id": "", "text": "", "show_until": "", "state": "active"}]

When an announcement was just activated, the message also has ``"notify": true``
for users with an account who had a valid ticket when they connected. Clients
then show a browser notification, if the user allows them and the page is not
in focus.

Additionally, all currently visible announcements are listed in the initial
response after authenticating, as the ``"announcements"`` field. The
``event.updated`` message has the same field while announcements are enabled.
