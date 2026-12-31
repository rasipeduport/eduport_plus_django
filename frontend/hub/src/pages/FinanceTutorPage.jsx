import { useEffect, useState } from 'react';
import { Link, useParams } from 'react-router-dom';
import { ArrowLeftIcon, ChevronDownIcon, HandCoinsIcon, HourglassIcon, InboxIcon, ListChecksIcon, WalletIcon } from 'lucide-react';

import api from '@/lib/api';
import { PERMISSIONS, can } from '@/lib/access';
import { EARNINGS_API, dayLabel, earningsError, formatInr, stampLabel } from '@/lib/earnings';
import { accountLabel, financeAction, isOpenRequest, leftAfter } from '@/lib/tutor-payments';
import { useLiveRefresh } from '@/hooks/use-live-refresh';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Card } from '@/components/ui/card';
import { Skeleton } from '@/components/ui/skeleton';
import { Panel, PanelEmpty, ToneIcon } from '@/components/dashboard/dashboard-primitives';
import { Tile } from '@/components/dashboard/kpi-cards';
import { Page, PageHeader } from '@/components/page/page';
import { RefreshButton } from '@/components/page/refresh-button';
import { ResponsiveList } from '@/components/page/responsive-list';
import { AccessDeniedState, ErrorState, Notice } from '@/components/page/states';
import { BankDetailsCard } from '@/components/earnings/bank-details';
import { BreakdownCard, LedgerCard } from '@/components/earnings/parts';
import { PaymentRequestFlow } from '@/components/earnings/payment-request-dialogs';
import { RequestStatusBadge } from '@/components/earnings/payment-requests';
import { PeriodFilter } from '@/components/earnings/period-filter';
import { cn } from '@/lib/utils';

/** The payment asked for the tutor now -- how much, by whom, when, and what they are still owed after it. */
function OpenRequest({ asked, outstanding, user, onOpen }) {
  const action = financeAction(asked, user);
  return (
    <section
      aria-label="Open payment request"
      className="border-warning/40 bg-warning/5 flex flex-wrap items-center gap-4 rounded-xl border p-4 text-sm"
    >
      <ToneIcon icon={InboxIcon} tone="warning" />
      <div className="min-w-0 flex-1 basis-64">
        <p className="flex flex-wrap items-center gap-2">
          <strong className="text-xl tabular-nums">{formatInr(asked.amount)} to pay</strong>
          <RequestStatusBadge status={asked.status} finance />
        </p>
        <p className="text-muted-foreground mt-0.5">
          Requested {stampLabel(asked.requested_at)} by {accountLabel(asked.requested_by)}.{' '}
          {formatInr(leftAfter(outstanding, asked.amount))} is still owed after it.
        </p>
        {asked.reviewed_by ? <p className="text-muted-foreground">Being reviewed by {accountLabel(asked.reviewed_by)}.</p> : null}
        {asked.notes ? <p className="mt-1 break-words">“{asked.notes}”</p> : null}
      </div>
      <Button variant={action === 'View' ? 'outline' : 'default'} onClick={() => onOpen(asked.id)}>
        {action === 'Continue' ? 'Continue review' : `${action} request`}
      </Button>
    </section>
  );
}

/** What was paid to the tutor -- for a request, or recorded without one -- and the requests cancelled, as one list, newest first. */
function historyOf({ payments, payment_requests: requests }) {
  const closed = requests.filter((asked) => !isOpenRequest(asked));
  const rows = [
    ...closed.map((asked) => ({ id: asked.id, asked, payment: asked.payment })),
    ...payments.filter((payment) => !payment.payment_request).map((payment) => ({ id: payment.id, asked: null, payment })),
  ].map((row) => ({
    ...row,
    status: row.payment?.voided ? 'VOIDED' : row.payment ? 'PAID' : 'CANCELLED',
    by: row.payment ? row.payment.recorded_by : row.asked.cancelled_by,
    at: row.payment ? row.payment.recorded_at : row.asked.cancelled_at,
    note: row.payment?.voided
      ? `By ${accountLabel(row.payment.voided_by)}, ${stampLabel(row.payment.voided_at)}: ${row.payment.void_reason}`
      : row.payment
        ? row.asked?.difference_reason && `Paid less: ${row.asked.difference_reason}`
        : row.asked.cancel_reason,
  }));
  return rows.sort((a, b) => new Date(b.at) - new Date(a.at));
}

