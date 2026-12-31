import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { ArrowLeftRightIcon, CheckIcon, EyeIcon, HistoryIcon, InboxIcon, LandmarkIcon, SendIcon, Undo2Icon, XIcon } from 'lucide-react';

import api from '@/lib/api';
import { PERMISSIONS, can } from '@/lib/access';
import { PAYMENT_METHODS, dayLabel, earningsError, formatInr, stampLabel } from '@/lib/earnings';
import {
  BANK_FIELDS,
  FINANCE_REQUEST_FILTERS,
  PAYMENT_REQUESTS_API,
  REQUEST_FILTERS,
  REQUEST_STATUSES,
  accountLabel,
  financeAction,
  isOpenRequest,
  leftAfter,
} from '@/lib/tutor-payments';
import { roleLabel } from '@/lib/team';
import { useLiveRefresh } from '@/hooks/use-live-refresh';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Skeleton } from '@/components/ui/skeleton';
import { Panel, PanelEmpty } from '@/components/dashboard/dashboard-primitives';
import { FilterSelect } from '@/components/page/list-toolbar';
import { Pagination } from '@/components/page/pagination';
import { ResponsiveList } from '@/components/page/responsive-list';
import { ErrorState } from '@/components/page/states';
import { cn } from '@/lib/utils';

/**
 * The requests to pay tutors, as the Tutor Earnings pages and the Finance
 * dashboard list them. A request is never shown as a payment: what was asked
 * is one column, and what was actually paid -- once recorded -- another.
 */

/** Where a request stands; `finance` words it as Finance reads it, a request nobody has started being New. */
export function RequestStatusBadge({ status, finance = false }) {
  const known = REQUEST_STATUSES.find((item) => item.value === status);
  return <Badge variant={known?.variant || 'outline'}>{(finance && known?.financeLabel) || known?.label || status}</Badge>;
}

/** What was actually paid for `asked`: nothing until it is recorded, and nothing again once that is voided. */
function PaidFor({ asked }) {
  const { payment } = asked;
  if (!payment) return <span className="text-muted-foreground">{isOpenRequest(asked) ? 'Not paid yet' : 'Not paid'}</span>;
  return (
    <>
      <span className={payment.voided ? 'text-muted-foreground line-through' : 'font-medium'}>{formatInr(payment.amount)}</span>
      {payment.voided ? (
        <Badge variant="secondary" className="ml-2">
          Voided
        </Badge>
      ) : null}
      <span className="text-muted-foreground block text-xs">
        {dayLabel(payment.paid_on)} · <span className="font-mono break-all">{payment.reference}</span>
      </span>
    </>
  );
}

/** Who has `asked` now, or closed it, and when. */
function HandledBy({ asked }) {
  const [by, at] = asked.payment
    ? [asked.payment.recorded_by, asked.payment.recorded_at]
    : asked.cancelled_by
      ? [asked.cancelled_by, asked.cancelled_at]
      : [asked.reviewed_by, asked.reviewed_at];
  if (!by) return <span className="text-muted-foreground">Nobody yet</span>;
  return (
    <>
      {accountLabel(by)}
      <span className="text-muted-foreground block text-xs">{stampLabel(at)}</span>
    </>
  );
}

const openLabel = (asked, canProcess) => (canProcess && isOpenRequest(asked) ? 'Review' : 'View');

/**
 * Requests, one row each: `onOpen(asked)` opens one. `withTutor` names the
 * tutor, where the page is not one tutor's own; `canProcess` offers Review.
 */
