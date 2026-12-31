import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { HandCoinsIcon, HourglassIcon, InboxIcon } from 'lucide-react';

import api from '@/lib/api';
import { dayLabel, earningsError, formatInr } from '@/lib/earnings';
import { FINANCE_DASHBOARD_API, accountLabel } from '@/lib/tutor-payments';
import { useLiveRefresh } from '@/hooks/use-live-refresh';
import { Button } from '@/components/ui/button';
import { Skeleton } from '@/components/ui/skeleton';
import { DashboardHeader } from '@/components/dashboard/dashboard-header';
import { Panel, PanelEmpty } from '@/components/dashboard/dashboard-primitives';
import { Tile } from '@/components/dashboard/kpi-cards';
import { Page } from '@/components/page/page';
import { RefreshButton } from '@/components/page/refresh-button';
import { AccessDeniedState, ErrorState, Notice } from '@/components/page/states';
import { PaymentRequestFlow } from '@/components/earnings/payment-request-dialogs';
import { FinanceRequestsList } from '@/components/earnings/payment-requests';

const plural = (count, one, many = `${one}s`) => `${count} ${count === 1 ? one : many}`;
const TILES = 'grid grid-cols-1 gap-4 md:grid-cols-3';

/** The latest payments recorded, each with who recorded it. */
function LatestPayments({ payments }) {
  if (!payments.length) {
    return <PanelEmpty icon={HandCoinsIcon} message="No payments recorded yet." />;
  }
  return (
    <ul className="flex flex-col divide-y text-sm">
      {payments.map((payment) => (
        <li key={payment.id} className="flex items-start justify-between gap-3 py-2">
          <div className="min-w-0">
            <Link to={`/tutor-earnings/${payment.tutor.id}`} className="font-medium underline-offset-4 hover:underline">
              {payment.tutor.name}
            </Link>
            <p className="text-muted-foreground text-xs break-words">
              {dayLabel(payment.paid_on)} · {payment.method_label} · <span className="font-mono break-all">{payment.reference}</span> · recorded
              by {accountLabel(payment.recorded_by)}
            </p>
          </div>
          <span className="font-medium whitespace-nowrap tabular-nums">{formatInr(payment.amount)}</span>
        </li>
      ))}
    </ul>
  );
}

/**
 * Finance's dashboard (GET /api/earnings/dashboard/): what to pay now and what
 * of it is new, what was paid this month, and what tutors are still owed --
 * then each request to pay, opened from here, and the latest payments. Read
 * again when the reader comes back to the tab, and every minute.
 */
export default function FinanceDashboardPage({ user }) {
  const [data, setData] = useState(null);
  const [failure, setFailure] = useState(null);
  const [pending, setPending] = useState(false);
  const [reloadKey, setReloadKey] = useState(0);
  const [notice, setNotice] = useState('');
  const [requestId, setRequestId] = useState(null);
  const reload = () => setReloadKey((key) => key + 1);
  useLiveRefresh(reload, { intervalMs: 60000, enabled: failure?.status !== 403 });

  useEffect(() => {
    let active = true;
    setPending(true);
    api
      .get(FINANCE_DASHBOARD_API)
      .then((response) => {
        if (!active) return;
        setData(response.data);
        setFailure(null);
      })
      .catch((err) => {
        if (active) setFailure(earningsError(err, 'Could not load the dashboard.'));
      })
      .finally(() => {
        if (active) setPending(false);
      });
    return () => {
      active = false;
    };
  }, [reloadKey]);

  let content;
  if (failure?.status === 403) {
    content = <AccessDeniedState title="You don't have access to the Finance dashboard." message={failure.message} />;
  } else if (!data) {
    content = failure ? (
      <ErrorState message={failure.message} onRetry={reload} pending={pending} />
    ) : (
      <div className="flex flex-col gap-4" aria-busy="true">
        <div className={TILES}>
          {[0, 1, 2].map((i) => (
            <Skeleton key={i} className="h-24 rounded-xl" />
          ))}
        </div>
        <Skeleton className="h-64 rounded-xl" />
      </div>
    );
  } else {
    const { totals, requests, this_month: month } = data;
    const fresh = requests.PENDING_FINANCE;
    const reviewing = requests.UNDER_REVIEW;
    const waiting = fresh.count + reviewing.count;
    content = (
      <>
        {failure ? <ErrorState message={failure.message} onRetry={reload} pending={pending} /> : null}
        <div className={TILES}>
          <Tile
            icon={InboxIcon}
            tone={waiting ? 'warning' : 'default'}
            label="To pay"
            value={formatInr(Number(fresh.amount) + Number(reviewing.amount))}
            hint={waiting ? `${plural(waiting, 'request')} · ${fresh.count} new` : 'No requests now'}
            hintTone={fresh.count ? 'warning' : 'muted'}
            to="/tutor-earnings?requests=open"
          />
          <Tile
            icon={HandCoinsIcon}
            tone="success"
            label="Paid this month"
            value={formatInr(month.paid)}
            hint={month.payments ? plural(month.payments, 'payment') : 'No payments yet'}
          />
          <Tile
            icon={HourglassIcon}
            tone="info"
            label="Still owed to tutors"
            value={formatInr(totals.outstanding)}
            hint={`${plural(totals.tutors_with_balance, 'tutor')} · ${formatInr(totals.earned)} earned, ${formatInr(totals.paid)} paid in all`}
            to="/tutor-earnings?balance=pending"
          />
        </div>

        <Panel
          icon={InboxIcon}
          title={waiting ? `To pay · ${waiting}` : 'To pay'}
          subtitle="What Admin asked you to pay, the longest waiting first."
          className="h-auto"
          action={
            waiting > data.open_requests.length ? (
              <Button variant="outline" size="sm" asChild>
                <Link to="/tutor-earnings?requests=open">View all {waiting}</Link>
              </Button>
            ) : null
          }
        >
          {data.open_requests.length ? (
            <FinanceRequestsList rows={data.open_requests} user={user} withBalance onOpen={(row) => setRequestId(row.id)} />
          ) : (
            <PanelEmpty icon={InboxIcon} message="Nothing to pay now." hint="New requests from Admin appear here." />
          )}
        </Panel>

        <Panel icon={HandCoinsIcon} title="Latest payments" className="h-auto">
          <LatestPayments payments={data.recent_payments} />
        </Panel>
      </>
    );
  }

  return (
    <Page>
      <DashboardHeader
        user={user}
        subtitle="What to pay, what is new, and what has been paid. In Indian rupees."
        actions={<RefreshButton onClick={reload} pending={pending} />}
      />
      {notice ? <Notice onDismiss={() => setNotice('')}>{notice}</Notice> : null}
      {content}
      <PaymentRequestFlow
        requestId={requestId}
        user={user}
        onClose={() => setRequestId(null)}
        onChanged={(message) => {
          if (message) setNotice(message);
          reload();
        }}
      />
    </Page>
  );
}
