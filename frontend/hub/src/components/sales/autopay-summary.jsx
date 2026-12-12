import { useId, useState } from 'react';
import { ChevronDownIcon, CircleCheckIcon, LinkIcon, PlusIcon, ReceiptTextIcon, TriangleAlertIcon } from 'lucide-react';

import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { ResponsiveList } from '@/components/page/responsive-list';
import { WorkspaceCard } from '@/components/bookings/redemo-workspace/parts';
import { CancelAutopay, ConvertAutopay } from '@/components/sales/cancel-autopay';
import { ResolveIssue } from '@/components/sales/resolve-issue';
import {
  CANCELLATION_SOURCES, ISSUE_TONE, PURCHASE_KINDS, afterCancellation, autopayStatus, billingDate, failureReason, issueLabel, issueMoney, openIssues,
  resolvedIssues, scheduleStatus, stripeObject, wholeAed,
} from '@/lib/payments';
import { cn } from '@/lib/utils';

function when(value, zone) {
  return value ? new Intl.DateTimeFormat('en-GB', { dateStyle: 'medium', timeStyle: 'short', timeZone: zone }).format(new Date(value)) : 'Initial Checkout';
}

// Once AutoPay has stopped, nothing is collected automatically: cancelled, or converted to ordinary payment.
const noCollection = (agreement) => (agreement.status === 'CONVERTED' ? 'None, converted to ordinary payment' : 'None, AutoPay cancelled');

/** An installment's state on the enquiry: after cancellation, how it is paid now; otherwise its own status. */
function InstallmentBadge({ agreement, row }) {
  const after = afterCancellation(agreement, row);
  if (after) return <Badge variant={after.variant}>{after.label}</Badge>;
  return <Badge variant={row.status === 'PAID' ? 'success' : row.status === 'FAILED' || row.status === 'REQUIRES_CUSTOMER_ACTION' ? 'warning' : 'outline'}>{row.status.replaceAll('_', ' ')}</Badge>;
}

