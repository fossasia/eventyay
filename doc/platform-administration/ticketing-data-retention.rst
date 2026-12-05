.. _admin-ticketing-data-retention:

Ticketing data retention
========================

Platform administrators control how organizers may anonymize the ticketing data of their events. The settings are in
the admin area under **Global settings → Ticketing → Data retention**. Changing them requires an active staff session.

.. list-table::
   :header-rows: 1
   :widths: 40 15 45

   * - Setting
     - Default
     - Meaning
   * - Minimum days after the event before manual anonymization
     - 14
     - The whole-event **Anonymize ticketing data** action in the event danger zone is available only this many
       days after the event's end (the last date for events with several dates). Set ``0`` to allow it as soon as the
       event is over. Anonymizing a single order only requires the event to have ended.
   * - Retention periods offered to organizers
     - 30, 60, 90, 180, 365
     - Choices for automatic anonymization, as days after the event.
   * - First reminder (days before anonymization)
     - 14
     - How long before an automatic anonymization organizers are warned.
   * - Offer the option to keep original data in trash
     - on
     - Whether organizers may keep the original data for a limited time so an administrator can restore it.
   * - Days to keep original data in trash
     - 30
     - How long that data is kept.
   * - Maximum postponement in days
     - no cap
     - How far organizers may postpone an automatic anonymization. ``0`` disables postponement.

Who may anonymize
-----------------

Core Organizing Team members and platform administrators with an active staff session can anonymize a whole event. The Core Organizing Team cannot be deleted, always has every permission, and cannot be
left without an active member: removing or anonymizing its last active member is refused.

Restoring an encrypted copy
---------------------------

Open **Admin → Global settings → Ticketing → Data retention** in an active staff session. Choose **Restore** beside a
completed run with an unexpired copy. Eventyay restores the identity fields captured by the run, records the restore
in the event log, disables automatic anonymization for that event, and removes the copy. Orders anonymized before
the run are outside the copy.

Encrypted copies expire after the configured number of days and are removed by periodic cleanup. Web and worker
processes must share the private data directory so administrators can open the copies the worker creates.

See :ref:`user-anonymizing-ticketing-data` for the organizer flow.
