.. _user-anonymizing-ticketing-data:

Anonymizing ticketing data
==========================

Once an event is over you usually no longer need to know *who* bought a ticket, only *that* tickets were sold.
Anonymizing ticketing data removes the names, email addresses, phone numbers and addresses of buyers and attendees
from an event while keeping what you need for your statistics and bookkeeping.

Records are not deleted. Orders, ticket counts, totals, payments, check-ins and the answers to your questions stay in
place; the buyer and attendee identifiers on them are removed, and old invoice PDFs are deleted and generated again
without buyer details.

.. warning::

   **Free-text answers are kept exactly as they are.** If an attendee typed their name, email address or other
   personal details into an answer, that text is still there afterwards and can identify them. Review your questions
   and the answers you keep before you anonymize.

What is anonymized and what stays
---------------------------------

.. list-table::
   :header-rows: 1
   :widths: 30 35 35

   * - Data
     - What happens
     - What stays
   * - Order contact
     - Email becomes a unique placeholder ending in ``@eventyay.invalid``, phone number is removed.
     - Order code, status, totals, dates, sales channel.
   * - Attendees
     - Name, email, company, address and job title are removed.
     - Product, price, taxes, seat, check-ins.
   * - Invoice address
     - Name, company, address, VAT ID and internal reference are removed.
     - Nothing; the address is cleared.
   * - Invoices
     - Buyer details are replaced and the PDF is regenerated without them. The old PDF file is deleted.
     - Invoice number, date, line items, amounts and taxes.
   * - Payments
     - Identifying data stored for the payment provider, such as account holder names, is removed. Bank transfer
       transactions lose the payer's details.
     - Amounts, payment state and the provider reference IDs needed to reconcile with your provider.
   * - Questions and answers
     - Nothing. Free-text answers are kept as they are.
     - Everything.
   * - Order links
     - The order secret and the ticket page secret are replaced, so old confirmation emails no longer open the order.
     - Nothing to keep.
   * - Waiting list, carts, email queue
     - Names, emails and phone numbers are removed or replaced.
     - The entries themselves.
   * - Video platform accounts
     - Profile and name are cleared for attendees of the event. Team members and organizers are not touched.
     - Everything else on the platform is not changed.
   * - Logs
     - Contact details in the order and waiting list history are masked.
     - The history itself.

Anonymizing does not change who is linked to an order by email address. Because an anonymized order has a placeholder
email, it no longer appears under a user's account.

.. warning::

   **Anonymizing is permanent unless a temporary encrypted copy is kept.** Tax law in your country may require you to
   keep complete invoices for several years. Download them before you anonymize. You are responsible for meeting these
   requirements.

Download your invoices first
----------------------------

Open the event's invoice downloads page (``…/orders/invoice-downloads/``) to download:

* **Invoice PDFs** – a ZIP archive with one PDF per invoice.
* **Invoice spreadsheet** – an Excel workbook with invoice details and line items.

The anonymize page links to this page and asks you to confirm that you downloaded what you need.

Anonymizing a single order
--------------------------

On an order's page, a team member with the *Can change orders* permission can choose **Anonymize**. This is useful
for a single deletion request. It anonymizes only that order and works at any time after the event has ended.
An anonymized order can no longer be edited.

Anonymizing a whole event
-------------------------

In **Settings → Danger zone → Data management**, **Anonymize ticketing data** anonymizes every order of the event.

* Only members of your organizer's **Core Organizing Team** see this action. See :ref:`user-teams`.
* It is available only after the event has ended **plus** a waiting period. The platform administrators set the
  waiting period; the default is 14 days. For events with several dates, the last date counts.
* You must have logged in recently. If not, you are asked for your password again.
* The page shows how many orders, attendees and invoices are affected and repeats the tax warning.
* You confirm that you downloaded your invoices and type the event name.

Anonymization runs in the background and the page shows its progress. If it is interrupted, for example because a
server restarts, open the page again and choose **Resume anonymization**. Orders that were already anonymized are
skipped.

Automatic data retention
------------------------

In **Settings → Data retention**, members of the **Core Organizing Team** can turn on automatic anonymization and
choose how many days after the event ends (or after its last date, for an event series) personal data should be
anonymized. The available periods are configured by platform administrators (by default 30, 60, 90, 180 or 365 days).

Before automatic anonymization runs, active Core Organizing Team members receive reminder emails with the scheduled
date, the number of affected orders, tickets and invoices, and links to download invoices or postpone:

* **First reminder** – sent before the scheduled date (by default 14 days ahead).
* **Final reminder** – sent 24 hours before anonymization starts.
* **Completion notice** – sent once automatic anonymization finishes.

To delay a scheduled run, open **Settings → Data retention** and use **Postpone anonymization**. Platform
administrators may cap the total number of days you can postpone or disable postponement. Once anonymization has
started, the retention policy can no longer be changed.

Keeping a temporary encrypted copy (trash)
------------------------------------------

If platform administrators enable the trash option, you can choose to keep an encrypted copy of the original buyer and
attendee details for a limited time (by default 30 days) before it is permanently purged.

* While the copy is kept, **only platform administrators** can restore the original data; organizers cannot restore it
  themselves.
* Keep in mind that while the encrypted copy exists in trash, personal data is still stored on the platform until the
  retention period expires.
