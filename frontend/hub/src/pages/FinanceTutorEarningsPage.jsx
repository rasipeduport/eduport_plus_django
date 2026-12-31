import { useEffect, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { ChevronRightIcon, WalletIcon } from 'lucide-react';

import api from '@/lib/api';
import { EARNINGS_API, earningsError, formatInr, stampLabel } from '@/lib/earnings';
import { useLiveRefresh } from '@/hooks/use-live-refresh';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Skeleton } from '@/components/ui/skeleton';
import { Tabs, TabsContent, TabsCount, TabsList, TabsTrigger } from '@/components/ui/tabs';
import { EmptyState, Page, PageHeader } from '@/components/page/page';
import { FilterSelect, ListToolbar, SearchField } from '@/components/page/list-toolbar';
import { RefreshButton } from '@/components/page/refresh-button';
import { ResponsiveList } from '@/components/page/responsive-list';
import { AccessDeniedState, ErrorState, Notice } from '@/components/page/states';
import { PaymentRequestFlow } from '@/components/earnings/payment-request-dialogs';
import { RequestStatusBadge, RequestsPanel } from '@/components/earnings/payment-requests';

// ?balance=: a tutor's balance as the API names it, or `requested`, those a payment is asked for now.
const REQUESTED = 'requested';
const BALANCES = [
  { value: REQUESTED, label: 'With a request' },
  { value: 'pending', label: 'Still owed' },
  { value: 'paid', label: 'Paid in full' },
  { value: 'overpaid', label: 'Overpaid' },
  { value: 'none', label: 'Nothing earned yet' },
];
// ?requests= opens the requests: those of that status, or all of them.
const ALL_REQUESTS = 'all';

const RANK = { PENDING_FINANCE: 0, UNDER_REVIEW: 1 };
const rank = (row) => RANK[row.open_request?.status] ?? 2;

/** What a tutor is still owed; one paid too much says so. */
function StillOwed({ row }) {
  const owed = Number(row.outstanding);
  if (owed < 0) return <Badge variant="destructive">{formatInr(-owed)} overpaid</Badge>;
  return <span className={owed ? 'font-semibold' : 'text-muted-foreground'}>{formatInr(owed)}</span>;
}

/** The payment asked for a tutor now: how much, whether it is new, and when. */
function AskedNow({ asked }) {
  if (!asked) return <span className="text-muted-foreground">No request</span>;
  return (
    <>
      <span className="flex flex-wrap items-center gap-2">
        <span className="font-semibold tabular-nums">{formatInr(asked.amount)}</span>
        <RequestStatusBadge status={asked.status} finance />
      </span>
      <span className="text-muted-foreground block text-xs">{stampLabel(asked.requested_at)}</span>
    </>
  );
}

/**
 * Tutor Earnings as Finance reads it: a row a tutor -- what they earned, what
 * was paid, what they are still owed and the payment asked for them now, those
 * asked for first -- and, on a tab of its own, every request. All time, in
 * Indian rupees. How it was earned is on the tutor's own page (FinanceTutorPage).
 * Read again when the reader comes back to the tab, and every minute.
 */