export function AutopaySummary({ agreement, action = null }) {
  if (!agreement) return null;
  const initial = agreement.installments.find((row) => row.position === 0);
  const billing = agreement.collection_engine === 'STRIPE_BILLING';
  return <WorkspaceCard title="Autopay" action={<Badge variant={agreement.attention_status ? 'warning' : agreement.status === 'ACTIVE' || agreement.status === 'COMPLETED' ? 'success' : 'outline'}>{(agreement.attention_status || agreement.status).replaceAll('_', ' ')}</Badge>}>
    <dl className="grid gap-3 text-sm sm:grid-cols-2 xl:grid-cols-4">
      {[
        ['Created by', `${agreement.creator.name} · ${agreement.creator.role}`], ['Source', agreement.source.replaceAll('_', ' ')],
        ['Package amount', wholeAed(agreement.package_amount)], ['Initial payment', `${wholeAed(initial?.amount)} · ${initial?.classes ?? '—'} classes · ${initial?.status ?? '—'}`],
        ['Remaining balance', wholeAed(agreement.remaining_amount)],
        ['Next scheduled collection', agreement.cancelled_at ? noCollection(agreement) : agreement.next_collection_at ? when(agreement.next_collection_at, agreement.billing_timezone) : 'None scheduled'],
        ['Payment method', agreement.card_last4 ? `${agreement.card_brand} ···· ${agreement.card_last4}` : agreement.setup_status.replaceAll('_', ' ')],
        ['Billing timezone', agreement.billing_timezone],
        ...(billing ? [['Billing engine', 'Stripe Billing'], ['Provisioning', agreement.billing_status.replaceAll('_', ' ')],
          ['Subscription status', agreement.stripe_subscription_status || 'Awaiting scheduled start'],
          ['Next Stripe recovery attempt', agreement.next_retry_at ? when(agreement.next_retry_at, agreement.billing_timezone) : 'Not scheduled by Stripe']] : []),
      ].map(([label, value]) => <div key={label} className="min-w-0"><dt className="text-muted-foreground">{label}</dt><dd className="mt-1 break-words font-medium">{value}</dd></div>)}
    </dl>
    {agreement.setup_message ? <p role="status" className="text-sm">{agreement.setup_message}</p> : null}
    {billing && agreement.billing_message ? <p role="status" className="text-sm">{agreement.billing_message}</p> : null}
    <AutopayConversion agreement={agreement} rows={agreement.installments} />
    <AutopayCancellation agreement={agreement} rows={agreement.installments} />
    <p className="text-muted-foreground text-xs">{billing ? 'Stripe Billing manages recurring invoices and payment recovery using the account’s recovery settings. Outstanding installments stay separate; only verified payments credit classes.' : 'Historical PaymentIntent agreement. An unpaid installment blocks later collections until this agreement is explicitly migrated to Stripe Billing.'}</p>
    <ol className="divide-y rounded-md border px-3" aria-label="Autopay installments">
      {agreement.installments.map((row) => <li key={row.id} className="min-w-0 py-3 text-sm">
        <div className="flex flex-wrap items-center justify-between gap-2"><strong>{row.position === 0 ? 'Initial payment' : `Installment ${row.position}`} · {row.classes} classes · {wholeAed(row.amount)}</strong><InstallmentBadge agreement={agreement} row={row} /></div>
        <p className="text-muted-foreground mt-1">{when(row.due_at, agreement.billing_timezone)}</p>
        {/* A voided invoice can no longer be paid: it stays listed, without its payment page. */}
        {row.stripe_invoice_id ? <div className="mt-2 space-y-1 text-xs"><p className="break-all">Invoice {row.stripe_invoice_number || row.stripe_invoice_id} · {row.stripe_invoice_status}</p>{row.next_payment_attempt ? <p>Stripe recovery: {when(row.next_payment_attempt, agreement.billing_timezone)}</p> : null}{row.stripe_invoice_url && row.stripe_invoice_status !== 'void' ? <a href={row.stripe_invoice_url} target="_blank" rel="noopener noreferrer" className="text-primary underline">View Stripe invoice / parent payment page</a> : null}</div> : null}
        {row.attempts.length ? <details className="mt-2"><summary className="cursor-pointer">Collection attempts ({row.attempts.length})</summary><ul className="mt-2 space-y-2">{row.attempts.map((attempt) => <li key={attempt.id} className="break-all text-xs">Attempt {attempt.number} · {attempt.status.replaceAll('_', ' ')} · {when(attempt.created_at, agreement.billing_timezone)}{attempt.error_code ? ` · ${attempt.error_code}` : ''}{attempt.stripe_payment_intent_id ? <span className="block font-mono">{attempt.stripe_payment_intent_id}</span> : null}{attempt.stripe_charge_id ? <span className="block font-mono">{attempt.stripe_charge_id}</span> : null}{attempt.stripe_checkout_id ? <span className="block font-mono">{attempt.stripe_checkout_id}</span> : null}{attempt.action_url ? <a href={attempt.action_url} target="_blank" rel="noopener noreferrer" className="text-primary mt-1 block underline">Parent authentication link</a> : null}</li>)}</ul></details> : null}
      </li>)}
    </ol>
    <p className="text-muted-foreground break-all font-mono text-xs">{agreement.stripe_customer_id} {agreement.stripe_payment_method_id ? `· ${agreement.stripe_payment_method_id}` : ''}</p>
    {billing ? <p className="text-muted-foreground break-all font-mono text-xs">{agreement.stripe_subscription_id || 'Subscription not started'} · {agreement.stripe_schedule_id || 'Schedule not provisioned'}{agreement.stripe_schedule_status ? ` · ${agreement.stripe_schedule_status}` : ''}</p> : null}
    {action && !agreement.cancelled_at && agreement.status !== 'COMPLETED' ? action : null}
  </WorkspaceCard>;
}

/**
 * An Autopay agreement at a glance (sales.student_finance autopay_brief): its
 * purchase, status, progress and next collection. Managing it is the AutoPay tab's.
 */
