import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { ClipboardCheckIcon, HandCoinsIcon, HourglassIcon, InboxIcon, WalletIcon } from 'lucide-react';

import api from '@/lib/api';
import { PERMISSIONS, can } from '@/lib/access';
import { dayLabel, earningsError, formatInr, stampLabel } from '@/lib/earnings';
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
import { RequestsList } from '@/components/earnings/payment-requests';

const plural = (count, one, many = `${one}s`) => `${count} ${count === 1 ? one : many}`;
const TILES = 'grid grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-5';

/** The latest payments recorded, each with who recorded it. */
function LatestPayments({ payments }) {
  if (!payments.length) {
    return <PanelEmpty icon={HandCoinsIcon} message="No payments recorded yet." hint="Payments appear here once they are recorded." />;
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
              {dayLabel(payment.paid_on)} · {payment.method_label} · <span className="font-mono break-all">{payment.reference}</span>
            </p>
            <p className="text-muted-foreground text-xs">
              Recorded by {accountLabel(payment.recorded_by)}, {stampLabel(payment.recorded_at)}
            </p>
          </div>
          <span className="font-medium whitespace-nowrap tabular-nums">{formatInr(payment.amount)}</span>
        </li>
      ))}
    </ul>
  );
}

/**
 * Finance's dashboard (GET /api/earnings/dashboard/): what tutors have earned
 * and are owed in all, the requests waiting to be reviewed and paid -- each
 * opened from here -- and the latest payments. Tutors and their money only.
 * Read again when the reader comes back to the tab, and every minute.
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
          {[0, 1, 2, 3, 4].map((i) => (
            <Skeleton key={i} className="h-24 rounded-xl" />
          ))}
        </div>
        <Skeleton className="h-64 rounded-xl" />
      </div>
    );
  } else {
    const { totals, requests } = data;
    const asked = requests.PENDING_FINANCE;
    const reviewing = requests.UNDER_REVIEW;
    const waiting = asked.count + reviewing.count;
    content = (
      <>
        {failure ? <ErrorState message={failure.message} onRetry={reload} pending={pending} /> : null}
        <div className={TILES}>
          <Tile icon={WalletIcon} tone="info" label="Total tutor earnings" value={formatInr(totals.earned)} hint="All time" to="/tutor-earnings" />
          <Tile
            icon={HourglassIcon}
            tone="warning"
            label="Total outstanding"
            value={formatInr(totals.outstanding)}
            hint={`Owed to ${plural(totals.tutors_with_balance, 'tutor')}`}
            to="/tutor-earnings?balance=pending"
          />
          <Tile
            icon={InboxIcon}
            tone={asked.count ? 'destructive' : 'default'}
            label="Pending requests"
            value={asked.count}
            hint={asked.count ? `${formatInr(asked.amount)} requested` : 'Nothing to review'}
            to="/tutor-earnings?requests=pending_finance"
          />
          <Tile
            icon={ClipboardCheckIcon}
            tone="info"
            label="Under review"
            value={reviewing.count}
            hint={reviewing.count ? `${formatInr(reviewing.amount)} to be paid and recorded` : 'None under review'}
            to="/tutor-earnings?requests=under_review"
          />
          <Tile
            icon={HandCoinsIcon}
            tone="success"
            label="Payments completed"
            value={formatInr(totals.paid)}
            hint={`${plural(totals.payments, 'payment')} · ${formatInr(data.this_month.paid)} this month`}
            to="/tutor-earnings?requests=paid"
          />
        </div>

        <Panel
          icon={InboxIcon}
          title={waiting ? `Waiting for payment · ${waiting}` : 'Waiting for payment'}
          subtitle="Asked of Finance and not paid yet, the longest waiting first."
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
            <RequestsList
              rows={data.open_requests}
              withTutor
              canProcess={can(user, PERMISSIONS.processTutorPayments)}
              onOpen={(row) => setRequestId(row.id)}
            />
          ) : (
            <PanelEmpty icon={InboxIcon} message="No payment is waiting." hint="Requests an administrator sends appear here." />
          )}
        </Panel>

        <Panel icon={HandCoinsIcon} title="Latest payments" subtitle="Already made and recorded." className="h-auto">
          <LatestPayments payments={data.recent_payments} />
        </Panel>
      </>
    );
  }

  return (
    <Page>
      <DashboardHeader
        user={user}
        subtitle="What tutors have earned, and what is waiting to be paid to them. In Indian rupees."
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