/** The tutor's payment history: what was asked, what was paid, how, and who recorded it. */
function PaymentHistory({ rows, pending, onOpen }) {
  const asked = (row) =>
    row.asked ? (
      <>
        <span className="tabular-nums">{formatInr(row.asked.amount)}</span>
        <span className="text-muted-foreground block text-xs">{stampLabel(row.asked.requested_at)}</span>
      </>
    ) : (
      <span className="text-muted-foreground">No request</span>
    );
  const paid = (row) =>
    row.payment ? (
      <>
        <span className={cn('font-semibold tabular-nums', row.payment.voided && 'text-muted-foreground line-through')}>
          {formatInr(row.payment.amount)}
        </span>
        <span className="text-muted-foreground block text-xs">
          {dayLabel(row.payment.paid_on)} · {row.payment.method_label} · <span className="font-mono break-all">{row.payment.reference}</span>
        </span>
        {row.payment.notes ? <span className="text-muted-foreground block text-xs break-words">{row.payment.notes}</span> : null}
      </>
    ) : (
      <span className="text-muted-foreground">Not paid</span>
    );
  const status = (row) => (
    <>
      {row.status === 'VOIDED' ? <Badge variant="secondary">Voided</Badge> : <RequestStatusBadge status={row.status} finance />}
      {row.note ? <span className="text-muted-foreground mt-1 block text-xs break-words">{row.note}</span> : null}
    </>
  );
  const by = (row) => (
    <>
      {accountLabel(row.by)}
      <span className="text-muted-foreground block text-xs">{stampLabel(row.at)}</span>
    </>
  );
  const view = (row) =>
    row.asked ? (
      <Button
        size="sm"
        variant="outline"
        onClick={() => onOpen(row.asked.id)}
        aria-label={`View the request of ${formatInr(row.asked.amount)}, ${stampLabel(row.asked.requested_at)}`}
      >
        View
      </Button>
    ) : null;
  const wrap = 'whitespace-normal';
  return (
    <ResponsiveList
      label="Payment history"
      rows={rows}
      pending={pending}
      minTableWidth={680}
      columns={[
        { key: 'asked', header: 'Requested', cell: asked, className: wrap },
        { key: 'paid', header: 'Paid', cell: paid, className: wrap },
        { key: 'status', header: 'Status', cell: status, className: wrap },
        { key: 'by', header: 'By', cell: by, className: wrap },
        { key: 'view', header: { srOnly: 'Open' }, cell: view, className: 'text-right' },
      ]}
      renderCard={(row) => (
        <div className="flex h-full flex-col gap-3 rounded-lg border p-3 text-sm">
          <div className="flex items-start justify-between gap-3">
            <div className="min-w-0">{paid(row)}</div>
            <div className="shrink-0 text-right">{status(row)}</div>
          </div>
          <div className="mt-auto flex items-end justify-between gap-3">
            <div className="text-muted-foreground min-w-0 text-xs">
              {row.asked ? (
                <p>
                  {formatInr(row.asked.amount)} requested {stampLabel(row.asked.requested_at)}
                </p>
              ) : null}
              <p>
                {row.status === 'CANCELLED' ? 'Cancelled' : 'Recorded'} by {accountLabel(row.by)}, {stampLabel(row.at)}
              </p>
            </div>
            {view(row)}
          </div>
        </div>
      )}
    />
  );
}

