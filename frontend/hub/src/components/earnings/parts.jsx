import { useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import {
  CalendarClockIcon,
  ChartNoAxesColumnIcon,
  InfoIcon,
  ListChecksIcon,
  MoreVerticalIcon,
  ReceiptIndianRupeeIcon,
  TagIcon,
  UserCheckIcon,
  WalletIcon,
} from 'lucide-react';

import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from '@/components/ui/dialog';
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from '@/components/ui/dropdown-menu';
import { Table, TableBody, TableCell, TableFooter, TableHead, TableHeader, TableRow } from '@/components/ui/table';
import { Panel, PanelEmpty } from '@/components/dashboard/dashboard-primitives';
import { FilterSelect } from '@/components/page/list-toolbar';
import { Pagination } from '@/components/page/pagination';
import {
  CLASS_TYPES,
  CONVERSION,
  CONVERSION_NOTE,
  NOT_COUNTED_REASONS,
  balanceLabel,
  classSubject,
  classTypeLabel,
  dayLabel,
  formatInr,
  monthLabel,
  rateDifference,
  rateLabel,
  stampLabel,
  timeLabel,
  trimUnits,
  unitPhrase,
  unitsLabel,
  whyItCounts,
} from '@/lib/earnings';
import { accountLabel } from '@/lib/tutor-payments';
import { cn } from '@/lib/utils';

/**
 * The pieces the Tutor Earnings pages share -- the Admin's overview and one
 * tutor's page, and a tutor's My Earnings. Each shows what the API served;
 * the actions (`onVoid`, `onReverse`) are offered only where the caller passes them.
 */

/** Where a rate came from: the tutor's own, or the global one. */
export function RateSourceBadge({ source }) {
  if (source === 'TUTOR') return <Badge variant="info">Tutor rate</Badge>;
  if (source === 'GLOBAL') return <Badge variant="outline">Global rate</Badge>;
  return null;
}

/** Under a rate field (`id` its aria-describedby): why it cannot be saved, or what the API refused it for. */
export function RateFieldError({ id, message }) {
  return message ? (
    <p id={id} className="text-destructive text-xs">
      {message}
    </p>
  ) : null;
}

// One side of a rate change: the amount ("Not set" when there is none), named Global or Tutor rate when `source` is given.
function RateSide({ amount, source, emphasis = false }) {
  const set = amount !== null && amount !== undefined && String(amount).trim() !== '';
  const name = { GLOBAL: 'Global', TUTOR: 'Tutor rate' }[source];
  let label = set ? formatInr(amount) : 'Not set';
  if (name) label = set ? `${name} ${label}` : `${name} (not set)`;
  return <span className={emphasis ? 'font-semibold' : undefined}>{label}</span>;
}

/**
 * A rate review's changes, a row a class type that changes: the rate now → the rate once confirmed, and the difference
 * when both are amounts. `changes`: [{ classType, unit, before, after, note }], each side `{ amount, source }` --
 * `source` ('GLOBAL' or 'TUTOR') given for a tutor's rates, where switching between them is a change of its own.
 */
export function RateChangeList({ changes }) {
  return (
    <ul className="divide-y rounded-lg border text-sm" aria-label="Rate changes">
      {changes.map(({ classType, unit, before, after, note }) => {
        const difference = rateDifference(before.amount, after.amount);
        return (
          <li key={classType} className="grid gap-1 px-3 py-2.5">
            <p className="font-medium">
              {classTypeLabel(classType)} <span className="text-muted-foreground font-normal">· {unitPhrase(unit)}</span>
            </p>
            <div className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-0.5">
              {/* Read as "From ₹400 to ₹425": the arrow is for the eye only. */}
              <p className="min-w-0 break-words">
                <span className="sr-only">From </span>
                <RateSide {...before} />
                <span aria-hidden="true"> → </span>
                <span className="sr-only"> to </span>
                <RateSide {...after} emphasis />
              </p>
              {difference ? <p className="text-muted-foreground tabular-nums">{difference}</p> : null}
            </div>
            {note ? <p className="text-muted-foreground text-xs">{note}</p> : null}
          </li>
        );
      })}
    </ul>
  );
}

/** What a tutor is owed: the amount pending, paid in full, overpaid, or nothing yet. */
export function BalanceBadge({ state, outstanding }) {
  const variant = { pending: 'warning', paid: 'success', overpaid: 'destructive' }[state] || 'outline';
  return <Badge variant={variant}>{balanceLabel(state, outstanding)}</Badge>;
}

/** When the sync last ran: earnings appear within 10 minutes of a class counting. */
export function SyncNote({ lastSync, className }) {
  return (
    <p className={cn('text-muted-foreground text-xs', className)}>
      Updated by the earnings sync every 10 minutes
      {lastSync?.finished_at ? ` · last run ${stampLabel(lastSync.finished_at)}` : ' · not run yet'}.
    </p>
  );
}

/** How many different rates `lines` (a class type's breakdown lines) were paid at -- one per amount, whatever its source. */
function ratesApplied(lines) {
  return new Set(lines.map((line) => Number(line.rate))).size;
}

/**
 * Per class type, one row: its classes and what it earned in the period
 * across every rate it was paid at (the API's totals), and under it the
 * rate -- or how many rates -- with a way to the earnings by rate
 * (EarningsBreakdownDialog); with the period's adjustments and the total.
 * These are earnings at the rates stored with them when each class ended,
 * never today's rates. Demo Conversion has a row of its own: the Demos
 * converted and only what converting added over the Demos' own earnings --
 * so no Demo is counted twice, and the class total leaves the conversions
 * out. An administrator's breakdown also says whose rate each was.
 */
export function BreakdownCard({ breakdown, adjustments, total, admin, period }) {
  const [view, setView] = useState({ open: false, classType: null });
  // The "View breakdown" that opened the dialog: focus goes back to it when the dialog closes.
  const opener = useRef(null);
  const adjusted = Number(adjustments) !== 0;
  const classes = breakdown.filter((type) => type.class_type !== CONVERSION).reduce((sum, type) => sum + type.classes, 0);
  return (
    <Panel
      icon={ListChecksIcon}
      title={admin ? 'Earnings by class type' : 'Your earnings by class type'}
      subtitle="Total classes and earnings by class type."
    >
      <div className="overflow-x-auto">
        <Table aria-label="Earnings by class type">
          <TableHeader>
            <TableRow>
              <TableHead>Class type</TableHead>
              <TableHead className="text-right">Classes</TableHead>
              <TableHead className="text-right">Earned</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {breakdown.map((type) => {
              const conversion = type.class_type === CONVERSION;
              const label = classTypeLabel(type.class_type);
              const applied = ratesApplied(type.lines);
              return (
                <TableRow key={type.class_type}>
                  <TableCell className="whitespace-normal">
                    <span className="font-medium">{label}</span>
                    <span className="text-muted-foreground mt-0.5 flex flex-col items-start gap-0.5 text-xs sm:flex-row sm:flex-wrap sm:items-center sm:gap-x-1.5">
                      {type.lines.length ? (
                        <>
                          <span className="tabular-nums">
                            {applied > 1 ? `${applied} rates applied` : rateLabel(type.lines[0].rate, type.unit)}
                          </span>
                          <span aria-hidden="true" className="hidden sm:inline">·</span>
                          <button
                            type="button"
                            aria-haspopup="dialog"
                            aria-label={`View ${label} earnings breakdown`}
                            onClick={(event) => {
                              opener.current = event.currentTarget;
                              setView({ open: true, classType: type.class_type });
                            }}
                            className="text-link focus-visible:ring-ring/50 rounded-sm font-medium underline underline-offset-4 outline-none focus-visible:ring-[3px]"
                          >
                            View breakdown
                          </button>
                        </>
                      ) : (
                        <span aria-label="No earnings">—</span>
                      )}
                    </span>
                  </TableCell>
                  <TableCell className="text-right tabular-nums">{type.classes}</TableCell>
                  <TableCell className="text-right font-medium tabular-nums">{formatInr(type.amount, { signed: conversion })}</TableCell>
                </TableRow>
              );
            })}
            {adjusted ? (
              <TableRow>
                <TableCell className="whitespace-normal">
                  <span className="font-medium">Adjustments</span>
                  <span className="text-muted-foreground mt-0.5 block text-xs">
                    Added, deducted or reversed by an administrator, each with its reason.
                  </span>
                </TableCell>
                <TableCell />
                <TableCell className="text-right font-medium tabular-nums">{formatInr(adjustments, { signed: true })}</TableCell>
              </TableRow>
            ) : null}
          </TableBody>
          <TableFooter>
            <TableRow>
              <TableCell>Total</TableCell>
              <TableCell className="text-right tabular-nums" title="Classes taught; conversions are not classes">
                {classes}
              </TableCell>
              <TableCell className="text-right tabular-nums">{formatInr(total)}</TableCell>
            </TableRow>
          </TableFooter>
        </Table>
      </div>
      {breakdown.some((type) => type.class_type === CONVERSION) ? (
        <p className="text-muted-foreground mt-2 text-xs">Demo Conversion: {CONVERSION_NOTE}</p>
      ) : null}
      <EarningsBreakdownDialog
        type={breakdown.find((type) => type.class_type === view.classType) || null}
        admin={admin}
        period={period}
        open={view.open}
        onOpenChange={(next) => setView((now) => ({ ...now, open: next }))}
        returnFocusTo={opener}
      />
    </Panel>
  );
}

/**
 * One class type's earnings in the period (`type`, a breakdown entry) by the
 * rate each class was paid at -- the rate stored with it when it ended, never
 * today's: a row per rate (for an administrator, per rate and whose rate it
 * was), with its classes, payable hours (Normal Sessions) and what it earned,
 * and the class type's total as the API counts it. Read only. Closed, it gives
 * focus back to `returnFocusTo` (a ref), the control that opened it.
 */
export function EarningsBreakdownDialog({ type, admin, period, open, onOpenChange, returnFocusTo }) {
  // Highest rate first; one amount paid as both the global and the tutor's own rate keeps one order.
  const lines = [...(type?.lines || [])].sort(
    (a, b) => Number(b.rate) - Number(a.rate) || (a.rate_source || '').localeCompare(b.rate_source || '')
  );
  const unit = type?.unit;
  const conversion = type?.class_type === CONVERSION;
  const hours = unit === 'HOUR';
  const label = type ? classTypeLabel(type.class_type) : '';
  const per = { HOUR: 'per hour', CONVERSION: 'per converted Demo' }[unit] || 'per class';
  const cell = 'px-2 sm:px-4';
  const giveFocusBack = (event) => {
    if (!returnFocusTo?.current) return;
    event.preventDefault();
    returnFocusTo.current.focus();
  };
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent
        className="flex max-h-[min(44rem,calc(100dvh-2rem))] flex-col overflow-hidden p-4 sm:max-w-xl sm:p-6"
        onCloseAutoFocus={giveFocusBack}
      >
        <div className="flex shrink-0 items-start gap-3 pr-8">
          <span className="bg-muted text-muted-foreground flex size-9 shrink-0 items-center justify-center rounded-md">
            <ChartNoAxesColumnIcon className="size-5" aria-hidden="true" />
          </span>
          <DialogHeader className="min-w-0 gap-1 text-left">
            <DialogTitle className="leading-snug">{label} – Earnings breakdown</DialogTitle>
            <DialogDescription>
              {monthLabel(period)} · Earnings grouped by the rate that was applied to completed classes.
            </DialogDescription>
          </DialogHeader>
        </div>
        <div className="-mx-4 min-h-0 flex-1 overflow-y-auto px-4 sm:-mx-6 sm:px-6">
          {lines.length ? (
            <Table aria-label={`${label} earnings by rate`}>
              <TableHeader>
                <TableRow className="bg-muted/50">
                  <TableHead className={cn(cell, 'whitespace-normal')}>{`Rate (${per})`}</TableHead>
                  {admin ? <TableHead className={cn(cell, 'hidden sm:table-cell')}>Rate type</TableHead> : null}
                  {hours ? <TableHead className={cn(cell, 'text-right')}>Hours</TableHead> : null}
                  <TableHead className={cn(cell, 'text-right')}>{conversion ? 'Conversions' : 'Classes'}</TableHead>
                  <TableHead className={cn(cell, 'text-right')}>Earned</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {lines.map((line) => (
                  <TableRow key={`${line.rate}-${line.rate_source ?? ''}`}>
                    <TableCell className={cn(cell, 'whitespace-normal')}>
                      <span className="tabular-nums">{rateLabel(line.rate, unit)}</span>
                      {/* On a narrow screen whose rate it was goes under the rate. */}
                      {admin ? (
                        <span className="mt-1 block sm:hidden">
                          <RateSourceBadge source={line.rate_source} />
                        </span>
                      ) : null}
                    </TableCell>
                    {admin ? (
                      <TableCell className={cn(cell, 'hidden sm:table-cell')}>
                        <RateSourceBadge source={line.rate_source} />
                      </TableCell>
                    ) : null}
                    {hours ? <TableCell className={cn(cell, 'text-right tabular-nums')}>{unitsLabel(line.units, unit)}</TableCell> : null}
                    <TableCell className={cn(cell, 'text-right tabular-nums')}>{line.classes}</TableCell>
                    <TableCell className={cn(cell, 'text-right font-medium tabular-nums')}>
                      {formatInr(line.amount, { signed: conversion })}
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
              <TableFooter>
                <TableRow>
                  <TableCell className={cell}>Total</TableCell>
                  {admin ? <TableCell className={cn(cell, 'hidden sm:table-cell')} /> : null}
                  {hours ? <TableCell className={cn(cell, 'text-right tabular-nums')}>{unitsLabel(type.units, unit)}</TableCell> : null}
                  <TableCell className={cn(cell, 'text-right tabular-nums')}>{type.classes}</TableCell>
                  <TableCell className={cn(cell, 'text-right tabular-nums')}>{formatInr(type.amount, { signed: conversion })}</TableCell>
                </TableRow>
              </TableFooter>
            </Table>
          ) : (
            <p className="text-muted-foreground py-6 text-center text-sm">Nothing earned for {label} in this period.</p>
          )}
        </div>
        {/* <div role="note" className="bg-info/10 flex shrink-0 items-start gap-3 rounded-lg px-4 py-3 text-sm">
          <InfoIcon className="text-info mt-0.5 size-4 shrink-0" aria-hidden="true" />
          <p>
            {conversion
              ? 'Each conversion keeps the rate that was in effect when the student enrolled. The rate is what a converted Demo earns in all, so a conversion adds the difference over what the Demo earned (₹350 − ₹200 = +₹150).'
              : 'Each class keeps the rate that was in effect when it ended.'}
          </p>
        </div> */}
      </DialogContent>
    </Dialog>
  );
}

/**
 * The rates a tutor is paid at now (`rates`, as the API resolves them: their
 * own rate where they have one, else the global one) -- for classes that end
 * from now on. Earned classes keep the rate they were paid at.
 */
export function CurrentRatesCard({ rates }) {
  return (
    <Panel icon={TagIcon} title="Your current rates" subtitle="">
      <dl className="grid grid-cols-2 gap-x-4 gap-y-3 sm:grid-cols-4 sm:gap-x-0 sm:divide-x">
        {(rates || []).map((rate) => (
          <div key={rate.class_type} className="min-w-0 sm:px-4 sm:first:pl-0">
            <dt className="text-muted-foreground text-xs">{classTypeLabel(rate.class_type)}</dt>
            <dd className="mt-1 font-semibold tabular-nums">{rate.amount ? rateLabel(rate.amount, rate.unit) : 'Not set yet'}</dd>
          </div>
        ))}
      </dl>
      <p className="text-muted-foreground mt-3 text-xs">
        
      </p>
    </Panel>
  );
}

/**
 * The Demos of a period and what converting them added: the eligible Demos
 * (by their scheduled end), the Demos converted (by the enrollment), the
 * Demos' own earnings, the conversion incentives on top of them -- never the
 * Demos again -- and the period's total earnings. Every figure is the API's.
 */
export function DemoConversionCard({ counts, total, period }) {
  const figures = [
    { label: 'Eligible Demos', value: counts.demo, hint: 'By the Demo’s scheduled end' },
    { label: 'Converted Demos', value: counts.conversions ?? 0, hint: 'By the enrollment date' },
    { label: 'Demo earnings', value: formatInr(counts.demo_earned ?? 0), hint: 'The Demos’ own rate' },
    {
      label: 'Conversion incentives',
      value: formatInr(counts.conversion_earned ?? 0, { signed: Number(counts.conversion_earned) > 0 }),
      hint: 'Conversion rate − Demo earning',
    },
    { label: 'Total earnings', value: formatInr(total), hint: 'Every class type and adjustment' },
  ];
  return (
    <Panel icon={UserCheckIcon} title="Demo conversions" subtitle={`${period} · a converted Demo earns the conversion rate in all`}>
      <dl className="grid grid-cols-2 gap-x-4 gap-y-3 sm:grid-cols-3 xl:grid-cols-5">
        {figures.map((figure) => (
          <div key={figure.label} className="min-w-0">
            <dt className="text-muted-foreground text-xs">{figure.label}</dt>
            <dd className="text-lg font-semibold tabular-nums">{figure.value}</dd>
            <dd className="text-muted-foreground text-xs">{figure.hint}</dd>
          </div>
        ))}
      </dl>
    </Panel>
  );
}

/**
 * By month (each class by its scheduled end, a Demo conversion by its
 * enrollment, India time): the classes that count, the conversions and what
 * was earned -- every entry of the month, so the months add up to the ledger.
 */
export function MonthsCard({ months, onPick }) {
  return (
    <Panel
      icon={CalendarClockIcon}
      title="By month"
      subtitle="Classes count in the month their scheduled end falls in; a Demo conversion in the month the student enrolled (India time)."
    >
      {months.length ? (
        <div className="overflow-x-auto">
          <Table aria-label="Earnings by month">
            <TableHeader>
              <TableRow>
                <TableHead>Month</TableHead>
                <TableHead className="text-right">Diagnostic</TableHead>
                <TableHead className="text-right">Demo</TableHead>
                <TableHead className="text-right">Sessions</TableHead>
                <TableHead className="text-right">Session hours</TableHead>
                <TableHead className="text-right">Conversions</TableHead>
                <TableHead className="text-right">Earned</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {months.map((row) => (
                <TableRow key={row.month}>
                  <TableCell className="font-medium">
                    {onPick ? (
                      <button type="button" className="underline-offset-4 hover:underline" onClick={() => onPick(row.month)}>
                        {monthLabel(row.month)}
                      </button>
                    ) : (
                      monthLabel(row.month)
                    )}
                  </TableCell>
                  <TableCell className="text-right tabular-nums">{row.diagnostic}</TableCell>
                  <TableCell className="text-right tabular-nums">{row.demo}</TableCell>
                  <TableCell className="text-right tabular-nums">{row.sessions}</TableCell>
                  <TableCell className="text-right tabular-nums">{trimUnits(row.session_hours)} h</TableCell>
                  <TableCell className="text-right tabular-nums">
                    {row.conversions ?? 0}
                    {Number(row.conversions) > 0 ? (
                      <span className="text-muted-foreground block text-xs">{formatInr(row.conversion_earned, { signed: true })}</span>
                    ) : null}
                  </TableCell>
                  <TableCell className="text-right font-medium tabular-nums">{formatInr(row.earned)}</TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </div>
      ) : (
        <PanelEmpty icon={CalendarClockIcon} message="Nothing earned yet." />
      )}
    </Panel>
  );
}

/** Where to act on a class not counted yet, for a tutor: their Complete Session, or their booking's report. */
function notCountedAction(item) {
  if (item.reason === 'NOTES_DUE') return { to: '/sessions?tab=needs_action', label: 'Complete session' };
  if (item.reason === 'REPORT_DUE') {
    const type = item.class_type === 'DIAGNOSTIC' ? 'diagnostic' : 'demo';
    return { to: `/my-bookings/${type}/${item.source_id}`, label: 'Write report' };
  }
  return null;
}

/** The classes not counted yet that may still count, and why; a tutor gets a way to act on their own. */
export function NotCountedCard({ items, tutorView = false, students = true }) {
  return (
    <Panel
      icon={CalendarClockIcon}
      title={items.length ? `${items.length} ${items.length === 1 ? 'class is' : 'classes are'} not counted yet` : 'Not counted yet'}
      subtitle="Not Started, No-show / Not Conducted and staff-only attendance never count, and are not listed."
    >
      {items.length ? (
        <ul className="flex flex-col divide-y text-sm">
          {items.map((item, index) => {
            const reason = NOT_COUNTED_REASONS[item.reason] || { label: item.reason, hint: '' };
            const action = tutorView ? notCountedAction(item) : null;
            // A tutor reads no source for a Demo conversion (its sale is an administrator's): keyed by place instead.
            return (
              <li
                key={`${item.class_type}-${item.source_id ?? index}`}
                className="flex flex-wrap items-center justify-between gap-2 py-2"
              >
                <div className="min-w-0">
                  <p className="font-medium">
                    {classTypeLabel(item.class_type, { singular: true })}
                    {item.is_redemo ? ' (Re-Demo)' : ''}
                    {students ? ` · ${classSubject(item)}` : ''} · {dayLabel(item.class_start)},{' '}
                    {timeLabel(item.class_start)}
                  </p>
                  <p className="text-muted-foreground">
                    <span className="text-foreground font-medium">{reason.label}.</span> {reason.hint}
                  </p>
                </div>
                {action ? (
                  <Button asChild size="sm" variant="outline">
                    <Link to={action.to}>{action.label}</Link>
                  </Button>
                ) : null}
              </li>
            );
          })}
        </ul>
      ) : (
        <PanelEmpty icon={CalendarClockIcon} message="Every class taught is counted." />
      )}
    </Panel>
  );
}

const KIND_LABEL = { EARNING: 'Earning', REVERSAL: 'Reversal', ADJUSTMENT: 'Adjustment' };

/**
 * The ledger, newest first: every earning (with why it counts and its rate),
 * reversal and adjustment (with its reason). A Demo conversion is its own
 * line -- what it added over the Demo, signed -- and a Demo that converted is
 * marked so. `onReverse(entry)` offers the administrator's reversal of an
 * earning or adjustment not reversed yet.
 */
export function LedgerCard({ title = 'Earned classes', data, admin, students = true, classType, onClassType, onPage, onReverse, pending }) {
  const rows = data?.results || [];
  return (
    <Panel
      icon={ReceiptIndianRupeeIcon}
      title={title}
      subtitle="Each class counts once, at the rate in effect when it ended; a Demo conversion once, at the rate in effect when the student enrolled. Corrections are added, never edited."
      action={
        onClassType ? (
          <FilterSelect
            label="Class type"
            placeholder="All class types"
            value={classType}
            onChange={onClassType}
            options={CLASS_TYPES.map((type) => ({ value: type.value, label: type.label }))}
          />
        ) : null
      }
    >
      {rows.length ? (
        <div className="flex flex-col gap-3">
          <div className="overflow-x-auto">
            <Table aria-label={title} aria-busy={pending || undefined}>
              <TableHeader>
                <TableRow>
                  <TableHead>Class date</TableHead>
                  <TableHead>Type</TableHead>
                  {students ? <TableHead>Student / lead</TableHead> : null}
                  <TableHead className="text-right">Units</TableHead>
                  <TableHead className="text-right">Rate</TableHead>
                  {admin ? <TableHead>Rate source</TableHead> : null}
                  <TableHead className="text-right">Amount</TableHead>
                  <TableHead>Why it counts</TableHead>
                  {onReverse ? (
                    <TableHead>
                      <span className="sr-only">Actions</span>
                    </TableHead>
                  ) : null}
                </TableRow>
              </TableHeader>
              <TableBody className={pending ? 'opacity-60' : undefined}>
                {rows.map((entry) => (
                  <TableRow key={entry.id} className={entry.reversed ? 'text-muted-foreground' : undefined}>
                    <TableCell className="whitespace-nowrap">
                      {entry.class_end ? (
                        <>
                          <span>{dayLabel(entry.class_start)}</span>
                          <span className="text-muted-foreground block text-xs">{timeLabel(entry.class_start)}</span>
                        </>
                      ) : (
                        <span>{monthLabel(entry.month)}</span>
                      )}
                    </TableCell>
                    <TableCell className="whitespace-nowrap">
                      {entry.kind === 'EARNING' ? classTypeLabel(entry.class_type, { singular: true }) : KIND_LABEL[entry.kind]}
                      {entry.details?.is_redemo ? ' (Re-Demo)' : ''}
                      {entry.conversion && !entry.conversion.reversed ? (
                        <Badge variant="success" className="ml-2" title={`Converted: ${formatInr(entry.conversion.amount, { signed: true })}`}>
                          Converted
                        </Badge>
                      ) : null}
                      {entry.reversed ? (
                        <Badge variant="secondary" className="ml-2">
                          Reversed
                        </Badge>
                      ) : null}
                    </TableCell>
                    {students ? <TableCell>{entry.class_type ? classSubject(entry) : '—'}</TableCell> : null}
                    <TableCell className="text-right whitespace-nowrap tabular-nums">{unitsLabel(entry.units, entry.unit)}</TableCell>
                    <TableCell className="text-right whitespace-nowrap tabular-nums">
                      {entry.rate ? rateLabel(entry.rate, entry.unit) : '—'}
                    </TableCell>
                    {admin ? <TableCell>{entry.rate_source ? <RateSourceBadge source={entry.rate_source} /> : null}</TableCell> : null}
                    <TableCell
                      className={cn('text-right font-medium whitespace-nowrap tabular-nums', entry.reversed && 'line-through')}
                    >
                      {formatInr(entry.amount, { signed: entry.kind !== 'EARNING' || entry.class_type === CONVERSION })}
                    </TableCell>
                    <TableCell className="min-w-56 text-sm">
                      {whyItCounts(entry)}
                      {entry.reversal ? (
                        <span className="text-muted-foreground block text-xs">
                          Reversed {dayLabel(entry.reversal.created_at)}
                          {admin && entry.reversal.created_by ? ` by ${entry.reversal.created_by.name}` : ''}: {entry.reversal.reason}
                        </span>
                      ) : null}
                      {entry.kind !== 'EARNING' && admin && entry.created_by ? (
                        <span className="text-muted-foreground block text-xs">
                          {entry.created_by.name}, {stampLabel(entry.created_at)}
                        </span>
                      ) : null}
                    </TableCell>
                    {onReverse ? (
                      <TableCell className="text-right">
                        {entry.kind !== 'REVERSAL' && !entry.reversed ? (
                          <DropdownMenu>
                            <DropdownMenuTrigger asChild>
                              <Button variant="ghost" size="icon" aria-label={`Actions for this ${KIND_LABEL[entry.kind].toLowerCase()}`}>
                                <MoreVerticalIcon />
                              </Button>
                            </DropdownMenuTrigger>
                            <DropdownMenuContent align="end">
                              <DropdownMenuItem onSelect={() => onReverse(entry)}>
                                Reverse {KIND_LABEL[entry.kind].toLowerCase()}…
                              </DropdownMenuItem>
                            </DropdownMenuContent>
                          </DropdownMenu>
                        ) : null}
                      </TableCell>
                    ) : null}
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </div>
          {data.count > data.page_size ? (
            <Pagination page={data.page} pageSize={data.page_size} total={data.count} pending={pending} onPageChange={onPage} />
          ) : null}
        </div>
      ) : (
        <PanelEmpty icon={ReceiptIndianRupeeIcon} message="No earned classes in this period." />
      )}
    </Panel>
  );
}

/**
 * Every payment recorded for the tutor, newest first: a voided one struck
 * through with why it was voided. `onVoid(payment)` offers the administrator's
 * void of one still counting; `action` adds Record payment to the card.
 */
export function PaymentsCard({ payments, admin, onVoid, action }) {
  const live = payments.filter((payment) => !payment.voided);
  const total = live.reduce((sum, payment) => sum + Number(payment.amount), 0);
  return (
    <Panel
      icon={WalletIcon}
      title="Payment history"
      subtitle={
        admin
          ? 'Payments made outside Eduport Plus and recorded here. Nothing is transferred from here.'
          : 'Payments made to you and recorded by Admin.'
      }
      action={action}
    >
      {payments.length ? (
        <div className="overflow-x-auto">
          <Table aria-label="Payment history">
            <TableHeader>
              <TableRow>
                <TableHead>Payment date</TableHead>
                <TableHead className="text-right">Amount</TableHead>
                <TableHead>Method</TableHead>
                <TableHead>Reference</TableHead>
                <TableHead>Notes</TableHead>
                {admin ? <TableHead>Status</TableHead> : null}
                {admin ? <TableHead>Recorded by</TableHead> : null}
                {onVoid ? (
                  <TableHead>
                    <span className="sr-only">Actions</span>
                  </TableHead>
                ) : null}
              </TableRow>
            </TableHeader>
            <TableBody>
              {payments.map((payment) => (
                <TableRow key={payment.id} className={payment.voided ? 'text-muted-foreground' : undefined}>
                  <TableCell className="whitespace-nowrap">{dayLabel(payment.paid_on)}</TableCell>
                  <TableCell className={cn('text-right font-medium tabular-nums', payment.voided && 'line-through')}>
                    {formatInr(payment.amount)}
                  </TableCell>
                  <TableCell>{payment.method_label}</TableCell>
                  <TableCell className="font-mono text-xs">{payment.reference}</TableCell>
                  <TableCell className="min-w-48 text-sm">
                    {payment.notes || (payment.voided || payment.payment_request ? null : '—')}
                    {admin && payment.payment_request ? (
                      <span className="text-muted-foreground block text-xs">
                        For the {formatInr(payment.payment_request.amount)} {accountLabel(payment.payment_request.requested_by)} requested
                        {payment.payment_request.difference_reason ? `. Paid less: ${payment.payment_request.difference_reason}` : ''}
                      </span>
                    ) : null}
                    {payment.voided ? (
                      <span className="block text-xs">
                        {admin ? null : (
                          <Badge variant="secondary" className="mr-1">
                            Voided
                          </Badge>
                        )}
                        {admin && payment.voided_by ? `Voided by ${accountLabel(payment.voided_by)}, ${stampLabel(payment.voided_at)}: ` : ''}
                        {payment.void_reason}
                      </span>
                    ) : null}
                  </TableCell>
                  {admin ? (
                    <TableCell>
                      {payment.voided ? <Badge variant="secondary">Voided</Badge> : <Badge variant="success">Paid</Badge>}
                    </TableCell>
                  ) : null}
                  {admin ? (
                    <TableCell className="text-sm">
                      {accountLabel(payment.recorded_by)}
                      <span className="text-muted-foreground block text-xs">{stampLabel(payment.recorded_at)}</span>
                    </TableCell>
                  ) : null}
                  {onVoid ? (
                    <TableCell className="text-right">
                      {payment.voided ? null : (
                        <DropdownMenu>
                          <DropdownMenuTrigger asChild>
                            <Button variant="ghost" size="icon" aria-label={`Actions for the payment of ${dayLabel(payment.paid_on)}`}>
                              <MoreVerticalIcon />
                            </Button>
                          </DropdownMenuTrigger>
                          <DropdownMenuContent align="end">
                            <DropdownMenuItem onSelect={() => onVoid(payment)}>Void payment…</DropdownMenuItem>
                          </DropdownMenuContent>
                        </DropdownMenu>
                      )}
                    </TableCell>
                  ) : null}
                </TableRow>
              ))}
            </TableBody>
            <TableFooter>
              <TableRow>
                <TableCell>Total paid</TableCell>
                <TableCell className="text-right tabular-nums">{formatInr(total)}</TableCell>
                <TableCell colSpan={(admin ? 5 : 3) + (onVoid ? 1 : 0)} className="text-muted-foreground text-xs font-normal">
                  Voided payments are not counted.
                </TableCell>
              </TableRow>
            </TableFooter>
          </Table>
        </div>
      ) : (
        <PanelEmpty
          icon={WalletIcon}
          message="No payments recorded yet."
          hint={admin ? 'Record a payment once it has been made outside Eduport Plus.' : 'Payments appear here when Admin records them.'}
        />
      )}
    </Panel>
  );
}
