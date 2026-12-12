import { useRef, useState } from 'react';

import api from '@/lib/api';
import { salesError } from '@/lib/sales';
import { PAYMENT_METHODS, billingDate, paymentToday, purchasePaymentsUrl, wholeAed } from '@/lib/payments';
import { FormDialog } from '@/components/form-dialog';
import { Label } from '@/components/ui/label';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import { DirectPaymentFields } from '@/components/enquiries/workspace/enquiry-sales-payment';

/**
 * Add Payment: one EMI of an AutoPay converted to ordinary payment, for the student's mentor or an administrator
 * (POST purchases/<sale>/payments/ with installment_id, backend sales.student_finance collect). The API offers it only
 * for the EMI to collect next (schedule_row can_add_payment) and takes exactly that EMI's amount and classes: a
 * one-time Stripe link for the parent, shared and expired from the purchase, or money already received, with its receipt.
 * `onClose(stale)` says whether anything may have changed since the Finance tab was read.
 */
export function AddEmiPayment({ agreement, row, stripeConfigured, onClose, onRecorded, onLinked }) {
  const requestId = useRef(crypto.randomUUID());
  const stale = useRef(false);
  const [method, setMethod] = useState('STRIPE');
  const [date, setDate] = useState(paymentToday());
  const [proof, setProof] = useState(null);
  const [reference, setReference] = useState('');
  const [confirmed, setConfirmed] = useState(false);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState(null);
  const direct = method !== 'STRIPE';
  const name = `EMI ${row.position}`;

  const submit = async () => {
    setPending(true);
    setError(null);
    try {
      let body = { request_id: requestId.current, method, installment_id: row.id };
      if (direct) {
        body = new FormData();
        for (const [key, value] of Object.entries({ request_id: requestId.current, method, installment_id: row.id, amount: row.amount,
          payment_date: date, received_confirmed: confirmed, transaction_reference: reference })) body.append(key, String(value));
        body.append('proof', proof);
      }
      const { data } = await api.post(purchasePaymentsUrl(agreement.sale_id), body);
      if (direct) onRecorded(data);
      else onLinked(data);
    } catch (err) {
      stale.current = true;
      setError(salesError(err, direct ? 'Could not record this payment.' : 'Could not create the payment link.').message);
    } finally {
      setPending(false);
    }
  };

  return <FormDialog open onOpenChange={(next) => { if (!next) onClose(stale.current); }} size="lg" title={`Add Payment · ${name}`}
    description="Collects this EMI in full as an ordinary payment. EMIs are collected in order, one at a time."
    onConfirm={submit} pending={pending} pendingLabel="Submitting…"
    confirmLabel={direct ? 'Confirm received payment' : 'Generate Stripe link'}
    confirmDisabled={direct ? !confirmed || !proof || !date : !stripeConfigured}>
    <div className="flex min-w-0 flex-col gap-4 text-sm">
      <dl className="grid grid-cols-2 gap-3 sm:grid-cols-4">
        {[['EMI', <>{name} · <span className="whitespace-nowrap">{agreement.reference ?? '—'}</span></>], ['Amount', wholeAed(row.amount)], ['Classes', row.classes],
          ['Due date', row.due_at ? billingDate(row.due_at, agreement.billing_timezone) : '—']].map(([label, value]) => <div key={label} className="min-w-0">
          <dt className="text-muted-foreground text-xs">{label}</dt><dd className="mt-0.5 font-medium break-words tabular-nums">{value}</dd>
        </div>)}
      </dl>
      <div className="flex flex-col gap-1.5"><Label htmlFor="emi-method">Payment method</Label>
        <Select value={method} onValueChange={setMethod} disabled={pending}><SelectTrigger id="emi-method" className="w-full"><SelectValue /></SelectTrigger>
          <SelectContent>{PAYMENT_METHODS.map((option) => <SelectItem key={option.value} value={option.value}>{option.label}</SelectItem>)}</SelectContent></Select></div>
      {direct ? <DirectPaymentFields amount={row.amount} amountReadOnly onAmount={() => {}} date={date} onDate={setDate} onProof={setProof}
        reference={reference} onReference={setReference} confirmed={confirmed} onConfirmed={setConfirmed} />
        : <p className="text-muted-foreground">{stripeConfigured
          ? `A one-time Stripe payment link for exactly ${wholeAed(row.amount)} is generated for the parent. The EMI is paid once Stripe confirms the payment; until then the link can be shared, or expired, from the purchase.`
          : 'Stripe payments are currently unavailable. Choose a direct payment method.'}</p>}
      {error ? <p role="alert" className="text-destructive wrap-anywhere">{error}</p> : null}
    </div>
  </FormDialog>;
}
