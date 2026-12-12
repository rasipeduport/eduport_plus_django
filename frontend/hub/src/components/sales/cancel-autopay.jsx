import { useEffect, useId, useRef, useState } from 'react';
import { ExternalLinkIcon, TriangleAlertIcon } from 'lucide-react';

import api from '@/lib/api';
import { salesError } from '@/lib/sales';
import { CANCELLATION_SOURCES, billingDate, cancelAutopayUrl, convertAutopayUrl, scheduleStatus, wholeAed } from '@/lib/payments';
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

// The two ways an administrator stops AutoPay (backend sales.billing cancel_agreement, kind CANCEL or CONVERT): both stop
// collection and void every open invoice. A cancellation leaves the unpaid EMIs uncollected; a conversion opens Add Payment.
const KINDS = {
  CANCEL: {
    url: cancelAutopayUrl, title: 'Cancel AutoPay', allowed: 'can_cancel', noun: 'cancellation', done: 'cancelled',
    description: 'Stops every future AutoPay collection for this purchase. Paid EMIs, payments and classes stay exactly as they are.',
    unpaid: 'Once cancelled, none of these is collected: not automatically, and not with Add Payment. Converting AutoPay to ordinary payment later collects them.',
    checking: 'Could not check what cancelling this AutoPay would do.', failed: 'Could not cancel AutoPay.',
    refused: 'AutoPay cannot be cancelled now', already: 'ALREADY_CANCELLED', alreadyTitle: 'Already cancelled',
  },
  CONVERT: {
    url: convertAutopayUrl, title: 'Convert to Ordinary Payment', allowed: 'can_convert', noun: 'conversion', done: 'converted',
    description: 'Stops AutoPay for good: its unpaid EMIs are then collected as ordinary payments with Add Payment. Paid EMIs, payments and classes stay exactly as they are.',
    unpaid: 'Once converted, nothing is collected automatically. Each of these is collected with Add Payment on the Finance tab: earliest first, one at a time, for its full amount.',
    checking: 'Could not check what converting this AutoPay would do.', failed: 'Could not convert AutoPay to ordinary payment.',
    refused: 'AutoPay cannot be converted now', already: 'ALREADY_CONVERTED', alreadyTitle: 'Already converted',
  },
};

/** The one confirmation voiding asks for: every open invoice, named. */
function voidConfirmation(kind, invoices) {
  const one = invoices.length === 1;
  const names = invoices.map(invoiceName).join(', ');
  return `I confirm that ${one ? `invoice ${names} is` : `all ${invoices.length} open invoices (${names}) are`} voided permanently. `
    + `The parent can no longer pay ${one ? 'it' : 'them'} on Stripe${kind === 'CONVERT'
      ? `; ${one ? 'its EMI is' : 'their EMIs are'} collected with Add Payment instead.` : '.'}`;
}

/**
 * Cancel AutoPay and Convert to Ordinary Payment, for an administrator (the Finance tab's AutoPay agreement). Opening
 * either reads what it would do (GET .../cancel/ or .../convert/): the unpaid EMIs and, at Stripe, the schedules and
 * subscriptions to stop, the draft invoices to pause and every open invoice -- all of which are voided, none left
 * payable. The administrator records who asked and why and confirms the voiding once. The request carries its own ID:
 * when Stripe has not confirmed it, Try again sends exactly the same request, which carries on the same change.
 */
export function CancelAutopay({ agreement, onChanged }) {
  return <StopAutopay kind="CANCEL" agreement={agreement} onChanged={onChanged} />;
}

export function ConvertAutopay({ agreement, onChanged }) {
  return <StopAutopay kind="CONVERT" agreement={agreement} onChanged={onChanged} />;
}

function StopAutopay({ kind, agreement, onChanged }) {
  const [open, setOpen] = useState(false);
  return <>
    <div><Button type="button" variant="outline" onClick={() => setOpen(true)}>{KINDS[kind].title}</Button></div>
    {open ? <StopAutopayDialog kind={kind} agreement={agreement} onChanged={onChanged} onClose={() => setOpen(false)} /> : null}
  </>;
}

