import { useEffect, useRef, useState } from 'react';
import { Link, useParams, useSearchParams } from 'react-router-dom';
import {
  AlertTriangleIcon,
  ArrowLeftIcon,
  ChevronRightIcon,
  HandCoinsIcon,
  HistoryIcon,
  HourglassIcon,
  InboxIcon,
  ListChecksIcon,
  PlusIcon,
  SendIcon,
  SlidersHorizontalIcon,
  WalletIcon,
} from 'lucide-react';

import api from '@/lib/api';
import { PERMISSIONS, can } from '@/lib/access';
import {
  EARNINGS_API,
  classSubject,
  classTypeLabel,
  countsLine,
  dayLabel,
  earningsError,
  formatInr,
  monthLabel,
  CONVERSION,
  rateLabel,
  reviewDetail,
  stampLabel,
} from '@/lib/earnings';
import { accountLabel, isOpenRequest } from '@/lib/tutor-payments';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Skeleton } from '@/components/ui/skeleton';
import { Panel, PanelEmpty } from '@/components/dashboard/dashboard-primitives';
import { Tile } from '@/components/dashboard/kpi-cards';
import { Page, PageHeader } from '@/components/page/page';
import { AccessDeniedState, ErrorState, Notice } from '@/components/page/states';
import {
  BreakdownCard,
  LedgerCard,
  MonthsCard,
  NotCountedCard,
  PaymentsCard,
  RateSourceBadge,
  SyncNote,
} from '@/components/earnings/parts';
import {
  AdjustmentDialog,
  KeepEarningDialog,
  RateHistoryDialog,
  RecordPaymentDialog,
  ReverseEntryDialog,
  TutorRatesDialog,
  VoidPaymentDialog,
} from '@/components/earnings/dialogs';
import { BankDetailsCard } from '@/components/earnings/bank-details';
import { PaymentRequestFlow, SendToFinanceDialog } from '@/components/earnings/payment-request-dialogs';
import { RequestStatusBadge, RequestsList } from '@/components/earnings/payment-requests';
import { PeriodFilter } from '@/components/earnings/period-filter';

// What the period filters -- and what it never does.
const PERIOD_NOTE = '';

/** The tutor's rates in effect, each with where it comes from, and a way to their rate history (`onHistory`). */
function RatesPanel({ data, onEdit, onHistory, historyRef }) {
  return (
    <Panel
      icon={SlidersHorizontalIcon}
      title={`Rates for ${data.tutor.name}`}
      action={
        onEdit ? (
          <Button size="sm" variant="outline" onClick={onEdit}>
            Edit
          </Button>
        ) : null
      }
    >
      <ul className="flex flex-col divide-y text-sm">
        {data.rates.map((row) => (
          <li key={row.class_type} className="flex items-start justify-between gap-3 py-2">
            <div>
              <p className="font-medium">{classTypeLabel(row.class_type)}</p>
              <p className="text-muted-foreground text-xs">
                {row.source === 'TUTOR'
                  ? `Overrides the global ${rateLabel(row.global_amount, row.unit)}`
                  : row.amount
                    ? 'Uses the global rate'
                    : 'No rate yet'}
              </p>
              {row.class_type === CONVERSION ? (
                <p className="text-muted-foreground text-xs">In all, for a converted Demo; adds the difference over the Demo</p>
              ) : null}
            </div>
            <div className="flex flex-col items-end gap-1">
              <span className="font-medium tabular-nums">{rateLabel(row.amount, row.unit)}</span>
              <RateSourceBadge source={row.source} />
            </div>
          </li>
        ))}
      </ul>
      <div className="mt-auto border-t pt-2">
        <Button
          ref={historyRef}
          type="button"
          variant="ghost"
          aria-haspopup="dialog"
          onClick={onHistory}
          className="-mx-2 w-[calc(100%+1rem)] justify-start px-2"
        >
          <HistoryIcon className="text-muted-foreground" aria-hidden="true" />
          <span className="flex-1 text-left">Rate history</span>
          <ChevronRightIcon className="text-muted-foreground" aria-hidden="true" />
        </Button>
      </div>
    </Panel>
  );
}

