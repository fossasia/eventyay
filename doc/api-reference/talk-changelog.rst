:orphan:

API release notes
=================

API changes are published with `GitHub Releases
<https://github.com/fossasia/eventyay/releases>`_. Use the unified
:doc:`API reference </api-reference/index>` for current integration details.

Access codes for multiple tracks and session types
--------------------------------------------------

An access code (``/api/events/{event}/access-codes/``) can now be restricted to
several tracks and session types instead of at most one of each.

* New ``tracks`` and ``submission_types`` fields hold lists of track and session
  type IDs. An empty list means the access code is valid for all tracks or all
  session types. When updating, leave a field out to keep its current value.
* The ``expand`` parameter now accepts ``tracks`` and ``submission_types``.
  ``track`` and ``submission_type`` are no longer expandable and are ignored.
* The singular ``track`` and ``submission_type`` fields are deprecated but still
  work:

  * On write, they restrict the access code to that one track or session type.
    They are ignored when the plural field is sent in the same request, and
    ``null`` does not clear the restriction. Send an empty ``tracks`` or
    ``submission_types`` list to allow all.
  * On read, they contain the ID when the access code is restricted to exactly
    one track or session type, and ``null`` otherwise.

* Existing access codes keep their track and session type restriction, which is
  now returned in the new list fields.
