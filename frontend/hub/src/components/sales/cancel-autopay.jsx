import { useEffect, useId, useRef, useState } from 'react';
import { ExternalLinkIcon, TriangleAlertIcon } from 'lucide-react';

import api from '@/lib/api';
import { salesError } from '@/lib/sales';
import { CANCELLATION_SOURCES, billingDate, cancelAutopayUrl, scheduleStatus, wholeAed } from '@/lib/payments';
import { FormDialog } from '@/components/form-dialog';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Label } from '@/components/ui/label';
import { Skeleton } from '@/components/ui/skeleton';
import { Textarea } from '@/components/ui/textarea';
import { ErrorState } from '@/components/page/states';

// The reason as the API keeps it: whitespace runs collapsed, at least 10 characters (backend sales.billing cancel_agreement).
const MIN_REASON = 10;
const tidy = (text) => text.split(/\s+/).filter(Boolean).join(' ');
const plural = (count, one) => `${count} ${one}${Number(count) === 1 ? '' : 's'}`;
const emiName = (position) => (position ? `EMI ${position}` : null);
const invoiceName = (row) => row.number || row.id;
const WARNING_BOX = 'border-warning/40 bg-warning/10 flex gap-2 rounded-lg border px-3 py-3';

/**
 * Cancel AutoPay, for an administrator (the enquiry's Autopay card). Opening it reads what cancelling would do
 * (GET .../cancel/): the unpaid EMIs and, at Stripe, the schedules and subscriptions to stop and the open and draft
 * invoices. The administrator records who asked and why, and chooses which open invoices to void -- each one
 * confirmed, as voiding cannot be undone; the others stay payable. The request carries its own ID: when Stripe has
 * not confirmed it, Try again sends exactly the same request, which carries on the same cancellation.
 */
export function CancelAutopay({ agreement, onChanged }) {
  const [open, setOpen] = useState(false);
  return <>
    <div><Button type="button" variant="outline" onClick={() => setOpen(true)}>Cancel Autopay</Button></div>
    {open ? <CancelAutopayDialog agreement={agreement} onChanged={onChanged} onClose={() => setOpen(false)} /> : null}
  </>;
}