export function RequestsList({ rows, withTutor = false, canProcess, onOpen, pending }) {
  const openButton = (asked) => (
    <Button
      size="sm"
      variant={canProcess && isOpenRequest(asked) ? 'default' : 'outline'}
      onClick={() => onOpen(asked)}
      aria-label={`${openLabel(asked, canProcess)} the request of ${formatInr(asked.amount)} for ${asked.tutor.name}`}
    >
      {openLabel(asked, canProcess)}
    </Button>
  );
  const tutorLink = (asked) => (
    <Link to={`/tutor-earnings/${asked.tutor.id}`} className="font-medium underline-offset-4 hover:underline">
      {asked.tutor.name}
    </Link>
  );
  const columns = [
    withTutor
      ? {
          key: 'tutor',
          header: 'Tutor',
          cell: (asked) => (
            <>
              {tutorLink(asked)}
              <span className="text-muted-foreground block text-xs">{asked.tutor.tutor_code}</span>
            </>
          ),
        }
      : null,
    {
      key: 'amount',
      header: 'Requested',
      cell: (asked) => formatInr(asked.amount),
      className: 'text-right font-medium tabular-nums',
      headerClassName: 'text-right',
    },
    { key: 'status', header: 'Status', cell: (asked) => <RequestStatusBadge status={asked.status} /> },
    {
      key: 'requested',
      header: 'Requested by',
      cell: (asked) => (
        <>
          {accountLabel(asked.requested_by)}
          <span className="text-muted-foreground block text-xs">{stampLabel(asked.requested_at)}</span>
        </>
      ),
    },
    { key: 'handled', header: 'Handled by', cell: (asked) => <HandledBy asked={asked} /> },
    { key: 'paid', header: 'Actually paid', cell: (asked) => <PaidFor asked={asked} /> },
    { key: 'open', header: { srOnly: 'Open' }, cell: openButton, className: 'text-right' },
  ].filter(Boolean);

  return (
    <ResponsiveList
      label="Payment requests"
      columns={columns}
      rows={rows}
      pending={pending}
      minTableWidth={withTutor ? 900 : 780}
      renderCard={(asked) => (
        <div className="bg-card flex flex-col gap-2 rounded-xl border p-4 text-sm">
          <div className="flex items-start justify-between gap-2">
            <div className="min-w-0">
              {withTutor ? <p className="truncate">{tutorLink(asked)}</p> : null}
              <p className="text-base font-semibold tabular-nums">{formatInr(asked.amount)}</p>
            </div>
            <RequestStatusBadge status={asked.status} />
          </div>
          <p className="text-muted-foreground text-xs">
            Requested by {accountLabel(asked.requested_by)}, {stampLabel(asked.requested_at)}
          </p>
          <div>
            <span className="text-muted-foreground text-xs">Actually paid: </span>
            <PaidFor asked={asked} />
          </div>
          <div className="flex justify-end">{openButton(asked)}</div>
        </div>
      )}
    />
  );
}

/**
 * Requests as Finance reads them, one row each: how much was asked, when and
 * by whom, whether it is new, and either what the tutor is still owed after it
 * (`withBalance`: rows served with `outstanding`) or what was paid for it.
 * `onOpen(asked)` opens one.
 */
export function FinanceRequestsList({ rows, user, withBalance = false, onOpen, pending }) {
  const openButton = (asked) => {
    const action = financeAction(asked, user);
    return (
      <Button
        size="sm"
        variant={action === 'View' ? 'outline' : 'default'}
        onClick={() => onOpen(asked)}
        aria-label={`${action} the request of ${formatInr(asked.amount)} for ${asked.tutor.name}`}
      >
        {action}
      </Button>
    );
  };
  const tutor = (asked) => (
    <>
      <Link to={`/tutor-earnings/${asked.tutor.id}`} className="font-medium underline-offset-4 hover:underline">
        {asked.tutor.name}
      </Link>
      <span className="text-muted-foreground block text-xs">{asked.tutor.tutor_code}</span>
    </>
  );
  const status = (asked) => (
    <>
      <RequestStatusBadge status={asked.status} finance />
      {asked.status === 'PENDING_FINANCE' ? null : (
        <span className="text-muted-foreground mt-1 block text-xs">
          <HandledBy asked={asked} />
        </span>
      )}
    </>
  );
  const balance = (asked) => (
    <>
      <span className="tabular-nums">{formatInr(leftAfter(asked.outstanding, asked.amount))}</span>
      <span className="text-muted-foreground block text-xs">of {formatInr(asked.outstanding)} owed now</span>
    </>
  );
  const columns = [
    { key: 'tutor', header: 'Tutor', cell: tutor },
    {
      key: 'amount',
      header: 'Requested',
      cell: (asked) => formatInr(asked.amount),
      className: 'text-right text-base font-semibold tabular-nums',
      headerClassName: 'text-right',
    },
    {
      key: 'when',
      header: 'When',
      cell: (asked) => (
        <>
          {stampLabel(asked.requested_at)}
          <span className="text-muted-foreground block text-xs">by {accountLabel(asked.requested_by)}</span>
        </>
      ),
    },
    withBalance
      ? { key: 'left', header: 'Left after this', cell: balance }
      : { key: 'paid', header: 'Paid', cell: (asked) => <PaidFor asked={asked} /> },
    { key: 'status', header: 'Status', cell: status },
    { key: 'open', header: { srOnly: 'Open' }, cell: openButton, className: 'text-right' },
  ];

  return (
    <ResponsiveList
      label="Payment requests"
      columns={columns}
      rows={rows}
      pending={pending}
      minTableWidth={820}
      renderCard={(asked) => (
        <div className="bg-card flex h-full flex-col gap-3 rounded-xl border p-4 text-sm">
          <div className="flex items-start justify-between gap-2">
            <div className="min-w-0">{tutor(asked)}</div>
            <div className="shrink-0 text-right">{status(asked)}</div>
          </div>
          <div>
            <p className="text-xl font-semibold tabular-nums">{formatInr(asked.amount)}</p>
            <p className="text-muted-foreground text-xs">
              Requested {stampLabel(asked.requested_at)} by {accountLabel(asked.requested_by)}
            </p>
          </div>
          <div className="mt-auto flex items-end justify-between gap-3">
            <div className="min-w-0">
              <p className="text-muted-foreground text-xs">{withBalance ? 'Left after this' : 'Paid'}</p>
              {withBalance ? balance(asked) : <PaidFor asked={asked} />}
            </div>
            {openButton(asked)}
          </div>
        </div>
      )}
    />
  );
}