export function AutopayBrief({ agreement }) {
  const attention = agreement.attention_status;
  const status = (attention || agreement.status).replaceAll('_', ' ').toLowerCase();
  const manual = manualOnes(agreement, agreement.schedule ?? []);
  return <div className="flex flex-wrap items-start justify-between gap-3 rounded-lg border p-3 text-sm">
    <div className="min-w-0">
      <p className="font-medium">{agreement.reference} · {agreement.installments_paid} of {agreement.installments_total} payments made</p>
      <p className="text-muted-foreground text-xs">
        {agreement.cancelled_at ? (agreement.status === 'CONVERTED'
          ? `Converted ${when(agreement.conversion?.completed_at ?? agreement.cancelled_at, agreement.billing_timezone)}`
          : `Cancelled ${when(agreement.cancelled_at, agreement.billing_timezone)}`)
          : agreement.next_collection_at ? `Next collection ${when(agreement.next_collection_at, agreement.billing_timezone)}` : 'No collection scheduled'}
        {' · '}{wholeAed(agreement.remaining_amount)} remaining{agreement.card_last4 ? ` · ${agreement.card_brand} ···· ${agreement.card_last4}` : ''}
      </p>
      {agreement.cancelled_at && agreement.unpaid_installments ? <p className="text-xs">
        No further automatic collections · {plural(agreement.unpaid_installments, 'unpaid EMI')} ({wholeAed(agreement.unpaid_amount)})
        {manual.length ? ` · manual payment: ${emiList(manual)}` : ''}
      </p> : null}
      {agreement.review_reason ? <p className="text-xs"><span className="font-medium">Why it needs review:</span> {agreement.review_reason}</p> : null}
    </div>
    <div className="flex flex-wrap items-center justify-end gap-2">
      <IssueBadges agreement={agreement} />
      <Badge variant={attention ? 'warning' : agreement.status === 'ACTIVE' || agreement.status === 'COMPLETED' ? 'success' : 'outline'} className="capitalize">{status}</Badge>
    </div>
  </div>;
}

// The Finance tab's dates, in the agreement's billing timezone: the one its collections are scheduled in.
const onDay = billingDate;
const paymentName = (row) => (row.position ? `EMI ${row.position}` : 'First payment');
const plural = (count, one) => `${count} ${one}${Number(count) === 1 ? '' : 's'}`;
const emiList = (rows) => rows.map((row) => `${paymentName(row)} (${wholeAed(row.amount)})`).join(', ');
const manualOnes = (agreement, rows) => rows.filter((row) => afterCancellation(agreement, row)?.manual);
// A Stripe invoice the cancellation voided, left open or paused (autopay.change_data): its number, and its EMI.
const invoiceList = (rows) => rows.map((row) => `${row.number || row.id}${row.position ? ` (EMI ${row.position})` : ''}`).join(', ');
// What Stripe confirmed doing to the agreement's invoices when a cancellation or conversion was applied.
const atStripe = (change) => (change?.status === 'APPLIED' ? [
  [change.voided_invoices, 'voided'], [change.left_open_invoices, 'left open, still payable'],
  [change.paused_draft_invoices, 'draft paused'], [change.already_paid_invoices, 'already paid'],
].filter(([list]) => list?.length).map(([list, what]) => `${invoiceList(list)} ${what}`).join(' · ') : '');
// Stopped before it was converted (an administrator's cancellation, or Stripe's own stop): that cancellation stays shown.
// Converted directly, the agreement's cancellation fields are the conversion's own, shown with it.
const cancelledFirst = (agreement) => !agreement.conversion || new Date(agreement.cancelled_at) < new Date(agreement.conversion.requested_at);
const WAITING_BOX = 'border-warning/40 bg-warning/10 flex flex-col gap-1 rounded-lg border px-3 py-3 text-sm';

/** After AutoPay stopped: how each unpaid EMI is paid now (lib/payments afterCancellation), listed by state. */
function EmiLines({ agreement, rows }) {
  const states = rows.map((row) => [row, afterCancellation(agreement, row)]).filter(([, state]) => state);
  const lines = [
    ['held', 'Paid at Stripe, credited once Stripe confirms:'], ['manual', 'Needs manual payment:'],
    ['payable', 'Still payable on its open Stripe invoice:'], ['uncollected', 'Not collected:'],
  ].map(([key, label]) => [label, states.filter(([, state]) => state[key]).map(([row]) => row)]).filter(([, list]) => list.length);
  return lines.map(([label, list]) => <p key={label}><span className="font-medium">{label}</span> {emiList(list)}</p>);
}

function Figure({ label, value, hint, className }) {
  return <div className={cn('min-w-0', className)}>
    <dt className="text-muted-foreground text-xs">{label}</dt>
    <dd className="mt-0.5 font-medium tabular-nums">{value}{hint ? <span className="text-muted-foreground block text-xs font-normal">{hint}</span> : null}</dd>
  </div>;
}

