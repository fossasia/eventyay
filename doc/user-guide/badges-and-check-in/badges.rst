Badges
======

The badges plugin is available from the shared
:doc:`plugin reference </reference/plugins>`.

Flow groups
-----------

In the badge layout editor, select several text fields and choose **Join flow group**.
When an attendee hides a field (or it is empty), the remaining fields move into the
free slots instead of leaving a blank gap.

* **Movement direction** controls which designed slot is filled first (down, up, left, or right).
* **Adopt style of the slot the field moves into** copies that slot's font, weight, color, alignment, and width onto the field that occupies it. The field's content is unchanged.
* **Adapt content to container width** is turned on for fields when they join a flow group, so long text shrinks to the slot width. You can turn it off per field.
* **Lock position** keeps an object (for example a QR code) in place so it is not used as a packing slot.

Stacked text fields close empty gaps automatically and keep their own font size. The default attendee badge layout (name, job title, company) uses this behavior without an explicit flow group. Join an explicit flow group to choose direction, lock objects, turn on slot-style adoption, and enable width autofit.