function StopAutopayDialog({ kind, agreement, onChanged, onClose }) {
  const text = KINDS[kind];
  const url = text.url(agreement.id);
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
      })
      .catch((err) => { if (active) setLoadError(salesError(err, text.checking)); })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [url, reload, text.checking]);

  const close = () => {
    onClose();
    if (stale.current) onChanged();
  };
  const stripe = preview?.stripe;
  const invoices = stripe?.open_invoices ?? [];
  // A change already waiting for Stripe (this dialog's earlier request, or another): finished by sending it again, as it was.
  const progress = preview?.in_progress;
  const target = sent?.url ?? (progress ? (KINDS[progress.kind] ?? text).url(agreement.id) : url);
  const request = sent?.body ?? (progress
    ? { request_id: progress.request_id, reason: progress.reason, source: progress.source, void_invoice_ids: progress.void_invoice_ids }
    : { request_id: requestId.current, reason: reason.trim(), source, void_invoice_ids: invoices.map((row) => row.id) });
  const send = async () => {
    const body = request;
    setPending(true);
    setProblem(null);
    try {
      const { data } = await api.post(target, body);
      onClose();
      onChanged(data);
    } catch (err) {
      const refused = salesError(err, text.failed);
      stale.current = true;
      if (refused.status === null || refused.status >= 500) {
        setSent({ url: target, body });
        setProblem({ waiting: true, message: refused.message });
        return;
      }
      // Refused: nothing was recorded for this request, so it may be changed and sent again.
      setSent(null);
      setProblem({ waiting: false, message: refused.message });
      if (refused.code === 'IDEMPOTENCY_CONFLICT') requestId.current = crypto.randomUUID();
      if (refused.status === 409) {
        // The open invoices (or the agreement) changed: read them again, and confirm the voiding again.
        setVoidConfirmed(false);
        setReload((key) => key + 1);
      }
    } finally {
      setPending(false);
    }
  };

  const frozen = Boolean(sent) || pending;
  const allowed = Boolean(preview?.[text.allowed]) && !progress;
  const ready = Boolean(sent) || Boolean(progress)
    || (allowed && tidy(reason).length >= MIN_REASON && (!invoices.length || voidConfirmed));
  return <FormDialog open onOpenChange={(next) => { if (!next) close(); }} size="lg" contentClassName="sm:max-w-2xl"
    title={text.title} confirmVariant="destructive" description={text.description}
    onConfirm={send} pending={pending} pendingLabel="Sending…"
    confirmLabel={sent ? 'Try again' : progress ? 'Retry confirmation' : text.title}
    cancelLabel={allowed && !sent ? 'Keep AutoPay' : 'Close'}
    confirmDisabled={loading || Boolean(loadError) || !preview || !ready}>
    <div className="flex min-w-0 flex-col gap-4 text-sm">
      {loadError ? <ErrorState message={loadError.message} onRetry={() => setReload((key) => key + 1)} pending={loading} /> : null}
      {!preview ? (loadError ? null : <Skeleton className="h-48 w-full" aria-busy="true" aria-label="Checking AutoPay with Stripe" />) : <>
        {problem?.waiting ? <Waiting kind={sent && sent.url !== url ? progress?.kind ?? kind : kind} message={problem.message} /> : null}
        {progress ? <InProgress change={progress} kind={progress.kind ?? kind} zone={preview.billing_timezone} />
          : preview.refusal ? <Refused kind={kind} refusal={preview.refusal} /> : null}
        <UnpaidEmis kind={kind} preview={preview} />
        {stripe ? <StripeCollection kind={kind} stripe={stripe} /> : null}
        {invoices.length ? <OpenInvoices invoices={invoices} voiding={allowed} /> : null}
        {stripe?.draft_invoices.length ? <DraftInvoices kind={kind} invoices={stripe.draft_invoices} /> : null}
        {allowed ? <>
          {invoices.length ? <label className="border-destructive/40 bg-destructive/5 flex items-start gap-2 rounded-lg border p-3">
            <input type="checkbox" className="accent-destructive mt-0.5" checked={voidConfirmed} disabled={frozen}
              onChange={(event) => setVoidConfirmed(event.target.checked)} />
            <span>{voidConfirmation(kind, invoices)}</span>
          </label> : null}
          <div className="flex flex-col gap-2">
            <p id={`${id}-source`} className="text-sm leading-none font-medium">Requested by</p>
            <div role="radiogroup" aria-labelledby={`${id}-source`} className="flex flex-wrap gap-4">
              {['ADMIN', 'PARENT_REQUEST'].map((key) => <label key={key} className="flex items-center gap-2">
                <input type="radio" name={`${id}-source`} className="accent-primary" checked={source === key} disabled={frozen} onChange={() => setSource(key)} />
                {CANCELLATION_SOURCES[key]}
              </label>)}
            </div>
          </div>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="cancel-reason">Reason (required)</Label>
            <Textarea id="cancel-reason" value={reason} maxLength={2000} disabled={frozen} aria-describedby={`${id}-reason-hint`}
              onChange={(event) => setReason(event.target.value)} />
            <p id={`${id}-reason-hint`} className="text-muted-foreground text-xs">At least {MIN_REASON} characters. Shown with the {text.noun} on the student’s
              Finance tab, to their mentor too, and kept in the audit trail.</p>
          </div>
        </> : null}
        {problem && !problem.waiting ? <p role="alert" className="text-destructive">{problem.message}</p> : null}
      </>}
    </div>
  </FormDialog>;
}

/** After Stripe did not confirm (or no answer came): what happened, and that sending it again is safe. */
function Waiting({ kind, message }) {
  const text = KINDS[kind] ?? KINDS.CANCEL;
  return <div role="status" className={WARNING_BOX}>
    <TriangleAlertIcon className="text-warning mt-0.5 size-4 shrink-0" aria-hidden="true" />
    <div className="flex min-w-0 flex-col gap-1">
      <p className="font-medium">Not confirmed yet</p>
      <p>{message}</p>
      <p className="text-muted-foreground text-xs">AutoPay is shown as {text.done} only once Stripe confirms. Try again sends exactly the same request,
        so nothing is {text.done} or voided twice. You can also close this dialog.</p>
    </div>
  </div>;
}

