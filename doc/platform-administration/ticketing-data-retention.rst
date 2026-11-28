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

.. note::

   The minimum days setting applies to the whole-event manual action. Automatic retention policies and trash recovery
   consume the remaining settings when enabled.

Who may anonymize
-----------------

Anonymizing a whole event is limited to members of the organizer's Core Organizing Team. Platform administrators are
not part of that team by default. The Core Organizing Team cannot be deleted, always has every permission, and cannot be
left without an active member: removing or anonymizing its last active member is refused.

Point organizers to :ref:`user-anonymizing-ticketing-data` for details on what is removed and how to download invoices
beforehand.

Restoring data from trash
-------------------------

When an organizer chooses to keep an encrypted copy during anonymization, it is retained for the configured **Days to
keep original data in trash** (default 30 days) and purged automatically when it expires. While that copy exists,
personal data remains stored in encrypted form on the platform.

Platform administrators can view all anonymization runs and restore an unexpired copy from **Ticketing data
anonymization** in the admin area:

* Each row shows the event, start time, run status and when the encrypted copy expires.
* Choose **Restore** to put the original buyer and attendee details back into the event. Restoring also disables and
  resets any active automatic retention policy for that event so it does not immediately re-run.