/**
 * An AutoPay cancellation as the API records it (autopay.change_data, and the agreement's own fields for one made
 * before changes were recorded): still waiting for Stripe to confirm it, or done -- when, by whom, at whose request
 * and why -- with how each unpaid EMI stands now and what Stripe did with their invoices. Converted directly, the
 * conversion (AutopayConversion) shows it instead. Mentors see it as administrators do. `rows` are the agreement's
 * installments (the enquiry's) or its schedule (the Finance tab's).
 */
export function AutopayCancellation({ agreement, rows }) {
  const change = agreement.cancellation;
  const zone = agreement.billing_timezone;
  if (!agreement.cancelled_at) {
    if (change?.status !== 'SUBMITTING') return null;
    return <div role="status" className={WAITING_BOX}>
      <p className="font-medium">Cancellation waiting for Stripe to confirm</p>
      <p>Requested by {change.requested_by} on {onDay(change.requested_at, zone, true)} · {CANCELLATION_SOURCES[change.source] ?? change.source}</p>
      <p className="break-words">Reason: {change.reason}</p>
      <p className="text-muted-foreground text-xs">AutoPay stays as it is until Stripe confirms the cancellation; it is retried automatically.
        {change.message ? ` Last attempt: ${change.message}` : ''}</p>
    </div>;
  }
  if (!cancelledFirst(agreement)) return null;
  const source = agreement.cancellation_source || change?.source;
  const by = source === 'STRIPE' ? 'Stripe' : agreement.cancelled_by || change?.requested_by;
  const reason = agreement.cancellation_reason || change?.reason;
  const stripe = atStripe(change);
  return <section aria-label="AutoPay cancellation" className="flex min-w-0 flex-col gap-3 rounded-lg border p-3 text-sm">
    <div className="flex flex-wrap items-center justify-between gap-2">
      <p className="font-medium">AutoPay cancelled</p>
      <Badge variant="outline">No further automatic collections</Badge>
    </div>
    <dl className="grid grid-cols-2 gap-x-4 gap-y-3 sm:grid-cols-4">
      <Figure label="Cancelled on" value={onDay(agreement.cancelled_at, zone, true)} />
      <Figure label="Cancelled by" value={by || '—'} />
      <Figure label="Source" value={CANCELLATION_SOURCES[source] ?? source ?? '—'} />
      {agreement.unpaid_installments != null ? <Figure label="Unpaid EMIs" value={`${agreement.unpaid_installments} · ${wholeAed(agreement.unpaid_amount)}`} /> : null}
      <Figure label="Reason" value={<span className="break-words">{reason || '—'}</span>} className="col-span-full" />
    </dl>
    {/* Converted since: the conversion lists how each EMI is paid now. */}
    {agreement.status === 'CONVERTED' ? null : <EmiLines agreement={agreement} rows={rows} />}
    {stripe ? <p className="text-muted-foreground text-xs break-words">At Stripe: {stripe}</p> : null}
  </section>;
}

/**
 * An AutoPay converted to ordinary payment (autopay.change_data `conversion`): still waiting for Stripe to confirm it,
 * or done -- when, by whom, at whose request and why -- with its unpaid EMIs, each now collected with Add Payment, and
 * what Stripe did with their invoices. Mentors see it as administrators do.
 */
