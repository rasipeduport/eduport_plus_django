import { useEffect, useState } from 'react';
import { AlertTriangleIcon, ArrowLeftIcon, HistoryIcon, InfoIcon } from 'lucide-react';

import api from '@/lib/api';
import { PERMISSIONS, can, isFinance } from '@/lib/access';
import { dayLabel, earningsError, formatInr, requestKey, stampLabel } from '@/lib/earnings';
import {
  accountLabel,
  bankDetailsUrl,
  hasBankDetails,
  isOpenRequest,
  leftAfter,
  requestAmountProblem,
  requestUrl,
  tutorRequestsUrl,
} from '@/lib/tutor-payments';
import { useOnOpen } from '@/hooks/use-on-open';
import { FormDialog } from '@/components/form-dialog';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { Skeleton } from '@/components/ui/skeleton';
import { Textarea } from '@/components/ui/textarea';
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip';
import { ErrorState } from '@/components/page/states';
import { BankDetailsDialog, BankDetailsList } from '@/components/earnings/bank-details';
import { ReasonField, RecordPaymentDialog } from '@/components/earnings/dialogs';
import { RateFieldError } from '@/components/earnings/parts';
import { RequestStatusBadge, RequestTimeline } from '@/components/earnings/payment-requests';

/**
 * Paying a tutor through Finance: asking for it (SendToFinanceDialog), and one
 * request from its review to its payment (PaymentRequestFlow) -- the same
 * steps for Finance and administrators. The transfer itself is made outside
 * Eduport Plus, and every dialog says so.
 */

/**
 * Ask Finance to pay `tutor` (POST /api/earnings/tutors/<id>/payment-requests/):
 * an amount, at most the `outstanding` balance, then a review before it is
 * sent. The dialog's own key makes a repeated submission send it once.
 * `onSaved(answer)` gets the API's answer.
 */