/** How the tutor's earnings add up -- by class type, and class by class, all time or in a month -- read only once opened. */
function HowEarned({ tutorId, classes }) {
  const [open, setOpen] = useState(false);
  const [month, setMonth] = useState('');
  const [classType, setClassType] = useState('');
  const [page, setPage] = useState(1);
  const [data, setData] = useState(null);
  const [failure, setFailure] = useState(null);
  const [pending, setPending] = useState(false);
  const [readKey, setReadKey] = useState(0);

  useEffect(() => {
    if (!open) return undefined;
    let active = true;
    const period = month ? { month } : {};
    setPending(true);
    Promise.all([
      api.get(`${EARNINGS_API}/tutors/${tutorId}/`, { params: period }),
      api.get(`${EARNINGS_API}/tutors/${tutorId}/entries/`, {
        params: { ...period, page, ...(classType ? { class_type: classType } : {}) },
      }),
    ])
      .then(([detail, ledger]) => {
        if (!active) return;
        // Kept together with the month they are of, so a total is never read under another month's name.
        setData({ detail: detail.data, entries: ledger.data, month });
        setFailure(null);
      })
      .catch((err) => {
        if (active) setFailure(earningsError(err, 'Could not load how it was earned.'));
      })
      .finally(() => {
        if (active) setPending(false);
      });
    return () => {
      active = false;
    };
  }, [open, tutorId, month, classType, page, readKey]);

  return (
    <Card className="gap-0 py-0">
      <button
        type="button"
        aria-expanded={open}
        aria-controls="how-earned"
        onClick={() => setOpen((value) => !value)}
        className="focus-visible:ring-ring/50 flex w-full items-center gap-3 rounded-xl px-4 py-3 text-left outline-none focus-visible:ring-[3px]"
      >
        <span className="bg-muted text-muted-foreground flex size-7 shrink-0 items-center justify-center rounded-md">
          <ListChecksIcon className="size-4" aria-hidden="true" />
        </span>
        <span className="min-w-0 flex-1">
          <span className="block text-sm font-semibold">How it was earned</span>
          <span className="text-muted-foreground block text-xs">
            {classes} {classes === 1 ? 'class' : 'classes'}, by type and one by one
          </span>
        </span>
        <ChevronDownIcon className={cn('text-muted-foreground size-4 shrink-0 transition-transform', open && 'rotate-180')} aria-hidden="true" />
      </button>
      {open ? (
        <div id="how-earned" className="flex flex-col gap-4 border-t p-4">
          {failure ? <ErrorState message={failure.message} onRetry={() => setReadKey((key) => key + 1)} pending={pending} /> : null}
          {!data && !failure ? <Skeleton className="h-64 w-full rounded-lg" /> : null}
          {data ? (
            <>
              <PeriodFilter
                months={data.detail.months}
                value={month}
                onChange={(value) => {
                  setMonth(value);
                  setPage(1);
                }}
              />
              <BreakdownCard
                breakdown={data.detail.breakdown}
                adjustments={data.detail.adjustments}
                total={data.detail.summary.earned}
                period={data.month}
                admin
              />
              <LedgerCard
                data={data.entries}
                admin
                students={false}
                classType={classType}
                onClassType={(value) => {
                  setClassType(value);
                  setPage(1);
                }}
                onPage={setPage}
                pending={pending}
              />
            </>
          ) : null}
        </div>
      ) : null}
    </Card>
  );
}

/**
 * One tutor as Finance reads them: the payment asked for now, what they
 * earned, were paid and are still owed (all time), where to pay them, and what
 * was paid before. How it was earned opens on request. Read again when the
 * reader comes back to the tab. An administrator's page, with the rates and
 * the corrections, is TutorEarningsDetailPage.
 */