export function AutopayConversion({ agreement, rows }) {
  const change = agreement.conversion;
  const zone = agreement.billing_timezone;
  if (change?.status === 'SUBMITTING') {
    return <div role="status" className={WAITING_BOX}>
      <p className="font-medium">Conversion to ordinary payment waiting for Stripe to confirm</p>
      <p>Requested by {change.requested_by} on {onDay(change.requested_at, zone, true)} · {CANCELLATION_SOURCES[change.source] ?? change.source}</p>
      <p className="break-words">Reason: {change.reason}</p>
      <p className="text-muted-foreground text-xs">Nothing is converted until Stripe confirms it; it is retried automatically.
        {change.message ? ` Last attempt: ${change.message}` : ''}</p>
    </div>;
  }
  if (agreement.status !== 'CONVERTED' || !change) return null;
  const stripe = atStripe(change);
  return <section aria-label="AutoPay conversion" className="flex min-w-0 flex-col gap-3 rounded-lg border p-3 text-sm">
    <div className="flex flex-wrap items-center justify-between gap-2">
      <p className="font-medium">Converted to ordinary payment</p>
      <Badge variant="outline">Unpaid EMIs collected with Add Payment</Badge>
    </div>
    <dl className="grid grid-cols-2 gap-x-4 gap-y-3 sm:grid-cols-4">
      <Figure label="Converted on" value={onDay(change.completed_at ?? change.requested_at, zone, true)} />
      <Figure label="Converted by" value={change.requested_by} />
      <Figure label="Source" value={CANCELLATION_SOURCES[change.source] ?? change.source} />
      {agreement.unpaid_installments != null ? <Figure label="Unpaid EMIs" value={`${agreement.unpaid_installments} · ${wholeAed(agreement.unpaid_amount)}`} /> : null}
      <Figure label="Reason" value={<span className="break-words">{change.reason}</span>} className="col-span-full" />
    </dl>
    <EmiLines agreement={agreement} rows={rows} />
    {stripe ? <p className="text-muted-foreground text-xs break-words">At Stripe: {stripe}</p> : null}
  </section>;
}

function ScheduleBadge({ agreement, row }) {
  const status = afterCancellation(agreement, row) ?? scheduleStatus(row);
  return <Badge variant={status.variant} className={status.className}>{status.label}</Badge>;
}

/** Under a payment's status: why it failed -- and once AutoPay has stopped, how it is paid now, its failure kept as history. */
function StatusNote({ agreement, row, as: Tag = 'span', className }) {
  const after = afterCancellation(agreement, row);
  const failure = failureReason(row);
  if (!after) return failure ? <Tag className={cn('text-destructive', className)}>{failure}</Tag> : null;
  const notes = [after.note, failure].filter(Boolean);
  return notes.length ? <Tag className={cn('text-muted-foreground', className)}>{notes.join(' · ')}</Tag> : null;
}

function DueDate({ row, zone }) {
  return <span title={row.due_at ? onDay(row.due_at, zone, true) : undefined}>{row.due_at ? onDay(row.due_at, zone) : 'At checkout'}
    {row.paid_at ? <span className="text-muted-foreground block text-xs">Paid {onDay(row.paid_at, zone)}</span> : null}</span>;
}

function Invoice({ row, label = null }) {
  if (!row.invoice_url) return '—';
  return <Button variant="outline" size={label ? 'sm' : 'icon'} asChild>
    <a href={row.invoice_url} target="_blank" rel="noopener noreferrer" aria-label={row.reference ? `Open invoice ${row.reference} in a new tab` : 'Open invoice in a new tab'}>
      <ReceiptTextIcon />{label}</a>
  </Button>;
}

/**
 * Once AutoPay is converted, the one EMI Add Payment may collect now (the earliest unpaid, schedule_row can_add_payment),
 * or the one whose payment link is open: never more than one at a time.
 */
function EmiAction({ agreement, row, onAddPayment, onViewLink }) {
  if (row.can_add_payment) return <Button onClick={() => onAddPayment(agreement, row)}><PlusIcon />Add Payment for {paymentName(row)}</Button>;
  return <Button variant="outline" onClick={() => onViewLink(agreement)}><LinkIcon />View link for {paymentName(row)}</Button>;
}

/**
 * An agreement's open payment issues (lib/payments openIssues), one badge for each kind: beside its status, never in
 * its place, so a converted agreement still reads Converted.
 */
function IssueBadges({ agreement }) {
  const counts = new Map();
  openIssues(agreement).forEach((issue) => counts.set(issueLabel(issue), (counts.get(issueLabel(issue)) ?? 0) + 1));
  return [...counts].map(([label, count]) => <Badge key={label} variant={ISSUE_TONE.variant} className={ISSUE_TONE.className}>
    <TriangleAlertIcon aria-hidden="true" /><span className="sr-only">Open issue: </span>{label}{count > 1 ? ` (${count})` : ''}</Badge>);
}

// The Stripe payment behind an issue, and when Django filed it.
const issueFacts = (issue, zone) => [issueMoney(issue), stripeObject(issue), `Reported ${onDay(issue.created_at, zone, true)}`].filter(Boolean).join(' · ');

/**
 * One open payment issue (backend sales.review issue_data): what happened and the Stripe payment behind it, never
 * credited. An administrator (`canManage`) marks it resolved once investigated; the student's mentor sees the same,
 * read-only.
 */
