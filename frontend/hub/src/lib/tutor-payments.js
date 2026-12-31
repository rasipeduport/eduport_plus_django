import { EARNINGS_API, formatInr } from './earnings';

// Paying tutors through Finance (backend earnings.payment_requests and
// earnings.bank_details): an administrator asks Finance to pay a tutor;
// Finance, or an administrator, reviews the request, makes the transfer
// outside Eduport Plus and records it. The API decides every step and every
// amount; the checks here only spare a round trip.

export const PAYMENT_REQUESTS_API = `${EARNINGS_API}/payment-requests`;
export const FINANCE_DASHBOARD_API = `${EARNINGS_API}/dashboard/`;
export const requestUrl = (id, step = '') => `${PAYMENT_REQUESTS_API}/${id}/${step}`;
export const tutorRequestsUrl = (tutorId) => `${EARNINGS_API}/tutors/${tutorId}/payment-requests/`;
export const bankDetailsUrl = (tutorId) => `${EARNINGS_API}/tutors/${tutorId}/bank-details/`;

// `financeLabel`: Finance's own word for it, where it differs -- a request nobody has started is new to them.
export const REQUEST_STATUSES = [
  { value: 'PENDING_FINANCE', label: 'Pending Finance review', financeLabel: 'New', variant: 'warning' },
  { value: 'UNDER_REVIEW', label: 'Under review', variant: 'info' },
  { value: 'PAID', label: 'Paid', variant: 'success' },
  { value: 'CANCELLED', label: 'Cancelled', variant: 'secondary' },
];

// The list's status filter (?status=): the open ones are those not paid or cancelled yet.
export const REQUEST_FILTERS = [
  { value: 'open', label: 'Waiting for payment' },
  ...REQUEST_STATUSES.map((status) => ({ value: status.value.toLowerCase(), label: status.label })),
];
export const FINANCE_REQUEST_FILTERS = [
  { value: 'open', label: 'To pay' },
  ...REQUEST_STATUSES.map((status) => ({ value: status.value.toLowerCase(), label: status.financeLabel || status.label })),
];

/** Whether `asked`, a payment request, still waits to be paid. */
export function isOpenRequest(asked) {
  return asked?.status === 'PENDING_FINANCE' || asked?.status === 'UNDER_REVIEW';
}

/** What Finance does next with `asked`: review a new one, carry on with their own, or look at any other. */
export function financeAction(asked, user) {
  if (asked.status === 'PENDING_FINANCE') return 'Review';
  return asked.status === 'UNDER_REVIEW' && asked.reviewed_by?.id === user?.id ? 'Continue' : 'View';
}

/** What a tutor owed `outstanding` is still owed once `amount` of it is paid. */
export function leftAfter(outstanding, amount) {
  return Math.max(Number(outstanding) - Number(amount), 0);
}

/** "Farah Finance (finance_01)": who did something, by name and the username they sign in with. */
export function accountLabel(account) {
  if (!account) return '—';
  const name = account.name || account.username || '—';
  return account.username && account.username !== name ? `${name} (${account.username})` : name;
}

// An amount in rupees as typed: digits, and at most two decimals.
export const AMOUNT_RE = /^\s*\d+(\.\d{1,2})?\s*$/;

/** Why `value`, as typed, cannot be asked of Finance for a tutor owed `outstanding`, or ''. */
export function requestAmountProblem(value, outstanding) {
  if (!AMOUNT_RE.test(value) || !(Number(value) > 0)) return 'Enter the amount in rupees, such as 7625 or 7625.50.';
  if (Number(value) > Number(outstanding)) return `The request can be at most the ${formatInr(outstanding)} outstanding.`;
  return '';
}

// -------------------------------------------------------------- bank details

// Where a tutor is paid, each optional: the API's fields, in the order they are read out.
export const BANK_FIELDS = [
  { name: 'bank_holder_name', label: 'Bank holder name', maxLength: 150 },
  { name: 'bank_name', label: 'Bank name', maxLength: 150 },
  { name: 'ifsc_code', label: 'IFSC code', maxLength: 20, hint: '11 characters, such as HDFC0001234.', code: true },
  { name: 'account_number', label: 'Account number', maxLength: 50, code: true },
];
export const NO_BANK_DETAILS = Object.fromEntries(BANK_FIELDS.map((field) => [field.name, '']));

// Typed or pasted with an IFSC or account number, and no part of it.
const plain = (value) => String(value ?? '').replace(/[\s-]+/g, '').toUpperCase();

/** `values`, the bank details as typed, as the API stores them. */
export function bankValues(values) {
  return Object.fromEntries(
    BANK_FIELDS.map((field) => [
      field.name,
      field.code ? plain(values?.[field.name]) : String(values?.[field.name] ?? '').trim().replace(/\s+/g, ' '),
    ])
  );
}

/** Each bank field that cannot be saved as typed, with why: every one may be blank. */
export function bankProblems(values) {
  const { ifsc_code: ifsc, account_number: number } = bankValues(values);
  const problems = {};
  if (ifsc && !/^[A-Z]{4}0[A-Z0-9]{6}$/.test(ifsc)) {
    problems.ifsc_code = 'An IFSC is 11 characters: four letters, a zero, then six letters or digits.';
  }
  if (number && !/^[A-Z0-9]{4,34}$/.test(number)) problems.account_number = 'Enter the account number: 4 to 34 digits or letters.';
  return problems;
}

/** Whether `bank` holds any bank detail. */
export function hasBankDetails(bank) {
  return BANK_FIELDS.some((field) => bank?.[field.name]);
}