function CancelAutopayDialog({ agreement, onChanged, onClose }) {
  const url = cancelAutopayUrl(agreement.id);
  const id = useId();
  const requestId = useRef(crypto.randomUUID());
  // Something may have changed since the page was read: read it again when the dialog closes.
  const stale = useRef(false);
  const [preview, setPreview] = useState(null);
  const [loadError, setLoadError] = useState(null);
  const [loading, setLoading] = useState(true);
  const [reload, setReload] = useState(0);
  const [source, setSource] = useState('ADMIN');
  const [reason, setReason] = useState('');
  const [voiding, setVoiding] = useState([]);
  const [voidConfirmed, setVoidConfirmed] = useState(false);
  // A request whose outcome is not known (Stripe did not confirm, or no answer came): sent again exactly as it was.
  const [sent, setSent] = useState(null);
  const [problem, setProblem] = useState(null);
  const [pending, setPending] = useState(false);

  useEffect(() => {
    let active = true;
    setLoading(true);
    api.get(url)
      .then(({ data }) => {
        if (!active) return;
        setPreview(data);
        setLoadError(null);
        if (data.refusal) stale.current = true;
        // Only an invoice still open can be voided.
        const open = new Set((data.stripe?.open_invoices ?? []).map((row) => row.id));
        setVoiding((ids) => ids.filter((invoice) => open.has(invoice)));
      })
      .catch((err) => { if (active) setLoadError(salesError(err, 'Could not check what cancelling this AutoPay would do.')); })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [url, reload]);

  const close = () => {
    onClose();
    if (stale.current) onChanged();
  };
  // A cancellation already waiting for Stripe (this dialog's earlier request, or another): finished by sending it again.
  const progress = preview?.in_progress;
  const request = sent ?? (progress
    ? { request_id: progress.request_id, reason: progress.reason, source: progress.source, void_invoice_ids: progress.void_invoice_ids }
    : { request_id: requestId.current, reason: reason.trim(), source, void_invoice_ids: voiding });
  const send = async () => {
    const body = request;
    setPending(true);
    setProblem(null);
    try {
      const { data } = await api.post(url, body);
      onClose();
      onChanged(data);
    } catch (err) {
      const refused = salesError(err, 'Could not cancel AutoPay.');
      stale.current = true;
      if (refused.status === null || refused.status >= 500) {
        setSent(body);
        setProblem({ waiting: true, message: refused.message });
        return;
      }
      // Refused: nothing was recorded for this request, so it may be changed and sent again.
      setSent(null);
      setProblem({ waiting: false, message: refused.message });
      if (refused.code === 'IDEMPOTENCY_CONFLICT') requestId.current = crypto.randomUUID();
      if (refused.status === 409) {
        setVoidConfirmed(false);
        setReload((key) => key + 1);
      }
    } finally {
      setPending(false);
    }
  };

  const frozen = Boolean(sent) || pending;
  const stripe = preview?.stripe;
  const selectable = Boolean(preview?.can_cancel) && !progress;
  const ready = Boolean(sent) || Boolean(progress)
    || (selectable && tidy(reason).length >= MIN_REASON && (!voiding.length || voidConfirmed));
  const toggle = (invoice) => {
    setVoidConfirmed(false);
    setVoiding((ids) => (ids.includes(invoice) ? ids.filter((value) => value !== invoice) : [...ids, invoice]));
  };
  const chosen = (stripe?.open_invoices ?? []).filter((row) => voiding.includes(row.id));
  return <FormDialog open onOpenChange={(next) => { if (!next) close(); }} size="lg" contentClassName="sm:max-w-2xl"
    title="Cancel Autopay" confirmVariant="destructive"
    description="Stops every future AutoPay collection for this purchase. Paid EMIs, payments and classes stay exactly as they are."
    onConfirm={send} pending={pending} pendingLabel="Sending…"
    confirmLabel={sent ? 'Try again' : progress ? 'Retry confirmation' : 'Cancel Autopay'}
    cancelLabel={selectable && !sent ? 'Keep AutoPay' : 'Close'}
    confirmDisabled={loading || Boolean(loadError) || !preview || !ready}>
    <div className="flex min-w-0 flex-col gap-4 text-sm">
      {loadError ? <ErrorState message={loadError.message} onRetry={() => setReload((key) => key + 1)} pending={loading} /> : null}
      {!preview ? (loadError ? null : <Skeleton className="h-48 w-full" aria-busy="true" aria-label="Checking AutoPay with Stripe" />) : <>
        {problem?.waiting ? <Waiting message={problem.message} /> : null}
        {progress ? <InProgress change={progress} zone={preview.billing_timezone} /> : preview.refusal ? <Refused refusal={preview.refusal} /> : null}
        <UnpaidEmis preview={preview} />
        {stripe ? <StripeCollection stripe={stripe} /> : null}
        {stripe?.open_invoices.length ? <OpenInvoices invoices={stripe.open_invoices} selectable={selectable} selected={voiding}
          onToggle={toggle} disabled={frozen} /> : null}
        {stripe?.draft_invoices.length ? <DraftInvoices invoices={stripe.draft_invoices} /> : null}
        {selectable ? <>
          {chosen.length ? <label className="border-destructive/40 bg-destructive/5 flex items-start gap-2 rounded-lg border p-3">
            <input type="checkbox" className="accent-destructive mt-0.5" checked={voidConfirmed} disabled={frozen}
              onChange={(event) => setVoidConfirmed(event.target.checked)} />
            <span>I confirm that {chosen.length === 1 ? `invoice ${invoiceName(chosen[0])} is` : `invoices ${chosen.map(invoiceName).join(', ')} are`} voided
              permanently. The parent can no longer pay {chosen.length === 1 ? 'it, and its EMI needs' : 'them, and their EMIs need'} a manual payment instead.</span>
          </label> : null}
          <div className="flex flex-col gap-2">
            <p id={`${id}-source`} className="text-sm leading-none font-medium">Requested by</p>
            <div role="radiogroup" aria-labelledby={`${id}-source`} className="flex flex-wrap gap-4">
              {['ADMIN', 'PARENT_REQUEST'].map((key) => <label key={key} className="flex items-center gap-2">
                <input type="radio" name="cancel-source" className="accent-primary" checked={source === key} disabled={frozen} onChange={() => setSource(key)} />
                {CANCELLATION_SOURCES[key]}
              </label>)}
            </div>
          </div>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="cancel-reason">Reason (required)</Label>
            <Textarea id="cancel-reason" value={reason} maxLength={2000} disabled={frozen} aria-describedby={`${id}-reason-hint`}
              onChange={(event) => setReason(event.target.value)} />
            <p id={`${id}-reason-hint`} className="text-muted-foreground text-xs">At least {MIN_REASON} characters. Shown with the cancellation on the student’s
              Finance tab, to their mentor too, and kept in the audit trail.</p>
          </div>
        </> : null}
        {problem && !problem.waiting ? <p role="alert" className="text-destructive">{problem.message}</p> : null}
      </>}
    </div>
  </FormDialog>;
}

/** After Stripe did not confirm (or no answer came): what happened, and that sending it again is safe. */
function Waiting({ message }) {
  return <div role="status" className={WARNING_BOX}>
    <TriangleAlertIcon className="text-warning mt-0.5 size-4 shrink-0" aria-hidden="true" />
    <div className="flex min-w-0 flex-col gap-1">
      <p className="font-medium">Not confirmed yet</p>
      <p>{message}</p>
      <p className="text-muted-foreground text-xs">AutoPay is shown as cancelled only once Stripe confirms. Try again sends exactly the same request,
        so nothing is cancelled or voided twice. You can also close this dialog.</p>
    </div>
  </div>;
}

/** A cancellation recorded earlier that Stripe has not confirmed yet (the preview's `in_progress`). */
function InProgress({ change, zone }) {
  return <div role="status" className={WARNING_BOX}>
    <TriangleAlertIcon className="text-warning mt-0.5 size-4 shrink-0" aria-hidden="true" />
    <div className="flex min-w-0 flex-col gap-1">
      <p className="font-medium">A cancellation is waiting for Stripe to confirm it</p>
      <p>Requested by {change.requested_by} on {billingDate(change.requested_at, zone, true)} · {CANCELLATION_SOURCES[change.source] ?? change.source}</p>
      <p className="break-words">Reason: {change.reason}</p>
      <p>{change.void_invoice_ids.length ? <>Invoices to void: <span className="font-mono text-xs break-all">{change.void_invoice_ids.join(', ')}</span></> : 'No invoices to void.'}</p>
      {change.message ? <p className="text-muted-foreground text-xs break-words">Last attempt: {change.message}</p> : null}
      <p className="text-muted-foreground text-xs">It is retried automatically. Retry confirmation sends this same request again now; nothing is cancelled or voided twice.</p>
    </div>
  </div>;
}

function Refused({ refusal }) {
  return <div role="alert" className={WARNING_BOX}>
    <TriangleAlertIcon className="text-warning mt-0.5 size-4 shrink-0" aria-hidden="true" />
    <div className="flex min-w-0 flex-col gap-1">
      <p className="font-medium">{refusal.error === 'ALREADY_CANCELLED' ? 'Already cancelled' : 'AutoPay cannot be cancelled now'}</p>
      <p>{refusal.message}</p>
    </div>
  </div>;
}

function Section({ title, children }) {
  const id = useId();
  return <section aria-labelledby={id} className="flex min-w-0 flex-col gap-2">
    <h3 id={id} className="font-medium">{title}</h3>
    {children}
  </section>;
}

/** Each unpaid EMI -- due date in the billing timezone, classes, amount and status -- and what they total. */
function UnpaidEmis({ preview }) {
  const rows = preview.unpaid_installments;
  if (!rows.length) return <Section title="Unpaid EMIs"><p className="text-muted-foreground">No unpaid EMIs.</p></Section>;
  return <Section title="Unpaid EMIs">
    <ul aria-label="Unpaid EMIs" className="divide-y rounded-md border">
      {rows.map((row) => {
        const status = scheduleStatus(row);
        return <li key={row.id} className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1 px-3 py-2">
          <span className="min-w-0"><span className="font-medium">{emiName(row.position)}</span> · due {billingDate(row.due_at, preview.billing_timezone)} · {row.classes} classes
            {row.stripe_invoice_status ? <span className="text-muted-foreground block text-xs">Stripe invoice {row.stripe_invoice_status}</span> : null}</span>
          <span className="flex items-center gap-2"><span className="font-medium tabular-nums">{wholeAed(row.amount)}</span>
            <Badge variant={status.variant} className={status.className}>{status.label}</Badge></span>
        </li>;
      })}
    </ul>
    <p className="flex flex-wrap justify-between gap-2 font-medium"><span>Total outstanding · {plural(preview.unpaid_count, 'EMI')}</span>
      <span className="tabular-nums">{wholeAed(preview.outstanding_amount)}</span></p>
    <p className="text-muted-foreground text-xs">Once cancelled, none of these is collected automatically. An EMI whose Stripe invoice stays open can still be
      paid on that invoice; every other one needs a manual payment.</p>
  </Section>;
}

/** The Stripe schedules and subscriptions this AutoPay collects through: each is cancelled at Stripe first. */
function StripeCollection({ stripe }) {
  const rows = [...stripe.schedules.map((row) => ['Subscription schedule', row]), ...stripe.subscriptions.map((row) => ['Subscription', row])];
  return <Section title="Stripe collection to stop">
    {rows.length ? <ul aria-label="Stripe collection" className="flex flex-col gap-1">
      {rows.map(([kind, row]) => <li key={row.id} className="flex flex-wrap items-center justify-between gap-2">
        <span className="min-w-0">{kind} <span className="font-mono text-xs break-all">{row.id}</span></span>
        <Badge variant="outline">{row.status ?? 'unknown'}</Badge>
      </li>)}
    </ul> : <p className="text-muted-foreground">No Stripe schedule or subscription is collecting for this AutoPay.</p>}
    <p className="text-muted-foreground text-xs">Stripe is asked to cancel each one. AutoPay is recorded as cancelled only once Stripe confirms it.</p>
  </Section>;
}

/** Open invoices the parent can still pay: voided only when chosen here, each one confirmed. */
function OpenInvoices({ invoices, selectable, selected, onToggle, disabled }) {
  return <Section title="Open invoices">
    <p className="text-muted-foreground">{selectable
      ? 'The parent can still pay these on Stripe. Select an invoice only to void it: a voided invoice can never be paid, and its EMI then needs a manual payment. Invoices left unselected stay open and payable.'
      : 'The parent can still pay these on Stripe.'}</p>
    <ul aria-label="Open invoices" className="divide-y rounded-md border">
      {invoices.map((row) => {
        const text = <>Invoice {invoiceName(row)}{emiName(row.position) ? ` · ${emiName(row.position)}` : ''} · {wholeAed(row.amount)} · {row.status}</>;
        return <li key={row.id} className="flex flex-wrap items-center gap-x-3 gap-y-1 px-3 py-2">
          {selectable
            ? <label className="flex min-w-0 flex-1 cursor-pointer items-start gap-2">
              <input type="checkbox" className="accent-destructive mt-0.5" checked={selected.includes(row.id)} disabled={disabled} onChange={() => onToggle(row.id)} />
              <span className="min-w-0 break-words">Void {text}</span>
            </label>
            : <span className="min-w-0 flex-1 break-words">{text}</span>}
          {row.processing ? <Badge variant="warning">Payment processing</Badge> : null}
          {row.hosted_invoice_url ? <a href={row.hosted_invoice_url} target="_blank" rel="noopener noreferrer"
            className="text-primary inline-flex items-center gap-1 text-xs underline" aria-label={`Open invoice ${invoiceName(row)} in a new tab`}>
            View invoice<ExternalLinkIcon className="size-3" aria-hidden="true" /></a> : null}
        </li>;
      })}
    </ul>
  </Section>;
}

function DraftInvoices({ invoices }) {
  return <Section title="Draft invoices">
    <p className="text-muted-foreground">Paused when AutoPay is cancelled, so Stripe never finalizes or charges them.</p>
    <ul aria-label="Draft invoices" className="flex flex-col gap-1">
      {invoices.map((row) => <li key={row.id} className="break-words">Invoice <span className="font-mono text-xs break-all">{invoiceName(row)}</span>
        {emiName(row.position) ? ` · ${emiName(row.position)}` : ''} · {wholeAed(row.amount)}</li>)}
    </ul>
  </Section>;
}
