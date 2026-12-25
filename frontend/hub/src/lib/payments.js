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
export const convertAutopayUrl = (agreementId) => `/api/sales/autopay/${agreementId}/convert/`;
export const stripeReviewUrl = '/api/sales/stripe-review/';
export const resolveReviewUrl = (id) => `${stripeReviewUrl}${id}/resolve/`;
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
  if (agreement.status === 'CONVERTED') return { label: 'Converted', variant: 'outline' };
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
 * An unpaid EMI once AutoPay has stopped (cancelled, or converted to ordinary payment), when nothing collects it
 * automatically any more (backend sales.autopay agreement_data, student_finance schedule_row):
 * - `paid_at_stripe`: Stripe reported its invoice paid; it is credited once Stripe confirms, and never collected again;
 * - converted: paid with Add Payment (`awaiting_manual_payment`), its payment link sent meanwhile (`link_pending`);
 * - its Stripe invoice still open: the parent can still pay that one on Stripe;
 * - otherwise, cancelled only: not collected at all, until an administrator converts it.
 * Null for any other payment (an EMI cancelled before cancellations were recorded keeps its own status), or while
 * AutoPay still collects.
 */
export function afterCancellation(agreement, row) {
  if (!agreement.cancelled_at || !row.position || ['PAID', 'CANCELLED'].includes(row.status)) return null;
  if (row.paid_at_stripe) return { label: 'Paid at Stripe', variant: 'info', held: true, note: 'Credited once Stripe confirms' };
  if (row.link_pending) return { label: 'Link sent', variant: 'warning', manual: true, note: 'Awaiting the parent’s payment' };
  if (row.awaiting_manual_payment) return { label: 'Manual payment', variant: 'warning', manual: true };
  const invoice = PAYABLE_INVOICES[row.stripe_invoice_status];
  if (invoice) return { label: invoice, variant: 'info', payable: true, note: 'The parent can still pay it on Stripe' };
  return agreement.status === 'CONVERTED' ? null : { label: 'Not collected', variant: 'outline', uncollected: true };
}
/** A payment Stripe took for an EMI already paid: never credited (backend stripe_gateway EMI_ALREADY_PAID). */
export const paidTwice = (payment) => payment.failure_code === 'EMI_ALREADY_PAID';
/**
 * ...and still to be handled in Stripe: its issue (`payment.issue`, backend sales.review) not yet resolved by an
 * administrator. A payment refused before issues were filed has none, and stays to be handled.
 */
export const refundRequired = (payment) => paidTwice(payment) && (payment.issue?.status ?? 'OPEN') === 'OPEN';
// A payment issue filed against an AutoPay agreement (backend sales.review issue_data): shown beside the agreement's own
// status, never in its place; open until an administrator resolves it, then kept with who resolved it, when and why.
const ISSUE_LABELS = { EMI_PAID_TWICE: 'Paid twice' };
export const ISSUE_TONE = FAILED_TONE;
export const issueLabel = (issue) => ISSUE_LABELS[issue.kind] ?? issue.kind_label;
export const openIssues = (agreement) => (agreement.issues ?? []).filter((issue) => issue.status === 'OPEN');
export const resolvedIssues = (agreement) => (agreement.issues ?? []).filter((issue) => issue.status !== 'OPEN');
// The Stripe object behind an issue, as an administrator finds it in Stripe.
const STRIPE_OBJECTS = { invoice: 'Invoice', 'checkout.session': 'Checkout session', payment_intent: 'PaymentIntent', charge: 'Charge' };
export const stripeObject = (issue) => (issue.object_id ? `${STRIPE_OBJECTS[issue.object_type] ?? 'Stripe object'} ${issue.object_id}` : null);
// The amount Stripe took, in its own currency and to the cent: the money an administrator traces in Stripe.
export const issueMoney = (issue) => (issue.amount == null ? null
  : `${issue.currency ?? 'AED'} ${new Intl.NumberFormat('en-US', { maximumFractionDigits: 2 }).format(Number(issue.amount))}`);
/** Why a scheduled payment failed: Stripe's message, else its decline code, else what the status itself says. */
export function failureReason(row) {
  const status = scheduleStatus(row);
  if (!status.failed) return null;
  const code = row.failure_code ? row.failure_code.replaceAll('_', ' ').replace(/^./, (first) => first.toUpperCase()) : null;
  return row.failure_message || code || status.reason || 'Stripe recorded no reason';
}
export const wholeAed = (amount) => amount == null ? '—' : `AED ${new Intl.NumberFormat('en-US', { maximumFractionDigits: 0 }).format(Number(amount))}`;
/**
 * A payment's amount to the fils: an imported payment keeps the fils its source sheet states ("AED 892.50", never
 * "AED 893"; backend sales.0030). Every whole amount -- every payment collected here -- prints exactly as wholeAed.
 */
export const exactAed = (amount) => {
  const value = Number(amount);
  if (amount == null || !Number.isFinite(value) || Number.isInteger(value)) return wholeAed(amount);
  return `AED ${new Intl.NumberFormat('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 }).format(value)}`;
};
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
