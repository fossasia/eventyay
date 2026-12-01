:orphan:

API release notes
=================

Access codes (``/api/events/{event}/access-codes/``)
----------------------------------------------------

* **Breaking:** ``track`` and ``submission_type`` are now lists ``tracks`` and
  ``submission_types`` (arrays of primary keys). An empty list means the code
  applies to all tracks / all session types. Existing single values migrate to
  one-element lists. Expand with ``?expand=tracks,submission_types``.

API changes are published with `GitHub Releases
<https://github.com/fossasia/eventyay/releases>`_. Use the unified
:doc:`API reference </api-reference/index>` for current integration details.