/**
 * Every tutor's payment requests (GET /api/earnings/payment-requests/), those
 * waiting for payment first: `status` is the filter in effect, '' for all, and
 * `onStatus` changes it. `finance` lists them as Finance reads them. Read again
 * whenever `refreshKey` changes, and when the reader comes back to the tab.
 */
export function RequestsPanel({ user, status, onStatus, onOpen, refreshKey, finance = false }) {
  const [page, setPage] = useState(1);
  const [data, setData] = useState(null);
  const [failure, setFailure] = useState(null);
  const [pending, setPending] = useState(false);
  const [readKey, setReadKey] = useState(0);
  const again = () => setReadKey((key) => key + 1);
  useLiveRefresh(again);

  useEffect(() => {
    let active = true;
    setPending(true);
    api
      .get(`${PAYMENT_REQUESTS_API}/`, { params: { ...(status ? { status } : {}), page, page_size: 10 } })
      .then((response) => {
        if (!active) return;
        setData(response.data);
        setFailure(null);
      })
      .catch((err) => {
        if (active) setFailure(earningsError(err, 'Could not load the payment requests.'));
      })
      .finally(() => {
        if (active) setPending(false);
      });
    return () => {
      active = false;
    };
  }, [status, page, refreshKey, readKey]);

  const waiting = data ? data.totals.PENDING_FINANCE.count + data.totals.UNDER_REVIEW.count : 0;
  const list = { rows: data?.results, onOpen, pending };
  return (
    <Panel
      icon={InboxIcon}
      title={waiting ? `Payment requests · ${waiting} waiting` : 'Payment requests'}
      subtitle={
        finance ? 'Every payment Admin asked for, and what was paid.' : 'Asked of Finance. No balance changes until a payment is recorded.'
      }
      action={
        <FilterSelect
          label="Request status"
          placeholder="All requests"
          value={status}
          onChange={(value) => {
            onStatus(value);
            setPage(1);
          }}
          options={finance ? FINANCE_REQUEST_FILTERS : REQUEST_FILTERS}
        />
      }
    >
      {failure ? <ErrorState message={failure.message} onRetry={again} pending={pending} className="mb-3" /> : null}
      {!data && !failure ? <Skeleton className="h-24 w-full rounded-lg" /> : null}
      {data && data.results.length === 0 ? (
        <PanelEmpty
          icon={InboxIcon}
          message={
            status !== 'open' ? 'No payment requests here.' : finance ? 'Nothing to pay now.' : 'No payment is waiting on Finance.'
          }
        />
      ) : null}
      {data?.results.length ? (
        <div className="flex flex-col gap-3">
          {finance ? (
            <FinanceRequestsList {...list} user={user} />
          ) : (
            <RequestsList {...list} withTutor canProcess={can(user, PERMISSIONS.processTutorPayments)} />
          )}
          {data.count > data.page_size ? (
            <Pagination page={data.page} pageSize={data.page_size} total={data.count} pending={pending} onPageChange={setPage} />
          ) : null}
        </div>
      ) : null}
    </Panel>
  );
}

const methodLabel = (method) => PAYMENT_METHODS.find((item) => item.value === method)?.label || method;

