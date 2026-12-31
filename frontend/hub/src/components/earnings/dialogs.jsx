import { useEffect, useRef, useState } from 'react';
import {
  AlertTriangleIcon,
  BookOpenIcon,
  CalendarIcon,
  ChevronDownIcon,
  ClipboardCheckIcon,
  GraduationCapIcon,
  HistoryIcon,
  InfoIcon,
  MessageSquareTextIcon,
  RepeatIcon,
  UserIcon,
  XIcon,
} from 'lucide-react';

import api from '@/lib/api';
import {
  ADJUSTMENT_MAX,
  CLASS_TYPES,
  CONVERSION,
  CONVERSION_NOTE,
  EARNINGS_API,
  PAYMENT_METHODS,
  RATE_LIMIT_HINT,
  classSubject,
  classTypeLabel,
  conversionFloorProblem,
  dayLabel,
  earningsError,
  formatInr,
  indiaToday,
  monthLabel,
  rateLabel,
  rateProblem,
  requestKey,
  reviewDetail,
  stampLabel,
  unitPhrase,
} from '@/lib/earnings';
import { AMOUNT_RE, requestUrl } from '@/lib/tutor-payments';
import { useOnOpen } from '@/hooks/use-on-open';
import { RateChangeList, RateFieldError, RateSourceBadge } from '@/components/earnings/parts';
import { FormDialog } from '@/components/form-dialog';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import { Textarea } from '@/components/ui/textarea';
import { cn } from '@/lib/utils';

function FieldError({ message }) {
  return message ? <p className="text-destructive text-sm">{message}</p> : null;
}

// `error`: under the reason -- left empty (`onBlur` says when it is left), or refused by the API.
export function ReasonField({ id, value, onChange, onBlur, disabled, label = 'Reason', hint, error }) {
  return (
    <div className="grid gap-2">
      <Label htmlFor={id} required>
        {label}
      </Label>
      <Textarea
        id={id}
        value={value}
        onChange={(event) => onChange(event.target.value)}
        onBlur={onBlur}
        rows={3}
        maxLength={500}
        disabled={disabled}
        aria-required="true"
        aria-invalid={error ? true : undefined}
        aria-describedby={error ? `${id}-error` : undefined}
      />
      {hint ? <p className="text-muted-foreground text-xs">{hint}</p> : null}
      <RateFieldError id={`${id}-error`} message={error} />
    </div>
  );
}

/**
 * A press on Cancel (marked data-close) or the dialog's Close keeps the focus in the field it is in. A field left
 * empty is said so once it is left: said as Cancel or Close is pressed, the message would grow the dialog and move
 * the button from under the pointer before the click, and the dialog would stay open.
 */
function keepFocusOnClose(event) {
  if (event.target.closest('[data-slot="dialog-close"], [data-close]')) event.preventDefault();
}

const nameOf = (tutor) => tutor?.name || tutor?.email || 'this tutor';

/**
 * Record a payment already made to `tutor` outside Eduport Plus (POST
 * /api/earnings/tutors/<id>/payments/): the amount (at most `outstanding`,
 * partial payments welcome), its date, method and reference, then a review
 * before it is recorded. The dialog's own request key makes a repeated
 * submission record it once. The API refuses a reference another payment
 * still counting has, and asks for a confirmation when the same amount was
 * recorded for the tutor that day. `onSaved(answer)` gets the API's answer.
 *
 * With `asked`, a payment request under the reader's review, it records the
 * payment made for that request (POST
 * /api/earnings/payment-requests/<id>/record/): at most what was asked, and
 * with a reason when it is less.
 */
