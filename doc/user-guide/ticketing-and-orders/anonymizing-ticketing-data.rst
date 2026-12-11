.. _user-anonymizing-ticketing-data:

Anonymizing ticketing data
==========================

Once an event is over you usually no longer need to know *who* bought a ticket, only *that* tickets were sold.
Anonymizing ticketing data removes the names, email addresses, phone numbers and addresses of buyers and attendees
from an event while keeping what you need for your statistics and bookkeeping.

Records are not deleted. Orders, ticket counts, totals, payments, check-ins and the answers to your questions stay in
place; the buyer and attendee identifiers on them are removed, and old invoice PDFs are regenerated
with redacted buyer fields.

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
     - Name, email, company and address are removed.
     - Product, price, taxes, seat, check-ins, and job title (if populated).
   * - Invoice address
     - Name, company, address, VAT ID and internal reference are removed.
     - Nothing; the address is cleared.
   * - Invoices
     - Buyer details are replaced and the PDF is regenerated with redacted buyer fields. The old PDF file is deleted.
     - Invoice number, date, line items, amounts and taxes. Line descriptions can still contain answers to
       questions configured to print on invoices.
   * - Payments
     - Identifying data stored for the payment provider, such as account holder names, is removed. Bank transfer
       transactions lose the payer's details.
     - Amounts and payment state. Retained payment references depend on the provider. Export any references
       you need for reconciliation before anonymizing.
   * - Questions and answers
     - Nothing. Free-text answers are kept as they are.
     - Everything.
   * - Order links
     - The order secret and the ticket page secret are replaced, so old confirmation emails no longer open the order.
     - Nothing to keep.
   * - Waiting list, carts, email queue
     - Single-order anonymization does not change these records. The event-wide run removes or replaces names, emails
       and phone numbers in waiting list entries and attendee email queue recipients. It changes only expired carts;
       active carts keep their data.
     - The entries themselves.
   * - Video platform accounts
     - Whole-event anonymization clears attendee profiles, names, email addresses, token IDs and client IDs.
     - Team and organizer accounts are preserved. Single-order anonymization leaves video accounts intact.
   * - Logs
     - Contact details in order history are masked. Whole-event anonymization also masks contact details in
       waiting-list voucher logs.
     - The history itself.

Anonymizing does not change who is linked to an order by email address. Because an anonymized order has a placeholder
email, it no longer appears under a user's account.

.. warning::

   **Anonymizing is permanent unless an administrator can restore an encrypted copy.** Tax law in your country may require you to keep complete invoices for several
   years. Download them before you anonymize. You are responsible for meeting these requirements.

Download your invoices first
----------------------------

Open the event's invoice downloads page (``…/orders/invoice-downloads/``) to download:

* **Invoice PDFs** – a ZIP archive with one PDF per invoice.
* **Invoice spreadsheet** – an Excel workbook with invoice details and line items.

On the whole-event anonymization page, select the categories you want under **Download ticketing data**.
You can include order and attendee contact details, billing addresses, invoice PDFs, the invoice spreadsheet,
and the waiting list. **Download selected data** saves them in one ZIP archive while keeping you on the page.
Keep the archive private and confirm that you downloaded the records you need before anonymizing.
For contact details, billing addresses, or waiting lists with more than 10,000 records, use the event export page.
Single-order anonymization does not provide invoice downloads or ask for confirmation, so download any needed invoices
separately before confirming a single-order anonymization.

Anonymizing a single order
--------------------------

On an order's page, a team member with the *Can change orders* permission can choose **Anonymize**. This is useful
for a single deletion request. It anonymizes only that order and works at any time after the event has ended.
Personal details on an anonymized order are locked. You can still update operational fields such as the
check-in attention flag.

Anonymizing a whole event
-------------------------

In **Settings → Danger zone → Data management**, **Anonymize ticketing data** anonymizes every order of the event.

* Only members of your organizer's **Core Organizing Team** see this action. See :ref:`user-teams`.
* It is available only after the event has ended **plus** a waiting period. The platform administrators set the
  waiting period; the default is 14 days. For events with several dates, the last date counts.
* You must have logged in recently. If not, you are asked for your password again.
* The page shows how many orders, attendees and invoices are affected and repeats the tax warning.
* You confirm that you downloaded your invoices and type the event name.

Anonymization runs in the background and the page shows its progress. If a run fails, open the page again and choose
**Resume anonymization**; orders that were already anonymized are skipped. (If a worker is interrupted before finishing,
the task is requeued by the broker rather than immediately marked failed.)


Encrypted copies
----------------

If the platform offers encrypted trash, choose **Keep an encrypted copy in trash** before starting manual
anonymization, or enable it under **Settings → Data retention** for a scheduled run. A platform administrator
can restore the identity data captured by that run before the copy expires. The default is 30 days.
Restoring a copy disables the event's automatic anonymization schedule.