function OpenIssue({ issue, zone, canManage, onChanged }) {
  return <li className="border-destructive/30 bg-destructive/5 flex flex-col gap-3 rounded-lg border px-3 py-3 text-sm sm:flex-row sm:items-start sm:justify-between">
    <div className="flex min-w-0 gap-2">
      <TriangleAlertIcon className="text-destructive mt-0.5 size-4 shrink-0" aria-hidden="true" />
      <div className="flex min-w-0 flex-col gap-1">
        <p className="font-medium">{issueLabel(issue)}</p>
        <p>{issue.summary}</p>
        <p className="text-muted-foreground text-xs wrap-anywhere">{issueFacts(issue, zone)}</p>
        <p className="text-muted-foreground text-xs">{canManage
          ? 'Mark it resolved once you have investigated it. Resolving records your note only: it moves no money and changes no EMI, class or balance.'
          : 'Only an administrator can mark it resolved.'}</p>
      </div>
    </div>
    {canManage ? <div className="shrink-0 max-sm:pl-6"><ResolveIssue issue={issue} onChanged={onChanged} /></div> : null}
  </li>;
}

/** A resolved payment issue, kept for good: what happened, then who resolved it, when and why. */
function ResolvedIssue({ issue, zone }) {
  return <li className="flex min-w-0 gap-2 rounded-lg border px-3 py-3 text-sm">
    <CircleCheckIcon className="text-success mt-0.5 size-4 shrink-0" aria-hidden="true" />
    <div className="flex min-w-0 flex-col gap-1">
      <p className="font-medium">{issueLabel(issue)} · Resolved</p>
      <p>{issue.summary}</p>
      <p className="text-muted-foreground text-xs wrap-anywhere">{issueFacts(issue, zone)}</p>
      <p className="text-xs">Resolved by {issue.resolved_by ?? 'an administrator'}{issue.resolved_at ? ` on ${onDay(issue.resolved_at, zone, true)}` : ''}</p>
      {issue.resolution_note ? <p className="text-xs wrap-anywhere"><span className="font-medium">Note:</span> {issue.resolution_note}</p> : null}
    </div>
  </li>;
}

/**
 * One AutoPay agreement in the Finance tab: its purchase and status, and
 * opened, its figures and the frozen schedule -- the first payment, then each
 * EMI with its status, why it failed, and the paid invoice as its receipt.
 * Every figure is the API's (sales.student_finance autopay_brief). An
 * administrator (`canManage`, the API's can_manage_autopay) may cancel it or
 * convert it to ordinary payment while its state allows; once converted, Add
 * Payment collects the EMI the API lets be collected next, for the student's
 * mentor as for an administrator. Its payment issues (an EMI paid twice) show
 * beside its status, never in its place: open ones first, which only an
 * administrator resolves, then the resolved ones with who resolved them, when
 * and why.
 */