export function RecordPaymentDialog({ tutor, outstanding, asked, open, onOpenChange, onSaved }) {
  const blank = { amount: '', paid_on: indiaToday(), method: 'ACCOUNT_TRANSFER', reference: '', notes: '', difference_reason: '' };
  const [form, setForm] = useState(blank);
  const [key, setKey] = useState(requestKey);
  const [step, setStep] = useState('form');
  const [errors, setErrors] = useState({});
  const [error, setError] = useState('');
  const [duplicate, setDuplicate] = useState(null);
  const [separate, setSeparate] = useState(false);
  const [pending, setPending] = useState(false);
  useOnOpen(open, () => {
    setForm(blank);
    setKey(requestKey());
    setStep('form');
    setErrors({});
    setError('');
    setDuplicate(null);
    setSeparate(false);
  });

  const owed = Number(outstanding);
  const requested = asked ? Number(asked.amount) : null;
  // The whole of what is being paid: the request, unless less than it is owed now.
  const full = asked ? Math.min(requested, owed) : owed;
  const typed = AMOUNT_RE.test(form.amount) && Number(form.amount) > 0 ? Number(form.amount) : null;
  // Less than was asked: said why, and what is left stays owed.
  const paidLess = asked && typed !== null && typed < requested;
  const set = (field) => (event) => setForm((value) => ({ ...value, [field]: event.target.value }));

  const check = () => {
    const found = {};
    if (typed === null) found.amount = 'Enter the amount in rupees, such as 7625 or 7625.50.';
    else if (asked && typed > requested) {
      found.amount = `At most the ${formatInr(requested)} requested can be recorded. If more was paid, an administrator must cancel this request and send one for the full amount.`;
    }
    else if (Number(form.amount) > owed) found.amount = `The payment can be at most the ${formatInr(owed)} outstanding.`;
    if (!form.paid_on) found.paid_on = 'Enter the payment date.';
    else if (form.paid_on > indiaToday()) found.paid_on = 'The payment date cannot be in the future.';
    if (!/[A-Za-z0-9]/.test(form.reference)) found.reference = 'Enter the bank UTR or the UPI transaction ID.';
    if (paidLess && !form.difference_reason.trim()) found.difference_reason = `Say why less than the ${formatInr(requested)} requested was paid.`;
    return found;
  };

  const review = (event) => {
    event.preventDefault();
    const found = check();
    setErrors(found);
    setError(Object.keys(found).length ? 'Check the highlighted fields.' : '');
    if (!Object.keys(found).length) {
      // A payment changed since the API asked about a duplicate is asked about afresh.
      setDuplicate(null);
      setSeparate(false);
      setStep('confirm');
    }
  };

  const record = async () => {
    setPending(true);
    setError('');
    try {
      const response = await api.post(asked ? requestUrl(asked.id, 'record/') : `${EARNINGS_API}/tutors/${tutor.id}/payments/`, {
        request_id: key,
        amount: form.amount.trim(),
        paid_on: form.paid_on,
        method: form.method,
        reference: form.reference.trim(),
        notes: form.notes.trim(),
        confirm_duplicate: separate,
        ...(paidLess ? { difference_reason: form.difference_reason.trim() } : {}),
      });
      onOpenChange(false);
      onSaved?.(response.data);
    } catch (err) {
      const refused = earningsError(err, 'Could not record the payment.');
      if (refused.code === 'POSSIBLE_DUPLICATE') {
        setDuplicate(refused.message);
      } else if (refused.code === 'DUPLICATE_REFERENCE' || (['INVALID_INPUT', 'EXCEEDS_REQUEST'].includes(refused.code) && refused.field)) {
        setStep('form');
        setErrors({ [refused.field || 'reference']: refused.message });
        setError('Check the highlighted fields.');
      } else {
        if (refused.code === 'IDEMPOTENCY_CONFLICT') setKey(requestKey());
        setError(refused.message);
      }
    } finally {
      setPending(false);
    }
  };

  const after = owed - Number(form.amount || 0);
  const method = PAYMENT_METHODS.find((item) => item.value === form.method)?.label;

  return (
    <Dialog open={open} onOpenChange={(next) => !pending && onOpenChange(next)}>
      <DialogContent className="sm:max-w-md">
        <DialogHeader>
          <DialogTitle>{step === 'form' ? 'Record payment' : `Record ${formatInr(form.amount)} for ${nameOf(tutor)}?`}</DialogTitle>
          <DialogDescription>
            {step === 'form'
              ? `${nameOf(tutor)} · ${asked ? `${formatInr(requested)} requested, ` : ''}${formatInr(owed)} outstanding. Record a payment already made; nothing is transferred from here.`
              : 'A recorded payment cannot be edited or deleted; one recorded by mistake is voided, with a reason.'}
          </DialogDescription>
        </DialogHeader>

        {step === 'form' ? (
          <form id="record-payment-form" onSubmit={review} className="grid gap-4" noValidate>
            <div className="grid gap-2">
              <Label htmlFor="payment-amount" required>
                {asked ? 'Amount actually paid (₹)' : 'Amount (₹)'}
              </Label>
              <Input
                id="payment-amount"
                inputMode="decimal"
                value={form.amount}
                onChange={set('amount')}
                aria-invalid={errors.amount ? true : undefined}
                aria-required="true"
              />
              <button
                type="button"
                className="text-link justify-self-start text-left text-xs underline-offset-4 hover:underline"
                onClick={() => setForm((value) => ({ ...value, amount: full.toFixed(2).replace(/\.00$/, '') }))}
              >
                {asked && full === requested ? 'The full requested amount was paid' : asked ? 'All that is outstanding was paid' : 'Pay the full outstanding balance'} (
                {formatInr(full)})
              </button>
              <FieldError message={errors.amount} />
            </div>
            {paidLess ? (
              <ReasonField
                id="payment-difference"
                label={`Why less than the ${formatInr(requested)} requested was paid`}
                value={form.difference_reason}
                onChange={(value) => setForm((current) => ({ ...current, difference_reason: value }))}
                hint={`This closes the request. The ${formatInr(requested - typed)} not paid stays outstanding.`}
                error={errors.difference_reason}
              />
            ) : null}
            <div className="grid gap-4 sm:grid-cols-2">
              <div className="grid gap-2">
                <Label htmlFor="payment-date" required>
                  Payment date
                </Label>
                <Input
                  id="payment-date"
                  type="date"
                  max={indiaToday()}
                  value={form.paid_on}
                  onChange={set('paid_on')}
                  aria-invalid={errors.paid_on ? true : undefined}
                />
                <FieldError message={errors.paid_on} />
              </div>
              <div className="grid gap-2">
                <Label htmlFor="payment-method" required>
                  Payment method
                </Label>
                <Select value={form.method} onValueChange={(value) => setForm((current) => ({ ...current, method: value }))}>
                  <SelectTrigger id="payment-method" className="w-full">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    {PAYMENT_METHODS.map((item) => (
                      <SelectItem key={item.value} value={item.value}>
                        {item.label}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </div>
            </div>
            <div className="grid gap-2">
              <Label htmlFor="payment-reference" required>
                Reference
              </Label>
              <Input
                id="payment-reference"
                value={form.reference}
                onChange={set('reference')}
                maxLength={100}
                aria-invalid={errors.reference ? true : undefined}
                aria-required="true"
              />
              <p className="text-muted-foreground text-xs">
                Bank UTR or UPI transaction ID. No two payments still counting share one.
              </p>
              <FieldError message={errors.reference} />
            </div>
            <div className="grid gap-2">
              <Label htmlFor="payment-notes">Notes (optional)</Label>
              <Textarea id="payment-notes" value={form.notes} onChange={set('notes')} rows={2} maxLength={1000} />
            </div>
            <p className="bg-muted/50 flex justify-between rounded-lg px-3 py-2 text-sm">
              <span className="text-muted-foreground">Outstanding {formatInr(owed)} → after this payment</span>
              <strong className="tabular-nums">{AMOUNT_RE.test(form.amount) ? formatInr(after) : '—'}</strong>
            </p>
          </form>
        ) : (
          <div className="grid gap-3">
            <dl className="grid grid-cols-[8rem_minmax(0,1fr)] gap-y-2 rounded-lg border px-3 py-3 text-sm">
              {asked ? (
                <>
                  <dt className="text-muted-foreground">Requested</dt>
                  <dd>{formatInr(requested)}</dd>
                  <dt className="text-muted-foreground">Actually paid</dt>
                  <dd className="font-medium">{formatInr(form.amount)}</dd>
                </>
              ) : null}
              {paidLess ? (
                <>
                  <dt className="text-muted-foreground">Why less</dt>
                  <dd className="break-words">{form.difference_reason.trim()}</dd>
                </>
              ) : null}
              <dt className="text-muted-foreground">Payment date</dt>
              <dd>{dayLabel(form.paid_on)}</dd>
              <dt className="text-muted-foreground">Method</dt>
              <dd>{method}</dd>
              <dt className="text-muted-foreground">Reference</dt>
              <dd className="font-mono text-xs break-all">{form.reference.trim()}</dd>
              {form.notes.trim() ? (
                <>
                  <dt className="text-muted-foreground">Notes</dt>
                  <dd>{form.notes.trim()}</dd>
                </>
              ) : null}
              <dt className="text-muted-foreground">Balance after</dt>
              <dd className="font-medium">{after === 0 ? `${formatInr(0)} · paid in full` : formatInr(after)}</dd>
            </dl>
            {duplicate ? (
              <div role="alert" className="border-warning/40 bg-warning/10 grid gap-2 rounded-lg border px-3 py-3 text-sm">
                <p className="flex items-center gap-2 font-medium">
                  <AlertTriangleIcon className="text-warning size-4" aria-hidden="true" />
                  Possible duplicate
                </p>
                <p>{duplicate}</p>
                <label className="flex items-center gap-2 font-medium">
                  <input
                    type="checkbox"
                    className="accent-primary size-4"
                    checked={separate}
                    onChange={(event) => setSeparate(event.target.checked)}
                  />
                  This is a separate payment
                </label>
              </div>
            ) : null}
          </div>
        )}

        {error ? <p className="text-destructive text-sm">{error}</p> : null}

        <DialogFooter>
          {step === 'form' ? (
            <>
              <Button type="button" variant="outline" onClick={() => onOpenChange(false)}>
                Cancel
              </Button>
              <Button type="submit" form="record-payment-form" disabled={!(owed > 0)}>
                Review payment
              </Button>
            </>
          ) : (
            <>
              <Button type="button" variant="outline" onClick={() => setStep('form')} disabled={pending}>
                Back
              </Button>
              <Button type="button" onClick={record} disabled={pending || (duplicate && !separate)}>
                {pending ? 'Recording…' : 'Record payment'}
              </Button>
            </>
          )}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

/** Void a payment recorded by mistake (POST /api/earnings/payments/<id>/void/), with the reason: final. */
export function VoidPaymentDialog({ payment, tutorName, open, onOpenChange, onSaved }) {
  const [reason, setReason] = useState('');
  const [error, setError] = useState('');
  const [pending, setPending] = useState(false);
  useOnOpen(open, () => {
    setReason('');
    setError('');
  });

  const confirm = async () => {
    setPending(true);
    setError('');
    try {
      const response = await api.post(`${EARNINGS_API}/payments/${payment.id}/void/`, { reason: reason.trim() });
      onOpenChange(false);
      onSaved?.(response.data);
    } catch (err) {
      setError(earningsError(err, 'Could not void the payment.').message);
    } finally {
      setPending(false);
    }
  };

  return (
    <FormDialog
      open={open}
      onOpenChange={(next) => !pending && onOpenChange(next)}
      title={payment ? `Void ${formatInr(payment.amount)} paid to ${tutorName}?` : 'Void payment'}
      description="The payment stays in the history marked Voided and no longer counts as paid; its reference can be used again. Voiding is final."
      error={error}
      onConfirm={confirm}
      confirmLabel="Void payment"
      pendingLabel="Voiding…"
      confirmVariant="destructive"
      confirmDisabled={!reason.trim()}
      pending={pending}
      size="md"
    >
      {payment ? (
        <dl className="grid grid-cols-[8rem_minmax(0,1fr)] gap-y-2 rounded-lg border px-3 py-3 text-sm">
          <dt className="text-muted-foreground">Payment date</dt>
          <dd>{dayLabel(payment.paid_on)}</dd>
          <dt className="text-muted-foreground">Method</dt>
          <dd>{payment.method_label}</dd>
          <dt className="text-muted-foreground">Reference</dt>
          <dd className="font-mono text-xs break-all">{payment.reference}</dd>
        </dl>
      ) : null}
      <ReasonField id="void-reason" value={reason} onChange={setReason} disabled={pending} />
    </FormDialog>
  );
}

/**
 * Reverse an earning or an adjustment in full (POST
 * /api/earnings/entries/<id>/reverse/), with the reason the tutor sees too.
 * The line stays, marked reversed; a reversed earning's class is never
 * earned again automatically.
 */
export function ReverseEntryDialog({ entry, tutorName, open, onOpenChange, onSaved }) {
  const [reason, setReason] = useState('');
  const [error, setError] = useState('');
  const [pending, setPending] = useState(false);
  useOnOpen(open, () => {
    setReason('');
    setError('');
  });

  const confirm = async () => {
    setPending(true);
    setError('');
    try {
      const response = await api.post(`${EARNINGS_API}/entries/${entry.id}/reverse/`, { reason: reason.trim() });
      onOpenChange(false);
      onSaved?.(response.data);
    } catch (err) {
      setError(earningsError(err, 'Could not reverse it.').message);
    } finally {
      setPending(false);
    }
  };

  const earning = entry?.kind === 'EARNING';
  return (
    <FormDialog
      open={open}
      onOpenChange={(next) => !pending && onOpenChange(next)}
      title={entry ? `Reverse ${formatInr(entry.amount)} for ${tutorName}?` : 'Reverse'}
      description={
        earning
          ? `Adds a ${formatInr(-Number(entry?.amount || 0))} reversal in ${monthLabel(entry?.month)}. The earning stays, marked reversed, and its class is never earned again automatically.`
          : `Adds a reversal of this adjustment in ${monthLabel(entry?.month)}. The adjustment stays, marked reversed.`
      }
      error={error}
      onConfirm={confirm}
      confirmLabel={earning ? 'Reverse earning' : 'Reverse adjustment'}
      pendingLabel="Reversing…"
      confirmVariant="destructive"
      confirmDisabled={!reason.trim()}
      pending={pending}
      size="md"
    >
      {entry && entry.class_type ? (
        <p className="rounded-lg border px-3 py-2 text-sm">
          {classTypeLabel(entry.class_type, { singular: true })} · {classSubject(entry)} · {dayLabel(entry.class_start)}
          {entry.rate ? ` · ${rateLabel(entry.rate, entry.unit)}` : ''}
        </p>
      ) : null}
      {entry?.conversion && !entry.conversion.reversed ? (
        <p className="border-warning/40 bg-warning/10 flex items-start gap-2 rounded-lg border px-3 py-2 text-sm">
          <AlertTriangleIcon className="text-warning mt-0.5 size-4 shrink-0" aria-hidden="true" />
          This Demo converted ({formatInr(entry.conversion.amount, { signed: true })}). Its conversion is a separate line: it
          comes up for review once this earning is reversed, to reverse or keep.
        </p>
      ) : null}
      <ReasonField id="reverse-reason" value={reason} onChange={setReason} disabled={pending} hint="The tutor sees this reason." />
    </FormDialog>
  );
}

/**
 * Add to or deduct from `tutor`'s earnings (POST
 * /api/earnings/tutors/<id>/adjustments/) in a month since the activation,
 * optionally about one of their classes (`entries`: earnings to pick from),
 * with the reason the tutor sees too. At most ADJUSTMENT_MAX either way --
 * and a deduction at most `available`, the tutor's all-time earned less paid
 * (the API checks both) -- and saved only once the administrator confirms the
 * tutor, the type and the amount on a second step. An adjustment is never
 * edited: a mistaken one is reversed.
 */
export function AdjustmentDialog({ tutor, available, months, entries, open, onOpenChange, onSaved }) {
  const [direction, setDirection] = useState('add');
  const [amount, setAmount] = useState('');
  const [month, setMonth] = useState('');
  const [about, setAbout] = useState('');
  const [reason, setReason] = useState('');
  const [step, setStep] = useState('form');
  // What the API said of the amount, shown under it until the amount or the direction changes.
  const [amountRefusal, setAmountRefusal] = useState('');
  // The reason left empty: said under it once the field is left, until one is entered.
  const [reasonLeft, setReasonLeft] = useState(false);
  const [error, setError] = useState('');
  const [pending, setPending] = useState(false);
  useOnOpen(open, () => {
    setDirection('add');
    setAmount('');
    setMonth(months?.[0] || '');
    setAbout('');
    setReason('');
    setStep('form');
    setAmountRefusal('');
    setReasonLeft(false);
    setError('');
  });

  const deduct = direction === 'deduct';
  const amountProblem = adjustmentAmountProblem(amount, { deduct, available }) || amountRefusal;
  const reasonProblem = reasonLeft && !reason.trim() ? 'Enter a reason.' : '';
  // A deduction's hint names the most that can be deducted: the unpaid earnings, never below ₹0 or above one adjustment's maximum.
  const amountHint =
    deduct && available != null && Number.isFinite(Number(available))
      ? `You can deduct up to ${formatInr(Math.min(Math.max(Number(available), 0), ADJUSTMENT_MAX))} from the tutor's available unpaid earnings.`
      : `Maximum adjustment: ${formatInr(ADJUSTMENT_MAX)}.`;
  const valid = amount.trim() && !amountProblem && reason.trim() && month;
  const classes = (entries || []).filter((entry) => entry.kind === 'EARNING');
  const signed = `${deduct ? '-' : ''}${amount.trim()}`;
  const changeAmount = (value) => {
    setAmount(value);
    setAmountRefusal('');
  };
  const changeDirection = (value) => {
    setDirection(value);
    setAmountRefusal('');
  };

  const review = () => {
    if (!valid) return;
    setError('');
    setStep('confirm');
  };

  const confirm = async () => {
    setPending(true);
    setError('');
    try {
      const response = await api.post(`${EARNINGS_API}/tutors/${tutor.id}/adjustments/`, {
        amount: signed,
        month,
        reason: reason.trim(),
        entry: about || null,
      });
      onOpenChange(false);
      onSaved?.(response.data);
    } catch (err) {
      const refused = earningsError(err, 'Could not add the adjustment.');
      // A field the API refused is fixed on the form -- the amount's message under the amount.
      if (refused.field) setStep('form');
      if (refused.field === 'amount') setAmountRefusal(refused.message);
      else setError(refused.message);
    } finally {
      setPending(false);
    }
  };

  return (
    <Dialog open={open} onOpenChange={(next) => !pending && onOpenChange(next)}>
      <DialogContent className="sm:max-w-md" onMouseDown={keepFocusOnClose}>
        <DialogHeader>
          <DialogTitle>{step === 'form' ? `Adjustment for ${nameOf(tutor)}` : 'Confirm adjustment'}</DialogTitle>
          <DialogDescription>
            {step === 'form'
              ? 'Added to the ledger with its reason, never edited: a mistaken adjustment is reversed.'
              : 'Check the tutor and the amount. Once added, an adjustment cannot be edited; a mistaken one is reversed.'}
          </DialogDescription>
        </DialogHeader>

        {step === 'form' ? (
          <AdjustmentForm
            {...{ direction, setDirection: changeDirection, amount, setAmount: changeAmount, amountProblem, amountHint, month, setMonth, months }}
            {...{ about, setAbout, classes, reason, setReason, reasonProblem, pending }}
            leaveReason={() => setReasonLeft(true)}
          />
        ) : (
          <dl className="grid grid-cols-[8rem_minmax(0,1fr)] gap-y-2 rounded-lg border px-3 py-3 text-sm">
            <dt className="text-muted-foreground">Tutor</dt>
            <dd className="font-medium">{nameOf(tutor)}</dd>
            <dt className="text-muted-foreground">Tutor ID</dt>
            <dd className="font-mono text-xs leading-5">{tutor?.tutor_code || '—'}</dd>
            <dt className="text-muted-foreground">Type</dt>
            <dd>{deduct ? 'Deduct from earnings' : 'Add to earnings'}</dd>
            <dt className="text-muted-foreground">Amount</dt>
            <dd className="font-medium tabular-nums">{formatInr(signed, { signed: true })}</dd>
          </dl>
        )}

        {/* As Record Payment does: each field to correct is highlighted, with its message under it, and said so here. */}
        {step === 'form' && (amountProblem || reasonProblem) ? <p className="text-destructive text-sm">Check the highlighted fields.</p> : null}
        {error ? <p className="text-destructive text-sm">{error}</p> : null}

        <DialogFooter>
          {step === 'form' ? (
            <>
              <Button key="cancel" type="button" variant="outline" data-close onClick={() => onOpenChange(false)}>
                Cancel
              </Button>
              <Button key="review" type="button" onClick={review} disabled={!valid}>
                Review adjustment
              </Button>
            </>
          ) : (
            <>
              {/* Buttons of their own (not the form's, relabelled), with Back focused, and Confirm deaf to the
                  second click of a double-click: the click or key press that opened this step never saves. */}
              <Button key="back" type="button" variant="outline" onClick={() => setStep('form')} disabled={pending} autoFocus>
                Back
              </Button>
              <Button key="confirm" type="button" onClick={(event) => event.detail < 2 && confirm()} disabled={pending}>
                {pending ? 'Adding…' : 'Confirm adjustment'}
              </Button>
            </>
          )}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

/**
 * Why `value`, an adjustment's amount as typed (no sign: the direction carries it), cannot be sent; '' when it can or is
 * blank. A deduction (`deduct`) is at most `available`, the tutor's all-time earned less paid; an addition is not limited by it.
 */
function adjustmentAmountProblem(value, { deduct = false, available } = {}) {
  if (!value.trim()) return '';
  if (/^\s*-/.test(value)) return 'Enter the amount without a minus sign. Choose “Deduct from earnings” to deduct.';
  if (!AMOUNT_RE.test(value)) return 'Enter the amount in rupees, such as 2500 or 2500.50.';
  if (!(Number(value) > 0)) return 'Enter an amount above ₹0.';
  if (Number(value) > ADJUSTMENT_MAX) return `An adjustment can be at most ${formatInr(ADJUSTMENT_MAX)}.`;
  if (deduct && Number(value) > Number(available)) return "This deduction exceeds the tutor's available earnings.";
  return '';
}

function AdjustmentForm({
  direction,
  setDirection,
  amount,
  setAmount,
  amountProblem,
  amountHint,
  month,
  setMonth,
  months,
  about,
  setAbout,
  classes,
  reason,
  setReason,
  reasonProblem,
  leaveReason,
  pending,
}) {
  return (
    <div className="grid gap-4">
      <fieldset className="flex gap-5 text-sm" disabled={pending}>
        <legend className="mb-2 text-sm font-medium">Direction</legend>
        {[
          ['add', 'Add to earnings'],
          ['deduct', 'Deduct from earnings'],
        ].map(([value, label]) => (
          <label key={value} className="flex items-center gap-2">
            <input type="radio" name="adjustment-direction" className="accent-primary size-4" checked={direction === value} onChange={() => setDirection(value)} />
            {label}
          </label>
        ))}
      </fieldset>
      {/* Top-aligned columns: what is under Amount never moves Counts in. */}
      <div className="grid items-start gap-4 sm:grid-cols-2">
        <div className="grid gap-2">
          <Label htmlFor="adjustment-amount" required>
            Amount (₹)
          </Label>
          <Input
            id="adjustment-amount"
            inputMode="decimal"
            value={amount}
            onChange={(event) => setAmount(event.target.value)}
            disabled={pending}
            aria-invalid={amountProblem ? true : undefined}
            aria-describedby="adjustment-amount-message"
          />
          {/* One size for the hint and the error, in room kept for them (two lines on a phone, three beside Counts in):
              switching Add / Deduct or showing an error never shifts the fields below. */}
          <p
            id="adjustment-amount-message"
            className={`min-h-8 text-xs sm:min-h-12 ${amountProblem ? 'text-destructive' : 'text-muted-foreground'}`}
          >
            {amountProblem || amountHint}
          </p>
        </div>
        <div className="grid gap-2">
          <Label htmlFor="adjustment-month" required>
            Counts in
          </Label>
          <Select value={month} onValueChange={setMonth} disabled={pending}>
            <SelectTrigger id="adjustment-month" className="w-full">
              <SelectValue placeholder="Month" />
            </SelectTrigger>
            <SelectContent>
              {(months || []).map((value) => (
                <SelectItem key={value} value={value}>
                  {monthLabel(value)}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
      </div>
      {classes.length ? (
        <div className="grid gap-2">
          <Label htmlFor="adjustment-class">Class (optional)</Label>
          <Select value={about || '__none__'} onValueChange={(value) => setAbout(value === '__none__' ? '' : value)} disabled={pending}>
            <SelectTrigger id="adjustment-class" className="w-full">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="__none__">No particular class</SelectItem>
              {classes.map((entry) => (
                <SelectItem key={entry.id} value={entry.id}>
                  {classTypeLabel(entry.class_type, { singular: true })} · {classSubject(entry)} · {dayLabel(entry.class_start)}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
      ) : null}
      <ReasonField
        id="adjustment-reason"
        value={reason}
        onChange={setReason}
        onBlur={leaveReason}
        disabled={pending}
        hint="The tutor sees this reason."
        error={reasonProblem}
      />
    </div>
  );
}

/**
 * A tutor's own rates (POST /api/earnings/tutors/<id>/rates/): per class type
 * the global rate or one of their own, with the reason. In effect from the
 * save, for the classes ending from then on; earned classes keep their rate.
 * Nothing is sent from the form: Review changes shows the tutor and each
 * changed rate, old → new (Global or Tutor rate on each side), and only
 * Confirm tutor rates saves.
 */
export function TutorRatesDialog({ tutor, rates, open, onOpenChange, onSaved }) {
  const fromRates = () =>
    Object.fromEntries(
      (rates || []).map((row) => [
        row.class_type,
        { mode: row.source === 'TUTOR' ? 'tutor' : 'global', amount: row.source === 'TUTOR' ? trimAmount(row.amount) : '' },
      ])
    );
  const [form, setForm] = useState(fromRates);
  const [reason, setReason] = useState('');
  // A tutor rate (by class type) or the reason ('reason') left blank: said so once the field is left.
  const [touched, setTouched] = useState({});
  // An API refusal of one field ('rates.DEMO', 'reason'), under it; `target` the element to focus. Any change clears
  // it; a refusal of no field here shows above the buttons instead.
  const [refusal, setRefusal] = useState(null);
  const [error, setError] = useState('');
  const [pending, setPending] = useState(false);
  // 'form', or 'review': the changes as they would be saved, before anything is sent.
  const [step, setStep] = useState('form');
  const content = useRef(null);
  const reviewButton = useRef(null);
  // Back from the review gives the focus to Review changes; a refusal of a field gives it to that field instead.
  const returning = useRef(false);
  // A save under way: a second Confirm sends nothing, however quickly it comes.
  const sending = useRef(false);
  useOnOpen(open, () => {
    setForm(fromRates());
    setReason('');
    setTouched({});
    setRefusal(null);
    setError('');
    setStep('form');
  });
  useEffect(() => {
    if (refusal?.target) document.getElementById(refusal.target)?.focus();
  }, [refusal]);
  useEffect(() => {
    if (step === 'review') {
      // The review from its title, however far down the dialog Review changes was.
      if (content.current) content.current.scrollTop = 0;
    } else if (returning.current) {
      returning.current = false;
      reviewButton.current?.focus();
    }
  }, [step]);

  // The API's rules, before sending: each tutor rate a valid rate, within RATE_MAX unless it is their own rate in effect
  // left as it is (it may predate the limit; a global rate above it taken as their own is a change); and when Demo or
  // Demo Conversion changes, this tutor's pair as it resolves -- their own rate, else the global one -- keeps the Demo
  // Conversion at least the Demo.
  const changes = {};
  const problems = {};
  for (const row of rates || []) {
    const choice = form[row.class_type] || { mode: 'global', amount: '' };
    if (choice.mode === 'tutor') {
      problems[row.class_type] = rateProblem(choice.amount, { current: row.source === 'TUTOR' ? row.amount : null });
      if (!problems[row.class_type] && (row.source !== 'TUTOR' || Number(choice.amount) !== Number(row.amount))) {
        changes[row.class_type] = choice.amount.trim();
      }
    } else if (row.source === 'TUTOR') {
      changes[row.class_type] = null;
    }
  }
  const resolved = (type) => {
    const row = (rates || []).find((item) => item.class_type === type);
    if (!row) return null;
    if (form[type]?.mode !== 'tutor') return row.global_amount;
    return problems[type] ? null : form[type].amount;
  };
  const floor = 'DEMO' in changes || CONVERSION in changes ? conversionFloorProblem(resolved('DEMO'), resolved(CONVERSION)) : '';
  const invalid = Object.values(problems).some(Boolean) || Boolean(floor);
  const changed = Object.keys(changes).length > 0;

  const refused = (key) => (refusal?.key === key ? refusal.message : '');
  const messageFor = (type) => {
    const choice = form[type];
    const own = choice?.mode === 'tutor' && ((choice.amount || '').trim() || touched[type]) ? problems[type] : '';
    return own || (type === CONVERSION ? floor : '') || refused(`rates.${type}`);
  };
  const reasonProblem = refused('reason') || (touched.reason && !reason.trim() ? 'Enter a reason.' : '');
  const flagged = CLASS_TYPES.some((type) => messageFor(type.value)) || Boolean(reasonProblem);

  const ready = changed && !invalid && Boolean(reason.trim());

  // Review changes -- or Enter in a field -- opens the review; it sends nothing.
  const review = (event) => {
    event.preventDefault();
    if (!ready || pending) return;
    setError('');
    setStep('review');
  };

  const back = () => {
    returning.current = true;
    setError('');
    setStep('form');
  };

  const confirm = async () => {
    if (sending.current) return;
    sending.current = true;
    setPending(true);
    setError('');
    setRefusal(null);
    try {
      const response = await api.post(`${EARNINGS_API}/tutors/${tutor.id}/rates/`, { rates: changes, reason: reason.trim() });
      onOpenChange(false);
      onSaved?.(response.data);
    } catch (err) {
      const answer = earningsError(err, 'Could not save the rates.');
      const type = /^rates\.(\w+)$/.exec(answer.field || '')?.[1];
      // A refusal of a field goes back to the form, under that field and focused; any other stays on the review.
      if (type && CLASS_TYPES.some((item) => item.value === type)) {
        setStep('form');
        setRefusal({ key: answer.field, message: answer.message, target: `tutor-rate-${type}` });
      } else if (answer.field === 'reason') {
        setStep('form');
        setRefusal({ key: 'reason', message: answer.message, target: 'tutor-rates-reason' });
      } else {
        setError(answer.message);
      }
    } finally {
      sending.current = false;
      setPending(false);
    }
  };

  const setChoice = (type, patch) => {
    setRefusal(null);
    setForm((current) => ({ ...current, [type]: { ...current[type], ...patch } }));
  };

  // Each changed rate as the review shows it: Global or Tutor rate on each side -- a switch is a change even at one amount.
  const changeRows = (rates || [])
    .filter((row) => row.class_type in changes)
    .map((row) => ({
      classType: row.class_type,
      unit: row.unit,
      before: row.source === 'TUTOR' ? { source: 'TUTOR', amount: row.amount } : { source: 'GLOBAL', amount: row.global_amount },
      after:
        changes[row.class_type] === null
          ? { source: 'GLOBAL', amount: row.global_amount }
          : { source: 'TUTOR', amount: changes[row.class_type] },
    }));
  const count = changeRows.length;

  return (
    <Dialog open={open} onOpenChange={(next) => !pending && onOpenChange(next)}>
      {/* The review is a confirmation: a click outside it does not close it (Escape and Close still do). The review is
          shorter than the form, so the dialog shrinks: the second click of a double-click on Review changes may land
          outside it, and must not throw away what was entered. */}
      <DialogContent
        ref={content}
        className="sm:max-w-lg"
        onInteractOutside={(event) => {
          if (step === 'review') event.preventDefault();
        }}
        onMouseDown={keepFocusOnClose}
      >
        <DialogHeader>
          <DialogTitle>
            {step === 'form' ? `Rates for ${nameOf(tutor)}` : `Change ${count} ${count === 1 ? 'rate' : 'rates'} for ${nameOf(tutor)}?`}
          </DialogTitle>
          <DialogDescription>
            {step === 'form'
              ? 'Each rate uses the global rate unless a tutor rate is set. A change applies to classes that end, and students who enroll, after it is saved; earned classes and conversions keep their rate.'
              : 'Check the tutor and each change. Nothing is saved until you confirm.'}
          </DialogDescription>
        </DialogHeader>

        {step === 'form' ? (
          <form id="tutor-rates-form" onSubmit={review} className="grid gap-4" noValidate>
            <TutorRatesFields
              {...{ rates, form, setChoice, setTouched, messageFor, reason, setReason, setRefusal, reasonProblem, pending }}
            />
          </form>
        ) : (
          <div className="grid gap-4">
            <dl className="grid grid-cols-[5rem_minmax(0,1fr)] gap-x-2 gap-y-2 rounded-lg border px-3 py-3 text-sm">
              <dt className="text-muted-foreground">Tutor</dt>
              <dd className="font-medium break-words">{nameOf(tutor)}</dd>
              <dt className="text-muted-foreground">Tutor ID</dt>
              <dd className="font-mono text-xs leading-5">{tutor?.tutor_code || '—'}</dd>
              <dt className="text-muted-foreground">Email</dt>
              <dd className="break-all">{tutor?.email || '—'}</dd>
            </dl>
            <RateChangeList changes={changeRows} />
            <dl className="grid grid-cols-[5rem_minmax(0,1fr)] gap-x-2 rounded-lg border px-3 py-2.5 text-sm">
              <dt className="text-muted-foreground">Reason</dt>
              <dd className="break-words whitespace-pre-line">{reason.trim()}</dd>
            </dl>
            <p className="text-muted-foreground text-xs">
              Applies to classes that end, and students who enroll, after you confirm. Classes and conversions already
              earned keep their rate; every rate version is kept in the rate history.
            </p>
          </div>
        )}

        {/* As Record Payment does: each field to correct is highlighted, with its message under it, and said so here. */}
        {step === 'form' && flagged ? <p className="text-destructive text-sm">Check the highlighted fields.</p> : null}
        {error ? (
          <p role="alert" className="text-destructive text-sm">
            {error}
          </p>
        ) : null}

        <DialogFooter>
          {step === 'form' ? (
            <>
              <Button key="cancel" type="button" variant="outline" data-close onClick={() => onOpenChange(false)}>
                Cancel
              </Button>
              <Button key="review" ref={reviewButton} type="submit" form="tutor-rates-form" disabled={!ready || pending}>
                Review changes
              </Button>
            </>
          ) : (
            <>
              {/* Back is focused, and Confirm deaf to the second click of a double-click: what opened the review never saves. */}
              <Button key="back" type="button" variant="outline" onClick={back} disabled={pending} autoFocus>
                Back
              </Button>
              <Button
                key="confirm"
                type="button"
                onClick={(event) => event.detail < 2 && confirm()}
                disabled={pending || !ready}
              >
                {pending ? 'Saving…' : 'Confirm tutor rates'}
              </Button>
            </>
          )}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

/** The tutor rates dialog's form: a choice per class type -- the global rate or one of their own -- and the reason. */
function TutorRatesFields({ rates, form, setChoice, setTouched, messageFor, reason, setReason, setRefusal, reasonProblem, pending }) {
  return (
    <>
      <p id="tutor-rates-limit" className="text-muted-foreground text-xs">
        {RATE_LIMIT_HINT}
      </p>
      {CLASS_TYPES.map((type) => {
        const row = (rates || []).find((item) => item.class_type === type.value);
        const choice = form[type.value] || { mode: 'global', amount: '' };
        const message = messageFor(type.value);
        return (
          <fieldset key={type.value} className="grid gap-2 rounded-lg border p-3 text-sm" disabled={pending}>
            <legend className="px-1 font-medium">
              {type.label} <span className="text-muted-foreground font-normal">· {unitPhrase(type.unit)}</span>
            </legend>
            {type.value === CONVERSION ? (
              <p className="text-muted-foreground -mt-1 text-xs">{CONVERSION_NOTE} At least the Demo rate.</p>
            ) : null}
            <div className="flex flex-wrap items-center gap-x-5 gap-y-2">
              <label className="flex items-center gap-2">
                <input
                  type="radio"
                  name={`rate-${type.value}`}
                  className="accent-primary size-4"
                  checked={choice.mode === 'global'}
                  onChange={() => setChoice(type.value, { mode: 'global' })}
                />
                Global ({row?.global_amount ? formatInr(row.global_amount) : '—'})
              </label>
              <label className="flex items-center gap-2">
                <input
                  type="radio"
                  name={`rate-${type.value}`}
                  className="accent-primary size-4"
                  checked={choice.mode === 'tutor'}
                  onChange={() => setChoice(type.value, { mode: 'tutor' })}
                />
                Tutor rate
              </label>
              {choice.mode === 'tutor' ? (
                <Input
                  id={`tutor-rate-${type.value}`}
                  aria-label={`${type.label} tutor rate in rupees`}
                  inputMode="decimal"
                  className="w-28"
                  value={choice.amount}
                  onChange={(event) => setChoice(type.value, { amount: event.target.value })}
                  onBlur={() => setTouched((current) => ({ ...current, [type.value]: true }))}
                  aria-invalid={message ? true : undefined}
                  aria-describedby={message ? `tutor-rate-${type.value}-error tutor-rates-limit` : 'tutor-rates-limit'}
                />
              ) : null}
            </div>
            <RateFieldError id={`tutor-rate-${type.value}-error`} message={message} />
          </fieldset>
        );
      })}
      <ReasonField
        id="tutor-rates-reason"
        value={reason}
        onChange={(value) => {
          setRefusal(null);
          setReason(value);
        }}
        onBlur={() => setTouched((current) => ({ ...current, reason: true }))}
        disabled={pending}
        error={reasonProblem}
      />
    </>
  );
}

function trimAmount(value) {
  if (value === null || value === undefined) return '';
  return String(value).replace(/\.00$/, '');
}

// The icon of each class type's section in the rate history.
const RATE_HISTORY_ICONS = {
  DIAGNOSTIC: ClipboardCheckIcon,
  DEMO: BookOpenIcon,
  SESSION: GraduationCapIcon,
  DEMO_CONVERSION: RepeatIcon,
};

/**
 * `history` (the tutor page's rate_history: the tutor's own versions and the
 * global ones) as one section per class type, the most recently changed
 * first, each newest first. Every version says whose rate it is; `current`
 * when it is the one `rates` (the tutor page's rates) says is in effect now;
 * `change` when saving it changed what the tutor is paid -- read as the API
 * resolves a rate (earnings.rates RateBook.resolve): their own rate when
 * they have one, else the global one.
 */
function rateHistoryGroups(history, rates) {
  const versions = [
    ...(history?.tutor || []).map((version) => ({ ...version, source: 'TUTOR' })),
    ...(history?.global || []).map((version) => ({ ...version, source: 'GLOBAL' })),
  ];
  const known = CLASS_TYPES.map((type) => type.value);
  const order = [...known, ...new Set(versions.map((version) => version.class_type).filter((type) => !known.includes(type)))];
  const from = (version) => Date.parse(version.effective_from);
  const oldestFirst = (a, b) => from(a) - from(b) || Date.parse(a.created_at) - Date.parse(b.created_at);
  return order
    .map((classType) => {
      const timeline = versions.filter((version) => version.class_type === classType).sort(oldestFirst);
      if (!timeline.length) return null;
      const applied = (rates || []).find((rate) => rate.class_type === classType);
      // What the tutor was paid once the first `count` versions were saved.
      const paidAt = (count) => {
        const saved = timeline.slice(0, count);
        const own = saved.filter((version) => version.source === 'TUTOR').at(-1);
        if (own && own.amount != null) return own;
        return saved.filter((version) => version.source === 'GLOBAL').at(-1) || null;
      };
      const entries = timeline
        .map((version, index) => {
          const before = paidAt(index);
          const after = paidAt(index + 1);
          return {
            ...version,
            current: Boolean(applied?.source && applied.source === version.source && Date.parse(applied.effective_from) === from(version)),
            change: before && after && Number(before.amount) !== Number(after.amount) ? { from: before, to: after } : null,
            // A global rate saved while the tutor's own rate was in effect: it did not change what they are paid.
            overridden: version.source === 'GLOBAL' && after?.source === 'TUTOR',
          };
        })
        .reverse();
      return { classType, entries, latest: from(entries[0]) };
    })
    .filter(Boolean)
    .sort((a, b) => b.latest - a.latest || order.indexOf(a.classType) - order.indexOf(b.classType));
}

/** One version in a section's timeline: the amount, whose rate, when, by whom and why, and what it changed. */
function RateHistoryEntry({ entry, last }) {
  const details = [
    { key: 'when', icon: CalendarIcon, text: stampLabel(entry.effective_from) },
    entry.created_by?.name ? { key: 'who', icon: UserIcon, text: `By ${entry.created_by.name}` } : null,
    entry.reason ? { key: 'why', icon: MessageSquareTextIcon, text: `Reason: ${entry.reason}` } : null,
  ].filter(Boolean);
  return (
    <li className="relative flex gap-3">
      {/* The timeline: a dot per version, joined to the next one down. */}
      <span aria-hidden="true" className="flex w-3 shrink-0 justify-center pt-5">
        <span className={cn('size-3 rounded-full', entry.current ? 'bg-success ring-success/20 ring-4' : 'bg-muted-foreground/30')} />
      </span>
      {last ? null : <span aria-hidden="true" className="bg-border absolute top-9 -bottom-5 left-[5.5px] w-px" />}
      <div
        className={cn(
          'mb-3 min-w-0 flex-1 rounded-lg border px-3 py-3 sm:px-4',
          entry.current ? 'border-success/30 bg-success/10' : 'bg-muted/40'
        )}
      >
        <div className="flex flex-wrap items-center gap-2">
          <p className="mr-1 text-base font-semibold tabular-nums sm:text-lg">
            {entry.amount ? rateLabel(entry.amount, entry.unit) : 'Back to the global rate'}
          </p>
          {entry.current ? <Badge className="bg-success text-success-foreground">Current rate</Badge> : null}
          <RateSourceBadge source={entry.source} />
          {entry.initial ? <Badge variant="outline">Initial pricing</Badge> : null}
        </div>
        <ul className="text-muted-foreground mt-2 flex flex-wrap items-center gap-x-3 gap-y-1 text-xs sm:text-sm">
          {details.map(({ key, icon: Icon, text }, index) => (
            <li key={key} className="flex min-w-0 items-center gap-3">
              {index ? <span aria-hidden="true" className="bg-border hidden h-4 w-px sm:block" /> : null}
              <span className="flex min-w-0 items-center gap-1.5 break-words">
                <Icon className="size-4 shrink-0" aria-hidden="true" />
                <span className="min-w-0 [overflow-wrap:anywhere]">{text}</span>
              </span>
            </li>
          ))}
        </ul>
        {entry.change ? (
          <p className={cn('mt-2 text-sm font-medium', entry.current ? 'text-success' : 'text-muted-foreground')}>
            Rate changed: {rateLabel(entry.change.from.amount, entry.change.from.unit)} → {rateLabel(entry.change.to.amount, entry.change.to.unit)}
          </p>
        ) : null}
        {entry.overridden ? (
          <p className="text-muted-foreground mt-2 text-sm">Not applied to this tutor: their own rate was in effect.</p>
        ) : null}
      </div>
    </li>
  );
}

/**
 * The rate history of `tutor`, read only: every version of their own rates
 * and of the global ones (`history`, the tutor page's rate_history), one
 * section per class type -- the most recently changed first, open when it
 * has changed since the initial rates -- each a timeline, newest first: the
 * amount (or back to the global rate), the rate in effect now (`rates`, the
 * tutor page's rates), whose rate it is, when it took effect, who saved it,
 * why, and what it changed for the tutor. Long histories scroll inside the
 * dialog. Closed, it gives focus back to `returnFocusTo` (a ref), the control that opened it.
 */
export function RateHistoryDialog({ tutor, history, rates, open, onOpenChange, returnFocusTo }) {
  const groups = rateHistoryGroups(history, rates);
  const [expanded, setExpanded] = useState(() => new Set());
  useOnOpen(open, () => {
    const changed = groups.filter((group) => group.entries.length > 1).map((group) => group.classType);
    setExpanded(new Set(changed.length ? changed : groups.slice(0, 1).map((group) => group.classType)));
  });
  const toggle = (classType) =>
    setExpanded((now) => {
      const next = new Set(now);
      if (next.has(classType)) next.delete(classType);
      else next.add(classType);
      return next;
    });
  const giveFocusBack = (event) => {
    if (!returnFocusTo?.current) return;
    event.preventDefault();
    returnFocusTo.current.focus();
  };
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent
        showCloseButton={false}
        className="flex max-h-[min(52rem,calc(100dvh-2rem))] flex-col gap-4 overflow-hidden p-4 sm:max-w-2xl sm:p-6 lg:max-w-3xl"
        onCloseAutoFocus={giveFocusBack}
      >
        <div className="flex shrink-0 items-start gap-3">
          <HistoryIcon className="text-foreground mt-0.5 size-6 shrink-0" aria-hidden="true" />
          <DialogHeader className="min-w-0 flex-1 gap-1 text-left">
            <DialogTitle className="text-xl">Rate history</DialogTitle>
            <DialogDescription className="break-words">
              {nameOf(tutor)}
              {tutor?.tutor_code ? ` · Tutor ID ${tutor.tutor_code}` : ''}
            </DialogDescription>
          </DialogHeader>
          <DialogClose asChild>
            <Button type="button" variant="outline" size="icon-sm" className="shrink-0">
              <XIcon />
              <span className="sr-only">Close</span>
            </Button>
          </DialogClose>
        </div>

        <div className="-mx-4 flex min-h-0 flex-1 flex-col gap-3 overflow-y-auto px-4 sm:-mx-6 sm:px-6">
          {groups.length ? (
            groups.map((group) => {
              const Icon = RATE_HISTORY_ICONS[group.classType] || HistoryIcon;
              const isOpen = expanded.has(group.classType);
              const count = group.entries.length;
              const panel = `rate-history-${group.classType}`;
              return (
                <section key={group.classType} className="bg-card shrink-0 rounded-xl border">
                  <h3>
                    <button
                      type="button"
                      aria-expanded={isOpen}
                      aria-controls={panel}
                      onClick={() => toggle(group.classType)}
                      className="hover:bg-muted/50 focus-visible:ring-ring/50 flex w-full items-center gap-3 rounded-xl px-3 py-3 text-left outline-none focus-visible:ring-[3px] sm:px-4"
                    >
                      <Icon className="text-muted-foreground size-5 shrink-0" aria-hidden="true" />
                      {/* On a narrow screen the count goes under the name rather than breaking it. */}
                      <span className="flex min-w-0 flex-1 flex-wrap items-center gap-x-3 gap-y-1">
                        <span className="text-base font-semibold">{classTypeLabel(group.classType)}</span>
                        <Badge variant="secondary">{`${count} ${count === 1 ? 'change' : 'changes'}`}</Badge>
                      </span>
                      <ChevronDownIcon
                        className={cn('text-muted-foreground size-5 shrink-0 transition-transform', isOpen && 'rotate-180')}
                        aria-hidden="true"
                      />
                    </button>
                  </h3>
                  {isOpen ? (
                    <ol id={panel} aria-label={`${classTypeLabel(group.classType)} rate history`} className="px-3 pb-1 sm:px-4">
                      {group.entries.map((entry, index) => (
                        <RateHistoryEntry key={entry.id} entry={entry} last={index === group.entries.length - 1} />
                      ))}
                    </ol>
                  ) : null}
                </section>
              );
            })
          ) : (
            <p className="text-muted-foreground py-6 text-center text-sm">No rates have been set yet.</p>
          )}
        </div>

        <div role="note" className="bg-info/10 flex shrink-0 items-start gap-3 rounded-lg px-4 py-3 text-sm">
          <InfoIcon className="text-info mt-0.5 size-4 shrink-0" aria-hidden="true" />
          <p>
            A change applies to classes ending, or students enrolling, after it is saved. Earned classes and conversions keep the
            rate stored with them.
          </p>
        </div>
      </DialogContent>
    </Dialog>
  );
}

/**
 * Keep an earning that needs review as earned (POST
 * /api/earnings/entries/<id>/keep/), with the reason: it stays as it is and
 * leaves Needs review while its class reads as it does now; a further change
 * brings it back. `item` is the review item as shown, and what it shows is
 * what is kept: when the class has changed since, or was settled meanwhile,
 * the API refuses and `onStale` reads what needs review again.
 */
export function KeepEarningDialog({ item, tutorName, open, onOpenChange, onSaved, onStale }) {
  const [reason, setReason] = useState('');
  const [error, setError] = useState('');
  const [pending, setPending] = useState(false);
  useOnOpen(open, () => {
    setReason('');
    setError('');
  });

  const entry = item?.entry;
  const confirm = async () => {
    setPending(true);
    setError('');
    try {
      const response = await api.post(`${EARNINGS_API}/entries/${entry.id}/keep/`, {
        reason: reason.trim(),
        seen: { problem: item.problem, current: item.current },
      });
      onOpenChange(false);
      onSaved?.(response.data);
    } catch (err) {
      const refused = earningsError(err, 'Could not keep it as earned.');
      setError(refused.message);
      if (refused.code === 'REVIEW_CHANGED' || refused.code === 'NOT_IN_REVIEW') onStale?.();
    } finally {
      setPending(false);
    }
  };

  return (
    <FormDialog
      open={open}
      onOpenChange={(next) => !pending && onOpenChange(next)}
      title={entry ? `Keep ${formatInr(entry.amount)} as earned for ${tutorName}?` : 'Keep as earned'}
      description="The earning stays as it is and leaves Needs review. If its class changes again, it comes back for review."
      error={error}
      onConfirm={confirm}
      confirmLabel="Keep as earned"
      pendingLabel="Keeping…"
      confirmDisabled={!reason.trim()}
      pending={pending}
      size="md"
    >
      {entry ? (
        <p className="rounded-lg border px-3 py-2 text-sm">
          {classTypeLabel(entry.class_type, { singular: true })} · {classSubject(entry)} · {dayLabel(entry.class_start)}.{' '}
          {reviewDetail(item)}
        </p>
      ) : null}
      <ReasonField id="keep-reason" value={reason} onChange={setReason} disabled={pending} hint="Recorded with your name. The tutor doesn't see it." />
    </FormDialog>
  );
}