/**
 * One tutor's earnings, for administrators (Finance's own is FinanceTutorPage): the
 * period's totals and outstanding balance, the breakdown by class type with
 * the rate applied and where it came from, the rates and their history, the
 * requests to pay the tutor and where they are paid, the classes not counted
 * yet, the ledger, the payments and the months. The actions -- asking Finance
 * to pay, reviewing that and recording its payment, the bank details, the
 * tutor's rates, an adjustment, recording a payment directly or voiding one,
 * reversing an entry -- are each offered on their own permission; the API
 * checks them all.
 */
export default function TutorEarningsDetailPage({ user }) {
  const { tutorId } = useParams();
  const [params, setParams] = useSearchParams();
  const month = params.get('month') || '';
  const [classType, setClassType] = useState('');
  const [page, setPage] = useState(1);
  const [data, setData] = useState(null);
  const [entries, setEntries] = useState(null);
  const [failure, setFailure] = useState(null);
  const [pending, setPending] = useState(false);
  const [reloadKey, setReloadKey] = useState(0);
  const [notice, setNotice] = useState(null);
  const [dialog, setDialog] = useState(null);
  // The rates card's history row: focus goes back to it when the rate history closes.
  const historyRow = useRef(null);

  const canRates = can(user, PERMISSIONS.manageTutorRates);
  const canPay = can(user, PERMISSIONS.manageTutorPayments);
  const canCorrect = can(user, PERMISSIONS.correctTutorEarnings);
  const canRequest = can(user, PERMISSIONS.requestTutorPayments);
  const canProcess = can(user, PERMISSIONS.processTutorPayments);
  // Whose classes they were is served only to those who may read students' records.
  const canStudents = can(user, PERMISSIONS.viewAllStudents);
  const query = month ? { month } : {};

  useEffect(() => {
    let active = true;
    setPending(true);
    Promise.all([
      api.get(`${EARNINGS_API}/tutors/${tutorId}/`, { params: query }),
      api.get(`${EARNINGS_API}/tutors/${tutorId}/entries/`, {
        params: { ...query, page, ...(classType ? { class_type: classType } : {}) },
      }),
    ])
      .then(([detail, ledger]) => {
        if (!active) return;
        setData(detail.data);
        setEntries(ledger.data);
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
    // `query` is derived from `month`.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tutorId, month, classType, page, reloadKey]);

  const reload = (message) => {
    if (message) setNotice(message);
    setReloadKey((key) => key + 1);
  };
  const pickMonth = (value) => {
    const next = new URLSearchParams(params);
    if (value) next.set('month', value);
    else next.delete('month');
    setParams(next, { replace: true });
    setPage(1);
  };

  const requests = data?.payment_requests || [];
  const openRequest = requests.find(isOpenRequest) || null;
  const outstanding = data ? Number(data.summary.outstanding) : 0;
  const nothingToPay = data && (!data.pricing ? 'Pricing has not started.' : outstanding <= 0 ? 'Nothing is outstanding.' : null);
  // One payment is asked for at a time, and while it is, it is recorded through its request.
  const requestDisabledWhy = openRequest ? 'A request is already open with Finance.' : nothingToPay;
  const payDisabledWhy = openRequest ? 'A request is open with Finance: record its payment there, or cancel it first.' : nothingToPay;
  const openFlow = (asked) => setDialog({ kind: 'request', id: asked.id });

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
        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-4">
          {[0, 1, 2, 3].map((i) => (
            <Skeleton key={i} className="h-24 rounded-xl" />
          ))}
        </div>
        <Skeleton className="h-72 rounded-xl" />
      </div>
    );
  } else {
    const summary = data.summary;
    const owed = outstanding;
    const overpaid = summary.balance_state === 'overpaid';
    const period = month ? monthLabel(month) : 'All time';
    content = (
      <div className="flex flex-col gap-4">
        {notice ? <Notice onDismiss={() => setNotice(null)}>{notice}</Notice> : null}
        {failure ? <ErrorState message={failure.message} onRetry={() => reload()} pending={pending} /> : null}
        {!data.pricing ? (
          <p role="status" className="border-warning/40 bg-warning/10 rounded-xl border px-4 py-3 text-sm">
            Pricing has not started: this tutor's eligible classes are counted but not priced, and nothing is owed yet.
          </p>
        ) : null}

        {openRequest ? (
          <section
            aria-label="Open payment request"
            className="border-info/40 bg-info/5 flex flex-wrap items-center gap-3 rounded-xl border px-4 py-3 text-sm"
          >
            <InboxIcon className="text-info size-4 shrink-0" aria-hidden="true" />
            <p className="min-w-0 flex-1 basis-64">
              <strong>{formatInr(openRequest.amount)} requested from Finance</strong>{' '}
              <RequestStatusBadge status={openRequest.status} />
              <span className="text-muted-foreground block text-xs">
                By {accountLabel(openRequest.requested_by)}, {stampLabel(openRequest.requested_at)}. Not paid yet: the outstanding
                balance has not changed.
              </span>
            </p>
            <Button size="sm" variant={canProcess ? 'default' : 'outline'} onClick={() => openFlow(openRequest)}>
              {canProcess ? 'Review request' : 'View request'}
            </Button>
          </section>
        ) : null}

        <div className="flex flex-wrap items-center gap-3">
          <PeriodFilter months={data.months} value={month} onChange={pickMonth} note={PERIOD_NOTE} />
          <p className="text-muted-foreground text-xs">{PERIOD_NOTE}</p>
        </div>

        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-4">
          <Tile icon={WalletIcon} tone="info" label="Total earned" value={formatInr(summary.earned)} hint={`${period} · ${summary.classes} eligible classes`} />
          <Tile
            icon={HandCoinsIcon}
            tone="success"
            label="Total paid"
            value={formatInr(summary.paid)}
            hint={`${period} · ${summary.payments} ${summary.payments === 1 ? 'payment' : 'payments'}${
              summary.voided_payments ? ` · ${summary.voided_payments} voided, not counted` : ''
            }${summary.last_paid_on ? ` · last ${dayLabel(summary.last_paid_on)}` : ''}`}
          />
          <Tile
            icon={HourglassIcon}
            tone={overpaid ? 'destructive' : 'warning'}
            label={overpaid ? 'Overpaid' : 'Outstanding balance'}
            value={formatInr(Math.abs(owed))}
            hint={overpaid ? 'Paid more than earned; no payment until new earnings cover it' : 'Earned − paid, all time'}
          />
          <Tile icon={ListChecksIcon} label="Eligible classes" value={summary.classes} hint={countsLine(summary)} />
        </div>

        {data.review.length ? (
          <div role="alert" className="border-warning/40 bg-warning/5 grid gap-2 rounded-xl border px-4 py-3 text-sm">
            <p className="flex items-center gap-2 font-medium">
              <AlertTriangleIcon className="text-warning size-4" aria-hidden="true" />
              {data.review.length} {data.review.length === 1 ? 'earning needs' : 'earnings need'} review
            </p>
            {data.review.map((item) => (
              <div key={item.entry.id} className="flex flex-wrap items-center justify-between gap-2">
                <span>
                  {classTypeLabel(item.entry.class_type, { singular: true })}
                  {canStudents ? ` · ${classSubject(item.entry)}` : ''} ·{' '}
                  {dayLabel(item.entry.class_start)} · earned {formatInr(item.entry.amount)}. {reviewDetail(item)}
                </span>
                {canCorrect ? (
                  <span className="flex flex-wrap gap-2">
                    <Button size="sm" variant="outline" onClick={() => setDialog({ kind: 'reverse', entry: item.entry })}>
                      Reverse earning…
                    </Button>
                    <Button size="sm" variant="outline" onClick={() => setDialog({ kind: 'keep', item })}>
                      Keep as earned…
                    </Button>
                  </span>
                ) : null}
              </div>
            ))}
          </div>
        ) : null}

        <div className="grid gap-4 xl:grid-cols-3">
          <div className="min-w-0 xl:col-span-2">
            <BreakdownCard breakdown={data.breakdown} adjustments={data.adjustments} total={summary.earned} period={month} admin />
          </div>
          <RatesPanel
            data={data}
            onEdit={canRates && data.pricing && data.tutor.is_tutor ? () => setDialog({ kind: 'rates' }) : null}
            onHistory={() => setDialog({ kind: 'history' })}
            historyRef={historyRow}
          />
        </div>

        <div className="grid gap-4 xl:grid-cols-3">
          <div className="min-w-0 xl:col-span-2">
            <Panel icon={InboxIcon} title="Payment requests" subtitle="Asked of Finance: not payments until one is recorded.">
              {requests.length ? (
                <RequestsList rows={requests} canProcess={canProcess} onOpen={openFlow} pending={pending} />
              ) : (
                <PanelEmpty icon={InboxIcon} message="Finance has not been asked to pay this tutor yet." />
              )}
            </Panel>
          </div>
          {can(user, PERMISSIONS.manageTutorBankDetails) ? (
            <BankDetailsCard tutor={data.tutor} refreshKey={reloadKey} onSaved={() => reload(`Bank details of ${data.tutor.name} saved.`)} />
          ) : null}
        </div>

        <NotCountedCard items={data.not_counted} students={canStudents} />

        <LedgerCard
          data={entries}
          admin
          students={canStudents}
          classType={classType}
          onClassType={(value) => {
            setClassType(value);
            setPage(1);
          }}
          onPage={setPage}
          onReverse={canCorrect ? (entry) => setDialog({ kind: 'reverse', entry }) : null}
          pending={pending}
        />

        <PaymentsCard
          payments={data.payments}
          admin
          onVoid={canPay ? (payment) => setDialog({ kind: 'void', payment }) : null}
          action={
            canPay ? (
              <Button
                size="sm"
                variant="outline"
                onClick={() => setDialog({ kind: 'pay' })}
                disabled={Boolean(payDisabledWhy)}
                title={payDisabledWhy || undefined}
              >
                Record payment
              </Button>
            ) : null
          }
        />

        <MonthsCard months={data.months_breakdown} onPick={pickMonth} />
        <SyncNote lastSync={data.last_sync} />
      </div>
    );
  }

  return (
    <Page>
      <Button variant="ghost" size="sm" className="-mb-2 self-start" asChild>
        <Link to="/tutor-earnings">
          <ArrowLeftIcon />
          All tutors
        </Link>
      </Button>
      <PageHeader
        title={data ? data.tutor.name : 'Tutor earnings'}
        description={
          data ? (
            <span className="flex flex-wrap items-center gap-2">
              {[data.tutor.tutor_code && `Tutor ID ${data.tutor.tutor_code}`, data.tutor.email].filter(Boolean).join(' · ')}
              {data.tutor.active ? null : <Badge variant="secondary">Inactive</Badge>}
              {data.own_rates ? <Badge variant="info">Tutor-specific rates</Badge> : <Badge variant="outline">Global rates</Badge>}
            </span>
          ) : null
        }
        actions={
          data ? (
            <>
              {canRates && data.pricing && data.tutor.is_tutor ? (
                <Button variant="outline" onClick={() => setDialog({ kind: 'rates' })}>
                  Edit tutor rates
                </Button>
              ) : null}
              {canCorrect && data.activated_at ? (
                <Button variant="outline" onClick={() => setDialog({ kind: 'adjust' })}>
                  Add adjustment
                </Button>
              ) : null}
              {canPay ? (
                <Button
                  variant={canRequest ? 'outline' : 'default'}
                  onClick={() => setDialog({ kind: 'pay' })}
                  disabled={Boolean(payDisabledWhy)}
                  title={payDisabledWhy || undefined}
                >
                  <PlusIcon />
                  Record payment
                </Button>
              ) : null}
              {canRequest ? (
                <Button
                  onClick={() => setDialog({ kind: 'send' })}
                  disabled={Boolean(requestDisabledWhy)}
                  title={requestDisabledWhy || undefined}
                >
                  <SendIcon />
                  Send to Finance
                </Button>
              ) : null}
            </>
          ) : null
        }
      />
      {content}
      {data ? (
        <>
          <SendToFinanceDialog
            tutor={data.tutor}
            outstanding={data.summary.outstanding}
            open={dialog?.kind === 'send'}
            onOpenChange={(next) => !next && setDialog(null)}
            onSaved={(answer) =>
              reload(`Finance was asked to pay ${formatInr(answer.request.amount)} to ${data.tutor.name}. Nothing is paid until they record it.`)
            }
          />
          <PaymentRequestFlow
            requestId={dialog?.kind === 'request' ? dialog.id : null}
            user={user}
            onClose={() => setDialog(null)}
            onChanged={reload}
          />
          <RecordPaymentDialog
            tutor={data.tutor}
            outstanding={data.summary.outstanding}
            open={dialog?.kind === 'pay'}
            onOpenChange={(next) => !next && setDialog(null)}
            onSaved={(answer) => reload(`Payment of ${formatInr(answer.payment.amount)} recorded for ${data.tutor.name}.`)}
          />
          <VoidPaymentDialog
            payment={dialog?.kind === 'void' ? dialog.payment : null}
            tutorName={data.tutor.name}
            open={dialog?.kind === 'void'}
            onOpenChange={(next) => !next && setDialog(null)}
            onSaved={(answer) => reload(`Payment of ${formatInr(answer.payment.amount)} voided.`)}
          />
          <ReverseEntryDialog
            entry={dialog?.kind === 'reverse' ? dialog.entry : null}
            tutorName={data.tutor.name}
            open={dialog?.kind === 'reverse'}
            onOpenChange={(next) => !next && setDialog(null)}
            onSaved={(answer) => reload(`Reversed: ${formatInr(answer.entry.amount, { signed: true })}.`)}
          />
          <KeepEarningDialog
            item={dialog?.kind === 'keep' ? dialog.item : null}
            tutorName={data.tutor.name}
            open={dialog?.kind === 'keep'}
            onOpenChange={(next) => !next && setDialog(null)}
            onSaved={() => reload('Kept as earned.')}
            onStale={() => reload()}
          />
          <AdjustmentDialog
            tutor={data.tutor}
            available={data.summary.outstanding}
            months={data.months}
            entries={entries?.results}
            open={dialog?.kind === 'adjust'}
            onOpenChange={(next) => !next && setDialog(null)}
            onSaved={(answer) => reload(`Adjustment of ${formatInr(answer.entry.amount, { signed: true })} added.`)}
          />
          <TutorRatesDialog
            tutor={data.tutor}
            rates={data.rates}
            open={dialog?.kind === 'rates'}
            onOpenChange={(next) => !next && setDialog(null)}
            onSaved={() => reload(`Rates for ${data.tutor.name} saved.`)}
          />
          <RateHistoryDialog
            tutor={data.tutor}
            history={data.rate_history}
            rates={data.rates}
            open={dialog?.kind === 'history'}
            onOpenChange={(next) => !next && setDialog(null)}
            returnFocusTo={historyRow}
          />
        </>
      ) : null}
    </Page>
  );
}