export default function FinanceTutorEarningsPage({ user }) {
  const [params, setParams] = useSearchParams();
  const q = params.get('q') || '';
  const balance = params.get('balance') || '';
  const requests = params.get('requests');
  const [data, setData] = useState(null);
  const [failure, setFailure] = useState(null);
  const [pending, setPending] = useState(false);
  const [reloadKey, setReloadKey] = useState(0);
  const [requestId, setRequestId] = useState(null);
  const [notice, setNotice] = useState('');
  const reload = () => setReloadKey((key) => key + 1);
  useLiveRefresh(reload, { intervalMs: 60000, enabled: failure?.status !== 403 });

  useEffect(() => {
    let active = true;
    setPending(true);
    api
      .get(`${EARNINGS_API}/overview/`)
      .then((response) => {
        if (!active) return;
        setData(response.data);
        setFailure(null);
      })
      .catch((err) => {
        if (active) setFailure(earningsError(err, 'Could not load Tutor Earnings.'));
      })
      .finally(() => {
        if (active) setPending(false);
      });
    return () => {
      active = false;
    };
  }, [reloadKey]);

  const update = (changes) => {
    const next = new URLSearchParams(params);
    for (const [key, value] of Object.entries(changes)) {
      if (value) next.set(key, value);
      else next.delete(key);
    }
    setParams(next, { replace: true });
  };
  const clear = () => update({ q: '', balance: '' });

  const review = (row) => {
    const asked = row.open_request;
    const fresh = asked.status === 'PENDING_FINANCE';
    const action = fresh ? 'Review' : 'View';
    return (
      <Button
        size="sm"
        variant={fresh ? 'default' : 'outline'}
        onClick={() => setRequestId(asked.id)}
        aria-label={`${action} the request of ${formatInr(asked.amount)} for ${row.name}`}
      >
        {action}
      </Button>
    );
  };
  const who = (row) => (
    <Link to={`/tutor-earnings/${row.id}`} className="flex min-w-0 flex-col underline-offset-4 hover:underline">
      <span className="font-medium">
        {row.name}
        {row.active ? null : (
          <Badge variant="secondary" className="ml-2">
            Inactive
          </Badge>
        )}
      </span>
      <span className="text-muted-foreground text-xs">{row.tutor_code}</span>
    </Link>
  );
  const amount = { className: 'text-right tabular-nums', headerClassName: 'text-right' };
  const columns = [
    { key: 'tutor', header: 'Tutor', cell: who },
    { key: 'earned', header: 'Earned', cell: (row) => formatInr(row.earned), ...amount },
    { key: 'paid', header: 'Paid', cell: (row) => formatInr(row.paid), ...amount },
    { key: 'owed', header: 'Still owed', cell: (row) => <StillOwed row={row} />, ...amount },
    { key: 'request', header: 'Requested now', cell: (row) => <AskedNow asked={row.open_request} />, className: 'pl-8', headerClassName: 'pl-8' },
    {
      key: 'open',
      header: { srOnly: 'Open' },
      cell: (row) => (
        <span className="flex items-center justify-end gap-1">
          {row.open_request ? review(row) : null}
          <Button variant="ghost" size="icon" asChild>
            <Link to={`/tutor-earnings/${row.id}`} aria-label={`Open ${row.name}`}>
              <ChevronRightIcon />
            </Link>
          </Button>
        </span>
      ),
    },
  ];
  const card = (row) => (
    <div className="bg-card flex h-full flex-col gap-3 rounded-xl border p-4 text-sm">
      {who(row)}
      <dl className="grid grid-cols-3 gap-2">
        {[
          ['Earned', formatInr(row.earned)],
          ['Paid', formatInr(row.paid)],
          ['Still owed', <StillOwed row={row} />],
        ].map(([label, value]) => (
          <div key={label} className="min-w-0">
            <dt className="text-muted-foreground text-xs">{label}</dt>
            <dd className="tabular-nums">{value}</dd>
          </div>
        ))}
      </dl>
      {row.open_request ? (
        <div className="mt-auto flex items-center justify-between gap-3 border-t pt-3">
          <div className="min-w-0">
            <AskedNow asked={row.open_request} />
          </div>
          {review(row)}
        </div>
      ) : null}
    </div>
  );

  let content;
  if (failure?.status === 403) {
    content = <AccessDeniedState title="You don't have access to Tutor Earnings." message={failure.message} />;
  } else if (failure && !data) {
    content = <ErrorState message={failure.message} onRetry={reload} pending={pending} />;
  } else if (!data) {
    content = <Skeleton className="h-72 rounded-xl" aria-busy="true" />;
  } else {
    const term = q.toLowerCase();
    const rows = data.tutors
      .filter(
        (row) =>
          (!term || [row.name, row.email, row.tutor_code].some((value) => (value || '').toLowerCase().includes(term))) &&
          (!balance || (balance === REQUESTED ? Boolean(row.open_request) : row.balance_state === balance))
      )
      // The API's order, the highest balance first, within each: new requests, those under review, then everyone else.
      .sort((a, b) => rank(a) - rank(b));
    const asked = data.tutors.filter((row) => row.open_request).length;
    content = (
      <Tabs
        value={requests ? 'requests' : 'tutors'}
        onValueChange={(tab) => update({ requests: tab === 'requests' ? 'open' : '' })}
        className="gap-4"
      >
        <TabsList aria-label="Tutor Earnings">
          <TabsTrigger value="tutors">
            Tutors <TabsCount value={data.tutors.length} />
          </TabsTrigger>
          <TabsTrigger value="requests">
            Requests <TabsCount value={asked} />
          </TabsTrigger>
        </TabsList>
        {failure ? <ErrorState message={failure.message} onRetry={reload} pending={pending} /> : null}

        <TabsContent value="tutors" className="flex flex-col gap-4">
          <ListToolbar active={Boolean(q || balance)} onClear={clear}>
            <SearchField value={q} onSearch={(text) => update({ q: text })} label="Search tutors" placeholder="Tutor name, email or Tutor ID…" />
            <FilterSelect label="Balance" placeholder="All tutors" value={balance} onChange={(value) => update({ balance: value })} options={BALANCES} />
          </ListToolbar>
          {rows.length ? (
            <>
              <ResponsiveList label="Tutor earnings" columns={columns} rows={rows} pending={pending} minTableWidth={760} renderCard={card} />
              <p className="text-muted-foreground text-xs">
                Showing {rows.length} of {data.tutors.length} tutors. Still owed is everything earned less everything paid, all time.
              </p>
            </>
          ) : (
            <EmptyState
              icon={WalletIcon}
              title={data.tutors.length ? 'No tutors match' : 'No tutors yet'}
              action={
                data.tutors.length ? (
                  <Button variant="outline" onClick={clear}>
                    Clear filters
                  </Button>
                ) : null
              }
            />
          )}
        </TabsContent>

        <TabsContent value="requests">
          <RequestsPanel
            finance
            user={user}
            status={requests === ALL_REQUESTS ? '' : requests || 'open'}
            onStatus={(value) => update({ requests: value || ALL_REQUESTS })}
            onOpen={(row) => setRequestId(row.id)}
            refreshKey={reloadKey}
          />
        </TabsContent>
      </Tabs>
    );
  }

  return (
    <Page>
      <PageHeader
        title="Tutor Earnings"
        description="What each tutor earned, was paid and is still owed. In Indian rupees."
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