// Each kind of step's mark and name on the timeline.
const STEPS = {
  REQUESTED: { icon: SendIcon, tone: 'bg-primary/10 text-primary', title: 'Sent to Finance' },
  REVIEW_STARTED: { icon: EyeIcon, tone: 'bg-info/10 text-info', title: 'Review started' },
  REVIEW_TAKEN_OVER: { icon: ArrowLeftRightIcon, tone: 'bg-warning/10 text-warning', title: 'Review taken over' },
  BANK_DETAILS_CHANGED: { icon: LandmarkIcon, tone: 'bg-muted text-muted-foreground', title: 'Bank details changed' },
  PAID: { icon: CheckIcon, tone: 'bg-success/10 text-success', title: 'Payment recorded' },
  CANCELLED: { icon: XIcon, tone: 'bg-destructive/10 text-destructive', title: 'Request cancelled' },
  PAYMENT_VOIDED: { icon: Undo2Icon, tone: 'bg-destructive/10 text-destructive', title: 'Payment voided' },
};

/** The bank fields `changes` touched, as [label, value]: each before and after, or only the value when there were none before. */
function bankRows(changes) {
  const touched = BANK_FIELDS.filter((field) => changes?.[field.name]);
  const added = touched.every((field) => !changes[field.name].old);
  return touched.map((field) => {
    const { old, new: now } = changes[field.name];
    const mono = field.code ? 'font-mono text-xs' : undefined;
    if (added) return [field.label, <span className={mono}>{now}</span>];
    return [
      field.label,
      <>
        <span className={cn('text-muted-foreground', old && 'line-through', old && mono)}>{old || 'Not given'}</span>{' '}
        <span aria-hidden="true">→</span>
        <span className="sr-only">changed to</span> <span className={now ? mono : undefined}>{now || 'Removed'}</span>
      </>,
    ];
  });
}

/** What one step of a request's history did: its title and, as [label, value], what it kept. */
function stepWords({ kind, details = {} }) {
  const title = STEPS[kind]?.title || kind;
  switch (kind) {
    case 'REQUESTED':
      return [title, [['Requested amount', formatInr(details.amount)], ['Outstanding then', formatInr(details.outstanding)], ['Notes', details.notes]]];
    case 'REVIEW_TAKEN_OVER':
      return [title, [['Taken over from', accountLabel(details.from_reviewer)]]];
    case 'PAID':
      return [title, [
        ['Actually paid', formatInr(details.amount)],
        ['Payment date', dayLabel(details.paid_on)],
        ['Method', methodLabel(details.method)],
        ['UTR / reference', <span className="font-mono text-xs break-all">{details.reference}</span>],
        ['Why less was paid', details.difference_reason],
      ]];
    case 'BANK_DETAILS_CHANGED': {
      const added = Object.values(details.changes || {}).every((change) => !change.old);
      return [added ? 'Bank details added' : title, bankRows(details.changes)];
    }
    case 'CANCELLED':
      return [title, [['Reason', details.reason]]];
    case 'PAYMENT_VOIDED':
      return [title, [['Amount', formatInr(details.amount)], ['Reason', details.reason]]];
    default:
      return [title, []];
  }
}

/** Everything done for a request, oldest first: what, by whom, in which role, and when. */
export function RequestTimeline({ steps }) {
  return (
    <ol aria-label="Request history">
      {steps.map((step) => {
        const { icon: Icon, tone } = STEPS[step.kind] || { icon: HistoryIcon, tone: 'bg-muted text-muted-foreground' };
        const [title, rows] = stepWords(step);
        const kept = rows.filter(([, value]) => value);
        return (
          <li key={`${step.kind}-${step.at}`} className="group flex gap-3">
            <span className="flex flex-col items-center" aria-hidden="true">
              <span className={cn('flex size-8 shrink-0 items-center justify-center rounded-full', tone)}>
                <Icon className="size-4" />
              </span>
              <span className="bg-border my-1 w-px flex-1 group-last:hidden" />
            </span>
            <div className="min-w-0 flex-1 pb-5 group-last:pb-0">
              <p className="text-sm font-medium">{title}</p>
              <p className="text-muted-foreground text-xs break-words">
                {accountLabel(step.by)}
                {step.by?.role ? ` · ${roleLabel(step.by.role)}` : ''} · {stampLabel(step.at)}
              </p>
              {kept.length ? (
                <dl className="bg-muted/50 mt-2 grid grid-cols-[minmax(0,8.5rem)_minmax(0,1fr)] gap-x-3 gap-y-1.5 rounded-lg px-3 py-2 text-sm">
                  {kept.map(([label, value]) => (
                    <div key={label} className="contents">
                      <dt className="text-muted-foreground">{label}</dt>
                      <dd className="break-words tabular-nums">{value}</dd>
                    </div>
                  ))}
                </dl>
              ) : null}
            </div>
          </li>
        );
      })}
    </ol>
  );
}