/** A cancellation or conversion recorded earlier that Stripe has not confirmed yet (the preview's `in_progress`). */
function InProgress({ change, kind, zone }) {
  const text = KINDS[kind] ?? KINDS.CANCEL;
  return <div role="status" className={WARNING_BOX}>
    <TriangleAlertIcon className="text-warning mt-0.5 size-4 shrink-0" aria-hidden="true" />
    <div className="flex min-w-0 flex-col gap-1">
      <p className="font-medium">A {text.noun} is waiting for Stripe to confirm it</p>
      <p>Requested by {change.requested_by} on {billingDate(change.requested_at, zone, true)} · {CANCELLATION_SOURCES[change.source] ?? change.source}</p>
      <p className="break-words">Reason: {change.reason}</p>
      <p>{change.void_invoice_ids.length ? <>Invoices to void: <span className="font-mono text-xs break-all">{change.void_invoice_ids.join(', ')}</span></> : 'No invoices to void.'}</p>
      {change.message ? <p className="text-muted-foreground text-xs break-words">Last attempt: {change.message}</p> : null}
      <p className="text-muted-foreground text-xs">It is retried automatically. Retry confirmation sends this same request again now; nothing is {text.done} or voided twice.</p>
    </div>
  </div>;
}

function Refused({ kind, refusal }) {
  const text = KINDS[kind];
  return <div role="alert" className={WARNING_BOX}>
    <TriangleAlertIcon className="text-warning mt-0.5 size-4 shrink-0" aria-hidden="true" />
    <div className="flex min-w-0 flex-col gap-1">
      <p className="font-medium">{refusal.error === text.already ? text.alreadyTitle : text.refused}</p>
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
function UnpaidEmis({ kind, preview }) {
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
    <p className="text-muted-foreground text-xs">{KINDS[kind].unpaid}</p>
  </Section>;
}

/** The Stripe schedules and subscriptions this AutoPay collects through: each is cancelled at Stripe first. */
function StripeCollection({ kind, stripe }) {
  const rows = [...stripe.schedules.map((row) => ['Subscription schedule', row]), ...stripe.subscriptions.map((row) => ['Subscription', row])];
  return <Section title="Stripe collection to stop">
    {rows.length ? <ul aria-label="Stripe collection" className="flex flex-col gap-1">
      {rows.map(([name, row]) => <li key={row.id} className="flex flex-wrap items-center justify-between gap-2">
        <span className="min-w-0">{name} <span className="font-mono text-xs break-all">{row.id}</span></span>
        <Badge variant="outline">{row.status ?? 'unknown'}</Badge>
      </li>)}
    </ul> : <p className="text-muted-foreground">No Stripe schedule or subscription is collecting for this AutoPay.</p>}
    <p className="text-muted-foreground text-xs">Stripe is asked to cancel each one. AutoPay is recorded as {KINDS[kind].done} only once Stripe confirms it.</p>
  </Section>;
}

/** Every open invoice the parent can still pay: all are voided, none is left payable. */
function OpenInvoices({ invoices, voiding }) {
  return <Section title={voiding ? `Open invoices to void (${invoices.length})` : 'Open invoices'}>
    <p className="text-muted-foreground">{voiding
      ? 'The parent can still pay these on Stripe. Every open invoice is voided, so none stays payable; a voided invoice can never be paid again.'
      : 'The parent can still pay these on Stripe.'}</p>
    <ul aria-label="Open invoices" className="divide-y rounded-md border">
      {invoices.map((row) => <li key={row.id} className="flex flex-wrap items-center gap-x-3 gap-y-1 px-3 py-2">
        <span className="min-w-0 flex-1 break-words">Invoice {invoiceName(row)}{emiName(row.position) ? ` · ${emiName(row.position)}` : ''} · {wholeAed(row.amount)} · {row.status}</span>
        {row.processing ? <Badge variant="warning">Payment processing</Badge> : null}
        {row.hosted_invoice_url ? <a href={row.hosted_invoice_url} target="_blank" rel="noopener noreferrer"
          className="text-primary inline-flex items-center gap-1 text-xs underline" aria-label={`Open invoice ${invoiceName(row)} in a new tab`}>
          View invoice<ExternalLinkIcon className="size-3" aria-hidden="true" /></a> : null}
      </li>)}
    </ul>
  </Section>;
}

function DraftInvoices({ kind, invoices }) {
  return <Section title="Draft invoices">
    <p className="text-muted-foreground">Paused when AutoPay is {KINDS[kind].done}, so Stripe never finalizes or charges them.</p>
    <ul aria-label="Draft invoices" className="flex flex-col gap-1">
      {invoices.map((row) => <li key={row.id} className="break-words">Invoice <span className="font-mono text-xs break-all">{invoiceName(row)}</span>
        {emiName(row.position) ? ` · ${emiName(row.position)}` : ''} · {wholeAed(row.amount)}</li>)}
    </ul>
  </Section>;
}