export default function FinanceTutorPage({ user }) {
  const { tutorId } = useParams();
  const [data, setData] = useState(null);
  const [failure, setFailure] = useState(null);
  const [pending, setPending] = useState(false);
  const [reloadKey, setReloadKey] = useState(0);
  const [requestId, setRequestId] = useState(null);
  const [notice, setNotice] = useState('');
  const reload = (message) => {
    if (message) setNotice(message);
    setReloadKey((key) => key + 1);
  };
  useLiveRefresh(() => reload(), { enabled: failure?.status !== 403 });

  useEffect(() => {
    let active = true;
    setPending(true);
    api
      .get(`${EARNINGS_API}/tutors/${tutorId}/`, { params: {} })
      .then((response) => {
        if (!active) return;
        setData(response.data);
        setFailure(null);
      })
      .catch((err) => {
        if (active) setFailure(earningsError(err, "Could not load the tutor's earnings."));
      })
      .finally(() => {
        if (active) setPending(false);
      });
    return () => {
      active = false;
    };
  }, [tutorId, reloadKey]);

  let content;
  if (failure?.status === 403) {
    content = <AccessDeniedState title="You don't have access to Tutor Earnings." message={failure.message} />;
  } else if (failure?.status === 404) {
    content = <AccessDeniedState title="No such tutor." message="This account is not a tutor and has no earnings." />;
  } else if (failure && !data) {
    content = <ErrorState message={failure.message} onRetry={() => reload()} pending={pending} />;
  } else if (!data) {
    content = (
      <div className="flex flex-col gap-4" aria-busy="true">
        <Skeleton className="h-24 rounded-xl" />
        <Skeleton className="h-72 rounded-xl" />
      </div>
    );
  } else {
    const { summary, tutor } = data;
    const owed = Number(summary.outstanding);
    const asked = data.payment_requests.find(isOpenRequest);
    const history = historyOf(data);
    content = (
      <>
        {failure ? <ErrorState message={failure.message} onRetry={() => reload()} pending={pending} /> : null}
        {asked ? <OpenRequest asked={asked} outstanding={summary.outstanding} user={user} onOpen={setRequestId} /> : null}

        <div className="grid grid-cols-1 gap-4 sm:grid-cols-3">
          <Tile icon={WalletIcon} tone="info" label="Earned" value={formatInr(summary.earned_all_time)} />
          <Tile
            icon={HandCoinsIcon}
            tone="success"
            label="Paid"
            value={formatInr(summary.paid_all_time)}
            hint={summary.last_paid_on ? `Last on ${dayLabel(summary.last_paid_on)}` : 'Nothing paid yet'}
          />
          <Tile
            icon={HourglassIcon}
            tone={owed < 0 ? 'destructive' : 'warning'}
            label={owed < 0 ? 'Overpaid' : 'Still owed'}
            value={formatInr(Math.abs(owed))}
            hint={asked ? `Includes the ${formatInr(asked.amount)} requested` : 'No request now'}
          />
        </div>

        <div className="grid items-start gap-4 xl:grid-cols-3">
          <div className="min-w-0 xl:col-span-2">
            <Panel icon={HandCoinsIcon} title="Payment history">
              {history.length ? (
                <PaymentHistory rows={history} pending={pending} onOpen={setRequestId} />
              ) : (
                <PanelEmpty icon={HandCoinsIcon} message="Nothing paid to this tutor yet." />
              )}
            </Panel>
          </div>
          {can(user, PERMISSIONS.manageTutorBankDetails) ? (
            <BankDetailsCard tutor={tutor} refreshKey={reloadKey} onSaved={() => reload(`Bank details of ${tutor.name} saved.`)} />
          ) : null}
        </div>

        <HowEarned key={tutorId} tutorId={tutorId} classes={summary.classes} />
      </>
    );
  }

  return (
    <Page className="gap-4">
      <Button variant="ghost" size="sm" className="self-start" asChild>
        <Link to="/tutor-earnings">
          <ArrowLeftIcon />
          All tutors
        </Link>
      </Button>
      <PageHeader
        title={data ? data.tutor.name : 'Tutor'}
        description={
          data ? (
            <span className="flex flex-wrap items-center gap-2">
              {[data.tutor.tutor_code && `Tutor ID ${data.tutor.tutor_code}`, data.tutor.email].filter(Boolean).join(' · ')}
              {data.tutor.active ? null : <Badge variant="secondary">Inactive</Badge>}
            </span>
          ) : null
        }
        actions={<RefreshButton onClick={() => reload()} pending={pending} />}
      />
      {notice ? <Notice onDismiss={() => setNotice('')}>{notice}</Notice> : null}
      {content}
      <PaymentRequestFlow requestId={requestId} user={user} onClose={() => setRequestId(null)} onChanged={reload} />
    </Page>
  );
}
