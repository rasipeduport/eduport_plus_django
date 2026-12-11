export const saleUrl = (id) => `/api/sales/enquiries/${id}/sale/`;
export const saleAmountUrl = (id) => `${saleUrl(id)}amount/`;
export const collectPaymentUrl = (id) => `${saleUrl(id)}payments/`;
export const installmentQuoteUrl = (id) => `/api/sales/enquiries/${id}/installment-quote/`;
// A Token Sale chosen with its tuition plan in Plan Choosing: the quote and, the first time, the reservation (backend sales.token_sales).
export const tokenSaleUrl = (id) => `/api/sales/enquiries/${id}/token-sale/`;
// A Token Sale's first payment, always (backend sales.payments TOKEN_AMOUNT).
export const TOKEN_AMOUNT = 100;
export const expirePaymentUrl = (id) => `/api/sales/payments/${id}/expire/`;
export const billingContactUrl = (id) => `${saleUrl(id)}billing-contact/`;
export const identityCorrectionUrl = (accountId) => `/api/sales/accounts/${accountId}/identity-correction/`;
export const cancelAutopayUrl = (agreementId) => `/api/sales/autopay/${agreementId}/cancel/`;
export const stripeReviewUrl = '/api/sales/stripe-review/';
// After enrollment, by the student's mentor (or an administrator): the student's finance and payments,
// a new (additional) sale on their own account, and collecting any of their purchases.
export const studentFinanceUrl = (studentId) => `/api/sales/students/${studentId}/finance/`;
export const studentPaymentsUrl = (studentId) => `/api/sales/students/${studentId}/payments/`;
export const studentPurchasesUrl = (studentId) => `/api/sales/students/${studentId}/purchases/`;
export const purchaseUrl = (saleId) => `/api/sales/purchases/${saleId}/`;
export const purchaseAmountUrl = (saleId) => `${purchaseUrl(saleId)}amount/`;
export const purchasePaymentsUrl = (saleId) => `${purchaseUrl(saleId)}payments/`;
export const purchaseExpireUrl = (saleId, paymentId) => `${purchasePaymentsUrl(saleId)}${paymentId}/expire/`;
export const PAYMENT_METHODS = [
  { value: 'STRIPE', label: 'Stripe' },
  { value: 'TRANSFER', label: 'Account Transfer' },
  { value: 'AJAS_UAE', label: 'AJAS – CEO UAE Account' },
  { value: 'AJAS_INDIA', label: 'AJAS – CEO Indian Account' },
];
// What a purchase is, how far it is paid, and what each payment was for (sales.student_finance).
export const PURCHASE_KINDS = { NEW: 'Initial enrollment', TOKEN: 'Initial enrollment', ADDITIONAL: 'Additional purchase', HISTORICAL: 'Imported history' };
export const PURCHASE_STATUSES = {
  PAID: { label: 'Completed', variant: 'success' },
  PARTIALLY_PAID: { label: 'Partially paid', variant: 'warning' },
  UNPAID: { label: 'Unpaid', variant: 'warning' },
  LINK_PENDING: { label: 'Awaiting payment', variant: 'outline' },
  AUTOPAY: { label: 'On AutoPay', variant: 'outline' },
};
export const PAYMENT_TYPES = {
  TOKEN: 'Token', INITIAL: 'Initial purchase', BALANCE: 'Balance payment', ADDITIONAL: 'Additional purchase',
  AUTOPAY_INITIAL: 'AutoPay · initial', AUTOPAY_INSTALLMENT: 'AutoPay installment',
};
export const PAYMENT_STATUSES = [
  { value: 'SUCCEEDED', label: 'Received' }, { value: 'PENDING', label: 'Pending' }, { value: 'FAILED', label: 'Failed' },
  { value: 'EXPIRED', label: 'Expired' },
];
// An AutoPay agreement's state and each scheduled payment's (sales.student_finance autopay_brief).
const FAILED_TONE = { variant: 'outline', className: 'border-destructive/30 bg-destructive/10 text-destructive' };
const NEEDS_REVIEW = { label: 'Needs review', variant: 'warning' };
const ACTION_REQUIRED = { label: 'Action required', variant: 'warning' };
export function autopayStatus(agreement) {
  if (agreement.status === 'CANCELLED') return { label: 'Cancelled', variant: 'outline' };
  if (agreement.status === 'COMPLETED') return { label: 'Completed', variant: 'success' };
  const attention = agreement.attention_status;
  if (['FAILED', 'VOID', 'UNCOLLECTIBLE'].includes(attention)) return { label: 'Failed', ...FAILED_TONE };
  if (attention === 'REQUIRES_CUSTOMER_ACTION') return ACTION_REQUIRED;
  if (attention) return NEEDS_REVIEW;
  if (agreement.status === 'ACTIVE') return { label: 'Active', variant: 'info' };
  if (agreement.status === 'SETUP_INCOMPLETE') return { label: 'Setup incomplete', variant: 'warning' };
  return { label: 'Awaiting first payment', variant: 'outline' };
}
const SCHEDULE_STATUSES = {
  PAID: { label: 'Paid', variant: 'success' },
  FAILED: { label: 'Failed', ...FAILED_TONE, failed: true },
  VOID: { label: 'Failed', ...FAILED_TONE, failed: true, reason: 'Invoice voided in Stripe' },
  UNCOLLECTIBLE: { label: 'Failed', ...FAILED_TONE, failed: true, reason: 'Invoice marked uncollectible in Stripe' },
  EXPIRED: { label: 'Failed', ...FAILED_TONE, failed: true, reason: 'The checkout link expired unpaid' },
  REQUIRES_CUSTOMER_ACTION: { ...ACTION_REQUIRED, failed: true, reason: 'The parent must authenticate the card payment' },
  REQUIRES_RECONCILIATION: { ...NEEDS_REVIEW, failed: true, reason: 'The payment’s outcome is being reconciled' },
  UNKNOWN: { ...NEEDS_REVIEW, failed: true, reason: 'The payment’s outcome is unknown' },
  CANCELLED: { label: 'Cancelled', variant: 'outline' },
};
export const scheduleStatus = (row) => SCHEDULE_STATUSES[row.status] ?? { label: 'Pending', variant: 'outline' };
/** A date in an AutoPay agreement's billing timezone, the one its collections are scheduled in; with `time`, its time and zone too. */
export const billingDate = (value, zone, time = false) => new Intl.DateTimeFormat('en-US', { month: 'short', day: 'numeric', year: 'numeric',
  ...(time ? { hour: 'numeric', minute: '2-digit', timeZoneName: 'short' } : {}), timeZone: zone }).format(new Date(value));
