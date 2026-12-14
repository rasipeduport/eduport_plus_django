# Class quota

One rule decides how many class hours a payment-managed student may book. It is the same for every student,
however they joined.

```
quota      = opening paid hours (prefilled students without imported payments only)
           + hours credited by verified tuition payments   (sales.PaymentClassCredit, imported ones included)
           + active Additional Hours                       (sales.AdditionalHoursAllocation)
used       = historical attended hours (prefilled students only)
           + hours of the student's sessions, except cancelled or credit-returned ones
remaining  = quota - used
```

`Student.total_class_quota` stores the quota. It changes only together with the record that explains the change, in the
same transaction. `manage.py check_class_quota [--strict]` checks it against the records. Used and remaining hours are
calculated by `sessions.services.calculate_credits_used`. The booking check, the Hub's quota card and Additional Hours
all read that function. One class is one quota hour.

## Tuition payments

Every verified tuition payment adds exactly its own `Payment.classes` to the quota, once. `Payment.classes` is the class
allocation the payment was collected for (`sales.payments.allocation`); it is never worked out again from the amount.

- **Enrollment:** the first verified tuition creates the student, and its payment is credited with source
  `ENROLLMENT`.
- **AutoPay instalments** are credited with source `AUTOPAY_INSTALLMENT`.
- **Every other verified payment after enrollment** is credited with source `PAYMENT`. That covers a remaining balance
  and the payments of an additional purchase (Finance → New Purchase), whether in full or in parts.
- **Imported historical payments** of a prefilled student are credited with source `IMPORTED`, once, when they are
  imported (see below).

Each credit is one `sales.PaymentClassCredit` row (`sales_payment_class_credits`), unique per payment. It is written in
the same transaction as the quota increase, under the sale lock with the student row locked. Database triggers keep the
ledger as history:

- a row is never changed or deleted;
- a row always matches its payment: verified tuition, the sale's student and exactly its classes.

**When a payment is not credited.** A pending, failed, expired or unverified payment is never credited. One that
succeeds later is credited when it succeeds. These cannot credit twice:

- a webhook delivered again, or replayed by the event backfill (the early return on `SUCCEEDED`);
- a duplicate PaymentIntent (refused);
- two direct receipts sent at once (the request ID under the sale lock);
- the same payment written a second time (the unique row).

**Refunds and disputes** keep their existing behaviour. They are recorded and change no quota.

## Payments before the ledger (2026-12-03)

Migration `sales.0024` creates the ledger. It also records every payment the earlier rules credited (enrollment and
AutoPay instalments) as `BACKFILL`, without changing any quota, because those classes are already in it.

Before that date, other payments after enrollment were recorded money only: remaining balances and additional
purchases. They stay uncredited. Finance reports them in `classes_not_credited`, and Additional Hours refuses with
`PAID_CLASSES_NOT_CREDITED` until they are resolved.

- `manage.py report_uncredited_payments [--student EDP…] [--csv]` lists them. It is read-only.
- Crediting any of them needs a separate, approved reconciliation.
- `manage.py backfill_payment_class_credits [--apply]` repeats the quota-neutral backfill. A full-stack deploy stops
  the previous worker and beat before the new backend migrates. As a safety net, still run the command once after
  deploying: it records only payments the earlier rules credited and changes no quota.
- The report and the backfill decide "verified", "has a ledger row" and "is an instalment" in one query, so a payment
  credited while they run is never mistaken for a money-only one.

## Additional Hours

Additional Hours keep their own model and workflow:

- the hours enter the quota when they are added;
- their payment is collected later and never changes the quota;
- they never become a sale, a quote or a tuition payment.

## Prefilled (legacy) students

```
manage.py import_legacy_students <file.json> --actor <admin> \
    (--enrollment-sheet <enrollment.csv> --recurring-sheet <recurring.csv> | --without-payment-history) [--apply]
```

imports students whose earlier class records were kept outside Eduport Plus.

