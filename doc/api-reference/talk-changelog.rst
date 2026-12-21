:orphan:

API release notes
=================

API changes are published with `GitHub Releases
<https://github.com/fossasia/eventyay/releases>`_. Use the unified
:doc:`API reference </api-reference/index>` for current integration details.

Access codes for multiple tracks and session types
--------------------------------------------------

An access code (``/api/events/{event}/access-codes/``) can now be restricted to
multiple tracks and session types instead of at most one of each.

* New ``tracks`` and ``submission_types`` fields accept and return arrays of
  track and session type IDs. An empty array means unrestricted access (valid
  for all tracks or all session types).
* When updating an access code, omitting both ``tracks`` and its legacy
  ``track`` alias (or both ``submission_types`` and ``submission_type``)
  preserves existing restrictions. Send an empty plural array (``[]``) to
  clear a restriction.
* The ``expand`` query parameter now accepts ``tracks`` and
  ``submission_types``. Legacy ``track`` and ``submission_type`` values are no
  longer expandable and are ignored.
* The singular ``track`` and ``submission_type`` fields are deprecated but
  retained for backward compatibility:

  * On read, they return the ID when the access code is restricted to exactly
    one track or session type, and ``null`` otherwise.
  * On write, they restrict the access code to that single track or session
    type. When the corresponding plural field (``tracks`` or
    ``submission_types``) is also supplied, the plural field takes precedence
    and the singular field is ignored. Sending ``null`` or an empty value does
    not clear existing restrictions; send an empty ``tracks`` or
    ``submission_types`` array instead.

* Existing access codes retain their track and session type restrictions after
  migration, and those restrictions are returned in ``tracks`` and
  ``submission_types``.