// Who asked for an AutoPay cancellation (backend sales.billing cancel_agreement; STRIPE: stopped in Stripe itself).
export const CANCELLATION_SOURCES = { ADMIN: 'Administrator decision', PARENT_REQUEST: 'Parent’s request', STRIPE: 'Stopped in Stripe' };
const PAYABLE_INVOICES = { open: 'Open invoice', uncollectible: 'Uncollectible invoice' };
/**
 * An unpaid EMI once AutoPay is cancelled, when nothing collects it automatically any more: paid by hand
 * (`awaiting_manual_payment`, backend sales.autopay agreement_data), unless its Stripe invoice is still open --
 * the parent can still pay that one on Stripe. Null for any other payment, or while AutoPay is not cancelled.
 */
export function afterCancellation(agreement, row) {
  if (!agreement.cancelled_at || !row.position || row.status === 'PAID') return null;
  if (row.awaiting_manual_payment) return { label: 'Manual payment', variant: 'warning', manual: true };
  const invoice = PAYABLE_INVOICES[row.stripe_invoice_status];
  return invoice ? { label: invoice, variant: 'info', payable: true, note: 'The parent can still pay it on Stripe' } : null;
}
/** Why a scheduled payment failed: Stripe's message, else its decline code, else what the status itself says. */
export function failureReason(row) {
  const status = scheduleStatus(row);
  if (!status.failed) return null;
  const code = row.failure_code ? row.failure_code.replaceAll('_', ' ').replace(/^./, (first) => first.toUpperCase()) : null;
  return row.failure_message || code || status.reason || 'Stripe recorded no reason';
}
export const wholeAed = (amount) => amount == null ? '—' : `AED ${new Intl.NumberFormat('en-US', { maximumFractionDigits: 0 }).format(Number(amount))}`;
export const paymentToday = () => new Date().toLocaleDateString('en-CA', { timeZone: 'Asia/Kolkata' });

export function collectionCompatibility(state, kind = state.sale?.kind) {
  const quote = state.quote;
  if (quote?.status !== 'ISSUED') return null;
  if (quote?.collection_intention_confirmed === false && !state.purchase && !state.payments?.length) {
    return { code: 'COLLECTION_INTENTION_REQUIRED', message: kind === 'TOKEN'
      ? 'This historical quote has no recorded collection intention. Issue a Token Sale replacement quote before collecting the token reservation.'
      : 'This historical quote has no recorded collection intention. Issue an explicit replacement quote before starting or collecting the sale.' };
  }
  if (kind === 'TOKEN' && quote?.collection_mode === 'AUTOPAY' && !state.purchase) {
    return { code: 'TOKEN_AUTOPAY_NOT_ALLOWED', message: 'A Token Sale cannot be collected against an Autopay quote. Issue a Token Sale replacement quote before continuing.' };
  }
  return null;
}

// Where an unenrolled Token Sale stands against its payment deadline (backend sales.payments deadline_state).
export const DEADLINE_STATUSES = {
  DUE: { label: 'Payment due soon', variant: 'warning' },
  OVERDUE: { label: 'Payment overdue', variant: 'destructive' },
};
/** A Token Sale's payment deadline in words: reservations made before deadlines existed fall back to their expected start. */
export const tokenDeadline = (sale) => sale.balance_due_date ?? `not set (expected class start ${sale.expected_start_date})`;

/** A Token Sale with no tuition package yet: no purchase and no issued quote, so no tuition to show or collect. */
export const tokenWithoutPlan = (state) => state.sale?.kind === 'TOKEN' && !state.purchase && state.quote?.status !== 'ISSUED';

// A token reservation's state (sales.payments token_state) in words.
const TOKEN_STATUSES = {
  AWAITING_PAYMENT: 'Awaiting token payment',
  UPCOMING: 'Token received',
  DUE: 'Token received · tuition due soon',
  OVERDUE: 'Token received · tuition overdue',
  ENROLLED: 'Enrolled',
};
export function tokenStatusLabel(sale, payments = []) {
  const pending = payments.filter((row) => row.purpose === 'TOKEN' && row.status === 'PENDING');
  if (sale.token_status === 'AWAITING_PAYMENT' && pending.length) {
    // A pending Stripe payment has its link once Stripe answered; until then (or while it awaits review) it has none.
    return pending.some((row) => row.payment_url) ? 'Awaiting token payment · Stripe link sent' : 'Awaiting token payment · Stripe link pending';
  }
  return TOKEN_STATUSES[sale.token_status] ?? sale.token_status;
}