export function SendToFinanceDialog({ tutor, outstanding, open, onOpenChange, onSaved }) {
  const [amount, setAmount] = useState('');
  const [notes, setNotes] = useState('');
  const [key, setKey] = useState(requestKey);
  const [step, setStep] = useState('form');
  const [amountError, setAmountError] = useState('');
  const [error, setError] = useState('');
  const [pending, setPending] = useState(false);
  useOnOpen(open, () => {
    setAmount('');
    setNotes('');
    setKey(requestKey());
    setStep('form');
    setAmountError('');
    setError('');
  });

  const review = (event) => {
    event.preventDefault();
    const problem = requestAmountProblem(amount, outstanding);
    setAmountError(problem);
    setError('');
    if (!problem) setStep('confirm');
  };

  const send = async () => {
    setPending(true);
    setError('');
    try {
      const response = await api.post(tutorRequestsUrl(tutor.id), { request_key: key, amount: amount.trim(), notes: notes.trim() });
      onOpenChange(false);
      onSaved?.(response.data);
    } catch (err) {
      const refused = earningsError(err, 'Could not send the request.');
      if (refused.field === 'amount') {
        setStep('form');
        setAmountError(refused.message);
      } else {
        if (refused.code === 'IDEMPOTENCY_CONFLICT') setKey(requestKey());
        setError(refused.message);
      }
    } finally {
      setPending(false);
    }
  };

  const owed = Number(outstanding);
  return (
    <Dialog open={open} onOpenChange={(next) => !pending && onOpenChange(next)}>
      <DialogContent className="sm:max-w-md">
        <DialogHeader>
          <DialogTitle>{step === 'form' ? 'Send to Finance' : `Ask Finance to pay ${formatInr(amount)}?`}</DialogTitle>
          <DialogDescription>
            {step === 'form'
              ? `${tutor.name} · ${formatInr(owed)} outstanding. A request is not a payment: nothing is paid until Finance records it.`
              : 'Everyone in Finance sees the request. The balance changes only when the payment is recorded.'}
          </DialogDescription>
        </DialogHeader>
        {step === 'form' ? (
          <form id="send-to-finance-form" onSubmit={review} className="grid gap-4" noValidate>
            <div className="grid gap-2">
              <Label htmlFor="request-amount" required>
                Amount to pay (₹)
              </Label>
              <Input
                id="request-amount"
                inputMode="decimal"
                value={amount}
                onChange={(event) => setAmount(event.target.value)}
                aria-required="true"
                aria-invalid={amountError ? true : undefined}
                aria-describedby={amountError ? 'request-amount-error' : undefined}
              />
              <button
                type="button"
                className="text-link justify-self-start text-left text-xs underline-offset-4 hover:underline"
                onClick={() => setAmount(owed.toFixed(2).replace(/\.00$/, ''))}
              >
                Request the full outstanding balance ({formatInr(owed)})
              </button>
              <RateFieldError id="request-amount-error" message={amountError} />
            </div>
            <div className="grid gap-2">
              <Label htmlFor="request-notes">Notes for Finance (optional)</Label>
              <Textarea id="request-notes" value={notes} onChange={(event) => setNotes(event.target.value)} rows={2} maxLength={1000} />
            </div>
          </form>
        ) : (
          <dl className="grid grid-cols-[9rem_minmax(0,1fr)] gap-y-2 rounded-lg border px-3 py-3 text-sm">
            <dt className="text-muted-foreground">Tutor</dt>
            <dd>{[tutor.name, tutor.tutor_code].filter(Boolean).join(' · ')}</dd>
            <dt className="text-muted-foreground">Requested amount</dt>
            <dd className="font-medium tabular-nums">{formatInr(amount)}</dd>
            <dt className="text-muted-foreground">Outstanding now</dt>
            <dd className="tabular-nums">{formatInr(owed)}</dd>
            <dt className="text-muted-foreground">Left once it is paid</dt>
            <dd className="tabular-nums">{formatInr(owed - Number(amount))}</dd>
            {notes.trim() ? (
              <>
                <dt className="text-muted-foreground">Notes</dt>
                <dd className="break-words">{notes.trim()}</dd>
              </>
            ) : null}
          </dl>
        )}
        {error ? <p className="text-destructive text-sm">{error}</p> : null}
        <DialogFooter>
          {step === 'form' ? (
            <>
              <Button type="button" variant="outline" onClick={() => onOpenChange(false)}>
                Cancel
              </Button>
              <Button type="submit" form="send-to-finance-form" disabled={!(owed > 0)}>
                Review request
              </Button>
            </>
          ) : (
            <>
              <Button type="button" variant="outline" onClick={() => setStep('form')} disabled={pending}>
                Back
              </Button>
              <Button type="button" onClick={send} disabled={pending}>
                {pending ? 'Sending…' : 'Proceed to Finance'}
              </Button>
            </>
          )}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

/** Cancel the open request `asked`, with the reason: nothing was paid for it. `onSaved(answer)` gets the API's answer. */
function CancelRequestDialog({ asked, open, onOpenChange, onSaved }) {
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
      const response = await api.post(requestUrl(asked.id, 'cancel/'), { reason: reason.trim() });
      onSaved(response.data);
    } catch (err) {
      setError(earningsError(err, 'Could not cancel the request.').message);
    } finally {
      setPending(false);
    }
  };
  return (
    <FormDialog
      open={open}
      onOpenChange={(next) => !pending && onOpenChange(next)}
      title={`Cancel the request of ${formatInr(asked.amount)} for ${asked.tutor.name}?`}
      description={
        asked.reviewed_by
          ? `${accountLabel(asked.reviewed_by)} is reviewing it: cancel only if the transfer has not been made. No balance changes.`
          : 'It stays in the history, marked Cancelled. No balance changes.'
      }
      error={error}
      onConfirm={confirm}
      confirmLabel="Cancel request"
      cancelLabel="Keep request"
      pendingLabel="Cancelling…"
      confirmVariant="destructive"
      confirmDisabled={!reason.trim()}
      pending={pending}
      size="md"
    >
      <ReasonField id="cancel-request-reason" value={reason} onChange={setReason} disabled={pending} />
    </FormDialog>
  );
}

function Alert({ children }) {
  return (
    <p role="alert" className="border-warning/40 bg-warning/10 flex items-start gap-2 rounded-lg border px-3 py-2 text-sm">
      <AlertTriangleIcon className="text-warning mt-0.5 size-4 shrink-0" aria-hidden="true" />
      <span className="min-w-0">{children}</span>
    </p>
  );
}