- **The input file** is a JSON list, or `{"students": [...]}`. It holds real names and phone numbers, so keep it outside
  Git. Each object has these fields:
  - `student_code`, `full_name`, `mobile` (text or a whole number, with the country's dial code), `grade`
  - `country` (India, UAE, Oman, Bahrain, Qatar, Kuwait or Saudi Arabia), `curriculum`, `joined_date`
  - `tutor`, `mentor` (username or full name of an active account)
  - `paid_classes`, `attended_classes` (whole or half hours)
- **The sheets** are the enrollment sheet and the recurring sales sheet, exported as CSV. They also hold real names and
  phone numbers: keep them outside Git. Give both, or `--without-payment-history` to keep `paid_classes` as an opening
  balance with no payments. That choice is final for each student created, so it is never made by leaving the sheets
  out.
- **What each student gets:**
  - a Learn login and its pending invitation;
  - an ordinary `PAYMENTS` student, with its timezone and `+`-prefixed mobile number set from the country, and its
    admission date and `created_at` set to the joined date;
  - a `StudentAccount` for Finance, with no enquiry and no guardian. Its identity is locked, as after any first
    payment, so a name is fixed only through the audited identity correction, which updates the student and the
    account together;
  - a mentor and a tutor from the input file, set through the reassign endpoint;
  - with the sheets, the school from the enrollment sheet, and its state only when the cell is a real state rather than
    the country again (Oman, UAE...). Different values in a student's rows are left out, never chosen between. The
    sheet's email is never imported, as a login email or a guardian: whose it is (student or parent) is not confirmed.
    `StudentOpeningBalance.details['profile']` says what was imported, from which row, and what was left out and why;
  - with the sheets, a staff note (Hub → Notes) for each source remark that promises free classes, word for word with
    the row and payment it came from. The free classes are never added to the quota;
  - one `students.StudentOpeningBalance` row with the attended hours, and the paid hours unless they are imported as
    payments.
- **The attended hours** count as used. They are never turned into sessions.
- **With `--without-payment-history`,** the opening balance holds the paid hours and the quota starts there. No sale or
  payment is created, and the payment history stays empty.
- **With the sheets,** the student's earlier payments are imported as they happened (`students.legacy_history`):
  - Rows are matched by the EDP ID in the "Unique ID" column only, never by name or phone.
  - Each matching row is one `sales.Payment` on the student's one "imported history" sale (`SaleKind.HISTORICAL`), with
    method `IMPORTED`, its own date, amount and classes, and the payment type the sheet gives. The Finance history shows
    it as "Imported history · <the sheet's Sales Type>" with "Imported record · <Payment Type>".
  - The enrollment sheet's "Token" rows are the AED 100 token: money only, no classes. Every other row (New, Renewal,
    Token Balance Payment, EMI Payment) is tuition.
  - Each tuition payment credits its own classes once through the class-credit ledger, as any verified payment does.
    The opening balance's paid hours are then 0, so nothing is counted twice. The imported classes must add up to
    `paid_classes`, or nothing is imported.
  - Each payment keeps its source in `sales.ImportedPaymentRecord`: the file's name and SHA-256, the row number in the
    sheet, every cell as read, the screenshot link and the flags below. The record is never changed or deleted.
  - Nothing is invented: no quote, purchase, Stripe ID, webhook, payer details, receipt file or transaction reference,
    and the database refuses them on an imported payment, at import and afterwards.
  - The sales dashboard leaves imported payments out: it counts what Eduport Plus sold and collected.
- **What the import refuses** rather than guess:
  - a sheet whose rows do not all have the header's width, or with a required column twice;
  - a cell it cannot read (amount, classes, date, payment type, link). Dates are read only in unambiguous forms
    (2026-03-04, March 4, 2026, Mar 4, 2026): a numeric 04/03/2026 is refused;
  - an unknown sales type, or a token that is not AED 100;
  - two rows that may be one payment: the same date, amount and classes for one student, or one payment screenshot on
    two rows of either sheet, whoever's rows they are;
  - a second token, an EDP ID with no rows, and classes that disagree with `paid_classes`.
