Check-in
========

Check-in lists and devices are available to organisers. Integrations can use
the :doc:`check-in list API </reference/unmapped/api/resources/checkinlists>`.

Counting previous entries
-------------------------

When a check-in rule compares the number of previous entries, the current
scan has not yet been counted. For example, with multiple entries enabled,
a rule of ``entries_number < 3`` allows the first three entries. A rule of
``entries_number <= 3`` also allows the fourth entry because the ticket has
exactly three previous entries at that point.