/** One request as read: the money asked and owed, what was paid, and where to pay it. */
function RequestDetails({ asked, canBank, bank, bankFailure, onEditBank }) {
  const { payment } = asked;
  const open = isOpenRequest(asked);
  const row = (label, value) => (
    <>
      <dt className="text-muted-foreground">{label}</dt>
      <dd className="min-w-0 break-words tabular-nums">{value}</dd>
    </>
  );
  return (
    <div className="grid gap-4">
      <dl className="grid grid-cols-[9.5rem_minmax(0,1fr)] gap-y-2 rounded-lg border px-3 py-3 text-sm">
        {row('Requested amount', <strong>{formatInr(asked.amount)}</strong>)}
        {row('Outstanding now', formatInr(asked.outstanding))}
        {open ? row('Left after this', formatInr(leftAfter(asked.outstanding, asked.amount))) : null}
        {row('Requested by', `${accountLabel(asked.requested_by)}, ${stampLabel(asked.requested_at)}`)}
        {asked.reviewed_by ? row('Reviewed by', `${accountLabel(asked.reviewed_by)}, ${stampLabel(asked.reviewed_at)}`) : null}
        {asked.notes ? row('Notes', asked.notes) : null}
      </dl>

      {payment ? (
        <section aria-label="Recorded payment" className="border-success/30 bg-success/5 rounded-lg border px-3 py-3 text-sm">
          <h3 className="mb-2 flex flex-wrap items-center gap-2 font-medium">
            Recorded payment
            {payment.voided ? <Badge variant="secondary">Voided</Badge> : null}
          </h3>
          <dl className="grid grid-cols-[8.75rem_minmax(0,1fr)] gap-y-2">
            {row('Actually paid', <strong className={payment.voided ? 'line-through' : undefined}>{formatInr(payment.amount)}</strong>)}
            {row('Payment date', dayLabel(payment.paid_on))}
            {row('Method', payment.method_label)}
            {row('UTR / reference', <span className="font-mono text-xs break-all">{payment.reference}</span>)}
            {row('Recorded by', `${accountLabel(payment.recorded_by)}, ${stampLabel(payment.recorded_at)}`)}
            {asked.difference_reason ? row('Why less was paid', asked.difference_reason) : null}
            {payment.notes ? row('Notes', payment.notes) : null}
            {payment.voided ? row('Voided', `${accountLabel(payment.voided_by)}, ${stampLabel(payment.voided_at)}: ${payment.void_reason}`) : null}
          </dl>
        </section>
      ) : null}
      {asked.cancel_reason ? (
        <p className="bg-muted/50 rounded-lg px-3 py-2 text-sm">
          Cancelled by {accountLabel(asked.cancelled_by)}, {stampLabel(asked.cancelled_at)}: {asked.cancel_reason}
        </p>
      ) : null}

      {canBank ? (
        <section aria-label="Bank details" className="rounded-lg border px-3 py-3">
          <div className="mb-2 flex items-center justify-between gap-2">
            <h3 className="text-sm font-medium">Bank details{open ? '' : ' on file now'}</h3>
            {bank && open ? (
              <Button size="sm" variant="outline" onClick={onEditBank}>
                {hasBankDetails(bank) ? 'Edit bank details' : 'Add bank details'}
              </Button>
            ) : null}
          </div>
          {bankFailure ? <p className="text-destructive text-sm">{bankFailure}</p> : null}
          {!bank && !bankFailure ? <Skeleton className="h-20 w-full" /> : null}
          {bank ? <BankDetailsList bank={bank} /> : null}
        </section>
      ) : null}
    </div>
  );
}