- **What it flags** and imports. Every flag of a payment is kept on its `ImportedPaymentRecord.flags`; the student's
  `StudentOpeningBalance.details['flags']` holds the plan's flags, then every payment's flag with the row it is on.
  - On the payment:
    - `MOBILE_DIFFERS`, `NAME_DIFFERS`: the row's phone or name differs from the student's (matched by EDP ID only);
    - `CLASSES_WRITTEN_AS_TEXT`, `TOKEN_CLASS_CELL`: "8classes", or a token's class cell reading "Token" or "NA";
    - `FREE_CLASSES_MENTIONED`: the remarks promise free classes (quoted in the flag). None are added to the quota;
    - `RECORDED_LATE`: the row was added to the sheet more than 31 days after its payment date;
      `RECORDED_BEFORE_PAYMENT_DATE`: it was added before its payment date;
    - `ADMISSION_DATE_DIFFERS`, `PAID_BEFORE_JOINING`, `NO_EVIDENCE`.
  - On the student only:
    - `PLAN_LARGER_THAN_PAID`: the sheets record a larger plan than what was paid. The rest is not recorded as owed;
    - `PAID_LESS_THAN_SALE_VALUE`, `PAID_MORE_THAN_SALE_VALUE`: the paid amount differs from the sheet's sale value;
    - `PLAN_FIGURES_DIFFER`: the sheets give more than one plan size or sale value.
- **Running the command:**
  - Without `--apply`, every write is rehearsed and rolled back.
  - Every tutor's scheduling lock is taken first, in one order, so the import never deadlocks with a concurrent
    reassignment.
  - One invalid record stops the whole file.
  - Learn passwords are never printed: staff retrieve them through the Hub's Learn invitation workflow.
  - A student already imported with the same name, figures and imported payments is skipped. One imported
    differently is refused, never topped up: a payment made since the import is recorded in Eduport Plus, not
    imported. A student prefilled without the sheets cannot have them added later, as that would count its paid hours
    twice.
- **Afterwards**, a prefilled student uses the same workflow as everyone else:
  - New Purchase payments credit their classes.
  - Additional Hours can be added once they have a plan.
  - Sessions use the remaining hours.

### What the screens show

| Screen | Field | Value |
| --- | --- | --- |
| Finance | Total classes purchased, Paid classes | purchases + opening paid hours + imported classes |
| Finance | Total, Paid amount | purchases + imported payments (token included) |
| Finance | `opening_balance`, `imported_history` | the opening figures; the imported payments' count, classes, amount, dates and sale |
| Finance | Purchases overview | the purchases, plus one read-only "Imported history" entry: not a purchase, nothing to open or collect |
| Finance | Payment history | real payments; imported ones "Imported history · <Sales Type>", "Imported record · <Payment Type>", with the screenshot link; the Purchase filter has "Imported history" |
| Sales dashboard | Payments, collected, recent | Eduport Plus collections only, never imported payments |
| Hub Overview | Class quota | Paid quota, Remaining (quota − used); "Used" for most students, and for a prefilled one "Attended before Eduport Plus" and "Booked in Eduport Plus" in its place |
| Hub Overview | "Classes attended" tile | attended sessions, counted ("Classes attended in Eduport Plus" for a prefilled student, with its earlier hours on their own line) |
| Hub Sessions | New Session drawer, credits left | quota − (the student row's `historical_attended_hours` + session hours) |
| Learn | Purchased | the quota |
| Learn | Attended | classes attended in Eduport Plus, counted (`attended_count`, as on dev) |
| Learn | below the cards | a prefilled student's `historical_attended_hours`, on their own line |

Hours attended before Eduport Plus are used quota, but they are never added to a count of classes and never called booked:
every screen shows them on their own.