export function AutopayAgreement({ agreement, canManage = false, onChanged, onAddPayment, onViewLink }) {
  const [open, setOpen] = useState(false);
  const id = useId();
  const status = autopayStatus(agreement);
  const unresolved = openIssues(agreement);
  const resolved = resolvedIssues(agreement);
  const zone = agreement.billing_timezone;
  const short = agreement.id.slice(0, 8);
  const schedule = agreement.schedule;
  const first = schedule.find((row) => row.position === 0);
  const emis = schedule.filter((row) => row.position > 0).map((row) => Number(row.amount));
  const low = Math.min(...emis), high = Math.max(...emis);
  const cancelled = schedule.filter((row) => row.status === 'CANCELLED').length;
  // Once stopped, every unpaid EMI is counted (the API's figure), with how each is paid now.
  const remaining = agreement.unpaid_installments ?? schedule.filter((row) => !['PAID', 'CANCELLED'].includes(row.status)).length;
  const states = schedule.map((row) => afterCancellation(agreement, row)).filter(Boolean);
  const remainingHint = [['manual', 'by manual payment'], ['payable', 'on an open Stripe invoice'], ['held', 'paid at Stripe'], ['uncollected', 'not collected']]
    .map(([key, what]) => [states.filter((state) => state[key]).length, what]).filter(([count]) => count)
    .map(([count, what]) => `${count} ${what}`).join(' · ') || (cancelled ? `${cancelled} cancelled` : null);
  const manage = canManage && (agreement.cancel_allowed || agreement.convert_allowed);
  const collecting = schedule.find((row) => row.can_add_payment || row.link_pending);
  const total = Number(agreement.package_amount);
  const percent = total > 0 ? Math.floor((100 * Number(agreement.paid_amount)) / total) : 0;
  const next = agreement.cancelled_at ? noCollection(agreement)
    : agreement.status === 'COMPLETED' ? 'None, fully paid'
      : agreement.next_collection_at ? onDay(agreement.next_collection_at, zone, true) : 'None scheduled';
  // A table nested in the agreement: tighter cells than a page's, so its seven columns fit beside the balance card.
  const columns = [
    { key: 'number', header: 'No.', cell: (row) => row.position + 1 },
    { key: 'type', header: 'Payment type', cell: (row) => <span>{paymentName(row)}<span className="text-muted-foreground block text-xs">{row.classes} classes</span></span> },
    { key: 'amount', header: 'Amount', cell: (row) => wholeAed(row.amount) },
    { key: 'due', header: 'Due date', cell: (row) => <DueDate row={row} zone={zone} /> },
    { key: 'status', header: 'Status', className: 'whitespace-normal', cell: (row) => <span className="flex max-w-28 flex-col items-start gap-1"><ScheduleBadge agreement={agreement} row={row} />
      <StatusNote agreement={agreement} row={row} className="text-xs" /></span> },
    // Capped so the table fits a 1440 px window beside the balance card, whichever badge its rows show.
    { key: 'method', header: 'Method / reference', className: 'whitespace-normal', cell: (row) => <span className="block max-w-30">{row.method_label ?? '—'}
      {row.reference ? <span className="text-muted-foreground block truncate text-xs" title={row.reference}>{row.reference}</span> : null}</span> },
    { key: 'receipt', header: 'Receipt', cell: (row) => <Invoice row={row} /> },
  ].map((column) => ({ ...column, className: cn('px-2 first:pl-3 last:pr-3', column.className), headerClassName: 'px-2 first:pl-3 last:pr-3' }));
  return <li className="min-w-0 rounded-lg border">
    <h3>
      <button type="button" id={`${id}-button`} aria-expanded={open} aria-controls={`${id}-panel`} onClick={() => setOpen((value) => !value)}
        className="hover:bg-muted/50 focus-visible:ring-ring/50 flex w-full flex-wrap items-center gap-x-3 gap-y-1.5 rounded-lg px-4 py-3 text-left text-sm outline-none focus-visible:ring-[3px]">
        <span className="font-medium max-sm:flex-1"><span className="text-muted-foreground font-normal">Agreement </span><span className="font-mono" title={agreement.id}>{short}</span></span>
        {/* A phone gives the purchase its own line under the agreement and its status. */}
        <span className="flex items-center gap-3 max-sm:order-last max-sm:basis-full">
          <Badge variant={agreement.purchase_kind === 'ADDITIONAL' ? 'secondary' : 'outline'}>{PURCHASE_KINDS[agreement.purchase_kind] ?? agreement.purchase_kind}</Badge>
          <span className="text-muted-foreground">{agreement.reference}</span>
        </span>
        <span className="ml-auto flex min-w-0 flex-wrap items-center justify-end gap-2">
          {agreement.manual_payment ? <Badge variant="warning">Manual payment</Badge> : null}
          <IssueBadges agreement={agreement} />
          <Badge variant={status.variant} className={status.className}>{status.label}</Badge>
          <ChevronDownIcon className={cn('text-muted-foreground size-4 transition-transform', open && 'rotate-180')} aria-hidden="true" />
        </span>
      </button>
    </h3>
    {open ? <div id={`${id}-panel`} role="region" aria-labelledby={`${id}-button`} className="flex min-w-0 flex-col gap-4 border-t px-4 py-4">
      {manage || collecting ? <div className="flex flex-wrap justify-end gap-2">
        {manage && agreement.cancel_allowed ? <CancelAutopay agreement={agreement} onChanged={() => onChanged()} /> : null}
        {manage && agreement.convert_allowed ? <ConvertAutopay agreement={agreement} onChanged={() => onChanged()} /> : null}
        {collecting ? <EmiAction agreement={agreement} row={collecting} onAddPayment={onAddPayment} onViewLink={onViewLink} /> : null}
      </div> : null}
      {agreement.review_reason ? <div role="note" className={WAITING_BOX}>
        <p className="font-medium">Why it needs review</p>
        <p>{agreement.review_reason}</p>
      </div> : null}
      {unresolved.length ? <section aria-labelledby={`${id}-issues`} className="flex min-w-0 flex-col gap-2">
        <h4 id={`${id}-issues`} className="text-sm font-semibold">Open payment issues</h4>
        <ul className="flex flex-col gap-2">{unresolved.map((issue) => <OpenIssue key={issue.id} issue={issue} zone={zone} canManage={canManage} onChanged={() => onChanged()} />)}</ul>
      </section> : null}
      <AutopayConversion agreement={agreement} rows={schedule} />
      <AutopayCancellation agreement={agreement} rows={schedule} />
      <dl className="grid grid-cols-2 gap-x-4 gap-y-3 text-sm sm:grid-cols-4">
        <Figure label="Total agreement amount" value={wholeAed(agreement.package_amount)} />
        <Figure label="Installment amount" value={!emis.length ? '—' : low === high ? wholeAed(low) : `${wholeAed(low)} – ${wholeAed(high)}`}
          hint={first ? `First payment ${wholeAed(first.amount)}` : null} />
        <Figure label="Total installments" value={schedule.length} hint={`First payment + ${emis.length} EMI${emis.length === 1 ? '' : 's'}`} />
        <Figure label="Paid installments" value={agreement.installments_paid} />
        <Figure label="Remaining installments" value={remaining} hint={remainingHint} />
        <Figure label="Next collection" value={next} />
        <Figure label="Remaining amount" value={wholeAed(agreement.remaining_amount)} />
        <Figure label="Card" value={agreement.card_last4 ? `${agreement.card_brand.replace(/^./, (first) => first.toUpperCase())} ···· ${agreement.card_last4}` : 'Not saved yet'} />
      </dl>
      <div>
        <div className="flex flex-wrap justify-between gap-2 text-xs">
          <span className="text-muted-foreground">Payment progress</span>
          <span className="font-medium tabular-nums">{wholeAed(agreement.paid_amount)} of {wholeAed(agreement.package_amount)} paid · {percent}%</span>
        </div>
        <div role="progressbar" aria-label="Payment progress" aria-valuemin={0} aria-valuemax={100} aria-valuenow={percent}
          className="bg-muted mt-1.5 h-2 overflow-hidden rounded-full">
          <div className="bg-success h-full rounded-full" style={{ width: `${percent}%` }} />
        </div>
      </div>
      <div className="flex min-w-0 flex-col gap-2">
        <h4 className="text-sm font-semibold">EMI schedule</h4>
        <ResponsiveList label={`EMI schedule of agreement ${short}`} columns={columns} rows={schedule} minTableWidth={640}
          renderCard={(row) => <article className="flex flex-col gap-1.5 rounded-lg border p-3 text-sm">
            <div className="flex flex-wrap items-start justify-between gap-2"><strong>{row.position + 1}. {paymentName(row)} · {wholeAed(row.amount)}</strong><ScheduleBadge agreement={agreement} row={row} /></div>
            <StatusNote agreement={agreement} row={row} as="p" />
            <p className="text-muted-foreground">{row.classes} classes · {row.due_at ? 'Due ' : ''}<DueDate row={row} zone={zone} /></p>
            {row.method_label ? <p className="text-muted-foreground break-all">{row.method_label}{row.reference ? ` · ${row.reference}` : ''}</p> : null}
            {row.invoice_url ? <div><Invoice row={row} label="Invoice" /></div> : null}
          </article>} />
      </div>
      {resolved.length ? <section aria-labelledby={`${id}-resolved`} className="flex min-w-0 flex-col gap-2">
        <h4 id={`${id}-resolved`} className="text-sm font-semibold">Resolved issues</h4>
        <ul className="flex flex-col gap-2">{resolved.map((issue) => <ResolvedIssue key={issue.id} issue={issue} zone={zone} />)}</ul>
      </section> : null}
      <p className="text-muted-foreground text-xs">Agreement ID <span className="font-mono break-all">{agreement.id}</span> · dates in {zone}. A paid installment’s Stripe invoice is its receipt.</p>
    </div> : null}
  </li>;
}