/** Everything done for `asked`, opened from the history icon on its dialog; closing it returns there. */
function RequestHistoryDialog({ asked, open, onBack }) {
  return (
    <Dialog open={open} onOpenChange={(next) => !next && onBack()}>
      <DialogContent className="sm:max-w-lg">
        <DialogHeader>
          <DialogTitle className="pr-6">Request history</DialogTitle>
          <DialogDescription>
            {asked.tutor.name} · {formatInr(asked.amount)} requested. Who did what, and when, from the first step to the latest.
          </DialogDescription>
        </DialogHeader>
        <RequestTimeline steps={asked.timeline || []} />
        <DialogFooter>
          <Button type="button" variant="outline" onClick={onBack}>
            <ArrowLeftIcon aria-hidden="true" />
            Back to request
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

/**
 * One payment request, from its review to its payment: `requestId` opens it,
 * null closes it (`onClose`). Whoever reviews it (accounts.process_tutor_payments)
 * starts the review, corrects the bank details, makes the transfer outside
 * Eduport Plus and records it; an administrator may cancel it instead. Each
 * step has its own dialog and returns here, as its history does. `onChanged(message)` tells the
 * page to read again, with what to say when there is something to.
 */
export function PaymentRequestFlow({ requestId, user, onClose, onChanged }) {
  const [asked, setAsked] = useState(null);
  const [bank, setBank] = useState(null);
  const [failure, setFailure] = useState(null);
  const [bankFailure, setBankFailure] = useState('');
  const [step, setStep] = useState('details');
  const [error, setError] = useState('');
  const [pending, setPending] = useState(false);
  const [takingOver, setTakingOver] = useState(false);
  const [readKey, setReadKey] = useState(0);
  const canProcess = can(user, PERMISSIONS.processTutorPayments);
  const canCancel = can(user, PERMISSIONS.requestTutorPayments);
  const canBank = can(user, PERMISSIONS.manageTutorBankDetails);

  // A different request (or none) starts afresh: nothing of the last one is shown for it.
  const [shownId, setShownId] = useState(requestId);
  if (requestId !== shownId) {
    setShownId(requestId);
    // The last one stays on the dialog while it closes.
    if (requestId) {
      setAsked(null);
      setBank(null);
    }
    setFailure(null);
    setBankFailure('');
    setStep('details');
    setError('');
    setTakingOver(false);
  }

  useEffect(() => {
    if (!requestId) return undefined;
    let active = true;
    api
      .get(requestUrl(requestId))
      .then((response) => {
        if (!active) return;
        setAsked(response.data);
        setFailure(null);
      })
      .catch((err) => {
        if (active) setFailure(earningsError(err, 'Could not load the request.'));
      });
    return () => {
      active = false;
    };
  }, [requestId, readKey]);

  const tutorId = asked?.tutor.id;
  useEffect(() => {
    if (!tutorId || !canBank) return undefined;
    let active = true;
    api
      .get(bankDetailsUrl(tutorId))
      .then((response) => {
        if (!active) return;
        setBank(response.data);
        setBankFailure('');
      })
      .catch((err) => {
        if (active) setBankFailure(earningsError(err, 'Could not load the bank details.').message);
      });
    return () => {
      active = false;
    };
  }, [tutorId, canBank, readKey]);

  const readAgain = () => setReadKey((key) => key + 1);
  // Back to the request from one of its own dialogs, as it stands now.
  const back = () => {
    setStep('details');
    readAgain();
  };

  const review = async (takeOver) => {
    setPending(true);
    setError('');
    try {
      const response = await api.post(requestUrl(requestId, 'review/'), { take_over: takeOver });
      setAsked(response.data.request);
      setTakingOver(false);
      onChanged();
    } catch (err) {
      const refused = earningsError(err, 'Could not start the review.');
      setError(refused.message);
      setTakingOver(false);
      // Someone else moved it on: show it as it stands.
      if (refused.status === 409) readAgain();
    } finally {
      setPending(false);
    }
  };

  const open = Boolean(requestId);
  const status = asked?.status;
  const mine = status === 'UNDER_REVIEW' && asked.reviewed_by?.id === user?.id;
  const others = status === 'UNDER_REVIEW' && !mine;
  const owed = Number(asked?.outstanding);
  const short = asked && isOpenRequest(asked) && owed < Number(asked.amount);

  let action = null;
  if (asked && canProcess && status === 'PENDING_FINANCE') {
    action = (
      <Button type="button" onClick={() => review(false)} disabled={pending}>
        {pending ? 'Starting…' : 'Start review'}
      </Button>
    );
  } else if (canProcess && others) {
    action = (
      <Button type="button" onClick={() => (takingOver ? review(true) : setTakingOver(true))} disabled={pending}>
        {pending ? 'Taking over…' : takingOver ? 'Yes, take it over' : 'Take over review'}
      </Button>
    );
  } else if (canProcess && mine) {
    action = (
      <Button type="button" onClick={() => setStep('pay')} disabled={pending || !(owed > 0)}>
        Record payment
      </Button>
    );
  }

  return (
    <>
      <Dialog open={open && step === 'details'} onOpenChange={(next) => !next && !pending && onClose()}>
        <DialogContent className="sm:max-w-xl">
          <DialogHeader>
            <DialogTitle className="flex flex-wrap items-center gap-2 pr-16">
              {asked ? `Pay ${asked.tutor.name}` : 'Payment request'}
              {asked ? <RequestStatusBadge status={status} finance={isFinance(user)} /> : null}
            </DialogTitle>
            <DialogDescription>
              {asked ? [asked.tutor.tutor_code && `Tutor ID ${asked.tutor.tutor_code}`, `${formatInr(asked.amount)} requested`].filter(Boolean).join(' · ') : 'Loading the request.'}
            </DialogDescription>
          </DialogHeader>

          {failure ? <ErrorState message={failure.message} onRetry={readAgain} /> : null}
          {!asked && !failure ? <Skeleton className="h-64 w-full rounded-lg" /> : null}
          {asked ? (
            <>
              {isOpenRequest(asked) && canProcess ? (
                <p className="bg-info/10 flex items-start gap-2 rounded-lg px-3 py-2 text-sm">
                  <InfoIcon className="text-info mt-0.5 size-4 shrink-0" aria-hidden="true" />
                  <span>
                    Eduport Plus does not transfer money.{' '}
                    {mine
                      ? 'Make the transfer from your bank or UPI app, then record it here.'
                      : 'Start the review so nobody else pays it, make the transfer from your bank or UPI app, then record it here.'}
                  </span>
                </p>
              ) : null}
              {short ? (
                <Alert>
                  {owed > 0
                    ? `Only ${formatInr(owed)} is outstanding now, less than was requested. Pay at most that, and say why when you record it.`
                    : 'Nothing is outstanding now, so nothing can be paid for this request. An administrator can cancel it.'}
                </Alert>
              ) : null}
              {others && canProcess && !takingOver ? <Alert>{accountLabel(asked.reviewed_by)} is reviewing this request.</Alert> : null}
              {takingOver ? (
                <Alert>
                  Check with {accountLabel(asked.reviewed_by)} first: take it over only if they have not made the transfer, or the
                  tutor could be paid twice.
                </Alert>
              ) : null}
              <RequestDetails asked={asked} canBank={canBank} bank={bank} bankFailure={bankFailure} onEditBank={() => setStep('bank')} />
            </>
          ) : null}
          {error ? (
            <p role="alert" className="text-destructive text-sm">
              {error}
            </p>
          ) : null}

          <DialogFooter>
            {asked && canCancel && isOpenRequest(asked) ? (
              <Button
                type="button"
                variant="ghost"
                className="text-destructive hover:text-destructive sm:mr-auto"
                onClick={() => setStep('cancel')}
                disabled={pending}
              >
                Cancel request…
              </Button>
            ) : null}
            <Button type="button" variant="outline" onClick={onClose} disabled={pending}>
              Close
            </Button>
            {action}
          </DialogFooter>

          {/* Beside the dialog's own close button; last here, so opening the dialog does not land on it. */}
          {asked ? (
            <Tooltip>
              <TooltipTrigger asChild>
                <Button
                  type="button"
                  variant="ghost"
                  size="icon"
                  className="absolute top-2 right-10 size-8"
                  aria-label="View request history"
                  onClick={() => setStep('history')}
                  disabled={pending}
                >
                  <HistoryIcon aria-hidden="true" />
                </Button>
              </TooltipTrigger>
              <TooltipContent>View history</TooltipContent>
            </Tooltip>
          ) : null}
        </DialogContent>
      </Dialog>

      {asked ? (
        <>
          <RequestHistoryDialog asked={asked} open={open && step === 'history'} onBack={() => setStep('details')} />
          <RecordPaymentDialog
            tutor={asked.tutor}
            outstanding={asked.outstanding}
            asked={asked}
            open={open && step === 'pay'}
            onOpenChange={(next) => !next && back()}
            onSaved={(answer) => {
              onClose();
              onChanged(`Payment of ${formatInr(answer.payment.amount)} to ${asked.tutor.name} recorded. The request is Paid.`);
            }}
          />
          <CancelRequestDialog
            asked={asked}
            open={open && step === 'cancel'}
            onOpenChange={(next) => !next && back()}
            onSaved={() => {
              onClose();
              onChanged(`The request of ${formatInr(asked.amount)} for ${asked.tutor.name} was cancelled.`);
            }}
          />
        </>
      ) : null}
      {asked && bank ? (
        <BankDetailsDialog
          tutor={asked.tutor}
          bank={bank}
          open={open && step === 'bank'}
          onOpenChange={(next) => !next && back()}
          onSaved={(saved) => {
            setBank(saved);
            onChanged();
          }}
        />
      ) : null}
    </>
  );
}
